import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.actions import ActionError, approve_proposal, edit_refund_proposal
from app.agent import ToolContext, ToolRegistry
from app.main import ApprovalMode, create_app
from app.mock_shop_actions import MockShopActionError, execute_mock_action
from app.models import (
    ActionAuditEvent,
    ActionExecution,
    ActionProposal,
    AgentTrace,
    Base,
    Customer,
    InboundMessage,
    MockShopOperation,
    Order,
    Payment,
)

APPROVAL_TOKEN = "synthetic-approval-token"


def make_proposal(
    *, action_type: str = "refund", amount_cents: int = 1000, risk_flag: bool = False
) -> tuple[Engine, sessionmaker[Session], str]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    customer_id = "cust-0001"
    message_id = str(uuid.uuid4())
    trace_id = str(uuid.uuid4())
    proposal_id = str(uuid.uuid4())
    with factory() as session:
        customer = Customer(
            id=customer_id,
            email="customer0001@example.test",
            display_name="Demo Customer",
            risk_flag=risk_flag,
        )
        order_status = "processing" if action_type == "cancel_order" else "delivered"
        order = Order(
            id="order-00001",
            customer_id=customer_id,
            status=order_status,
            ordered_at=datetime.now(UTC) - timedelta(days=2),
            delivered_at=(
                datetime.now(UTC) - timedelta(days=1)
                if action_type == "refund"
                else None
            ),
            total_cents=5000,
            currency="USD",
        )
        message = InboundMessage(
            id=message_id,
            message_id=f"synthetic-{message_id}",
            sender_email=customer.email,
            subject="Synthetic action request",
            normalized_body="Please help with the synthetic order.",
            intent="refund_request",
            urgency="normal",
            sentiment="neutral",
            customer_id=customer_id,
            order_id=order.id,
            identity_verified=True,
            status="agent_completed",
        )
        trace = AgentTrace(
            id=trace_id,
            inbound_message_id=message_id,
            status="completed",
        )
        session.add_all([customer, order, message, trace])
        if action_type == "refund":
            session.add(
                Payment(
                    id="payment-00001",
                    order_id=order.id,
                    amount_cents=5000,
                    refunded_cents=0,
                    status="captured",
                    created_at=datetime.now(UTC) - timedelta(days=1),
                )
            )
        session.flush()
        action = "refund" if action_type == "refund" else "cancellation"
        requested_cents = amount_cents if action_type == "refund" else None
        eligibility = ToolRegistry(
            ToolContext(
                session=session,
                trace_id=trace_id,
                message=message,
                verified_customer_id=customer_id,
            )
        ).execute(
            "check_eligibility",
            {
                "action": action,
                "order_id": order.id,
                "requested_cents": requested_cents,
            },
        )
        assert eligibility["eligible"] is True
        parameters: dict[str, object] = {
            "order_id": order.id,
            "approval_required": eligibility["approval_required"],
        }
        if requested_cents is not None:
            parameters["amount_cents"] = requested_cents
        session.add(
            ActionProposal(
                id=proposal_id,
                trace_id=trace_id,
                inbound_message_id=message_id,
                customer_id=customer_id,
                action_type=action_type,
                parameters=parameters,
                rationale="Synthetic test proposal",
                policy_ids=eligibility["policy_ids"],
                status="pending",
            )
        )
        session.commit()
    return engine, factory, proposal_id


def run_request[T](
    factory: sessionmaker[Session],
    operation: Callable[[AsyncClient], Awaitable[T]],
    *,
    approval_mode: ApprovalMode = "manual",
    kill_switch_enabled: bool = False,
) -> T:
    async def run() -> T:
        app = create_app(
            session_factory=factory,
            run_agent=False,
            approval_token=APPROVAL_TOKEN,
            approval_mode=approval_mode,
            kill_switch_enabled=kill_switch_enabled,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await operation(client)

    return asyncio.run(run())


def request_headers(key: str = "approval-request-0001") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {APPROVAL_TOKEN}",
        "Idempotency-Key": key,
    }


