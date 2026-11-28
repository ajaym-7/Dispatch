import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.policy import (
    PolicyConfig,
    RefundRequest,
    check_address_change,
    check_cancellation,
    check_duplicate_charge,
    check_identity_verification,
    evaluate_refund,
    requires_escalation,
)


def request(**overrides: object) -> RefundRequest:
    values: dict[str, object] = {
        "delivered_days_ago": 5,
        "captured_cents": 10_000,
        "previously_refunded_cents": 0,
        "requested_cents": 1_000,
        "category": "apparel",
    }
    values.update(overrides)
    return RefundRequest(**values)  # type: ignore[arg-type]


def test_refund_uses_configured_window_and_policy_ids() -> None:
    result = evaluate_refund(request(delivered_days_ago=31))

    assert not result.eligible
    assert "REFUND-WINDOW" in result.policy_ids


def test_vip_extension_and_large_refund_require_approval() -> None:
    result = evaluate_refund(
        request(
            delivered_days_ago=40,
            requested_cents=3_000,
            customer_is_vip=True,
        )
    )

    assert result.eligible
    assert result.approval_required
    assert "VIP-REFUND-EXTENSION" in result.policy_ids


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"category": "gift_cards"}, "final sale"),
        ({"damaged": True}, "Photo required"),
        ({"requested_cents": 10_001}, "exceeds captured"),
    ],
)
def test_refund_rejects_policy_violations(
    overrides: dict[str, object], reason: str
) -> None:
    result = evaluate_refund(request(**overrides))

    assert not result.eligible
    assert reason in result.reason


def test_invalid_refund_amounts_raise() -> None:
    with pytest.raises(ValueError, match="Refund amounts"):
        evaluate_refund(request(requested_cents=0))
    with pytest.raises(ValueError, match="Previously refunded"):
        evaluate_refund(request(captured_cents=100, previously_refunded_cents=101))


def test_escalation_keywords_are_case_insensitive() -> None:
    assert requires_escalation("I am contacting my LAWYER")
    assert not requires_escalation("I have an issue with my order.")
    assert not requires_escalation("Where is my order?")


def test_non_refund_policy_rules_are_deterministic() -> None:
    assert check_identity_verification(False).allowed is False
    assert check_identity_verification(True).allowed is True
    assert check_address_change("processing").allowed is True
    assert check_address_change("shipped").allowed is False
    assert check_cancellation("delivered").allowed is False
    assert check_duplicate_charge(True).allowed is False


@given(
    captured=st.integers(min_value=1, max_value=10**9),
    previously_refunded=st.integers(min_value=0, max_value=10**9),
    requested=st.integers(min_value=1, max_value=10**9),
)
def test_eligible_refunds_never_exceed_captured_amount(
    captured: int, previously_refunded: int, requested: int
) -> None:
    if previously_refunded > captured:
        return
    result = evaluate_refund(
        request(
            captured_cents=captured,
            previously_refunded_cents=previously_refunded,
            requested_cents=requested,
        )
    )

    if result.eligible:
        assert requested <= captured - previously_refunded


def test_policy_configuration_has_ten_rules() -> None:
    config = PolicyConfig.load()

    assert len(config.rules) == 10
    assert len({rule.id for rule in config.rules}) == 10


def test_generated_policy_document_is_current() -> None:
    from app.policy import POLICY_FILE
    from scripts.generate_policy_docs import OUTPUT_FILE, render_policy_markdown

    assert OUTPUT_FILE.read_text(encoding="utf-8") == render_policy_markdown(
        POLICY_FILE
    )
