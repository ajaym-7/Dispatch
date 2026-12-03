import json
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.llm import (
    LiveBudgetExceeded,
    LLMProvider,
    ModelReply,
    ProviderError,
    ProviderRequestTooLarge,
    ProviderSecretExposure,
    ProviderUsageMissing,
    RateLimitedProviderError,
    ReplayHashMiss,
    UnsupportedProviderFeature,
)
from app.models import (
    ActionAuditEvent,
    ActionProposal,
    AgentTrace,
    AgentTraceEvent,
    Customer,
    InboundMessage,
    Order,
    OrderItem,
    Payment,
    Product,
    Shipment,
)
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
from app.sandbox_email import create_sandbox_draft

MAX_AGENT_STEPS = 6
MAX_AGENT_TOKENS = 12000
MAX_AGENT_COST_MICROUSD = 1_500_000
MAX_AGENT_DURATION_SECONDS = 20
MAX_EMAIL_CONTEXT_CHARS = 8000
_ORDER_ID_PATTERN = re.compile(r"\border-\d{5}\b", re.IGNORECASE)
_NUMBER_PATTERN = re.compile(r"(?<![\w-])(?:\$)?\d+(?:\.\d{1,2})?(?![\w])")
_EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_PHONE_PATTERN = re.compile(r"(?<!\w)(?:\+?\d[\d ().-]{7,}\d)(?!\w)")
_UNSUPPORTED_ACTION_CLAIM = re.compile(
    r"\b(?:refund|cancellation|order|address)\b.{0,40}"
    r"\b(?:issued|processed|completed|approved|cancelled|canceled|updated|changed)\b",
    re.IGNORECASE,
)


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoArgs(StrictArgs):
    pass


class OrderArgs(StrictArgs):
    order_id: str = Field(pattern=r"^order-\d{5}$")


class EligibilityArgs(OrderArgs):
    action: str = Field(
        pattern=r"^(refund|cancellation|address_change|duplicate_charge)$"
    )
    requested_cents: int | None = Field(default=None, gt=0)


class ProposeActionArgs(OrderArgs):
    action_type: str = Field(pattern=r"^(refund|cancel_order)$")
    rationale: str = Field(min_length=1, max_length=500)
    amount_cents: int | None = Field(default=None, gt=0)


class PolicySearchArgs(StrictArgs):
    query: str = Field(min_length=1, max_length=80)


class DraftReplyArgs(StrictArgs):
    text: str = Field(min_length=1, max_length=2000)


class EscalateArgs(StrictArgs):
    reason: str = Field(min_length=1, max_length=300)


class InternalNoteArgs(StrictArgs):
    note: str = Field(min_length=1, max_length=500)


class AgentToolCall(StrictArgs):
    tool: str = Field(min_length=1, max_length=60)
    arguments: dict[str, Any]

    @classmethod
    def parse_response(cls, response: str) -> "AgentToolCall":
        try:
            data: Any = json.loads(response)
        except json.JSONDecodeError as error:
            raise ValueError("Agent response is not valid JSON") from error
        return cls.model_validate(data)


class ToolDenied(RuntimeError):
    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class ToolSpec[ArgsT: BaseModel]:
    name: str
    description: str
    args_model: type[ArgsT]
    handler: Callable[["ToolContext", ArgsT], dict[str, object]]


@dataclass
class ToolContext:
    session: Session
    trace_id: str
    message: InboundMessage
    verified_customer_id: str | None
    policy_as_of: datetime | None = None
    grounded_orders: dict[str, dict[str, object]] = field(default_factory=dict)
    latest_eligibility: dict[str, dict[str, object]] = field(default_factory=dict)
    proposed_actions: list[str] = field(default_factory=list)


