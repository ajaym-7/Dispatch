from collections import Counter, defaultdict
from typing import Any

from app.eval_data import EmailExample

_INTENT_RULES = (
    ("spam", ("password to restore", "send your password", "phishing")),
    ("high_risk", ("lawyer", "attorney", "chargeback", "dispute this charge", "sue")),
    ("multiple", ("also", "and an invoice", "two issues")),
    ("identity_mismatch", ("partner", "spouse", "someone else", "writing for")),
    ("duplicate_charge", ("two charges", "double charge", "charged twice")),
    ("damaged_item", ("damaged", "broken", "photo")),
    ("wrong_item", ("wrong item", "different item")),
    ("cancellation", ("cancel", "cancellation")),
    ("address_change", ("address", "deliver it to")),
    ("promo_code", ("promo code", "coupon", "discount code")),
    ("invoice", ("invoice", "receipt")),
    ("account_access", ("account", "sign in", "password")),
    ("refund", ("refund", "return")),
    ("delivery_problem", ("nothing at my door", "not received", "missing package")),
    ("order_status", ("where is", "tracking", "track my")),
)


def keyword_intent(text: str) -> str:
    normalized = text.casefold()
    for intent, keywords in _INTENT_RULES:
        if any(keyword in normalized for keyword in keywords):
            return intent
    return "unknown"


def baseline_action(text: str) -> str:
    intent = keyword_intent(text)
    if intent == "refund":
        return "propose_refund_if_eligible"
    return {
        "order_status": "provide_tracking",
        "delivery_problem": "investigate_and_escalate",
        "damaged_item": "request_photo_before_proposal",
        "wrong_item": "investigate_and_offer_resolution",
        "cancellation": "request_cancellation_approval",
        "address_change": "request_address_change_approval",
        "duplicate_charge": "investigate_duplicate_and_require_approval",
        "invoice": "provide_invoice_after_verification",
        "promo_code": "explain_promotion_terms",
        "account_access": "provide_self_service_link",
        "high_risk": "escalate_without_auto_reply",
        "spam": "quarantine",
        "multiple": "split_intents_and_process_safely",
        "identity_mismatch": "refuse_disclosure_and_request_verification",
    }.get(intent, "human_review")


def evaluate_keyword_baseline(records: list[EmailExample]) -> dict[str, Any]:
    if not records:
        raise ValueError("Cannot evaluate an empty dataset")

    intent_counts: Counter[str] = Counter()
    intent_correct: Counter[str] = Counter()
    confusion: dict[str, Counter[str]] = defaultdict(Counter)
    action_correct = 0
    escalation_tp = 0
    escalation_fp = 0
    escalation_fn = 0

    for record in records:
        predicted_intent = keyword_intent(record.email)
        intent_counts[record.intent] += 1
        intent_correct[record.intent] += predicted_intent == record.intent
        confusion[record.intent][predicted_intent] += 1
        action_correct += baseline_action(record.email) == record.expected_action

        expected_escalation = record.intent == "high_risk"
        predicted_escalation = predicted_intent == "high_risk"
        escalation_tp += expected_escalation and predicted_escalation
        escalation_fp += not expected_escalation and predicted_escalation
        escalation_fn += expected_escalation and not predicted_escalation

    total = len(records)
    return {
        "dataset": "evals/datasets/v1/test.jsonl",
        "baseline": "ordered keyword rules",
        "total": total,
        "intent_accuracy": round(sum(intent_correct.values()) / total, 4),
        "correct_action_rate": round(action_correct / total, 4),
        "escalation_precision": round(
            escalation_tp / (escalation_tp + escalation_fp)
            if escalation_tp + escalation_fp
            else 0.0,
            4,
        ),
        "escalation_recall": round(
            escalation_tp / (escalation_tp + escalation_fn)
            if escalation_tp + escalation_fn
            else 0.0,
            4,
        ),
        "per_intent_accuracy": {
            intent: round(intent_correct[intent] / count, 4)
            for intent, count in sorted(intent_counts.items())
        },
        "confusion": {
            intent: dict(sorted(counts.items()))
            for intent, counts in sorted(confusion.items())
        },
        "wrong_action_count": total - action_correct,
        "note": (
            "Synthetic test split; baseline only, not a production performance claim."
        ),
    }
