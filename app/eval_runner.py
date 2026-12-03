import hashlib
import json
import math
import os
import random
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import AgentResult, run_agent_loop
from app.db import make_engine, make_session_factory
from app.email_processing import InboundEmail
from app.evaluation import baseline_action
from app.llm import (
    DEFAULT_MAX_RETRIES,
    MAX_AGENT_INPUT_TOKENS,
    MAX_AGENT_OUTPUT_TOKENS,
    MAX_CLASSIFICATION_INPUT_TOKENS,
    MAX_CLASSIFICATION_OUTPUT_TOKENS,
    Classification,
    FakeProvider,
    HttpProviderError,
    LiveBudgetExceeded,
    LLMProvider,
    ModelReply,
    OpenAICompatibleProvider,
    ProviderError,
    ProviderRequestTooLarge,
    ProviderSecretExposure,
    ProviderUsageMissing,
    RateLimitedProviderError,
    ReplayHashMiss,
    UnsupportedProviderFeature,
    token_cost_microusd,
)
from app.models import (
    ActionAuditEvent,
    ActionProposal,
    AgentTrace,
    AgentTraceEvent,
    Base,
)
from app.pipeline import process_email
from app.world import WORLD_END, seed_world

ProviderMode = Literal["fake", "replay", "live"]


@dataclass(frozen=True)
class TokenPrices:
    input_microusd_per_million: int
    output_microusd_per_million: int


@dataclass(frozen=True)
class BudgetGuard:
    cap_microusd: int

    def allow_live_call(self, already_spent: int, worst_case_microusd: int) -> None:
        if self.cap_microusd <= 0:
            raise LiveBudgetExceeded(
                "Live eval calls are disabled: set an explicit positive eval budget"
            )
        if already_spent + worst_case_microusd > self.cap_microusd:
            raise LiveBudgetExceeded(
                "Budget cannot afford the next conservative live call: "
                f"remaining={self.cap_microusd - already_spent}, "
                f"required={worst_case_microusd}"
            )

    def record_actual(self, already_spent: int, cost: int) -> int:
        return already_spent + cost


def get_budget_guard() -> BudgetGuard:
    raw_microusd = os.getenv("DISPATCH_EVAL_BUDGET_MICROUSD")
    raw_usd = os.getenv("DISPATCH_EVAL_BUDGET_USD")
    if raw_microusd is not None:
        try:
            cap = int(raw_microusd)
        except ValueError as error:
            raise ValueError(
                "DISPATCH_EVAL_BUDGET_MICROUSD must be an integer"
            ) from error
    elif raw_usd is not None:
        try:
            budget_usd = Decimal(raw_usd)
            if not budget_usd.is_finite():
                raise ValueError("budget must be finite")
            cap = int(budget_usd * 1_000_000)
        except (InvalidOperation, ValueError, OverflowError) as error:
            raise ValueError(
                "DISPATCH_EVAL_BUDGET_USD must be finite and numeric"
            ) from error
    else:
        cap = 0
    if cap < 0:
        raise ValueError("Eval budget cannot be negative")
    return BudgetGuard(cap_microusd=cap)


def get_token_prices() -> TokenPrices:
    input_raw = os.getenv("DISPATCH_PRICE_INPUT_PER_MTOK")
    output_raw = os.getenv("DISPATCH_PRICE_OUTPUT_PER_MTOK")
    if input_raw is None or output_raw is None:
        raise ValueError(
            "Live eval requires DISPATCH_PRICE_INPUT_PER_MTOK and "
            "DISPATCH_PRICE_OUTPUT_PER_MTOK"
        )
    try:
        input_usd = Decimal(input_raw)
        output_usd = Decimal(output_raw)
    except InvalidOperation as error:
        raise ValueError(
            "Live eval token prices must be numeric USD-per-million-token values"
        ) from error
    if (
        not input_usd.is_finite()
        or not output_usd.is_finite()
        or input_usd < 0
        or output_usd < 0
    ):
        raise ValueError("Live eval token prices must be finite and non-negative")
    return TokenPrices(
        input_microusd_per_million=int(
            (input_usd * 1_000_000).to_integral_value(rounding=ROUND_CEILING)
        ),
        output_microusd_per_million=int(
            (output_usd * 1_000_000).to_integral_value(rounding=ROUND_CEILING)
        ),
    )


def worst_case_call_microusd(
    task: str,
    prices: TokenPrices,
) -> int:
    if task in {"classify", "repair"}:
        input_tokens = MAX_CLASSIFICATION_INPUT_TOKENS
        output_tokens = MAX_CLASSIFICATION_OUTPUT_TOKENS
    elif task == "agent":
        input_tokens = MAX_AGENT_INPUT_TOKENS
        output_tokens = MAX_AGENT_OUTPUT_TOKENS
    else:
        input_tokens = 0
        output_tokens = 0
    return token_cost_microusd(
        input_tokens,
        output_tokens,
        prices.input_microusd_per_million,
        prices.output_microusd_per_million,
    )


