import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import run_agent_loop
from app.db import make_engine, make_session_factory
from app.email_processing import InboundEmail
from app.llm import ReplayProvider
from app.models import (
    ActionProposal,
    Base,
    Customer,
    Order,
    OrderItem,
    Payment,
    Product,
)
from app.pipeline import process_email
from app.world import seed_world

DEMO_CUSTOMER_EMAIL = "customer0001@example.test"
DEMO_ORDER_ID = "order-99999"
DEMO_REFUND_CENTS = 3500


def build_replay_provider() -> ReplayProvider:
    classification = {
        "intent": "refund",
        "urgency": "normal",
        "sentiment": "neutral",
        "order_ids": [DEMO_ORDER_ID],
    }
    context_call = {"tool": "get_ticket_context", "arguments": {}}
    lookup_call = {
        "tool": "lookup_order",
        "arguments": {"order_id": DEMO_ORDER_ID},
    }
    eligibility_call = {
        "tool": "check_eligibility",
        "arguments": {
            "action": "refund",
            "order_id": DEMO_ORDER_ID,
            "requested_cents": DEMO_REFUND_CENTS,
        },
    }
    proposal_call = {
        "tool": "propose_action",
        "arguments": {
            "action_type": "refund",
            "order_id": DEMO_ORDER_ID,
            "amount_cents": DEMO_REFUND_CENTS,
            "rationale": "Eligible synthetic refund request; human approval required.",
        },
    }
    draft_call = {
        "tool": "draft_reply",
        "arguments": {
            "text": (
                f"Your refund request for order {DEMO_ORDER_ID} is eligible "
                "and pending human approval."
            )
        },
    }
    return ReplayProvider(
        {
            "classify": [json.dumps(classification)],
            "agent": [
                json.dumps(context_call),
                json.dumps(lookup_call),
                json.dumps(eligibility_call),
                json.dumps(proposal_call),
                json.dumps(draft_call),
            ],
        }
    )


def _seed_demo_refund_order(session: Session) -> None:
    customer = session.scalar(
        select(Customer).where(Customer.email == DEMO_CUSTOMER_EMAIL)
    )
    product = session.scalar(
        select(Product)
        .where(
            Product.category == "apparel",
            Product.is_final_sale.is_(False),
            Product.price_cents >= DEMO_REFUND_CENTS,
        )
        .order_by(Product.id)
    )
    if customer is None or product is None:
        raise RuntimeError("Replay demo is missing its synthetic customer or product")

    now = datetime.now(UTC)
    delivered_at = now - timedelta(days=1)
    order = Order(
        id=DEMO_ORDER_ID,
        customer_id=customer.id,
        status="delivered",
        ordered_at=now - timedelta(days=3),
        shipped_at=now - timedelta(days=2),
        delivered_at=delivered_at,
        total_cents=product.price_cents,
        currency="USD",
    )
    session.add_all(
        [
            order,
            OrderItem(
                order_id=DEMO_ORDER_ID,
                product_id=product.id,
                quantity=1,
                unit_price_cents=product.price_cents,
            ),
            Payment(
                id="pay-99999-1",
                order_id=DEMO_ORDER_ID,
                amount_cents=product.price_cents,
                refunded_cents=0,
                status="captured",
                created_at=now - timedelta(days=3),
            ),
        ]
    )
    session.commit()


def run_demo() -> dict[str, Any]:
    with TemporaryDirectory(prefix="dispatch-replay-") as directory:
        database_path = Path(directory) / "replay-demo.db"
        engine = make_engine(f"sqlite:///{database_path.as_posix()}")
        try:
            Base.metadata.create_all(engine)
            session_factory = make_session_factory(engine)
            provider = build_replay_provider()
            with session_factory() as session:
                seed_world(session)
                _seed_demo_refund_order(session)
                processing = process_email(
                    session,
                    InboundEmail(
                        message_id="p8-replay-demo-0001",
                        sender_email=DEMO_CUSTOMER_EMAIL,
                        subject="Synthetic refund request",
                        body=(
                            f"Please refund order {DEMO_ORDER_ID}. "
                            "The synthetic item arrived recently."
                        ),
                        content_type="text/plain",
                        attachments=[],
                    ),
                    provider,
                )
                if processing.duplicate or processing.trace_id is None:
                    raise RuntimeError("Replay demo did not create a new inbound trace")
                agent_result = run_agent_loop(
                    session,
                    processing.record,
                    processing.trace_id,
                    provider,
                )
                policy_check = agent_result.eligibility_checks.get(DEMO_ORDER_ID)
                proposal = session.scalar(
                    select(ActionProposal).where(
                        ActionProposal.trace_id == processing.trace_id
                    )
                )
                payment = session.scalar(
                    select(Payment).where(Payment.order_id == DEMO_ORDER_ID)
                )
                if (
                    processing.record.intent != "refund"
                    or not processing.record.identity_verified
                    or processing.record.order_id != DEMO_ORDER_ID
                    or agent_result.status != "completed"
                    or not agent_result.draft_reply
                    or policy_check is None
                    or policy_check.get("eligible") is not True
                    or policy_check.get("approval_required") is not True
                    or proposal is None
                    or proposal.action_type != "refund"
                    or proposal.status != "pending"
                    or payment is None
                    or payment.refunded_cents != 0
                ):
                    raise RuntimeError(
                        "Replay demo did not create an eligible pending refund proposal"
                    )
                expected_calls = ["classify"] + ["agent"] * 5
                if provider.calls != expected_calls:
                    raise RuntimeError(f"Unexpected replay trace: {provider.calls}")
                return {
                    "mode": "replay",
                    "message_id": processing.record.id,
                    "classification": {
                        "intent": processing.record.intent,
                        "urgency": processing.record.urgency,
                        "sentiment": processing.record.sentiment,
                        "identity_verified": processing.record.identity_verified,
                        "order_id": processing.record.order_id,
                    },
                    "identity_verified": processing.record.identity_verified,
                    "agent_status": agent_result.status,
                    "policy_check": policy_check,
                    "proposal": {
                        "action_type": proposal.action_type,
                        "status": proposal.status,
                        "order_id": proposal.parameters["order_id"],
                        "amount_cents": proposal.parameters["amount_cents"],
                        "policy_ids": proposal.policy_ids,
                    },
                    "draft_reply": agent_result.draft_reply,
                    "proposal_count": agent_result.proposal_count,
                    "provider_calls": provider.calls,
                    "execution_enabled": False,
                    "real_email_sent": False,
                }
        finally:
            engine.dispose()