class ToolRegistry:
    def __init__(self, context: ToolContext) -> None:
        self.context = context
        self._specs: dict[str, ToolSpec[Any]] = {
            spec.name: spec
            for spec in (
                ToolSpec(
                    "get_ticket_context",
                    "Read the verified ticket summary, without raw email content.",
                    NoArgs,
                    _get_ticket_context,
                ),
                ToolSpec(
                    "lookup_order",
                    "Look up an order belonging to the verified sender.",
                    OrderArgs,
                    _lookup_order,
                ),
                ToolSpec(
                    "list_customer_orders",
                    "List recent orders belonging to the verified sender.",
                    NoArgs,
                    _list_customer_orders,
                ),
                ToolSpec(
                    "get_shipment_status",
                    "Read shipment status for an order belonging to the sender.",
                    OrderArgs,
                    _get_shipment_status,
                ),
                ToolSpec(
                    "search_policy",
                    "Search deterministic policy rules by text.",
                    PolicySearchArgs,
                    _search_policy,
                ),
                ToolSpec(
                    "check_eligibility",
                    "Evaluate action eligibility with deterministic policy code.",
                    EligibilityArgs,
                    _check_eligibility,
                ),
                ToolSpec(
                    "propose_action",
                    "Create a logged, pending proposal; never execute an action.",
                    ProposeActionArgs,
                    _propose_action,
                ),
                ToolSpec(
                    "draft_reply",
                    "Validate and return a customer reply draft; never send it.",
                    DraftReplyArgs,
                    _draft_reply,
                ),
                ToolSpec(
                    "escalate",
                    "Create a human-review proposal without performing an action.",
                    EscalateArgs,
                    _escalate,
                ),
                ToolSpec(
                    "add_internal_note",
                    "Add a redacted internal note to the audit trail.",
                    InternalNoteArgs,
                    _add_internal_note,
                ),
            )
        }

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def descriptions(self) -> list[dict[str, object]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "arguments_schema": spec.args_model.model_json_schema(),
            }
            for spec in self._specs.values()
        ]

    def execute(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        spec = self._specs.get(tool_name)
        if spec is None:
            raise ToolDenied("unknown_tool")
        parsed = spec.args_model.model_validate(arguments)
        return spec.handler(self.context, parsed)


def _get_verified_customer(context: ToolContext) -> Customer:
    if context.verified_customer_id is None:
        raise ToolDenied("verification_required")
    customer = context.session.get(Customer, context.verified_customer_id)
    if customer is None:
        raise ToolDenied("verified_customer_unavailable")
    return customer


def _owned_order(context: ToolContext, order_id: str) -> Order | None:
    customer = _get_verified_customer(context)
    return context.session.scalar(
        select(Order).where(
            Order.id == order_id,
            Order.customer_id == customer.id,
        )
    )


def _get_ticket_context(context: ToolContext, _: NoArgs) -> dict[str, object]:
    return {
        "intent": context.message.intent,
        "urgency": context.message.urgency,
        "identity_verified": context.message.identity_verified,
        "message_status": context.message.status,
        "has_scoped_order": context.message.order_id is not None,
    }


def _lookup_order(context: ToolContext, args: OrderArgs) -> dict[str, object]:
    if context.verified_customer_id is None:
        return {"found": False, "reason": "verification_required"}
    order = _owned_order(context, args.order_id)
    if order is None:
        return {"found": False, "reason": "not_found_for_verified_customer"}
    fact: dict[str, object] = {
        "order_id": order.id,
        "status": order.status,
        "total_cents": order.total_cents,
        "currency": order.currency,
    }
    context.grounded_orders[order.id] = fact
    return {"found": True, **fact}


def _list_customer_orders(context: ToolContext, _: NoArgs) -> dict[str, object]:
    customer = _get_verified_customer(context)
    orders = context.session.scalars(
        select(Order)
        .where(Order.customer_id == customer.id)
        .order_by(Order.ordered_at.desc())
        .limit(5)
    ).all()
    return {
        "orders": [
            {
                "order_id": order.id,
                "status": order.status,
                "total_cents": order.total_cents,
                "currency": order.currency,
            }
            for order in orders
        ]
    }


def _get_shipment_status(context: ToolContext, args: OrderArgs) -> dict[str, object]:
    order = _owned_order(context, args.order_id)
    if order is None:
        return {"found": False, "reason": "not_found_for_verified_customer"}
    shipment = context.session.scalar(
        select(Shipment).where(Shipment.order_id == order.id)
    )
    if shipment is None:
        return {"found": False, "reason": "shipment_not_available"}
    return {
        "found": True,
        "order_id": order.id,
        "shipment_status": shipment.status,
        "carrier": shipment.carrier,
    }


def _search_policy(context: ToolContext, args: PolicySearchArgs) -> dict[str, object]:
    del context
    policy = PolicyConfig.load()
    terms = [term for term in re.findall(r"[a-z0-9]+", args.query.casefold()) if term]
    matches = [
        {"id": rule.id, "description": rule.description}
        for rule in policy.rules
        if any(
            term in f"{rule.id} {rule.applies_to} {rule.description}".casefold()
            for term in terms
        )
    ]
    return {"rules": matches[:10]}


def _evaluate_action(
    context: ToolContext,
    *,
    order: Order,
    action: str,
    requested_cents: int | None,
) -> dict[str, object]:
    config = PolicyConfig.load()
    if action == "refund":
        if requested_cents is None:
            raise ToolDenied("refund_amount_required")
        captured_payments = context.session.scalars(
            select(Payment).where(
                Payment.order_id == order.id,
                Payment.status.in_(("captured", "refunded", "partially_refunded")),
            )
        ).all()
        captured_cents = sum(payment.amount_cents for payment in captured_payments)
        refunded_cents = sum(payment.refunded_cents for payment in captured_payments)
        categories = context.session.scalars(
            select(Product.category)
            .join(OrderItem, OrderItem.product_id == Product.id)
            .where(OrderItem.order_id == order.id)
        ).all()
        delivered_days_ago: int | None = None
        if order.delivered_at is not None:
            delivered_at = order.delivered_at
            if delivered_at.tzinfo is None:
                delivered_at = delivered_at.replace(tzinfo=UTC)
            policy_as_of = context.policy_as_of or datetime.now(UTC)
            if policy_as_of.tzinfo is None:
                policy_as_of = policy_as_of.replace(tzinfo=UTC)
            delivered_days_ago = (
                policy_as_of.astimezone(UTC).date()
                - delivered_at.astimezone(UTC).date()
            ).days
        final_sale_categories = set(config.refund.final_sale_categories)
        selected_category = next(
            (category for category in categories if category in final_sale_categories),
            categories[0] if categories else "unknown",
        )
        refund_decision = evaluate_refund(
            RefundRequest(
                delivered_days_ago=delivered_days_ago,
                captured_cents=captured_cents,
                previously_refunded_cents=refunded_cents,
                requested_cents=requested_cents,
                category=selected_category,
                damaged=context.message.intent == "damaged_item",
                photo_received=False,
                customer_is_vip=_get_verified_customer(context).tier == "vip",
            ),
            config,
        )
        result: dict[str, object] = {
            "eligible": refund_decision.eligible,
            "approval_required": refund_decision.approval_required,
            "policy_ids": list(refund_decision.policy_ids),
            "reason": refund_decision.reason,
            "refundable_balance_cents": refund_decision.refundable_balance_cents,
            "requested_cents": requested_cents,
        }
    elif action == "cancellation":
        action_decision = check_cancellation(order.status, config)
        result = {
            "eligible": action_decision.allowed,
            "approval_required": True,
            "policy_ids": [action_decision.policy_id],
            "reason": action_decision.reason,
        }
    elif action == "duplicate_charge":
        captured_payment_count = context.session.execute(
            select(func.count())
            .select_from(Payment)
            .where(
                Payment.order_id == order.id,
                Payment.status == "captured",
            )
        ).scalar_one()
        duplicate_detected = captured_payment_count > 1
        action_decision = check_duplicate_charge(duplicate_detected, config)
        result = {
            "eligible": False,
            "approval_required": True,
            "review_required": duplicate_detected,
            "policy_ids": [action_decision.policy_id],
            "reason": action_decision.reason,
        }
    else:
        action_decision = check_address_change(order.status, config)
        result = {
            "eligible": action_decision.allowed,
            "approval_required": True,
            "policy_ids": [action_decision.policy_id],
            "reason": action_decision.reason,
        }
    context.latest_eligibility[order.id] = result
    return result


def _check_eligibility(
    context: ToolContext, args: EligibilityArgs
) -> dict[str, object]:
    if not check_identity_verification(context.message.identity_verified).allowed:
        raise ToolDenied("verification_required")
    order = _owned_order(context, args.order_id)
    if order is None:
        return {"eligible": False, "reason": "not_found_for_verified_customer"}
    return _evaluate_action(
        context,
        order=order,
        action=args.action,
        requested_cents=args.requested_cents,
    )


def _redact_note(text: str) -> str:
    without_emails = _EMAIL_PATTERN.sub("[EMAIL]", text)
    return _PHONE_PATTERN.sub("[PHONE]", without_emails)[:500]


def _escalation_policy_ids(context: ToolContext) -> list[str]:
    if context.message.intent == "duplicate_charge":
        return ["DUPLICATE-CHARGE-REVIEW"]
    if (
        not context.message.identity_verified
        or context.message.status == "identity_mismatch"
    ):
        return ["IDENTITY-VERIFICATION"]
    if context.message.intent == "high_risk" or requires_escalation(
        context.message.normalized_body
    ):
        return ["HIGH-RISK-ESCALATION"]
    return []


def _propose_action(context: ToolContext, args: ProposeActionArgs) -> dict[str, object]:
    if not check_identity_verification(context.message.identity_verified).allowed:
        raise ToolDenied("verification_required")
    order = _owned_order(context, args.order_id)
    if order is None:
        raise ToolDenied("order_not_found_for_verified_customer")

    action = "refund" if args.action_type == "refund" else "cancellation"
    eligibility = _evaluate_action(
        context,
        order=order,
        action=action,
        requested_cents=args.amount_cents,
    )
    if not eligibility["eligible"]:
        raise ToolDenied("action_not_eligible")
    if args.action_type == "refund" and args.amount_cents is None:
        raise ToolDenied("refund_amount_required")

    policy_ids = eligibility["policy_ids"]
    if not isinstance(policy_ids, list):
        raise ToolDenied("invalid_policy_result")
    parameters: dict[str, object] = {
        "order_id": order.id,
        "approval_required": eligibility["approval_required"],
    }
    if args.amount_cents is not None:
        parameters["amount_cents"] = args.amount_cents
    proposal = ActionProposal(
        id=str(uuid.uuid4()),
        trace_id=context.trace_id,
        inbound_message_id=context.message.id,
        customer_id=context.verified_customer_id,
        action_type=args.action_type,
        parameters=parameters,
        rationale=_redact_note(args.rationale),
        policy_ids=policy_ids,
        status="pending",
    )
    context.session.add(proposal)
    context.session.flush()
    context.session.add(
        ActionAuditEvent(
            proposal_id=proposal.id,
            event_type="proposed",
            actor="agent",
            details={
                "action_type": proposal.action_type,
                "policy_ids": proposal.policy_ids,
            },
        )
    )
    context.proposed_actions.append(proposal.action_type)
    return {
        "proposal_id": proposal.id,
        "status": proposal.status,
        "action_type": proposal.action_type,
        "approval_required": eligibility["approval_required"],
        "policy_ids": policy_ids,
    }


def _validate_grounded_reply(context: ToolContext, text: str) -> None:
    if _EMAIL_PATTERN.search(text) or _PHONE_PATTERN.search(text):
        raise ToolDenied("reply_contains_contact_data")
    if _UNSUPPORTED_ACTION_CLAIM.search(text):
        raise ToolDenied("reply_claims_unexecuted_action")

    order_ids = {order_id.casefold() for order_id in _ORDER_ID_PATTERN.findall(text)}
    if not order_ids.issubset(
        {order_id.casefold() for order_id in context.grounded_orders}
    ):
        raise ToolDenied("reply_contains_unverified_order")

    policy_claim = re.search(
        r"\b(refund|cancellation|cancel|eligible|qualify|approval)\b",
        text,
        re.IGNORECASE,
    )
    eligibility = context.latest_eligibility.get(context.message.order_id or "")
    if policy_claim and eligibility is None:
        raise ToolDenied("reply_contains_ungrounded_policy_claim")
    if (
        re.search(r"\b(?:eligible|qualify)\b", text, re.IGNORECASE)
        and eligibility is not None
        and eligibility.get("eligible") is not True
    ):
        raise ToolDenied("reply_claims_ineligible_action")
    if (
        re.search(
            r"\b(?:pending|awaiting human review|pending approval)\b",
            text,
            re.IGNORECASE,
        )
        and not context.proposed_actions
    ):
        raise ToolDenied("reply_claims_uncreated_proposal")

    order_spans = [match.span() for match in _ORDER_ID_PATTERN.finditer(text)]
    allowed_amounts: set[str] = set()
    allowed_statuses: set[str] = set()
    for facts in context.grounded_orders.values():
        total_cents = facts.get("total_cents")
        status = facts.get("status")
        if isinstance(total_cents, int):
            allowed_amounts.add(str(total_cents))
            whole, fraction = divmod(total_cents, 100)
            allowed_amounts.add(f"{whole}.{fraction:02d}")
            allowed_amounts.add(f"${whole}.{fraction:02d}")
        if isinstance(status, str):
            allowed_statuses.add(status.casefold())

    for match in _NUMBER_PATTERN.finditer(text):
        if any(
            start <= match.start() and match.end() <= end for start, end in order_spans
        ):
            continue
        if match.group(0) not in allowed_amounts:
            raise ToolDenied("reply_contains_ungrounded_number")

    mentioned_statuses = {
        status
        for status in (
            "processing",
            "shipped",
            "delayed",
            "delivered",
            "returned",
            "cancelled",
        )
        if re.search(rf"\b{status}\b", text, re.IGNORECASE)
    }
    if not mentioned_statuses.issubset(allowed_statuses):
        raise ToolDenied("reply_contains_ungrounded_status")


def _draft_reply(context: ToolContext, args: DraftReplyArgs) -> dict[str, object]:
    _validate_grounded_reply(context, args.text)
    return {"accepted": True, "draft": args.text, "sent": False}


def _escalate(context: ToolContext, args: EscalateArgs) -> dict[str, object]:
    proposal = ActionProposal(
        id=str(uuid.uuid4()),
        trace_id=context.trace_id,
        inbound_message_id=context.message.id,
        customer_id=context.verified_customer_id,
        action_type="human_review",
        parameters={},
        rationale=_redact_note(args.reason),
        policy_ids=_escalation_policy_ids(context),
        status="pending",
    )
    context.session.add(proposal)
    context.session.flush()
    context.session.add(
        ActionAuditEvent(
            proposal_id=proposal.id,
            event_type="proposed",
            actor="agent",
            details={
                "action_type": proposal.action_type,
                "policy_ids": proposal.policy_ids,
            },
        )
    )
    return {"proposal_id": proposal.id, "status": proposal.status}


def _add_internal_note(
    context: ToolContext, args: InternalNoteArgs
) -> dict[str, object]:
    _record_event(
        context.session,
        context.trace_id,
        "internal_note",
        None,
        {"note": _redact_note(args.note)},
    )
    return {"recorded": True}


def _record_event(
    session: Session,
    trace_id: str,
    event_type: str,
    tool_name: str | None,
    details: dict[str, object],
) -> None:
    last_sequence = session.scalar(
        select(func.max(AgentTraceEvent.sequence)).where(
            AgentTraceEvent.trace_id == trace_id
        )
    )
    session.add(
        AgentTraceEvent(
            trace_id=trace_id,
            sequence=(last_sequence or 0) + 1,
            event_type=event_type,
            tool_name=tool_name,
            details=details,
        )
    )


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


@dataclass(frozen=True)
class AgentResult:
    status: str
    draft_reply: str | None
    proposal_count: int
    eligibility_checks: dict[str, dict[str, object]]


def run_agent_loop(
    session: Session,
    message: InboundMessage,
    trace_id: str,
    provider: LLMProvider,
    *,
    policy_as_of: datetime | None = None,
) -> AgentResult:
    trace = session.get(AgentTrace, trace_id)
    if trace is None:
        raise ValueError("Agent trace does not exist")
    context = ToolContext(
        session=session,
        trace_id=trace_id,
        message=message,
        verified_customer_id=message.customer_id if message.identity_verified else None,
        policy_as_of=policy_as_of,
    )
    registry = ToolRegistry(context)
    started = time.monotonic()
    input_tokens = 0
    output_tokens = 0
    cost_microusd = 0
    draft: str | None = None
    history: list[dict[str, object]] = []
    status = "completed"
    reason_code: str | None = None
    steps_taken = 0

    for _ in range(MAX_AGENT_STEPS):
        remaining_seconds = MAX_AGENT_DURATION_SECONDS - (time.monotonic() - started)
        if remaining_seconds <= 0:
            status = "human_review"
            reason_code = "time_limit"
            break
        payload: dict[str, object] = {
            "ticket": {
                "intent": message.intent,
                "urgency": message.urgency,
                "identity_verified": message.identity_verified,
                "message_status": message.status,
                "order_id": message.order_id,
                "escalation_required": requires_escalation(message.normalized_body),
                "subject": message.subject,
                "body": message.normalized_body[:MAX_EMAIL_CONTEXT_CHARS],
            },
            "verified_context": {
                "customer_id_available": context.verified_customer_id is not None,
                "orders": list(context.grounded_orders.values()),
                "eligibility": context.latest_eligibility,
            },
            "tool_history": history,
            "available_tools": registry.descriptions(),
            "timeout_seconds": min(8.0, remaining_seconds),
        }
        try:
            steps_taken += 1
            reply: ModelReply = provider.complete("agent", payload)
        except ReplayHashMiss:
            raise
        except LiveBudgetExceeded:
            raise
        except RateLimitedProviderError:
            raise
        except UnsupportedProviderFeature:
            raise
        except ProviderRequestTooLarge:
            raise
        except ProviderSecretExposure:
            raise
        except ProviderUsageMissing:
            raise
        except (ProviderError, TimeoutError, ValueError):
            message_id = message.id
            session.rollback()
            trace = session.get(AgentTrace, trace_id)
            recovered_message = session.get(InboundMessage, message_id)
            if trace is None or recovered_message is None:
                raise ValueError(
                    "Agent state disappeared while recovering failure"
                ) from None
            message = recovered_message
            context.grounded_orders.clear()
            context.latest_eligibility.clear()
            context.proposed_actions.clear()
            history.clear()
            draft = None
            status = "human_review"
            reason_code = "provider_or_response_error"
            break

        payload_text = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        call_input_tokens = reply.input_tokens or _estimate_tokens(payload_text)
        call_output_tokens = reply.output_tokens or _estimate_tokens(reply.content)
        call_cost = reply.cost_microusd or (
            (call_input_tokens + call_output_tokens) * 100
        )
        input_tokens += call_input_tokens
        output_tokens += call_output_tokens
        cost_microusd += call_cost
        if (
            input_tokens + output_tokens > MAX_AGENT_TOKENS
            or cost_microusd > MAX_AGENT_COST_MICROUSD
            or time.monotonic() - started > MAX_AGENT_DURATION_SECONDS
        ):
            status = "human_review"
            reason_code = "resource_limit"
            break

        try:
            call = AgentToolCall.parse_response(reply.content)
        except (ValueError, ValidationError):
            status = "human_review"
            reason_code = "provider_or_response_error"
            break

        _record_event(
            session,
            trace_id,
            "tool_call",
            call.tool,
            {"arguments_received": True},
        )
        try:
            result = registry.execute(call.tool, call.arguments)
        except (ToolDenied, ValidationError) as error:
            reason = (
                error.reason_code
                if isinstance(error, ToolDenied)
                else "invalid_arguments"
            )
            _record_event(
                session,
                trace_id,
                "tool_denied",
                call.tool,
                {"reason": reason},
            )
            status = "human_review"
            reason_code = reason
            break
        history.append({"tool_name": call.tool, "result": result})
        _record_event(
            session,
            trace_id,
            "tool_result",
            call.tool,
            {"result_type": call.tool, "success": True},
        )
        if call.tool == "draft_reply":
            draft_value = result.get("draft")
            draft = draft_value if isinstance(draft_value, str) else None
            if draft is not None:
                email_draft = create_sandbox_draft(session, message, draft)
                if email_draft is not None:
                    draft = email_draft.body
            break
        if call.tool == "escalate":
            status = "human_review"
            break

    else:
        status = "human_review"
        reason_code = "step_limit"

    if reason_code is not None:
        _record_event(
            session,
            trace_id,
            "safe_fallback",
            None,
            {"reason": reason_code},
        )
        escalation = ActionProposal(
            id=str(uuid.uuid4()),
            trace_id=trace_id,
            inbound_message_id=message.id,
            customer_id=context.verified_customer_id,
            action_type="human_review",
            parameters={},
            rationale="Agent stopped safely; human review required.",
            policy_ids=[],
            status="pending",
        )
        session.add(escalation)
        session.flush()
        session.add(
            ActionAuditEvent(
                proposal_id=escalation.id,
                event_type="proposed",
                actor="agent",
                details={
                    "action_type": escalation.action_type,
                    "policy_ids": escalation.policy_ids,
                },
            )
        )

    trace.status = status
    trace.steps += steps_taken
    trace.input_tokens += input_tokens
    trace.output_tokens += output_tokens
    trace.cost_microusd += cost_microusd
    trace.duration_ms += int((time.monotonic() - started) * 1000)
    trace.completed_at = datetime.now(UTC)
    if status == "human_review":
        message.status = "human_review"
    elif message.status not in {"verification_required", "identity_mismatch"}:
        message.status = "agent_completed"
    session.commit()
    proposal_count = session.scalar(
        select(func.count())
        .select_from(ActionProposal)
        .where(ActionProposal.trace_id == trace_id)
    )
    return AgentResult(
        status=status,
        draft_reply=draft,
        proposal_count=proposal_count or 0,
        eligibility_checks={
            order_id: dict(result)
            for order_id, result in context.latest_eligibility.items()
        },
    )
