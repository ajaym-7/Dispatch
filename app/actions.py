import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent import ToolContext, ToolDenied, ToolRegistry
from app.mock_shop_actions import (
    MockShopActionError,
    execute_mock_action,
    existing_mock_shop_result,
)
from app.models import (
    ActionAuditEvent,
    ActionExecution,
    ActionProposal,
    Customer,
    InboundMessage,
    Order,
)

_ORDER_ID_PATTERN = re.compile(r"^order-\d{5}$")
_SUPPORTED_FAULTS = {None, "rate_limit", "timeout", "partial_failure"}


class ActionError(RuntimeError):
    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class ApprovalResult:
    proposal_id: str
    proposal_status: str
    execution_id: str
    execution_status: str
    attempt_count: int
    result: dict[str, object]
    replayed: bool


def _record_audit(
    session: Session,
    proposal_id: str,
    event_type: str,
    details: dict[str, object],
    *,
    idempotency_key: str | None = None,
) -> None:
    if idempotency_key is not None:
        existing = session.scalar(
            select(ActionAuditEvent.id).where(
                ActionAuditEvent.proposal_id == proposal_id,
                ActionAuditEvent.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return
    session.add(
        ActionAuditEvent(
            proposal_id=proposal_id,
            event_type=event_type,
            actor="approval_api",
            idempotency_key=idempotency_key,
            details=details,
        )
    )


def _proposal_order_id(proposal: ActionProposal) -> str:
    value = proposal.parameters.get("order_id")
    if not isinstance(value, str) or not _ORDER_ID_PATTERN.fullmatch(value):
        raise ActionError("invalid_proposal_order")
    return value


def _eligibility_for_proposal(
    session: Session,
    proposal: ActionProposal,
    *,
    amount_cents_override: int | None = None,
    verify_snapshot: bool = True,
) -> dict[str, object]:
    if proposal.action_type not in {"refund", "cancel_order"}:
        raise ActionError("action_not_executable")
    if set(proposal.parameters).difference(
        {"order_id", "approval_required", "amount_cents"}
    ):
        raise ActionError("unexpected_proposal_parameter")
    message = session.get(InboundMessage, proposal.inbound_message_id)
    if (
        message is None
        or not message.identity_verified
        or message.customer_id is None
        or proposal.customer_id != message.customer_id
    ):
        raise ActionError("verified_identity_required")
    customer = session.get(Customer, proposal.customer_id)
    if customer is None:
        raise ActionError("verified_customer_unavailable")
    if customer.risk_flag:
        raise ActionError("risk_routed")

    order_id = _proposal_order_id(proposal)
    action = "refund" if proposal.action_type == "refund" else "cancellation"
    requested_cents: int | None = None
    if action == "refund":
        amount = (
            amount_cents_override
            if amount_cents_override is not None
            else proposal.parameters.get("amount_cents")
        )
        if type(amount) is not int or amount <= 0:
            raise ActionError("invalid_proposal_amount")
        requested_cents = amount
    elif "amount_cents" in proposal.parameters:
        raise ActionError("unexpected_proposal_amount")

    context = ToolContext(
        session=session,
        trace_id=proposal.trace_id,
        message=message,
        verified_customer_id=customer.id,
    )
    try:
        result = ToolRegistry(context).execute(
            "check_eligibility",
            {
                "action": action,
                "order_id": order_id,
                "requested_cents": requested_cents,
            },
        )
    except ToolDenied as error:
        raise ActionError(error.reason_code) from error
    if result.get("eligible") is not True:
        raise ActionError("policy_no_longer_allows_action")
    policy_ids = result.get("policy_ids")
    if not isinstance(policy_ids, list) or not all(
        isinstance(policy_id, str) for policy_id in policy_ids
    ):
        raise ActionError("invalid_policy_result")
    if verify_snapshot and policy_ids != proposal.policy_ids:
        raise ActionError("policy_changed")
    approval_required = proposal.parameters.get("approval_required")
    current_approval_required = result.get("approval_required")
    if not isinstance(current_approval_required, bool):
        raise ActionError("invalid_policy_result")
    if verify_snapshot and approval_required is not current_approval_required:
        raise ActionError("approval_requirement_changed")
    return result


def edit_refund_proposal(
    session: Session,
    proposal_id: str,
    amount_cents: int,
    idempotency_key: str,
) -> ActionProposal:
    if type(amount_cents) is not int or amount_cents <= 0:
        raise ActionError("invalid_proposal_amount", 422)
    proposal = session.scalar(
        select(ActionProposal).where(ActionProposal.id == proposal_id).with_for_update()
    )
    if proposal is None:
        raise ActionError("proposal_not_found", 404)
    if proposal.status != "pending":
        raise ActionError("proposal_not_pending")
    if proposal.action_type != "refund":
        raise ActionError("only_refund_proposals_are_editable")

    existing_event = session.scalar(
        select(ActionAuditEvent).where(
            ActionAuditEvent.proposal_id == proposal.id,
            ActionAuditEvent.idempotency_key == idempotency_key,
        )
    )
    if existing_event is not None:
        if (
            existing_event.event_type == "edited"
            and existing_event.details.get("new_amount_cents") == amount_cents
            and proposal.parameters.get("amount_cents") == amount_cents
        ):
            return proposal
        raise ActionError("idempotency_key_conflict")

    eligibility = _eligibility_for_proposal(
        session,
        proposal,
        amount_cents_override=amount_cents,
        verify_snapshot=False,
    )
    policy_ids = eligibility.get("policy_ids")
    approval_required = eligibility.get("approval_required")
    if (
        not isinstance(policy_ids, list)
        or not all(isinstance(policy_id, str) for policy_id in policy_ids)
        or not isinstance(approval_required, bool)
    ):
        raise ActionError("invalid_policy_result")
    previous_amount = proposal.parameters.get("amount_cents")
    updated_parameters = dict(proposal.parameters)
    updated_parameters["amount_cents"] = amount_cents
    updated_parameters["approval_required"] = approval_required
    proposal.parameters = updated_parameters
    proposal.policy_ids = policy_ids
    _record_audit(
        session,
        proposal.id,
        "edited",
        {
            "old_amount_cents": previous_amount,
            "new_amount_cents": amount_cents,
            "policy_ids": policy_ids,
        },
        idempotency_key=idempotency_key,
    )
    session.commit()
    return proposal


def _result(
    proposal: ActionProposal, execution: ActionExecution, *, replayed: bool
) -> ApprovalResult:
    return ApprovalResult(
        proposal_id=proposal.id,
        proposal_status=proposal.status,
        execution_id=execution.id,
        execution_status=execution.status,
        attempt_count=execution.attempt_count,
        result=execution.result,
        replayed=replayed,
    )


def _mark_failed_proposal(
    session: Session,
    proposal_id: str,
    code: str,
    idempotency_key: str,
) -> None:
    proposal = session.get(ActionProposal, proposal_id)
    if proposal is None:
        raise ActionError("proposal_not_found", 404)
    proposal.status = "human_review" if code == "risk_routed" else "stale"
    _record_audit(
        session,
        proposal.id,
        "risk_routed" if code == "risk_routed" else "approval_denied",
        {"reason": code, "status": proposal.status},
        idempotency_key=idempotency_key,
    )
    session.commit()


def approve_proposal(
    session: Session,
    proposal_id: str,
    idempotency_key: str,
    *,
    execution_enabled: bool = False,
    block_reason: str = "kill_switch_engaged",
    fault_mode: str | None = None,
) -> ApprovalResult:
    if fault_mode not in _SUPPORTED_FAULTS:
        raise ActionError("unsupported_fault_mode", 400)
    proposal = session.scalar(
        select(ActionProposal).where(ActionProposal.id == proposal_id).with_for_update()
    )
    if proposal is None:
        raise ActionError("proposal_not_found", 404)
    execution = session.scalar(
        select(ActionExecution)
        .where(ActionExecution.proposal_id == proposal.id)
        .with_for_update()
    )
    if proposal.status == "completed":
        if execution is None or execution.status != "completed":
            raise ActionError("inconsistent_execution_state", 500)
        return _result(proposal, execution, replayed=True)
    if not execution_enabled:
        _record_audit(
            session,
            proposal.id,
            "execution_blocked",
            {"reason": block_reason},
        )
        session.commit()
        raise ActionError(block_reason, 423)
    if proposal.status == "pending":
        try:
            _eligibility_for_proposal(session, proposal)
        except ActionError as error:
            _mark_failed_proposal(session, proposal.id, error.code, idempotency_key)
            raise
        if execution is None:
            execution = ActionExecution(
                id=str(uuid.uuid4()),
                proposal_id=proposal.id,
                idempotency_key=proposal.id,
                status="pending",
                attempt_count=0,
            )
            session.add(execution)
        proposal.status = "approved"
        _record_audit(
            session,
            proposal.id,
            "approved",
            {
                "action_type": proposal.action_type,
                "status": proposal.status,
            },
            idempotency_key=idempotency_key,
        )
        session.commit()
    elif proposal.status != "approved":
        raise ActionError("proposal_not_pending")
    elif execution is None:
        raise ActionError("inconsistent_execution_state", 500)

    return _execute_approved_proposal(
        session,
        proposal.id,
        execution.id,
        fault_mode=fault_mode,
    )


def _apply_action(
    session: Session, proposal: ActionProposal, idempotency_key: str
) -> dict[str, object]:
    order_id = _proposal_order_id(proposal)
    amount = proposal.parameters.get("amount_cents")
    requested_cents = amount if type(amount) is int else None
    if proposal.customer_id is None:
        raise ActionError("verified_customer_required")
    try:
        existing = existing_mock_shop_result(
            session,
            idempotency_key=idempotency_key,
            action_type=proposal.action_type,
            customer_id=proposal.customer_id,
            order_id=order_id,
            amount_cents=requested_cents,
        )
    except MockShopActionError as error:
        raise ActionError(error.code) from error
    if existing is not None:
        return existing

    order = session.scalar(
        select(Order)
        .where(Order.id == order_id, Order.customer_id == proposal.customer_id)
        .with_for_update()
    )
    if order is None:
        raise ActionError("order_not_found_for_verified_customer")
    _eligibility_for_proposal(session, proposal)
    try:
        return execute_mock_action(
            session,
            idempotency_key=idempotency_key,
            action_type=proposal.action_type,
            customer_id=proposal.customer_id,
            order_id=order_id,
            amount_cents=requested_cents,
        )
    except MockShopActionError as error:
        raise ActionError(error.code) from error


def _execute_approved_proposal(
    session: Session,
    proposal_id: str,
    execution_id: str,
    *,
    fault_mode: str | None,
) -> ApprovalResult:
    proposal = session.get(ActionProposal, proposal_id)
    execution = session.get(ActionExecution, execution_id)
    if proposal is None or execution is None:
        raise ActionError("inconsistent_execution_state", 500)
    if execution.status == "completed":
        return _result(proposal, execution, replayed=True)
    if proposal.status != "approved":
        raise ActionError("proposal_not_approved")

    execution.attempt_count += 1
    execution.status = "running"
    execution.error_code = None
    _record_audit(
        session,
        proposal.id,
        "execution_started",
        {"attempt": execution.attempt_count},
    )
    session.commit()

    if fault_mode == "rate_limit":
        execution.status = "retryable"
        execution.error_code = "rate_limit"
        _record_audit(
            session,
            proposal.id,
            "execution_retryable",
            {"reason": "rate_limit", "attempt": execution.attempt_count},
        )
        session.commit()
        raise ActionError("injected_rate_limit", 429)

    try:
        result = _apply_action(session, proposal, execution.idempotency_key)
        execution.status = "completed"
        execution.result = result
        proposal.status = "completed"
        _record_audit(
            session,
            proposal.id,
            "execution_completed",
            {
                "action_type": proposal.action_type,
                "order_id": result["order_id"],
                "status": proposal.status,
            },
        )
        session.commit()
    except ActionError as error:
        session.rollback()
        proposal = session.get(ActionProposal, proposal_id)
        execution = session.get(ActionExecution, execution_id)
        if proposal is None or execution is None:
            raise ActionError("inconsistent_execution_state", 500) from error
        proposal.status = "human_review" if error.code == "risk_routed" else "stale"
        execution.status = "failed"
        execution.error_code = error.code
        _record_audit(
            session,
            proposal.id,
            "risk_routed" if error.code == "risk_routed" else "execution_denied",
            {"reason": error.code, "status": proposal.status},
        )
        session.commit()
        raise
    except SQLAlchemyError as error:
        session.rollback()
        proposal = session.get(ActionProposal, proposal_id)
        execution = session.get(ActionExecution, execution_id)
        if proposal is None or execution is None:
            raise
        execution.status = "retryable"
        execution.error_code = "database_error"
        _record_audit(
            session,
            proposal.id,
            "execution_retryable",
            {"reason": "database_error", "attempt": execution.attempt_count},
        )
        session.commit()
        raise ActionError("execution_storage_error", 503) from error

    if fault_mode == "timeout":
        raise ActionError("injected_timeout_after_commit", 504)
    if fault_mode == "partial_failure":
        raise ActionError("injected_partial_failure_after_commit", 503)
    return _result(proposal, execution, replayed=False)


def reject_proposal(session: Session, proposal_id: str, idempotency_key: str) -> str:
    proposal = session.scalar(
        select(ActionProposal).where(ActionProposal.id == proposal_id).with_for_update()
    )
    if proposal is None:
        raise ActionError("proposal_not_found", 404)
    if proposal.status == "rejected":
        return proposal.status
    if proposal.status != "pending":
        raise ActionError("proposal_not_pending")
    proposal.status = "rejected"
    _record_audit(
        session,
        proposal.id,
        "rejected",
        {"status": proposal.status},
        idempotency_key=idempotency_key,
    )
    session.commit()
    return proposal.status
