import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MockShopOperation, Order, Payment


class MockShopActionError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def existing_mock_shop_result(
    session: Session,
    *,
    idempotency_key: str,
    action_type: str,
    customer_id: str,
    order_id: str,
    amount_cents: int | None,
) -> dict[str, object] | None:
    operation = session.scalar(
        select(MockShopOperation)
        .where(MockShopOperation.idempotency_key == idempotency_key)
        .with_for_update()
    )
    if operation is None:
        return None
    if (
        operation.action_type != action_type
        or operation.customer_id != customer_id
        or operation.order_id != order_id
        or operation.amount_cents != amount_cents
    ):
        raise MockShopActionError("idempotency_key_conflict")
    return operation.result


def execute_mock_action(
    session: Session,
    *,
    idempotency_key: str,
    action_type: str,
    customer_id: str,
    order_id: str,
    amount_cents: int | None,
) -> dict[str, object]:
    existing = existing_mock_shop_result(
        session,
        idempotency_key=idempotency_key,
        action_type=action_type,
        customer_id=customer_id,
        order_id=order_id,
        amount_cents=amount_cents,
    )
    if existing is not None:
        return existing

    order = session.scalar(
        select(Order)
        .where(Order.id == order_id, Order.customer_id == customer_id)
        .with_for_update()
    )
    if order is None:
        raise MockShopActionError("order_not_found_for_verified_customer")

    if action_type == "cancel_order":
        if amount_cents is not None:
            raise MockShopActionError("invalid_cancellation_amount")
        if order.status != "processing":
            raise MockShopActionError("order_not_cancellable")
        order.status = "cancelled"
        result: dict[str, object] = {
            "action_type": action_type,
            "order_id": order.id,
        }
    elif action_type == "refund":
        if type(amount_cents) is not int or amount_cents <= 0:
            raise MockShopActionError("invalid_refund_amount")
        payments = session.scalars(
            select(Payment)
            .where(
                Payment.order_id == order.id,
                Payment.status.in_(("captured", "refunded", "partially_refunded")),
            )
            .order_by(Payment.created_at, Payment.id)
            .with_for_update()
        ).all()
        remaining = amount_cents
        for payment in payments:
            available = payment.amount_cents - payment.refunded_cents
            applied = min(available, remaining)
            payment.refunded_cents += applied
            remaining -= applied
            if remaining == 0:
                break
        if remaining:
            raise MockShopActionError("refund_balance_changed")
        result = {
            "action_type": action_type,
            "order_id": order.id,
            "refunded_cents": amount_cents,
        }
    else:
        raise MockShopActionError("unsupported_action")

    session.add(
        MockShopOperation(
            id=str(uuid.uuid4()),
            idempotency_key=idempotency_key,
            action_type=action_type,
            customer_id=customer_id,
            order_id=order.id,
            amount_cents=amount_cents,
            result=result,
        )
    )
    return result
