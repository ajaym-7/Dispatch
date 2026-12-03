import asyncio
import hashlib
import hmac
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.llm import FakeProvider
from app.main import create_app
from app.models import Base, Customer, InboundMessage, SandboxOutboundEmail
from app.sandbox_email import SandboxEmailError, send_to_mailpit

WEBHOOK_SECRET = "synthetic-webhook-secret-for-tests-32"
APPROVAL_TOKEN = "synthetic-integration-token"


def make_database() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        session.add(
            Customer(
                id="cust-0001",
                email="customer0001@example.test",
                display_name="Synthetic Test Customer",
            )
        )
        session.commit()
    return engine, factory


def signed_headers(
    payload: bytes,
    *,
    secret: str = WEBHOOK_SECRET,
    timestamp: int | None = None,
) -> dict[str, str]:
    sent_at = str(timestamp if timestamp is not None else int(time.time()))
    signature = hmac.new(
        secret.encode("utf-8"),
        sent_at.encode("ascii") + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Dispatch-Timestamp": sent_at,
        "X-Dispatch-Signature": f"sha256={signature}",
    }


def email_json(message_id: str = "signed-email-001") -> bytes:
    return json.dumps(
        {
            "message_id": message_id,
            "sender_email": "customer0001@example.test",
            "subject": "Synthetic delivery question",
            "body": "Where is order order-00001?",
            "content_type": "text/plain",
            "attachments": [],
        },
        separators=(",", ":"),
    ).encode("utf-8")


def test_signed_inbound_webhook_processes_and_deduplicates() -> None:
    engine, factory = make_database()
    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        run_agent=False,
        inbound_webhook_secret=WEBHOOK_SECRET,
    )
    payload = email_json()
    headers = signed_headers(payload)

    async def post_twice() -> tuple[Response, Response]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.post(
                "/integrations/email/inbound", content=payload, headers=headers
            )
            replay = await client.post(
                "/integrations/email/inbound", content=payload, headers=headers
            )
            return first, replay

    first, replay = asyncio.run(post_twice())
    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.json()["duplicate"] is True
    assert replay.json()["id"] == first.json()["id"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(InboundMessage)) == 1
    engine.dispose()


def test_signed_inbound_webhook_rejects_bad_signature_and_stale_timestamp() -> None:
    engine, factory = make_database()
    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        run_agent=False,
        inbound_webhook_secret=WEBHOOK_SECRET,
    )
    payload = email_json()
    now = int(time.time())

    async def verify_rejections() -> tuple[Response, Response]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            bad_signature = await client.post(
                "/integrations/email/inbound",
                content=payload,
                headers=signed_headers(payload, secret="wrong-secret", timestamp=now),
            )
            stale_timestamp = await client.post(
                "/integrations/email/inbound",
                content=payload,
                headers=signed_headers(payload, timestamp=now - 301),
            )
            return bad_signature, stale_timestamp

    bad_signature, stale_timestamp = asyncio.run(verify_rejections())
    assert bad_signature.status_code == 401
    assert stale_timestamp.status_code == 401
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(InboundMessage)) == 0
    engine.dispose()


def test_signed_inbound_webhook_fails_closed_when_secret_is_unset() -> None:
    engine, factory = make_database()
    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        run_agent=False,
        inbound_webhook_secret=None,
    )
    payload = email_json()

    async def post_without_secret() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post(
                "/integrations/email/inbound",
                content=payload,
                headers=signed_headers(payload),
            )

    response = asyncio.run(post_without_secret())
    assert response.status_code == 503
    engine.dispose()


def test_signed_inbound_webhook_rejects_weak_secret_configuration() -> None:
    engine, factory = make_database()
    with pytest.raises(ValueError, match="at least 32 characters"):
        create_app(
            session_factory=factory,
            provider=FakeProvider(),
            run_agent=False,
            inbound_webhook_secret="too-short",
        )
    engine.dispose()


