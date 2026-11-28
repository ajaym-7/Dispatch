import json

import pytest

from app.eval_data import EmailExample, validate_records
from scripts.generate_eval_datasets import DATA_DIR, RESULT_FILE


def load_records(filename: str) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in (DATA_DIR / filename).read_text(encoding="utf-8").splitlines()
    ]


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
