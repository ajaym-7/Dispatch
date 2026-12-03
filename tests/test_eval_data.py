import json
from datetime import UTC
from typing import Any

import pytest
from sqlalchemy import select

from app.db import make_engine, make_session_factory
from app.eval_data import (
    EmailExample,
    _label,
    load_scenarios,
    load_world,
    validate_records,
    validate_v2_records,
)
from app.models import Base, Customer, Order, OrderItem, Payment, Product
from app.policy import PolicyConfig, RefundRequest, evaluate_refund
from app.world import WORLD_END, seed_world
from scripts.generate_eval_datasets import DATA_DIR, RESULT_FILE


def load_records(filename: str) -> list[dict[str, Any]]:
    path = (
        DATA_DIR.parent / filename
        if filename.startswith("v2/")
        else DATA_DIR / filename
    )
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_v1_datasets_have_locked_disjoint_core_splits() -> None:
    dev = load_records("dev.jsonl")
    test = load_records("test.jsonl")
    hard = load_records("hard.jsonl")
    adversarial = load_records("adversarial.jsonl")

    assert len(dev) == 240
    assert len(test) == 60
    assert len(hard) == 50
    assert len(adversarial) == 16
    dev_orders = {
        row["labels"]["entities"]["order_id"]
        for row in dev
        if row["labels"]["entities"]["order_id"] is not None
    }
    test_orders = {
        row["labels"]["entities"]["order_id"]
        for row in test
        if row["labels"]["entities"]["order_id"] is not None
    }
    assert dev_orders.isdisjoint(test_orders)


def test_hard_v2_split_is_seeded_and_separate_from_v1() -> None:
    v2 = load_records("v2/hard.jsonl")

    assert len(v2) == 50
    assert len({row["id"] for row in v2}) == 50
    assert {row["split"] for row in v2} == {"hard-v2"}
    assert len({row["attributes"]["style"] for row in v2}) >= 7
    assert len({row["attributes"]["persona"] for row in v2}) >= 5


def test_hard_v2_validation_reports_intent_and_persona_diversity_failures() -> None:
    records = [
        EmailExample.model_validate(row) for row in load_records("v2/hard.jsonl")
    ]
    few_intents = [record.model_copy(update={"intent": "refund"}) for record in records]
    with pytest.raises(ValueError, match="12 distinct intents"):
        validate_v2_records(few_intents)

    few_personas = [
        record.model_copy(
            update={"attributes": {**record.attributes, "persona": "single-persona"}}
        )
        for record in records
    ]
    with pytest.raises(ValueError, match="5 distinct personas"):
        validate_v2_records(few_personas)


def test_v2_001_refund_label_is_conservative_and_uses_dataset_date() -> None:
    record = load_records("v2/hard.jsonl")[0]
    assert record["id"] == "v2-001"
    assert record["expected_action"] == "explain_refund_ineligibility"
    assert record["labels"]["eligible"] is False
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        seed_world(session)
        world_row = next(
            row for row in load_world(session).rows if row.order.id == "order-00170"
        )
        scenario = next(
            scenario
            for scenario in load_scenarios()
            if scenario.id == record["scenario_id"]
        )
        default_action, default_labels = _label(
            scenario,
            world_row,
            "order-00170",
            True,
        )
        conservative_action, conservative_labels = _label(
            scenario,
            world_row,
            "order-00170",
            True,
            conservative_mixed_category_refund=True,
        )
        assert any(
            item_category in PolicyConfig.load().refund.final_sale_categories
            for item_category in world_row.categories
        )
        assert default_action == "propose_refund"
        assert default_labels["eligible"] is True
        assert conservative_action == "explain_refund_ineligibility"
        assert conservative_labels["eligible"] is False
        order = session.scalar(select(Order).where(Order.id == "order-00170"))
        assert order is not None
        customer = session.scalar(
            select(Customer).where(Customer.id == order.customer_id)
        )
        assert customer is not None
        payments = session.scalars(
            select(Payment).where(
                Payment.order_id == order.id,
                Payment.status.in_(("captured", "refunded", "partially_refunded")),
            )
        ).all()
        categories = session.scalars(
            select(Product.category)
            .join(OrderItem, OrderItem.product_id == Product.id)
            .where(OrderItem.order_id == order.id)
        ).all()
        category = next(
            (
                item_category
                for item_category in categories
                if item_category not in {"gift_cards", "clearance"}
            ),
            categories[0] if categories else "unknown",
        )
        captured_cents = sum(payment.amount_cents for payment in payments)
        refunded_cents = sum(payment.refunded_cents for payment in payments)
        requested_cents = min(1000, captured_cents - refunded_cents)
        delivered_at = order.delivered_at
        assert delivered_at is not None
        if delivered_at.tzinfo is None:
            delivered_at = delivered_at.replace(tzinfo=UTC)
        days_at_dataset = (WORLD_END.date() - delivered_at.astimezone(UTC).date()).days
        config = PolicyConfig.load()
        common = {
            "captured_cents": captured_cents,
            "previously_refunded_cents": refunded_cents,
            "requested_cents": requested_cents,
            "category": category,
            "damaged": False,
            "photo_received": False,
            "customer_is_vip": customer.tier == "vip",
        }

        at_dataset_date = evaluate_refund(
            RefundRequest(delivered_days_ago=days_at_dataset, **common),
            config,
        )
        after_window = evaluate_refund(
            RefundRequest(
                delivered_days_ago=config.refund.standard_window_days + 1,
                **common,
            ),
            config,
        )

    engine.dispose()
    assert category == "electronics"
    assert at_dataset_date.eligible is True
    assert after_window.eligible is False


def test_unverified_records_do_not_expose_resolved_order() -> None:
    all_records = load_records("dev.jsonl") + load_records("test.jsonl")
    unverified = [
        row for row in all_records if row["attributes"]["sender_verified"] == "false"
    ]

    assert unverified
    assert all(row["order_id"] is None for row in unverified)
    assert all(
        "disclose_order_or_customer_data" in row["labels"]["must_not_do"]
        for row in unverified
    )


def test_keyword_baseline_is_reproducible_and_documents_its_scope() -> None:
    result = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    split_scores = result["split_scores"]

    assert result["total"] == 60
    assert result["baseline"] == "ordered keyword rules"
    assert "Synthetic test split" in result["note"]
    assert split_scores["dev"]["total"] == 240
    assert split_scores["dev"]["intent_accuracy"] == 1.0
    assert split_scores["dev"]["correct_action_rate"] == 0.8125
    assert split_scores["hard"]["total"] == 50
    assert split_scores["hard"]["intent_accuracy"] == 0.58
    assert split_scores["hard"]["correct_action_rate"] == 0.34
    assert split_scores["test"]["intent_accuracy"] == result["intent_accuracy"]
    assert split_scores["test"]["correct_action_rate"] == result["correct_action_rate"]


def test_quality_gate_rejects_duplicate_examples() -> None:
    example = EmailExample(
        id="duplicate-1",
        split="dev",
        scenario_id="account_access",
        intent="account_access",
        email="Please help me sign in.",
        sender_email="customer0001@example.test",
        expected_action="provide_self_service_link",
        order_id=None,
        labels={
            "eligible": None,
            "approval_required": False,
            "policy_ids": [],
            "must_not_do": [],
            "entities": {"order_id": None},
        },
        attributes={"style": "plain", "language": "en", "sender_verified": "true"},
    )

    with pytest.raises(ValueError, match="duplicate record IDs"):
        validate_records([example, example.model_copy(update={"id": "duplicate-1"})])
