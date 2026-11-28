import pytest
from sqlalchemy import func, select

from app.db import make_engine, make_session_factory
from app.models import (
    Base,
    Customer,
    Order,
    OrderItem,
    Payment,
    Shipment,
    Ticket,
)
from app.world import seed_world


def test_seeded_world_has_expected_size_and_consistent_amounts() -> None:
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    session_factory = make_session_factory(engine)

    with session_factory() as session:
        counts = seed_world(session)

        assert counts.customers == 300
        assert counts.products == 80
        assert counts.orders == 2_000
        assert counts.shipments > 0
        assert counts.payments >= counts.orders
        assert counts.tickets == 400
        assert (
            session.scalar(select(func.count()).select_from(OrderItem))
            == counts.order_items
        )
        assert (
            session.scalar(select(func.count()).select_from(Shipment))
            == counts.shipments
        )
        assert (
            session.scalar(select(func.count()).select_from(Ticket)) == counts.tickets
        )

        for payment in session.scalars(select(Payment)):
            assert 0 <= payment.refunded_cents <= payment.amount_cents

        for order in session.scalars(select(Order)):
            item_total = session.scalar(
                select(func.sum(OrderItem.quantity * OrderItem.unit_price_cents)).where(
                    OrderItem.order_id == order.id
                )
            )
            assert order.total_cents == item_total

    engine.dispose()


def test_seed_is_repeatable_for_the_same_seed() -> None:
    snapshots: list[list[tuple[str, str, int]]] = []

    for _ in range(2):
        engine = make_engine("sqlite://")
        Base.metadata.create_all(engine)
        session_factory = make_session_factory(engine)
        with session_factory() as session:
            seed_world(session, seed=1701)
            snapshots.append(
                [
                    (order_id, status, total_cents)
                    for order_id, status, total_cents in session.execute(
                        select(Order.id, Order.status, Order.total_cents).order_by(
                            Order.id
                        )
                    )
                ]
            )
        engine.dispose()

    assert snapshots[0] == snapshots[1]


def test_seeder_refuses_to_duplicate_existing_world() -> None:
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    session_factory = make_session_factory(engine)

    with session_factory() as session:
        session.add(
            Customer(
                id="existing",
                email="existing@example.test",
                display_name="Existing Demo Customer",
            )
        )
        session.commit()

        with pytest.raises(ValueError, match="refusing to reseed"):
            seed_world(session)

    engine.dispose()
