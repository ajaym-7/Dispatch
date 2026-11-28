import asyncio
from datetime import UTC, datetime

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.mock_shop import create_app
from app.models import Base, Customer, Order


def test_mock_shop_returns_orders_and_injects_rate_limit_fault() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    with session_factory() as session:
        session.add(
            Customer(
                id="cust-0001",
                email="customer0001@example.test",
                display_name="Demo Customer",
            )
        )
        session.add(
            Order(
                id="order-00001",
                customer_id="cust-0001",
                status="delivered",
                ordered_at=datetime(2026, 1, 1, tzinfo=UTC),
                shipped_at=datetime(2026, 1, 2, tzinfo=UTC),
                delivered_at=datetime(2026, 1, 5, tzinfo=UTC),
                total_cents=2500,
                currency="USD",
            )
        )
        session.commit()

    async def verify_api() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=create_app(session_factory)),
            base_url="http://test",
        ) as client:
            assert (await client.get("/health")).json() == {"status": "ok"}
            order = await client.get("/orders/order-00001")
            assert order.status_code == 200
            assert order.json()["total_cents"] == 2500
            assert (await client.get("/orders/missing")).status_code == 404

            throttled = await client.get(
                "/orders/order-00001",
                headers={"X-Fault-Mode": "rate_limit"},
            )
            assert throttled.status_code == 429
            assert throttled.headers["retry-after"] == "1"
            assert (
                await client.get(
                    "/orders/order-00001",
                    headers={"X-Fault-Mode": "timeout"},
                )
            ).status_code == 504
            assert (
                await client.get(
                    "/orders/order-00001",
                    headers={"X-Fault-Mode": "partial_failure"},
                )
            ).status_code == 503
            stale = await client.get(
                "/orders/order-00001",
                headers={"X-Fault-Mode": "stale_read"},
            )
            assert stale.status_code == 200
            assert stale.json()["status"] == "processing"
            assert (await client.get("/orders/order-00001")).json()[
                "status"
            ] == "delivered"
            unsupported = await client.get(
                "/orders/order-00001",
                headers={"X-Fault-Mode": "unknown"},
            )
            assert unsupported.status_code == 400

    asyncio.run(verify_api())

    engine.dispose()