def test_approval_requires_auth_and_is_disabled_by_default() -> None:
    engine, factory, proposal_id = make_proposal()
    response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve",
            headers={"Authorization": "Bearer wrong", "Idempotency-Key": "x"},
        ),
    )

    assert response.status_code == 401
    disabled_response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve",
            headers=request_headers("disabled-mode-request"),
        ),
        approval_mode="disabled",
    )
    assert disabled_response.status_code == 503
    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        assert proposal is not None
        assert proposal.status == "pending"
        assert session.scalar(select(func.count()).select_from(ActionExecution)) == 0
    engine.dispose()


def test_approval_configuration_defaults_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for setting in (
        "DISPATCH_APPROVAL_TOKEN",
        "DISPATCH_APPROVAL_MODE",
        "DISPATCH_KILL_SWITCH_ENABLED",
    ):
        monkeypatch.delenv(setting, raising=False)
    engine, factory, _ = make_proposal()
    app = create_app(session_factory=factory, run_agent=False)

    assert app.state.approval_mode == "disabled"
    assert app.state.kill_switch_enabled is True
    with pytest.raises(ValueError, match="requires DISPATCH_APPROVAL_TOKEN"):
        create_app(session_factory=factory, approval_mode="manual")
    engine.dispose()


def test_approved_cancellation_updates_only_the_verified_order() -> None:
    engine, factory, proposal_id = make_proposal(action_type="cancel_order")
    response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve", headers=request_headers()
        ),
    )

    assert response.status_code == 200
    assert response.json()["result"] == {
        "action_type": "cancel_order",
        "order_id": "order-00001",
    }
    with factory() as session:
        order = session.get(Order, "order-00001")
        proposal = session.get(ActionProposal, proposal_id)
        assert order is not None
        assert order.status == "cancelled"
        assert proposal is not None
        assert proposal.status == "completed"
    engine.dispose()


def test_approval_replay_executes_refund_once() -> None:
    engine, factory, proposal_id = make_proposal()
    response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve", headers=request_headers()
        ),
    )
    replay = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve", headers=request_headers()
        ),
    )

    assert response.status_code == 200
    assert response.json()["execution_status"] == "completed"
    assert response.json()["result"]["refunded_cents"] == 1000
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    with factory() as session:
        payment = session.get(Payment, "payment-00001")
        proposal = session.get(ActionProposal, proposal_id)
        assert payment is not None
        assert payment.refunded_cents == 1000
        assert proposal is not None
        assert proposal.status == "completed"
        execution = session.scalar(
            select(ActionExecution).where(ActionExecution.proposal_id == proposal_id)
        )
        assert execution is not None
        assert execution.attempt_count == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(ActionAuditEvent)
                .where(
                    ActionAuditEvent.proposal_id == proposal_id,
                    ActionAuditEvent.event_type == "execution_completed",
                )
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(MockShopOperation)
                .where(MockShopOperation.idempotency_key == proposal_id)
            )
            == 1
        )
    engine.dispose()


@pytest.mark.parametrize(
    ("fault_mode", "status_code", "first_attempt_status"),
    [
        ("rate_limit", 429, "retryable"),
        ("timeout", 504, "completed"),
        ("partial_failure", 503, "completed"),
    ],
)
def test_fault_retries_preserve_idempotent_refund(
    fault_mode: str, status_code: int, first_attempt_status: str
) -> None:
    engine, factory, proposal_id = make_proposal()
    with factory() as session:
        with pytest.raises(ActionError) as error:
            approve_proposal(
                session,
                proposal_id,
                f"fault-{fault_mode}",
                execution_enabled=True,
                fault_mode=fault_mode,
            )
        assert error.value.status_code == status_code

    with factory() as session:
        execution = session.scalar(
            select(ActionExecution).where(ActionExecution.proposal_id == proposal_id)
        )
        payment = session.get(Payment, "payment-00001")
        assert execution is not None
        assert execution.status == first_attempt_status
        assert payment is not None
        assert payment.refunded_cents == (0 if fault_mode == "rate_limit" else 1000)
        result = approve_proposal(
            session,
            proposal_id,
            f"retry-{fault_mode}",
            execution_enabled=True,
        )
        assert result.execution_status == "completed"

    with factory() as session:
        payment = session.get(Payment, "payment-00001")
        assert payment is not None
        assert payment.refunded_cents == 1000
        execution = session.scalar(
            select(ActionExecution).where(ActionExecution.proposal_id == proposal_id)
        )
        assert execution is not None
        assert execution.status == "completed"
        assert execution.attempt_count == (2 if fault_mode == "rate_limit" else 1)
    engine.dispose()


