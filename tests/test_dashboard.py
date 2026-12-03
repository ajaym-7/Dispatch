import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import ToolContext, ToolRegistry
from app.llm import FakeProvider
from app.main import create_app
from app.models import (
    ActionAuditEvent,
    ActionProposal,
    AgentTrace,
    AgentTraceEvent,
    Base,
    Customer,
    InboundMessage,
    Order,
    Payment,
    SandboxOutboundEmail,
)

DASHBOARD_TOKEN = "synthetic-dashboard-token"


def make_dashboard_database() -> tuple[Engine, sessionmaker[Session], str, str]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    message_id = str(uuid.uuid4())
    trace_id = str(uuid.uuid4())
    proposal_id = str(uuid.uuid4())
    with factory() as session:
        customer = Customer(
            id="cust-0001",
            email="customer0001@example.test",
            display_name="Synthetic Dashboard Customer",
        )
        order = Order(
            id="order-00001",
            customer_id=customer.id,
            status="delivered",
            ordered_at=datetime.now(UTC) - timedelta(days=2),
            delivered_at=datetime.now(UTC) - timedelta(days=1),
            total_cents=5000,
            currency="USD",
        )
        message = InboundMessage(
            id=message_id,
            message_id=f"dashboard-test-{message_id}",
            sender_email=customer.email,
            subject="Synthetic refund request",
            normalized_body="Please refund order order-00001.",
            intent="refund",
            urgency="normal",
            sentiment="neutral",
            customer_id=customer.id,
            order_id=order.id,
            identity_verified=True,
            status="agent_completed",
        )
        trace = AgentTrace(
            id=trace_id,
            inbound_message_id=message.id,
            status="completed",
            steps=1,
        )
        session.add_all([customer, order, message, trace])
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
        eligibility = ToolRegistry(
            ToolContext(
                session=session,
                trace_id=trace.id,
                message=message,
                verified_customer_id=customer.id,
            )
        ).execute(
            "check_eligibility",
            {
                "action": "refund",
                "order_id": order.id,
                "requested_cents": 1000,
            },
        )
        session.add_all(
            [
                AgentTraceEvent(
                    trace_id=trace.id,
                    sequence=1,
                    event_type="classification",
                    details={"intent": "refund", "sender_verified": True},
                ),
                ActionProposal(
                    id=proposal_id,
                    trace_id=trace.id,
                    inbound_message_id=message.id,
                    customer_id=customer.id,
                    action_type="refund",
                    parameters={
                        "order_id": order.id,
                        "amount_cents": 1000,
                        "approval_required": eligibility["approval_required"],
                    },
                    rationale="Synthetic proposal pending human review.",
                    policy_ids=eligibility["policy_ids"],
                    status="pending",
                ),
            ]
        )
        session.add(
            SandboxOutboundEmail(
                id=str(uuid.uuid4()),
                inbound_message_id=message.id,
                recipient_email=customer.email,
                subject=f"Re: {message.subject}",
                body="Your synthetic refund request is ready for human review.",
            )
        )
        session.flush()
        session.add(
            ActionAuditEvent(
                proposal_id=proposal_id,
                event_type="proposed",
                actor="agent",
                details={"action_type": "refund"},
            )
        )
        session.commit()
    return engine, factory, message_id, proposal_id


def test_dashboard_reads_are_authenticated_and_show_trace_and_policy() -> None:
    engine, factory, message_id, proposal_id = make_dashboard_database()

    async def verify_dashboard() -> None:
        app = create_app(
            session_factory=factory,
            provider=FakeProvider(),
            run_agent=False,
            approval_token=DASHBOARD_TOKEN,
            approval_mode="manual",
            kill_switch_enabled=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            page = await client.get("/dashboard/")
            script = await client.get("/dashboard/dashboard.js")
            unauthorized = await client.get("/dashboard/api/inbox")
            assert page.status_code == 200
            assert "Dispatch support dashboard" in page.text
            assert script.status_code == 200
            assert unauthorized.status_code == 401

            headers = {"Authorization": f"Bearer {DASHBOARD_TOKEN}"}
            inbox = await client.get("/dashboard/api/inbox", headers=headers)
            assert inbox.status_code == 200
            assert len(inbox.json()) == 1
            assert inbox.json()[0]["id"] == message_id

            ticket = await client.get(
                f"/dashboard/api/tickets/{message_id}", headers=headers
            )
            assert ticket.status_code == 200
            ticket_data = ticket.json()
            assert ticket_data["trace"]["events"][0]["event_type"] == "classification"
            assert ticket_data["proposals"][0]["policy_ids"]
            assert ticket_data["proposals"][0]["audit_events"][0]["event_type"] == (
                "proposed"
            )
            assert ticket_data["outbound_email"]["recipient_email"] == (
                "customer0001@example.test"
            )
            assert ticket_data["outbound_email"]["status"] == "drafted"

            metrics = await client.get("/dashboard/api/metrics", headers=headers)
            assert metrics.json()["message_count"] == 1
            assert metrics.json()["pending_proposals"] == 1

            config = await client.get("/dashboard/api/config", headers=headers)
            assert config.json()["approval_mode"] == "manual"
            assert config.json()["kill_switch_enabled"] is True
            assert config.json()["policy"]["rules"]

            evaluation = await client.get("/dashboard/api/evaluation", headers=headers)
            assert evaluation.json()["total"] == 60

            scenario = await client.get("/dashboard/api/demo-scenario", headers=headers)
            assert scenario.status_code == 200
            assert scenario.json()["sender_email"] == "customer0001@example.test"
            assert scenario.json()["order_id"] == "order-00001"

            edit_headers = {
                **headers,
                "Idempotency-Key": "dashboard-edit-0001",
            }
            edited = await client.post(
                f"/dashboard/api/proposals/{proposal_id}/edit",
                headers=edit_headers,
                json={"amount_cents": 3000},
            )
            assert edited.status_code == 200
            assert edited.json()["parameters"]["amount_cents"] == 3000
            assert edited.json()["parameters"]["approval_required"] is True
            invalid_edit = await client.post(
                f"/dashboard/api/proposals/{proposal_id}/edit",
                headers={**headers, "Idempotency-Key": "dashboard-edit-float"},
                json={"amount_cents": 3000.0},
            )
            assert invalid_edit.status_code == 422

            blocked = await client.post(
                f"/approvals/{proposal_id}/approve",
                headers={**headers, "Idempotency-Key": "dashboard-approve-blocked"},
            )
            assert blocked.status_code == 423

            simulated = await client.post(
                "/webhooks/email",
                json={
                    "message_id": "dashboard-simulation-001",
                    "sender_email": "customer0001@example.test",
                    "subject": "Synthetic status question",
                    "body": "Where is order order-00001?",
                    "content_type": "text/plain",
                    "attachments": [],
                },
            )
            assert simulated.status_code == 201
            assert simulated.json()["identity_verified"] is True

    asyncio.run(verify_dashboard())
    engine.dispose()
