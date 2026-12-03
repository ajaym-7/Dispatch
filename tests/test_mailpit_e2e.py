import asyncio
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.llm import FakeProvider
from app.main import create_app
from app.models import (
    ActionProposal,
    Base,
    Customer,
    Order,
    OrderItem,
    Payment,
    Product,
)

MAILPIT_API = "http://127.0.0.1:8025/api/v1"
WEBHOOK_SECRET = "mailpit-e2e-synthetic-webhook-secret"
APPROVAL_TOKEN = "mailpit-e2e-synthetic-approval-token"
SYNTHETIC_EMAIL = "mailpit-e2e-customer@example.test"


def mailpit_api_available() -> bool:
    try:
        with urllib.request.urlopen(f"{MAILPIT_API}/messages", timeout=1) as response:
            return bool(response.status == 200)
    except (OSError, urllib.error.URLError, TimeoutError):
        return False


def mailpit_json(path: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{MAILPIT_API}{path}", timeout=3) as response:
        payload: object = json.loads(response.read())
    if not isinstance(payload, dict):
        raise AssertionError("Mailpit returned an invalid JSON response")
    return payload


def signed_headers(payload: bytes) -> dict[str, str]:
    timestamp = str(int(time.time()))
    digest = hmac.new(
        WEBHOOK_SECRET.encode(),
        timestamp.encode() + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Dispatch-Timestamp": timestamp,
        "X-Dispatch-Signature": f"sha256={digest}",
    }


@pytest.mark.integration
def test_signed_inbound_approval_delivers_reply_to_mailpit() -> None:
    if not mailpit_api_available():
        pytest.skip(
            "Start Mailpit with `docker compose up -d mailpit` to run this E2E test"
        )

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(UTC)
    with factory() as session:
        customer = Customer(
            id="mailpit-customer-1",
            email=SYNTHETIC_EMAIL,
            display_name="Mailpit E2E Synthetic Customer",
        )
        product = Product(
            id="mailpit-product-1",
            sku="MAILPIT-TEST-1",
            name="Synthetic E2E Product",
            category="apparel",
            price_cents=5000,
            is_final_sale=False,
        )
        order = Order(
            id="order-00001",
            customer_id=customer.id,
            status="delivered",
            ordered_at=now - timedelta(days=3),
            delivered_at=now - timedelta(days=2),
            total_cents=5000,
            currency="USD",
        )
        session.add_all([customer, product, order])
        session.flush()
        session.add_all(
            [
                OrderItem(
                    order_id=order.id,
                    product_id=product.id,
                    quantity=1,
                    unit_price_cents=5000,
                ),
                Payment(
                    id="mailpit-payment-1",
                    order_id=order.id,
                    amount_cents=5000,
                    refunded_cents=0,
                    status="captured",
                    created_at=now - timedelta(days=2),
                ),
            ]
        )
        session.commit()

    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        approval_token=APPROVAL_TOKEN,
        approval_mode="manual",
        kill_switch_enabled=False,
        inbound_webhook_secret=WEBHOOK_SECRET,
    )
    unique_subject = f"Mailpit E2E refund {uuid.uuid4()}"
    inbound = {
        "message_id": f"mailpit-e2e-{uuid.uuid4()}",
        "sender_email": SYNTHETIC_EMAIL,
        "subject": unique_subject,
        "body": "Please refund order order-00001.",
        "content_type": "text/plain",
        "attachments": [],
    }
    inbound_payload = json.dumps(inbound, separators=(",", ":")).encode()
    auth_headers = {"Authorization": f"Bearer {APPROVAL_TOKEN}"}

    async def execute_flow() -> tuple[dict[str, Any], dict[str, Any]]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            received = await client.post(
                "/integrations/email/inbound",
                content=inbound_payload,
                headers=signed_headers(inbound_payload),
            )
            assert received.status_code == 201, received.text
            result = received.json()
            assert result["identity_verified"] is True
            assert result["agent_status"] == "completed"
            assert result["proposal_count"] == 1

            with factory() as session:
                proposal = session.scalar(
                    select(ActionProposal).where(
                        ActionProposal.inbound_message_id == result["id"]
                    )
                )
                assert proposal is not None
                assert proposal.status == "pending"
                proposal_id = proposal.id

            blocked_capture = await client.post(
                f"/integrations/email/outbound/sandbox/{result['id']}",
                headers={
                    **auth_headers,
                    "Idempotency-Key": f"capture-before-approval-{uuid.uuid4()}",
                },
            )
            assert blocked_capture.status_code == 409
            assert blocked_capture.json()["detail"] == "action_approval_required"

            approved = await client.post(
                f"/approvals/{proposal_id}/approve",
                headers={
                    **auth_headers,
                    "Idempotency-Key": f"approve-{uuid.uuid4()}",
                },
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["proposal_status"] == "completed"
            assert approved.json()["execution_status"] == "completed"

            capture_key = f"capture-{uuid.uuid4()}"
            captured = await client.post(
                f"/integrations/email/outbound/sandbox/{result['id']}",
                headers={
                    **auth_headers,
                    "Idempotency-Key": capture_key,
                },
            )
            assert captured.status_code == 200, captured.text
            assert captured.json()["delivery"] == "sandbox"
            replay = await client.post(
                f"/integrations/email/outbound/sandbox/{result['id']}",
                headers={
                    **auth_headers,
                    "Idempotency-Key": capture_key,
                },
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["replayed"] is True
            return result, captured.json()

    try:
        result, captured = asyncio.run(execute_flow())
        assert captured["status"] == "captured"

        deadline = time.monotonic() + 5
        matching_message: dict[str, Any] | None = None
        matching_count = 0
        while time.monotonic() < deadline:
            listing = mailpit_json("/messages")
            entries = [
                entry
                for entry in listing.get("messages", [])
                if isinstance(entry, dict)
                and entry.get("Subject") == f"Re: {unique_subject}"
            ]
            matching_count = len(entries)
            for entry in entries:
                if (
                    isinstance(entry, dict)
                    and entry.get("Subject") == f"Re: {unique_subject}"
                ):
                    message_id = entry.get("ID")
                    if isinstance(message_id, str):
                        matching_message = mailpit_json(
                            f"/message/{urllib.parse.quote(message_id, safe='')}"
                        )
                        break
            if matching_message is not None:
                break
            time.sleep(0.1)

        assert matching_message is not None, "Approved reply did not appear in Mailpit"
        assert matching_count == 1
        assert matching_message["From"]["Address"] == "dispatch-sandbox@example.test"
        assert matching_message["To"][0]["Address"] == SYNTHETIC_EMAIL
        assert matching_message["Subject"] == f"Re: {unique_subject}"
        assert matching_message["MessageID"].startswith("dispatch-")
        assert "approved and processed" in matching_message["Text"]
        assert "pending human review" not in matching_message["Text"]
        assert result["proposal_count"] == 1
    finally:
        engine.dispose()
