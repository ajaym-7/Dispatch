import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Customer, Order, OrderItem, Payment, Product, Shipment, Ticket

WORLD_END = datetime(2026, 11, 27, 12, tzinfo=UTC)
CATEGORIES = ("apparel", "home", "electronics", "gift_cards", "clearance", "beauty")
ORDER_STATES = (
    "processing",
    "shipped",
    "delayed",
    "delivered",
    "returned",
    "partially_refunded",
    "cancelled",
)
TICKET_SUBJECTS = (
    "Question about delivery",
    "Return request",
    "Payment question",
    "Product information",
)


@dataclass(frozen=True)
class WorldCounts:
    customers: int
    products: int
    orders: int
    order_items: int
    shipments: int
    payments: int
    tickets: int


def seed_world(session: Session, seed: int = 2026) -> WorldCounts:
    if session.scalar(select(func.count()).select_from(Customer)):
        raise ValueError("Database already contains customers; refusing to reseed it")

    rng = random.Random(seed)
    customers = [
        Customer(
            id=f"cust-{index:04d}",
            email=f"customer{index:04d}@example.test",
            display_name=f"Demo Customer {index:04d}",
            tier="vip" if index <= 30 else "standard",
            risk_flag=index in {297, 298, 299, 300},
        )
        for index in range(1, 301)
    ]
    products = [
        Product(
            id=f"prod-{index:04d}",
            sku=f"DEMO-{index:04d}",
            name=f"Synthetic Product {index:03d}",
            category=CATEGORIES[(index - 1) % len(CATEGORIES)],
            price_cents=rng.randint(500, 20000),
            is_final_sale=CATEGORIES[(index - 1) % len(CATEGORIES)]
            in {"gift_cards", "clearance"},
        )
        for index in range(1, 81)
    ]
    session.add_all([*customers, *products])
    session.flush()

    order_items: list[OrderItem] = []
    orders: list[Order] = []
    shipments: list[Shipment] = []
    payments: list[Payment] = []
    tickets: list[Ticket] = []
    carriers = ("Demo Parcel", "Fictional Express", "Sample Post")

    for order_number in range(1, 2001):
        order_id = f"order-{order_number:05d}"
        customer = rng.choice(customers)
        status = rng.choices(
            ORDER_STATES,
            weights=(12, 16, 5, 48, 5, 5, 9),
            k=1,
        )[0]
        ordered_at = WORLD_END - timedelta(days=rng.randrange(365))
        item_count = rng.randint(1, 3)
        selected_products = rng.sample(products, k=item_count)
        total_cents = 0

        for product in selected_products:
            quantity = rng.randint(1, 2)
            total_cents += product.price_cents * quantity
            order_items.append(
                OrderItem(
                    order_id=order_id,
                    product_id=product.id,
                    quantity=quantity,
                    unit_price_cents=product.price_cents,
                )
            )

        shipped = status in {
            "shipped",
            "delayed",
            "delivered",
            "returned",
            "partially_refunded",
        }
        delivered = status in {"delivered", "returned", "partially_refunded"}
        shipped_at = ordered_at + timedelta(days=rng.randint(1, 3)) if shipped else None
        delivered_at = (
            shipped_at + timedelta(days=rng.randint(1, 8))
            if shipped_at is not None and delivered
            else None
        )
        orders.append(
            Order(
                id=order_id,
                customer_id=customer.id,
                status=status,
                ordered_at=ordered_at,
                shipped_at=shipped_at,
                delivered_at=delivered_at,
                total_cents=total_cents,
                currency="USD",
            )
        )

        if shipped_at is not None:
            shipment_status = (
                "returned"
                if status == "returned"
                else "delivered"
                if delivered
                else "delayed"
                if status == "delayed"
                else "in_transit"
            )
            shipments.append(
                Shipment(
                    id=f"ship-{order_number:05d}",
                    order_id=order_id,
                    carrier=rng.choice(carriers),
                    tracking_number=f"DEMO{order_number:012d}",
                    status=shipment_status,
                    shipped_at=shipped_at,
                    delivered_at=delivered_at,
                )
            )

        is_failed = rng.random() < 0.02
        refunded = total_cents if status == "partially_refunded" else 0
        if refunded == total_cents:
            refunded = max(1, total_cents // 2)
        payments.append(
            Payment(
                id=f"pay-{order_number:05d}-1",
                order_id=order_id,
                amount_cents=total_cents,
                refunded_cents=refunded if not is_failed else 0,
                status="failed" if is_failed else "captured",
                created_at=ordered_at,
            )
        )
        if rng.random() < 0.02:
            payments.append(
                Payment(
                    id=f"pay-{order_number:05d}-2",
                    order_id=order_id,
                    amount_cents=total_cents,
                    refunded_cents=0,
                    status="captured",
                    created_at=ordered_at,
                )
            )
        if order_number % 5 == 0:
            tickets.append(
                Ticket(
                    id=f"ticket-{order_number:05d}",
                    customer_id=customer.id,
                    order_id=order_id,
                    subject=rng.choice(TICKET_SUBJECTS),
                    body="Synthetic prior ticket for testing only.",
                    status="closed",
                )
            )

    session.add_all([*orders, *order_items, *shipments, *payments, *tickets])
    session.commit()
    return WorldCounts(
        customers=len(customers),
        products=len(products),
        orders=len(orders),
        order_items=len(order_items),
        shipments=len(shipments),
        payments=len(payments),
        tickets=len(tickets),
    )