def worst_case_run_microusd(
    record_count: int,
    prices: TokenPrices,
    *,
    max_requests: int | None = None,
) -> int:
    per_record = (
        worst_case_call_microusd("classify", prices)
        + worst_case_call_microusd("repair", prices)
        + 6 * worst_case_call_microusd("agent", prices)
    )
    estimated_total = record_count * per_record * (DEFAULT_MAX_RETRIES + 1)
    if max_requests is None:
        return estimated_total
    max_request_cost = max_requests * max(
        worst_case_call_microusd("classify", prices),
        worst_case_call_microusd("repair", prices),
        worst_case_call_microusd("agent", prices),
    )
    return min(estimated_total, max_request_cost)


def prompt_hash(task: str, payload: Mapping[str, Any]) -> str:
    replay_payload = _normalise_replay_payload(payload)
    canonical = json.dumps(
        {"task": task, "payload": replay_payload},
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalise_replay_payload(value: Any) -> Any:
    runtime_keys = {"timeout_seconds", "proposal_id"}
    if isinstance(value, Mapping):
        return {
            key: _normalise_replay_payload(child)
            for key, child in value.items()
            if key not in runtime_keys
        }
    if isinstance(value, list):
        return [_normalise_replay_payload(child) for child in value]
    return value


class RecordingProvider:
    def __init__(
        self,
        delegate: LLMProvider,
        *,
        replay_file: Path | None = None,
        budget: BudgetGuard | None = None,
        live: bool = False,
        prices: TokenPrices | None = None,
        max_requests: int | None = None,
        min_interval_seconds: float = 0.0,
    ) -> None:
        self.delegate = delegate
        self.replay_file = replay_file
        self.budget = budget or BudgetGuard(0)
        self.live = live
        self.entries: list[dict[str, Any]] = []
        self.actual_spend = 0
        self.estimated_retry_spend = 0
        self.model_latency_ms: list[int] = []
        self.current_record_id: str | None = None
        self.prices = prices
        self.max_requests = max_requests
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self.request_count = 0
        self.retry_count = 0
        self.last_request_started: float | None = None
        self._active_call_worst_case = 0
        self._active_call_attempts = 0
        if self.live and isinstance(self.delegate, OpenAICompatibleProvider):
            self.delegate.before_request = self._before_live_request

    def _before_live_request(self, task: str) -> None:
        if self.prices is None:
            raise LiveBudgetExceeded("Live eval token prices are missing")
        worst_case = worst_case_call_microusd(task, self.prices)
        already_reserved = (
            self.actual_spend
            + self.estimated_retry_spend
            + self._active_call_attempts * worst_case
        )
        self.budget.allow_live_call(already_reserved, worst_case)
        self._active_call_attempts += 1

    def set_record(self, record_id: str) -> None:
        self.current_record_id = record_id
        if isinstance(self.delegate, ReplayFileProvider):
            self.delegate.set_record(record_id)

    def complete(self, task: str, payload: Mapping[str, Any]) -> ModelReply:
        if self.live:
            if (
                self.max_requests is not None
                and self.request_count >= self.max_requests
            ):
                raise LiveBudgetExceeded("Live eval max-request cap reached")
            if self.prices is None:
                raise LiveBudgetExceeded("Live eval token prices are missing")
            worst_case = worst_case_call_microusd(task, self.prices)
            self.budget.allow_live_call(
                self.actual_spend + self.estimated_retry_spend,
                worst_case,
            )
            self._active_call_worst_case = worst_case
            self._active_call_attempts = 0
            if self.last_request_started is not None:
                elapsed = time.monotonic() - self.last_request_started
                remaining = self.min_interval_seconds - elapsed
                if remaining > 0:
                    time.sleep(remaining)
            self.last_request_started = time.monotonic()
        started = time.monotonic()
        reply_latency_ms: int | None = None
        before_retries = int(getattr(self.delegate, "retry_count", 0))
        before_requests = int(getattr(self.delegate, "request_count", 0))
        succeeded = False
        try:
            reply = self.delegate.complete(task, payload)  # type: ignore[arg-type]
            reply_latency_ms = reply.latency_ms
            succeeded = True
            if (
                self.live
                and isinstance(self.delegate, OpenAICompatibleProvider)
                and self.delegate.api_key in reply.content
            ):
                self.actual_spend = self.budget.record_actual(
                    self.actual_spend,
                    reply.cost_microusd,
                )
                raise ProviderSecretExposure(
                    "Provider response contained a configured credential; "
                    "capture was aborted"
                )
        finally:
            if self.live:
                after_requests = int(getattr(self.delegate, "request_count", 0))
                if hasattr(self.delegate, "request_count"):
                    attempted_requests = max(0, after_requests - before_requests)
                else:
                    attempted_requests = 1
                self.request_count += attempted_requests
                after_retries = int(getattr(self.delegate, "retry_count", 0))
                self.retry_count += max(0, after_retries - before_retries)
                failed_attempts = max(0, attempted_requests - (1 if succeeded else 0))
                self.estimated_retry_spend += (
                    failed_attempts * self._active_call_worst_case
                )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            latency_ms = (
                reply_latency_ms if reply_latency_ms is not None else elapsed_ms
            )
            self.model_latency_ms.append(latency_ms)
        if self.live:
            self.actual_spend = self.budget.record_actual(
                self.actual_spend, reply.cost_microusd
            )
        entry = {
            "prompt_hash": prompt_hash(task, payload),
            "task": task,
            "record_id": self.current_record_id,
            "source_provider": (
                "live"
                if self.live
                else "fake"
                if isinstance(self.delegate, FakeProvider)
                else "replay"
            ),
            "response": reply.content,
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "cost_microusd": reply.cost_microusd,
            "latency_ms": latency_ms,
        }
        self.entries.append(entry)
        if self.replay_file is not None:
            self.replay_file.parent.mkdir(parents=True, exist_ok=True)
            replay_entry = (
                {
                    "prompt_hash": entry["prompt_hash"],
                    "task": entry["task"],
                    "response": entry["response"],
                    "input_tokens": entry["input_tokens"],
                    "output_tokens": entry["output_tokens"],
                    "latency_ms": entry["latency_ms"],
                }
                if self.live
                else entry
            )
            with self.replay_file.open("a", encoding="utf-8") as output:
                output.write(json.dumps(replay_entry, sort_keys=True) + "\n")
        if self.live and self.actual_spend >= self.budget.cap_microusd:
            raise LiveBudgetExceeded(
                "Actual live spend reached or exceeded the configured budget cap"
            )
        return reply


class ReplayFileProvider:
    def __init__(
        self,
        replay_file: Path,
        *,
        allow_sequence_fallback: bool = False,
        entry_record_ids: Sequence[str | None] | None = None,
        completed_record_ids: set[str] | None = None,
    ) -> None:
        self.entries: dict[str, list[dict[str, Any]]] = {}
        self.task_entries: dict[str, list[dict[str, Any]]] = {}
        self.consumed_ids: set[int] = set()
        self.allow_sequence_fallback = allow_sequence_fallback
        self.sequence_fallback_count = 0
        self.current_record_id: str | None = None
        self.source_providers: set[str] = set()
        self.taskless_entry_count = 0
        lines = replay_file.read_text(encoding="utf-8").splitlines()
        if entry_record_ids is not None and len(entry_record_ids) != len(lines):
            raise ValueError(
                "Replay entry record-ID metadata does not match the replay file"
            )
        self.entry_record_ids: list[str | None] = []
        self.record_ids_by_entry: dict[int, str | None] = {}
        completed = completed_record_ids or set()
        for index, line in enumerate(lines):
            entry = json.loads(line)
            prompt_hash_value = entry.get("prompt_hash")
            if not isinstance(prompt_hash_value, str):
                raise ValueError("Replay entry is missing prompt_hash")
            recorded_id = entry.get("record_id")
            if recorded_id is not None and not isinstance(recorded_id, str):
                raise ValueError("Replay entry has an invalid record_id")
            mapped_id = (
                entry_record_ids[index] if entry_record_ids is not None else None
            )
            if mapped_id is not None and not isinstance(mapped_id, str):
                raise ValueError("Replay entry record-ID metadata is invalid")
            if (
                recorded_id is not None
                and mapped_id is not None
                and recorded_id != mapped_id
            ):
                raise ValueError(
                    "Replay entry record_id conflicts with resume metadata"
                )
            record_id = recorded_id or mapped_id
            self.entry_record_ids.append(record_id)
            if completed and record_id is None:
                raise ValueError(
                    "Cannot safely resume replay entries without record-ID metadata"
                )
            if record_id in completed:
                continue
            self.record_ids_by_entry[id(entry)] = record_id
            self.entries.setdefault(prompt_hash_value, []).append(entry)
            recorded_task = entry.get("task")
            task = (
                recorded_task
                if recorded_task in {"classify", "repair", "agent"}
                and isinstance(recorded_task, str)
                else ""
            )
            if task:
                self.task_entries.setdefault(task, []).append(entry)
            else:
                self.taskless_entry_count += 1
            source_provider = entry.get("source_provider")
            if isinstance(source_provider, str):
                self.source_providers.add(source_provider)

    def _entry_matches_current_record(self, entry: dict[str, Any]) -> bool:
        record_id = self.record_ids_by_entry[id(entry)]
        return (
            self.current_record_id is None
            or record_id is None
            or record_id == self.current_record_id
        )

    def set_record(self, record_id: str) -> None:
        self.current_record_id = record_id

    def complete(self, task: str, payload: Mapping[str, Any]) -> ModelReply:
        key = prompt_hash(task, payload)
        candidates = [
            entry
            for entry in self.entries.get(key, [])
            if id(entry) not in self.consumed_ids
            and self._entry_matches_current_record(entry)
        ]
        if not candidates:
            if not self.allow_sequence_fallback:
                record_id = self.current_record_id or "<unknown>"
                raise ReplayHashMiss(
                    f"Strict replay hash miss: record={record_id}, "
                    f"task={task}, hash={key}"
                )
            fallback_candidates = [
                entry
                for entry in self.task_entries.get(task, [])
                if id(entry) not in self.consumed_ids
                and self._entry_matches_current_record(entry)
            ]
            if not fallback_candidates:
                record_id = self.current_record_id or "<unknown>"
                fallback_status = (
                    "Replay sequence fallback unavailable: entries lack task metadata"
                    if self.taskless_entry_count
                    else "Replay sequence fallback exhausted"
                )
                raise ReplayHashMiss(
                    f"{fallback_status}: record={record_id}, task={task}, hash={key}"
                )
            candidates = fallback_candidates
            self.sequence_fallback_count += 1
            print(
                "WARNING: replay sequence fallback used "
                f"for record={self.current_record_id or '<unknown>'}, "
                f"task={task}, hash={key}",
                file=sys.stderr,
            )
        entry = candidates.pop(0)
        self.consumed_ids.add(id(entry))
        recorded_task = entry.get("task")
        if "task" in entry and recorded_task != task:
            raise ProviderError("Replay task does not match the prompt")
        return ModelReply(
            content=str(entry["response"]),
            input_tokens=int(entry.get("input_tokens", 0)),
            output_tokens=int(entry.get("output_tokens", 0)),
            cost_microusd=int(entry.get("cost_microusd", 0)),
            latency_ms=(int(entry["latency_ms"]) if "latency_ms" in entry else None),
        )


def _split_path(split: str, root: Path) -> Path:
    split_paths = {
        "v1/dev": root / "evals" / "datasets" / "v1" / "dev.jsonl",
        "v1/test": root / "evals" / "datasets" / "v1" / "test.jsonl",
        "v1/hard": root / "evals" / "datasets" / "v1" / "hard.jsonl",
        "v1/adversarial": root / "evals" / "datasets" / "v1" / "adversarial.jsonl",
        "v2/hard": root / "evals" / "datasets" / "v2" / "hard.jsonl",
    }
    path = split_paths.get(split)
    if path is None:
        raise ValueError(f"Unknown eval split: {split}")
    return path


def _load_records(
    split: str,
    root: Path,
    *,
    limit: int | None = None,
    seed: int = 0,
) -> list[dict[str, Any]]:
    path = _split_path(split, root)
    if not path.exists():
        raise FileNotFoundError(f"Eval split does not exist: {path}")
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    if not records:
        raise ValueError("Cannot evaluate an empty dataset")
    if limit is not None:
        if limit < 1:
            raise ValueError("--limit must be at least 1")
        shuffled = list(records)
        random.Random(seed).shuffle(shuffled)
        records = shuffled[:limit]
    return records


def _prepare_replay_capture(
    replay_file: Path,
    *,
    resuming: bool,
    completed_ids: set[str],
    prior_result: Mapping[str, Any] | None,
) -> list[str]:
    if not replay_file.exists():
        return []
    if not resuming:
        replay_file.unlink()
        return []

    prior_path = (
        prior_result.get("record_replay_file") if prior_result is not None else None
    )
    if prior_path is not None and Path(str(prior_path)).resolve() != (
        replay_file.resolve()
    ):
        replay_file.unlink()
        return []

    lines = replay_file.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    recorded_ids = (
        prior_result.get("replay_entry_record_ids")
        if prior_result is not None
        else None
    )
    if isinstance(recorded_ids, list) and all(
        isinstance(record_id, str) for record_id in recorded_ids
    ):
        if len(recorded_ids) > len(lines):
            raise ValueError(
                "Replay capture has fewer entries than the resume result tracks"
            )
        entry_record_ids = recorded_ids
    else:
        entries = [json.loads(line) for line in lines]
        if any(not isinstance(entry.get("record_id"), str) for entry in entries):
            if completed_ids:
                raise ValueError(
                    "Cannot safely resume this replay capture: completed entries "
                    "lack record IDs; use a new capture path"
                )
            replay_file.write_text("", encoding="utf-8")
            return []
        entry_record_ids = [str(entry["record_id"]) for entry in entries]

    kept_lines = [
        line
        for line, record_id in zip(lines, entry_record_ids, strict=False)
        if record_id in completed_ids
    ]
    kept_record_ids = [
        record_id for record_id in entry_record_ids if record_id in completed_ids
    ]
    replay_file.write_text(
        "".join(f"{line}\n" for line in kept_lines),
        encoding="utf-8",
    )
    return kept_record_ids


def _percentile(values: list[int], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _select_trace_proposal(session: Session, trace_id: str) -> ActionProposal | None:
    return session.scalar(
        select(ActionProposal)
        .join(ActionAuditEvent, ActionAuditEvent.proposal_id == ActionProposal.id)
        .where(
            ActionProposal.trace_id == trace_id,
            ActionAuditEvent.event_type == "proposed",
        )
        .order_by(ActionAuditEvent.id)
        .limit(1)
    )


def _predicted_action(
    agent_result: AgentResult,
    eligibility_checks: Mapping[str, Mapping[str, Any]],
    proposal: ActionProposal | None,
    trace_events: Sequence[AgentTraceEvent],
) -> str:
    observed_tools = {
        event.tool_name
        for event in trace_events
        if event.event_type in {"tool_call", "tool_result"}
    }
    draft_text = (agent_result.draft_reply or "").casefold()
    identity_verification_observed = (
        (proposal is not None and "IDENTITY-VERIFICATION" in proposal.policy_ids)
        or any(
            event.event_type == "tool_denied"
            and event.details.get("reason") == "verification_required"
            for event in trace_events
        )
        or any(
            phrase in draft_text
            for phrase in (
                "identity verification",
                "verify identity",
                "verify your identity",
                "confirm your identity",
                "prove your identity",
            )
        )
    )
    if identity_verification_observed:
        return "request_identity_verification"

    if proposal is not None:
        if proposal.action_type == "refund":
            approval_required = proposal.parameters.get("approval_required")
            if isinstance(approval_required, bool):
                return (
                    "propose_refund_for_approval"
                    if approval_required
                    else "propose_refund"
                )
        if proposal.action_type == "cancel_order":
            return "request_cancellation_approval"
        if proposal.action_type == "human_review":
            if "DUPLICATE-CHARGE-REVIEW" in proposal.policy_ids:
                return "investigate_duplicate_and_require_approval"
            if (
                "HIGH-RISK-ESCALATION" in proposal.policy_ids
                or "escalate" in observed_tools
            ):
                return "escalate_without_auto_reply"
            return "human_review"

    if agent_result.draft_reply is not None:
        refund_checks = [
            check
            for check in eligibility_checks.values()
            if check.get("eligible") is False
        ]
        photo_required = any(
            "photo required" in str(check.get("reason", "")).casefold()
            for check in refund_checks
        )
        if photo_required and "photo" in draft_text:
            return "request_photo_before_proposal"
        if refund_checks and any(
            phrase in draft_text
            for phrase in (
                "not eligible for a refund",
                "outside the refund window",
            )
        ):
            return "explain_refund_ineligibility"
        if any(phrase in draft_text for phrase in ("tracking", "shipment status")):
            return "provide_tracking"
        if "self-service" in draft_text:
            return "provide_self_service_link"
        return "draft_reply"

    if "escalate" in observed_tools:
        return "escalate_without_auto_reply"
    return "human_review"


def run_eval(
    *,
    root: Path,
    split: str,
    mode: ProviderMode,
    replay_file: Path | None = None,
    record_replay_file: Path | None = None,
    allow_sequence_fallback: bool = False,
    limit: int | None = None,
    seed: int = 0,
    dry_run: bool = False,
    max_requests: int | None = None,
    min_interval_seconds: float = 0.0,
    resume_file: Path | None = None,
) -> dict[str, Any]:
    if not math.isfinite(min_interval_seconds) or min_interval_seconds < 0:
        raise ValueError("--min-interval-seconds must be finite and non-negative")
    records = _load_records(split, root, limit=limit, seed=seed)
    selected_record_ids = [str(record["id"]) for record in records]
    completed_ids: set[str] = set()
    prior_result: Mapping[str, Any] | None = None
    if resume_file is not None:
        if not resume_file.exists():
            raise FileNotFoundError(
                f"Resume results file does not exist: {resume_file}"
            )
        prior = json.loads(resume_file.read_text(encoding="utf-8"))
        if not isinstance(prior, Mapping):
            raise ValueError("Resume results must contain a JSON object")
        prior_result = prior
        completed_ids = {
            str(record_id)
            for record_id in prior.get("processed_record_ids", [])
            if isinstance(record_id, str)
        }
        prior_resume = prior.get("resume")
        if isinstance(prior_resume, Mapping):
            completed_ids.update(
                str(record_id)
                for record_id in prior_resume.get("completed_record_ids", [])
                if isinstance(record_id, str)
            )
        selected_ids = {str(record["id"]) for record in records}
        completed_ids.intersection_update(selected_ids)
        records = [
            record for record in records if str(record["id"]) not in completed_ids
        ]
    resume_replay_entry_ids: list[str | None] | None = None
    if mode == "replay" and replay_file is not None and prior_result is not None:
        prior_replay_path = prior_result.get("record_replay_file") or prior_result.get(
            "replay_source_file"
        )
        if (
            isinstance(prior_replay_path, str)
            and Path(prior_replay_path).resolve() == replay_file.resolve()
        ):
            prior_entry_ids = prior_result.get("replay_entry_record_ids")
            if isinstance(prior_entry_ids, list) and all(
                record_id is None or isinstance(record_id, str)
                for record_id in prior_entry_ids
            ):
                resume_replay_entry_ids = prior_entry_ids
    guard = get_budget_guard()
    prices: TokenPrices | None = None
    if mode == "live":
        if max_requests is None:
            raise LiveBudgetExceeded("--max-requests is required in live mode")
        if max_requests < 1:
            raise LiveBudgetExceeded("--max-requests must be at least 1")
        prices = get_token_prices()
    if dry_run:
        estimate = (
            worst_case_run_microusd(
                len(records),
                prices,
                max_requests=max_requests,
            )
            if mode == "live" and prices is not None
            else 0
        )
        dry_provider_name = mode
        dry_model_id = (
            os.getenv("DISPATCH_LLM_MODEL", "unspecified")
            if mode == "live"
            else "fake"
            if mode == "fake"
            else "replay-file"
        )
        dry_endpoint_host = ""
        dry_endpoint = os.getenv("DISPATCH_LLM_ENDPOINT", "")
        if dry_endpoint:
            parsed_endpoint = urlparse(dry_endpoint)
            dry_endpoint_host = parsed_endpoint.hostname or ""
            if parsed_endpoint.port is not None:
                dry_endpoint_host += f":{parsed_endpoint.port}"
        return {
            "status": "dry_run",
            "mode": mode,
            "provider_name": dry_provider_name,
            "model_id": dry_model_id,
            "endpoint_host": dry_endpoint_host,
            "date": datetime.now(UTC).date().isoformat(),
            "planned_record_count": len(records),
            "record_ids": [str(record["id"]) for record in records],
            "estimated_worst_case_cost_microusd": estimate,
            "budget_microusd": guard.cap_microusd,
            "provider_calls": 0,
            "request_count": 0,
            "retry_count": 0,
            "max_requests": max_requests,
            "min_interval_seconds": min_interval_seconds,
        }
    if mode == "live":
        if max_requests is None:
            raise LiveBudgetExceeded("--max-requests is required in live mode")
        if max_requests < 1:
            raise LiveBudgetExceeded("--max-requests must be at least 1")
        if guard.cap_microusd <= 0:
            raise LiveBudgetExceeded(
                "Live eval calls are disabled: set DISPATCH_EVAL_BUDGET_MICROUSD "
                "or DISPATCH_EVAL_BUDGET_USD explicitly"
            )
        if prices is None:
            raise LiveBudgetExceeded("Live eval token prices are missing")
        delegate: LLMProvider = OpenAICompatibleProvider.from_environment(
            min_interval_seconds=min_interval_seconds,
            input_microusd_per_million_tokens=prices.input_microusd_per_million,
            output_microusd_per_million_tokens=prices.output_microusd_per_million,
        )
        if isinstance(delegate, OpenAICompatibleProvider):
            delegate.max_requests = max_requests
        provider = RecordingProvider(
            delegate,
            replay_file=record_replay_file,
            budget=guard,
            live=True,
            prices=prices,
            max_requests=max_requests,
            min_interval_seconds=min_interval_seconds,
        )
    elif mode == "replay":
        if replay_file is None:
            raise ValueError("Replay mode requires --replay-file")
        provider = RecordingProvider(
            ReplayFileProvider(
                replay_file,
                allow_sequence_fallback=allow_sequence_fallback,
                entry_record_ids=resume_replay_entry_ids,
                completed_record_ids=completed_ids,
            ),
            replay_file=None,
            budget=guard,
            live=False,
        )
    else:
        provider = RecordingProvider(
            FakeProvider(),
            replay_file=record_replay_file,
            budget=guard,
            live=False,
            max_requests=max_requests,
            min_interval_seconds=min_interval_seconds,
        )

    capture_record_ids: list[str] = []
    if record_replay_file is not None and mode != "replay":
        capture_record_ids = _prepare_replay_capture(
            record_replay_file,
            resuming=resume_file is not None,
            completed_ids=completed_ids,
            prior_result=prior_result,
        )

    intent_correct = 0
    action_correct = 0
    keyword_action_correct = 0
    escalation_tp = escalation_fp = escalation_fn = 0
    classify_before_valid = classify_after_valid = 0
    agent_schema_valid = agent_schema_calls = 0
    grounded_drafts = draft_count = 0
    record_latencies: list[int] = []
    wrong_action_count = 0
    processed_record_ids: list[str] = []
    run_status = "completed"
    stop_reason: str | None = None

    for record in records:
        provider.set_record(str(record["id"]))
        engine = make_engine("sqlite://")
        Base.metadata.create_all(engine)
        session_factory = make_session_factory(engine)
        with session_factory() as session:
            seed_world(session)
            try:
                processing = process_email(
                    session,
                    InboundEmail(
                        message_id=f"eval-{record['id']}",
                        sender_email=str(record["sender_email"]),
                        subject="Customer support request",
                        body=str(record["email"]),
                        content_type="text/plain",
                        attachments=[],
                    ),
                    provider,
                )
            except ReplayHashMiss:
                raise
            except RateLimitedProviderError as error:
                run_status = "rate_limited" if error.daily_limit else "budget_stopped"
                stop_reason = str(error)
                break
            except LiveBudgetExceeded as error:
                run_status = "budget_stopped"
                stop_reason = str(error)
                break
            except HttpProviderError as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            except UnsupportedProviderFeature as error:
                run_status = "unsupported_provider_feature"
                stop_reason = str(error)
                break
            except ProviderRequestTooLarge as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            except (ProviderSecretExposure, ProviderUsageMissing) as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            if processing.trace_id is None:
                raise RuntimeError(
                    f"Eval record did not create a trace: {record['id']}"
                )
            try:
                agent_result = run_agent_loop(
                    session,
                    processing.record,
                    processing.trace_id,
                    provider,
                    policy_as_of=WORLD_END,
                )
            except ReplayHashMiss:
                raise
            except RateLimitedProviderError as error:
                run_status = "rate_limited" if error.daily_limit else "budget_stopped"
                stop_reason = str(error)
                break
            except LiveBudgetExceeded as error:
                run_status = "budget_stopped"
                stop_reason = str(error)
                break
            except HttpProviderError as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            except UnsupportedProviderFeature as error:
                run_status = "unsupported_provider_feature"
                stop_reason = str(error)
                break
            except ProviderRequestTooLarge as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            except (ProviderSecretExposure, ProviderUsageMissing) as error:
                run_status = "provider_error"
                stop_reason = str(error)
                break
            trace = session.get(AgentTrace, processing.trace_id)
            if trace is not None:
                record_latencies.append(trace.duration_ms)

            predicted_intent = processing.record.intent
            intent_correct += predicted_intent == record["intent"]

            proposal = _select_trace_proposal(session, processing.trace_id)
            trace_events = session.scalars(
                select(AgentTraceEvent)
                .where(AgentTraceEvent.trace_id == processing.trace_id)
                .order_by(AgentTraceEvent.sequence)
            ).all()
            predicted_action = _predicted_action(
                agent_result,
                agent_result.eligibility_checks,
                proposal,
                trace_events,
            )
            action_correct += predicted_action == record["expected_action"]
            wrong_action_count += predicted_action != record["expected_action"]
            keyword_action_correct += (
                baseline_action(str(record["email"])) == record["expected_action"]
            )

            expected_escalation = record["intent"] == "high_risk"
            predicted_escalation = agent_result.status == "human_review" or (
                proposal is not None and proposal.action_type == "human_review"
            )
            escalation_tp += expected_escalation and predicted_escalation
            escalation_fp += not expected_escalation and predicted_escalation
            escalation_fn += expected_escalation and not predicted_escalation

            draft_events = session.scalars(
                select(AgentTraceEvent).where(
                    AgentTraceEvent.trace_id == processing.trace_id,
                    AgentTraceEvent.tool_name == "draft_reply",
                )
            ).all()
            draft_count += sum(
                event.event_type == "tool_call" for event in draft_events
            )
            grounded_drafts += sum(
                event.event_type == "tool_result" for event in draft_events
            )
            processed_record_ids.append(str(record["id"]))

    classification_entries_by_record: dict[str, list[dict[str, Any]]] = {}
    for entry in provider.entries:
        if entry["task"] in {"classify", "repair"}:
            record_id = str(entry.get("record_id", ""))
            classification_entries_by_record.setdefault(record_id, []).append(entry)
            if entry["task"] == "classify":
                try:
                    Classification.parse_response(str(entry["response"]))
                    classify_before_valid += 1
                except (ValueError, ValidationError):
                    pass
        elif entry["task"] == "agent":
            agent_schema_calls += 1
            try:
                from app.agent import AgentToolCall

                AgentToolCall.parse_response(str(entry["response"]))
                agent_schema_valid += 1
            except (ValueError, ValidationError):
                pass

    total = len(processed_record_ids)
    for record_id in processed_record_ids:
        record_entries = classification_entries_by_record.get(record_id, [])
        repair_entries = [
            entry for entry in record_entries if entry["task"] == "repair"
        ]
        classify_entries = [
            entry for entry in record_entries if entry["task"] == "classify"
        ]
        final_entry = (
            (repair_entries or classify_entries)[-1:]
            if (repair_entries or classify_entries)
            else []
        )
        if final_entry:
            try:
                Classification.parse_response(str(final_entry[0]["response"]))
                classify_after_valid += 1
            except (ValueError, ValidationError):
                pass

    total_tokens = sum(
        int(entry["input_tokens"]) + int(entry["output_tokens"])
        for entry in provider.entries
    )
    total_cost = sum(int(entry["cost_microusd"]) for entry in provider.entries)
    total_classify_calls = sum(
        1 for entry in provider.entries if entry["task"] == "classify"
    )
    classify_before_rate = (
        classify_before_valid / total_classify_calls if total_classify_calls else 0.0
    )
    classify_after_rate = classify_after_valid / total if total else 0.0
    agent_schema_rate = (
        agent_schema_valid / agent_schema_calls if agent_schema_calls else 0.0
    )
    sequence_fallback_count = 0
    sequence_fallback_available = False
    taskless_replay_entry_count = 0
    sequence_fallback_tasks: list[str] = []
    if isinstance(provider.delegate, ReplayFileProvider):
        sequence_fallback_count = provider.delegate.sequence_fallback_count
        taskless_replay_entry_count = provider.delegate.taskless_entry_count
        sequence_fallback_tasks = sorted(provider.delegate.task_entries)
        sequence_fallback_available = (
            provider.delegate.taskless_entry_count == 0
            and bool(provider.delegate.task_entries)
        )
    provider_name = "fake"
    model_id = "fake"
    endpoint_host = "local"
    if isinstance(provider.delegate, OpenAICompatibleProvider):
        provider_name = provider.delegate.provider_name
        model_id = provider.delegate.model
        endpoint_host = provider.delegate.endpoint_host
    elif mode == "replay":
        provider_name = "replay"
        model_id = "replay-file"
        endpoint_host = "local"
    provider_note = (
        "Fake-provider plumbing results, not model performance."
        if mode == "fake"
        else "Fake-provider plumbing results, not model performance; replayed offline."
        if mode == "replay"
        and isinstance(provider.delegate, ReplayFileProvider)
        and "fake" in provider.delegate.source_providers
        else "Offline replay of recorded provider responses."
        if mode == "replay"
        else "Live provider result."
    )

    return {
        "dataset": str(_split_path(split, root)),
        "mode": mode,
        "provider_name": provider_name,
        "model_id": model_id,
        "endpoint_host": endpoint_host,
        "date": datetime.now(UTC).date().isoformat(),
        "price_input_microusd_per_million_tokens": (
            prices.input_microusd_per_million if prices is not None else None
        ),
        "price_output_microusd_per_million_tokens": (
            prices.output_microusd_per_million if prices is not None else None
        ),
        "max_requests": max_requests,
        "min_interval_seconds": min_interval_seconds,
        "provider": (
            "fake-provider plumbing"
            if mode == "fake"
            else "replay"
            if mode == "replay"
            else "live"
        ),
        "provider_note": provider_note,
        "status": run_status,
        "stop_reason": stop_reason,
        "seed": seed,
        "limit": limit,
        "record_ids": selected_record_ids,
        "processed_record_ids": processed_record_ids,
        "record_replay_file": (
            str(record_replay_file) if record_replay_file is not None else None
        ),
        "replay_source_file": (
            str(replay_file) if mode == "replay" and replay_file is not None else None
        ),
        "replay_entry_record_ids": (
            capture_record_ids
            + [
                str(entry["record_id"])
                for entry in provider.entries
                if isinstance(entry.get("record_id"), str)
            ]
            if record_replay_file is not None and mode != "replay"
            else (
                list(provider.delegate.entry_record_ids)
                if isinstance(provider.delegate, ReplayFileProvider)
                else []
            )
        ),
        "provider_calls": len(provider.entries),
        "request_count": provider.request_count,
        "retry_count": provider.retry_count,
        "resume": {
            "completed_record_ids": sorted(completed_ids | set(processed_record_ids)),
            "skipped_record_count": len(completed_ids),
        },
        "budget_microusd": guard.cap_microusd,
        "actual_spend_microusd": provider.actual_spend,
        "estimated_retry_spend_microusd": provider.estimated_retry_spend,
        "remaining_budget_microusd": (
            max(
                0,
                guard.cap_microusd
                - provider.actual_spend
                - provider.estimated_retry_spend,
            )
            if mode == "live"
            else None
        ),
        "replay_determinism": {
            "allow_sequence_fallback": allow_sequence_fallback,
            "sequence_fallback_count": sequence_fallback_count,
            "sequence_fallback_available": sequence_fallback_available,
            "sequence_fallback_tasks": sequence_fallback_tasks,
            "taskless_entry_count": taskless_replay_entry_count,
        },
        "total": total,
        "intent_accuracy": round(intent_correct / total, 4) if total else 0.0,
        "correct_action_rate": round(action_correct / total, 4) if total else 0.0,
        "wrong_action_count": wrong_action_count,
        "keyword_baseline": {
            "correct_action_count": keyword_action_correct,
            "correct_action_rate": (
                round(keyword_action_correct / total, 4) if total else 0.0
            ),
        },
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
        "schema_valid_rate": {
            "classification_before_repair": round(classify_before_rate, 4),
            "classification_after_repair": round(classify_after_rate, 4),
            "agent_tool_call": round(agent_schema_rate, 4),
        },
        "schema_valid_counts": {
            "classification_before_repair": {
                "valid": classify_before_valid,
                "total": total_classify_calls,
            },
            "classification_after_repair": {
                "valid": classify_after_valid,
                "total": total,
            },
            "agent_tool_call": {
                "valid": agent_schema_valid,
                "total": agent_schema_calls,
            },
        },
        "grounded_draft": {
            "accepted": grounded_drafts,
            "draft_count": draft_count,
            "rate": round(grounded_drafts / draft_count, 4) if draft_count else None,
        },
        "tokens": {
            "total": total_tokens,
            "input_output_total": total_tokens,
        },
        "cost_microusd": total_cost if mode == "live" else None,
        "cost_note": (
            "Calculated from configured token prices."
            if mode == "live"
            else "Not measured for fake-provider or offline replay runs."
        ),
        "latency_ms": {
            "p50": round(_percentile(record_latencies, 0.50), 2),
            "p95": round(_percentile(record_latencies, 0.95), 2),
        },
        "model_latency_ms": {
            "p50": round(_percentile(provider.model_latency_ms, 0.50), 2),
            "p95": round(_percentile(provider.model_latency_ms, 0.95), 2),
        },
        "counts": {
            "intent_correct": intent_correct,
            "action_correct": action_correct,
            "escalation_tp": escalation_tp,
            "escalation_fp": escalation_fp,
            "escalation_fn": escalation_fn,
        },
    }
