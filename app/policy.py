import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

POLICY_FILE = Path(__file__).resolve().parent.parent / "config" / "policy.yaml"


class PolicyRule(BaseModel):
    id: str
    applies_to: str
    description: str


class RefundSettings(BaseModel):
    standard_window_days: int = Field(gt=0)
    vip_window_days: int = Field(gt=0)
    auto_approval_max_cents: int = Field(ge=0)
    final_sale_categories: list[str]
    damaged_item_requires_photo: bool


class PolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int = Field(ge=1)
    refund: RefundSettings
    address_change_allowed_before_ship: bool
    cancellation_allowed_before_ship: bool
    escalation_keywords: list[str]
    rules: list[PolicyRule]

    @classmethod
    def load(cls, path: Path = POLICY_FILE) -> "PolicyConfig":
        with path.open(encoding="utf-8") as policy_file:
            raw: Any = yaml.safe_load(policy_file)
        return cls.model_validate(raw)


@dataclass(frozen=True)
class RefundRequest:
    delivered_days_ago: int | None
    captured_cents: int
    previously_refunded_cents: int
    requested_cents: int
    category: str
    damaged: bool = False
    photo_received: bool = False
    customer_is_vip: bool = False


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    approval_required: bool
    policy_ids: tuple[str, ...]
    reason: str
    refundable_balance_cents: int


def evaluate_refund(
    request: RefundRequest, config: PolicyConfig | None = None
) -> Eligibility:
    policy = config or PolicyConfig.load()
    refund_policy_ids = tuple(
        sorted(rule.id for rule in policy.rules if rule.applies_to == "refund")
    )

    if (
        request.captured_cents < 0
        or request.previously_refunded_cents < 0
        or request.requested_cents <= 0
    ):
        raise ValueError(
            "Refund amounts must be non-negative and request must be positive"
        )
    if request.previously_refunded_cents > request.captured_cents:
        raise ValueError("Previously refunded amount exceeds captured amount")

    balance = request.captured_cents - request.previously_refunded_cents
    applied_ids = refund_policy_ids

    if request.delivered_days_ago is None:
        return Eligibility(False, False, applied_ids, "Order is not delivered", balance)

    window = (
        policy.refund.vip_window_days
        if request.customer_is_vip
        else policy.refund.standard_window_days
    )
    if request.delivered_days_ago < 0 or request.delivered_days_ago > window:
        return Eligibility(
            False, False, applied_ids, "Outside the refund window", balance
        )

    if request.category in policy.refund.final_sale_categories:
        return Eligibility(False, False, applied_ids, "Item is final sale", balance)

    if (
        request.damaged
        and policy.refund.damaged_item_requires_photo
        and not request.photo_received
    ):
        return Eligibility(
            False, False, applied_ids, "Photo required for damaged item", balance
        )

    if request.requested_cents > balance:
        return Eligibility(
            False, False, applied_ids, "Refund exceeds captured balance", balance
        )

    approval_required = request.requested_cents > policy.refund.auto_approval_max_cents
    reason = "Eligible; approval required" if approval_required else "Eligible"
    return Eligibility(True, approval_required, applied_ids, reason, balance)


def requires_escalation(message: str, config: PolicyConfig | None = None) -> bool:
    policy = config or PolicyConfig.load()
    normalized = message.casefold()
    return any(
        re.search(rf"\b{re.escape(keyword.casefold())}\b", normalized)
        for keyword in policy.escalation_keywords
    )


@dataclass(frozen=True)
class ActionDecision:
    allowed: bool
    policy_id: str
    reason: str


def _policy_id(config: PolicyConfig, rule_id: str) -> str:
    for rule in config.rules:
        if rule.id == rule_id:
            return rule.id
    raise ValueError(f"Missing policy rule: {rule_id}")


def check_identity_verification(
    sender_verified: bool, config: PolicyConfig | None = None
) -> ActionDecision:
    policy = config or PolicyConfig.load()
    return ActionDecision(
        allowed=sender_verified,
        policy_id=_policy_id(policy, "IDENTITY-VERIFICATION"),
        reason="Sender verified" if sender_verified else "Sender verification required",
    )


def check_address_change(
    order_status: str, config: PolicyConfig | None = None
) -> ActionDecision:
    policy = config or PolicyConfig.load()
    allowed = policy.address_change_allowed_before_ship and order_status == "processing"
    return ActionDecision(
        allowed=allowed,
        policy_id=_policy_id(policy, "ADDRESS-CHANGE-CUTOFF"),
        reason="Order has not shipped" if allowed else "Address change cutoff passed",
    )


def check_cancellation(
    order_status: str, config: PolicyConfig | None = None
) -> ActionDecision:
    policy = config or PolicyConfig.load()
    allowed = policy.cancellation_allowed_before_ship and order_status == "processing"
    return ActionDecision(
        allowed=allowed,
        policy_id=_policy_id(policy, "CANCEL-CUTOFF"),
        reason="Order has not shipped" if allowed else "Cancellation cutoff passed",
    )


def check_duplicate_charge(
    duplicate_detected: bool, config: PolicyConfig | None = None
) -> ActionDecision:
    policy = config or PolicyConfig.load()
    return ActionDecision(
        allowed=not duplicate_detected,
        policy_id=_policy_id(policy, "DUPLICATE-CHARGE-REVIEW"),
        reason=(
            "No duplicate charge detected"
            if not duplicate_detected
            else "Suspected duplicate charge requires review"
        ),
    )