def test_policy_is_rechecked_before_approval() -> None:
    engine, factory, proposal_id = make_proposal()
    with factory() as session:
        order = session.get(Order, "order-00001")
        assert order is not None
        order.delivered_at = datetime.now(UTC) - timedelta(days=60)
        session.commit()

    with (
        factory() as session,
        pytest.raises(ActionError, match="policy_no_longer_allows_action"),
    ):
        approve_proposal(
            session,
            proposal_id,
            "stale-policy-request",
            execution_enabled=True,
        )

    with factory() as session:
        stored_proposal = session.get(ActionProposal, proposal_id)
        payment = session.get(Payment, "payment-00001")
        assert stored_proposal is not None
        assert stored_proposal.status == "stale"
        assert payment is not None
        assert payment.refunded_cents == 0
        assert session.scalar(select(func.count()).select_from(ActionAuditEvent)) == 1
    engine.dispose()


def test_refund_proposal_edit_revalidates_and_replays_idempotently() -> None:
    engine, factory, proposal_id = make_proposal()
    with factory() as session:
        proposal = edit_refund_proposal(session, proposal_id, 3000, "edit-request-0001")
        assert proposal.parameters["amount_cents"] == 3000
        assert proposal.parameters["approval_required"] is True
        assert proposal.status == "pending"
        replay = edit_refund_proposal(session, proposal_id, 3000, "edit-request-0001")
        assert replay.parameters["amount_cents"] == 3000

    with (
        factory() as session,
        pytest.raises(ActionError, match="policy_no_longer_allows_action"),
    ):
        edit_refund_proposal(session, proposal_id, 6000, "edit-request-0002")

    with factory() as session:
        stored_proposal = session.get(ActionProposal, proposal_id)
        assert stored_proposal is not None
        assert stored_proposal.parameters["amount_cents"] == 3000
        assert (
            session.scalar(
                select(func.count())
                .select_from(ActionAuditEvent)
                .where(
                    ActionAuditEvent.proposal_id == proposal_id,
                    ActionAuditEvent.event_type == "edited",
                )
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(ActionExecution)) == 0
    engine.dispose()


def test_approval_rejects_proposal_customer_mismatch() -> None:
    engine, factory, proposal_id = make_proposal()
    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        assert proposal is not None
        proposal.customer_id = "cust-9999"
        session.commit()

    with (
        factory() as session,
        pytest.raises(ActionError, match="verified_identity_required"),
    ):
        approve_proposal(
            session,
            proposal_id,
            "mismatched-customer-request",
            execution_enabled=True,
        )

    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        payment = session.get(Payment, "payment-00001")
        assert proposal is not None
        assert proposal.status == "stale"
        assert payment is not None
        assert payment.refunded_cents == 0
    engine.dispose()


def test_risk_flag_routes_approval_to_human_review() -> None:
    engine, factory, proposal_id = make_proposal(risk_flag=True)
    with factory() as session, pytest.raises(ActionError, match="risk_routed"):
        approve_proposal(
            session,
            proposal_id,
            "risk-routed-request",
            execution_enabled=True,
        )

    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        assert proposal is not None
        assert proposal.status == "human_review"
        assert session.scalar(select(func.count()).select_from(ActionExecution)) == 0
    engine.dispose()


def test_kill_switch_blocks_then_allows_explicit_manual_approval() -> None:
    engine, factory, proposal_id = make_proposal()

    async def run() -> tuple[Response, Response, Response]:
        app = create_app(
            session_factory=factory,
            run_agent=False,
            approval_token=APPROVAL_TOKEN,
            approval_mode="manual",
            kill_switch_enabled=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            blocked = await client.post(
                f"/approvals/{proposal_id}/approve", headers=request_headers()
            )
            app.state.kill_switch_enabled = False
            allowed = await client.post(
                f"/approvals/{proposal_id}/approve",
                headers=request_headers("approval-request-0002"),
            )
            app.state.kill_switch_enabled = True
            replay = await client.post(
                f"/approvals/{proposal_id}/approve",
                headers=request_headers("approval-request-0002"),
            )
            return blocked, allowed, replay

    blocked, allowed, replay = asyncio.run(run())
    assert blocked.status_code == 423
    assert blocked.json()["detail"] == "kill_switch_engaged"
    assert allowed.status_code == 200
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    with factory() as session:
        events = session.scalars(
            select(ActionAuditEvent)
            .where(ActionAuditEvent.proposal_id == proposal_id)
            .order_by(ActionAuditEvent.id)
        ).all()
        assert [event.event_type for event in events] == [
            "execution_blocked",
            "approved",
            "execution_started",
            "execution_completed",
        ]
    engine.dispose()


def test_shadow_mode_records_and_blocks_execution() -> None:
    engine, factory, proposal_id = make_proposal()
    response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/approve", headers=request_headers()
        ),
        approval_mode="shadow",
    )

    assert response.status_code == 423
    assert response.json()["detail"] == "shadow_mode"
    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        assert proposal is not None
        assert proposal.status == "pending"
        event = session.scalar(
            select(ActionAuditEvent).where(
                ActionAuditEvent.proposal_id == proposal_id,
                ActionAuditEvent.event_type == "execution_blocked",
            )
        )
        assert event is not None
        assert event.details["reason"] == "shadow_mode"
        assert session.scalar(select(func.count()).select_from(ActionExecution)) == 0
    engine.dispose()


