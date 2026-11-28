import re
import smtplib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ActionExecution,
    ActionProposal,
    Customer,
    InboundMessage,
    SandboxOutboundEmail,
    utc_now,
)

_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ORDER_ID_PATTERN = re.compile(r"^order-\d{5}$")
_SANDBOX_EMAIL_DOMAIN = "@example.test"
MAILPIT_SMTP_HOST = "127.0.0.1"
MAILPIT_SMTP_PORT = 1025
SANDBOX_SENDER = "dispatch-sandbox@example.test"


class SandboxEmailError(RuntimeError):
    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class SandboxCaptureResult:
    email: SandboxOutboundEmail
    replayed: bool


def send_to_mailpit(email: SandboxOutboundEmail) -> None:
    if not email.recipient_email.casefold().endswith(_SANDBOX_EMAIL_DOMAIN):
        raise SandboxEmailError("sandbox_recipient_must_be_synthetic", 403)

    message = EmailMessage()
    message["From"] = SANDBOX_SENDER
    message["To"] = email.recipient_email
    message["Subject"] = email.subject
    message["Message-ID"] = f"<dispatch-{email.id}@example.test>"
    message["X-Dispatch-Sandbox"] = "mailpit"
    message.set_content(email.body)

    try:
        with smtplib.SMTP(
            MAILPIT_SMTP_HOST, MAILPIT_SMTP_PORT, timeout=5
        ) as connection:
            refused = connection.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        raise SandboxEmailError("mailpit_delivery_failed", 503) from error
    if refused:
        raise SandboxEmailError("mailpit_recipient_rejected", 503)


def _approved_reply_body(session: Session, email: SandboxOutboundEmail) -> str:
    proposals = session.scalars(
        select(ActionProposal).where(
            ActionProposal.inbound_message_id == email.inbound_message_id
        )
    ).all()
    if not proposals:
        return email.body
    if any(proposal.status != "completed" for proposal in proposals):
        raise SandboxEmailError("action_approval_required", 409)

    confirmations: list[str] = []
    for proposal in proposals:
        if proposal.action_type not in {"refund", "cancel_order"}:
            raise SandboxEmailError("unsupported_approved_action", 409)
        execution = session.scalar(
            select(ActionExecution).where(ActionExecution.proposal_id == proposal.id)
        )
        if execution is None or execution.status != "completed":
            raise SandboxEmailError("action_execution_not_completed", 409)
        order_id = execution.result.get("order_id")
        if not isinstance(order_id, str) or not _ORDER_ID_PATTERN.fullmatch(order_id):
            raise SandboxEmailError("invalid_completed_action_result", 409)
        if proposal.action_type == "refund":
            refunded_cents = execution.result.get("refunded_cents")
            if type(refunded_cents) is not int or refunded_cents <= 0:
                raise SandboxEmailError("invalid_completed_action_result", 409)
            amount = f"${refunded_cents // 100}.{refunded_cents % 100:02d}"
            confirmations.append(
                f"Your refund of {amount} for order {order_id} has been "
                "approved and processed."
            )
        else:
            confirmations.append(
                f"Your cancellation for order {order_id} has been approved "
                "and processed."
            )
    return "\n\n".join(confirmations)


def capture_sandbox_email(
    session: Session,
    message_id: str,
    idempotency_key: str,
    *,
    sender: Callable[[SandboxOutboundEmail], None] = send_to_mailpit,
) -> SandboxCaptureResult:
    if not _IDEMPOTENCY_KEY_PATTERN.fullmatch(idempotency_key):
        raise SandboxEmailError("invalid_idempotency_key", 422)

    message = session.get(InboundMessage, message_id)
    if message is None or not message.identity_verified or message.customer_id is None:
        raise SandboxEmailError("verified_identity_required", 403)
    customer = session.get(Customer, message.customer_id)
    if customer is None or customer.email != message.sender_email:
        raise SandboxEmailError("verified_recipient_required", 403)
    if not customer.email.casefold().endswith(_SANDBOX_EMAIL_DOMAIN):
        raise SandboxEmailError("sandbox_recipient_must_be_synthetic", 403)

    email = session.scalar(
        select(SandboxOutboundEmail)
        .where(SandboxOutboundEmail.inbound_message_id == message.id)
        .with_for_update()
    )
    if email is None:
        raise SandboxEmailError("sandbox_draft_not_found", 404)

    existing = session.scalar(
        select(SandboxOutboundEmail).where(
            SandboxOutboundEmail.idempotency_key == idempotency_key
        )
    )
    if existing is not None and existing.id != email.id:
        raise SandboxEmailError("idempotency_key_conflict")
    if email.status == "captured":
        if email.idempotency_key == idempotency_key:
            return SandboxCaptureResult(email=email, replayed=True)
        raise SandboxEmailError("sandbox_email_already_captured")
    if email.status != "drafted":
        raise SandboxEmailError("sandbox_draft_not_pending")

    email.body = _approved_reply_body(session, email)
    sender(email)
    email.status = "captured"
    email.idempotency_key = idempotency_key
    email.captured_at = utc_now()
    session.commit()
    return SandboxCaptureResult(email=email, replayed=False)


def create_sandbox_draft(
    session: Session, message: InboundMessage, draft_body: str
) -> SandboxOutboundEmail | None:
    if not message.identity_verified or message.customer_id is None:
        return None
    customer = session.get(Customer, message.customer_id)
    if customer is None or customer.email != message.sender_email:
        return None
    if not customer.email.casefold().endswith(_SANDBOX_EMAIL_DOMAIN):
        return None

    existing = session.scalar(
        select(SandboxOutboundEmail).where(
            SandboxOutboundEmail.inbound_message_id == message.id
        )
    )
    if existing is not None:
        return existing

    subject = message.subject
    if not subject.casefold().startswith("re:"):
        subject = f"Re: {subject}"
    email = SandboxOutboundEmail(
        id=str(uuid.uuid4()),
        inbound_message_id=message.id,
        recipient_email=customer.email,
        subject=subject[:200],
        body=draft_body,
        status="drafted",
    )
    session.add(email)
    return email