def test_sandbox_outbound_capture_is_authenticated_and_idempotent() -> None:
    engine, factory = make_database()
    sent_email_ids: list[str] = []
    delivery_available = [False]

    def fake_sender(email: SandboxOutboundEmail) -> None:
        if not delivery_available[0]:
            raise SandboxEmailError("mailpit_delivery_failed", 503)
        sent_email_ids.append(email.id)

    message_id = "inbound-verified-0001"
    with factory() as session:
        session.add(
            InboundMessage(
                id=message_id,
                message_id="outbound-test-001",
                sender_email="customer0001@example.test",
                subject="Delivery question",
                normalized_body="Where is my order?",
                intent="order_status",
                urgency="normal",
                sentiment="neutral",
                customer_id="cust-0001",
                identity_verified=True,
                status="agent_completed",
            )
        )
        session.flush()
        session.add(
            SandboxOutboundEmail(
                id="sandbox-email-0001",
                inbound_message_id=message_id,
                recipient_email="customer0001@example.test",
                subject="Re: Delivery question",
                body="Your synthetic order is on its way.",
                status="drafted",
            )
        )
        session.commit()

    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        run_agent=False,
        approval_token=APPROVAL_TOKEN,
        sandbox_sender=fake_sender,
    )

    async def capture_twice() -> tuple[
        Response, Response, Response, Response, Response
    ]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = f"/integrations/email/outbound/sandbox/{message_id}"
            unauthorized = await client.post(
                path, headers={"Idempotency-Key": "sandbox-send-001"}
            )
            headers = {
                "Authorization": f"Bearer {APPROVAL_TOKEN}",
                "Idempotency-Key": "sandbox-send-001",
            }
            failed = await client.post(path, headers=headers)
            delivery_available[0] = True
            captured = await client.post(path, headers=headers)
            replay = await client.post(path, headers=headers)
            conflict = await client.post(
                path,
                headers={
                    "Authorization": f"Bearer {APPROVAL_TOKEN}",
                    "Idempotency-Key": "sandbox-send-002",
                },
            )
            return unauthorized, failed, captured, replay, conflict

    unauthorized, failed, captured, replay, conflict = asyncio.run(capture_twice())
    assert unauthorized.status_code == 401
    assert failed.status_code == 503
    assert captured.status_code == 200
    assert captured.json()["delivery"] == "sandbox"
    assert captured.json()["status"] == "captured"
    assert captured.json()["replayed"] is False
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert conflict.status_code == 409
    assert sent_email_ids == ["sandbox-email-0001"]
    with factory() as session:
        email = session.get(SandboxOutboundEmail, "sandbox-email-0001")
        assert email is not None
        assert email.status == "captured"
        assert email.idempotency_key == "sandbox-send-001"
        assert email.captured_at is not None
    engine.dispose()


def test_sandbox_outbound_capture_rejects_unverified_customer() -> None:
    engine, factory = make_database()
    message_id = "inbound-unverified-0001"
    with factory() as session:
        session.add(
            InboundMessage(
                id=message_id,
                message_id="outbound-test-002",
                sender_email="stranger@example.test",
                subject="Delivery question",
                normalized_body="Where is my order?",
                intent="order_status",
                urgency="normal",
                sentiment="neutral",
                identity_verified=False,
                status="verification_required",
            )
        )
        session.flush()
        session.add(
            SandboxOutboundEmail(
                id="sandbox-email-0002",
                inbound_message_id=message_id,
                recipient_email="stranger@example.test",
                subject="Re: Delivery question",
                body="This reply must not be captured.",
                status="drafted",
            )
        )
        session.commit()

    app = create_app(
        session_factory=factory,
        provider=FakeProvider(),
        run_agent=False,
        approval_token=APPROVAL_TOKEN,
    )

    async def capture_unverified() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post(
                f"/integrations/email/outbound/sandbox/{message_id}",
                headers={
                    "Authorization": f"Bearer {APPROVAL_TOKEN}",
                    "Idempotency-Key": "sandbox-send-unverified",
                },
            )

    response = asyncio.run(capture_unverified())
    assert response.status_code == 403
    with factory() as session:
        email = session.get(SandboxOutboundEmail, "sandbox-email-0002")
        assert email is not None
        assert email.status == "drafted"
    engine.dispose()


def test_mailpit_sender_rejects_non_synthetic_recipient() -> None:
    email = SandboxOutboundEmail(
        id="sandbox-email-external",
        inbound_message_id="inbound-external",
        recipient_email="outside@example.com",
        subject="Synthetic test",
        body="This must never leave the local sink.",
    )
    with pytest.raises(SandboxEmailError, match="sandbox_recipient_must_be_synthetic"):
        send_to_mailpit(email)