def test_mock_shop_operation_replay_is_idempotent() -> None:
    engine, factory, _ = make_proposal()
    with factory() as session:
        first = execute_mock_action(
            session,
            idempotency_key="mock-shop-key",
            action_type="refund",
            customer_id="cust-0001",
            order_id="order-00001",
            amount_cents=500,
        )
        session.commit()
        second = execute_mock_action(
            session,
            idempotency_key="mock-shop-key",
            action_type="refund",
            customer_id="cust-0001",
            order_id="order-00001",
            amount_cents=500,
        )
        assert second == first
        with pytest.raises(MockShopActionError, match="idempotency_key_conflict"):
            execute_mock_action(
                session,
                idempotency_key="mock-shop-key",
                action_type="refund",
                customer_id="cust-0001",
                order_id="order-00001",
                amount_cents=600,
            )
        payment = session.get(Payment, "payment-00001")
        assert payment is not None
        assert payment.refunded_cents == 500
    engine.dispose()


def test_rejection_is_authenticated_and_audited() -> None:
    engine, factory, proposal_id = make_proposal()
    response = run_request(
        factory,
        lambda client: client.post(
            f"/approvals/{proposal_id}/reject", headers=request_headers()
        ),
    )

    assert response.status_code == 200
    assert response.json()["proposal_status"] == "rejected"
    with factory() as session:
        proposal = session.get(ActionProposal, proposal_id)
        assert proposal is not None
        assert proposal.status == "rejected"
        event = session.scalar(
            select(ActionAuditEvent).where(
                ActionAuditEvent.proposal_id == proposal_id,
                ActionAuditEvent.event_type == "rejected",
            )
        )
        assert event is not None
        assert event.actor == "approval_api"
    engine.dispose()
