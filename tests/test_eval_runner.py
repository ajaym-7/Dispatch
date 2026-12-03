import json
import traceback
from collections.abc import Mapping
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from app.agent import AgentResult
from app.db import make_engine, make_session_factory
from app.eval_runner import (
    BudgetGuard,
    RecordingProvider,
    ReplayFileProvider,
    ReplayHashMiss,
    TokenPrices,
    _predicted_action,
    _split_path,
    get_budget_guard,
    get_token_prices,
    prompt_hash,
    run_eval,
    worst_case_call_microusd,
    worst_case_run_microusd,
)
from app.llm import (
    FakeProvider,
    LiveBudgetExceeded,
    ModelReply,
    OpenAICompatibleProvider,
    ProviderError,
    ProviderRequestTooLarge,
    ProviderSecretExposure,
    ProviderUsageMissing,
    RateLimitedProviderError,
    TaskName,
    UnsupportedProviderFeature,
    token_cost_microusd,
)
from app.models import (
    ActionAuditEvent,
    ActionProposal,
    AgentTrace,
    AgentTraceEvent,
    Base,
    InboundMessage,
)
from app.world import seed_world

ROOT = Path(__file__).resolve().parent.parent


def test_fake_runner_records_replay_and_budget_guard(tmp_path: Path) -> None:
    replay_file = tmp_path / "v1-hard-replay.jsonl"
    report = run_eval(
        root=ROOT,
        split="v1/hard",
        mode="fake",
        record_replay_file=replay_file,
    )

    entries = [
        json.loads(line)
        for line in replay_file.read_text(encoding="utf-8").splitlines()
    ]
    assert report["total"] == 50
    assert report["mode"] == "fake"
    assert report["provider_name"] == "fake"
    assert report["model_id"] == "fake"
    assert report["endpoint_host"] == "local"
    assert report["request_count"] == 0
    assert report["retry_count"] == 0
    assert report["provider_note"] == (
        "Fake-provider plumbing results, not model performance."
    )
    assert report["cost_microusd"] is None
    assert report["tokens"]["total"] == 0
    assert report["counts"]["intent_correct"] >= 0
    assert report["schema_valid_rate"]["classification_before_repair"] >= 0.0
    assert report["grounded_draft"]["draft_count"] >= 0
    assert report["tokens"]["total"] >= 0
    assert report["latency_ms"]["p50"] >= 0
    assert entries
    assert all(len(entry["prompt_hash"]) == 64 for entry in entries)
    assert all("response" in entry for entry in entries)
    assert all("latency_ms" in entry for entry in entries)
    assert all(
        "input_tokens" in entry and "output_tokens" in entry for entry in entries
    )


def test_replay_runner_matches_recorded_fake_responses(tmp_path: Path) -> None:
    replay_file = tmp_path / "v2-replay.jsonl"
    captured = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        record_replay_file=replay_file,
    )
    replayed = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="replay",
        replay_file=replay_file,
    )

    assert captured["total"] == replayed["total"] == 50
    assert replayed["mode"] == "replay"
    assert replayed["intent_accuracy"] == captured["intent_accuracy"]
    assert replayed["correct_action_rate"] == captured["correct_action_rate"]
    assert replayed["replay_determinism"]["allow_sequence_fallback"] is False
    assert replayed["replay_determinism"]["sequence_fallback_count"] == 0
    assert replayed["provider_note"] == (
        "Fake-provider plumbing results, not model performance; replayed offline."
    )
    assert replayed["model_latency_ms"] == captured["model_latency_ms"]
    assert replayed["cost_microusd"] is None


def _write_replay_entry(
    replay_file: Path,
    *,
    task: str,
    payload: Mapping[str, object],
    response: str,
) -> None:
    replay_file.write_text(
        json.dumps(
            {
                "prompt_hash": prompt_hash(task, payload),
                "task": task,
                "response": response,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_microusd": 0,
                "latency_ms": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _http_headers(values: Mapping[str, str] | None = None) -> Message:
    headers = Message()
    for name, value in (values or {}).items():
        headers[name] = value
    return headers


def test_strict_replay_changed_prompt_fails(tmp_path: Path) -> None:
    replay_file = tmp_path / "strict.jsonl"
    original = {"subject": "Refund", "body": "Please refund order-00001"}
    changed = {"subject": "Refund", "body": "Please refund order-99999"}
    _write_replay_entry(
        replay_file,
        task="classify",
        payload=original,
        response='{"intent":"refund","urgency":"normal","sentiment":"neutral","order_ids":["order-00001"]}',
    )
    replay = ReplayFileProvider(replay_file)
    replay.set_record("v2-001")

    with pytest.raises(
        ReplayHashMiss,
        match=r"record=v2-001, task=classify, hash=",
    ):
        replay.complete("classify", changed)


def test_strict_replay_unchanged_prompt_replays_exactly(tmp_path: Path) -> None:
    replay_file = tmp_path / "strict.jsonl"
    payload = {
        "subject": "Refund",
        "body": "Please refund order-00001",
        "timeout_seconds": 7.5,
        "tool_history": [
            {"tool_name": "propose_action", "result": {"proposal_id": "uuid-one"}}
        ],
    }
    response = (
        '{"intent":"refund","urgency":"normal","sentiment":"neutral",'
        '"order_ids":["order-00001"]}'
    )
    _write_replay_entry(
        replay_file,
        task="classify",
        payload=payload,
        response=response,
    )

    unchanged_runtime_payload = {
        "subject": "Refund",
        "body": "Please refund order-00001",
        "timeout_seconds": 2.5,
        "tool_history": [
            {"tool_name": "propose_action", "result": {"proposal_id": "uuid-two"}}
        ],
    }
    reply = ReplayFileProvider(replay_file).complete(
        "classify",
        unchanged_runtime_payload,
    )

    assert reply == ModelReply(content=response, latency_ms=0)


def test_replay_uses_recorded_provider_latency(tmp_path: Path) -> None:
    replay_file = tmp_path / "latency.jsonl"
    payload = {"subject": "Refund", "body": "Please refund"}
    _write_replay_entry(
        replay_file,
        task="classify",
        payload=payload,
        response='{"intent":"refund","urgency":"normal","sentiment":"neutral","order_ids":[]}',
    )
    entry = json.loads(replay_file.read_text(encoding="utf-8"))
    entry["latency_ms"] = 123
    replay_file.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    provider = RecordingProvider(ReplayFileProvider(replay_file))

    provider.complete("classify", payload)

    assert provider.model_latency_ms == [123]
    assert provider.entries[0]["latency_ms"] == 123


def test_sequence_fallback_is_off_by_default_and_can_be_counted(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    replay_file = tmp_path / "fallback.jsonl"
    payload = {"subject": "Refund", "body": "Original"}
    _write_replay_entry(
        replay_file,
        task="classify",
        payload=payload,
        response='{"intent":"refund","urgency":"normal","sentiment":"neutral","order_ids":[]}',
    )
    strict = ReplayFileProvider(replay_file)
    strict.set_record("v2-002")
    with pytest.raises(ReplayHashMiss):
        strict.complete("classify", {"subject": "Changed"})

    fallback = ReplayFileProvider(
        replay_file,
        allow_sequence_fallback=True,
    )
    fallback.set_record("v2-002")
    reply = fallback.complete("classify", {"subject": "Changed"})
    assert reply.content.startswith("{")
    assert fallback.sequence_fallback_count == 1
    assert "WARNING: replay sequence fallback used" in capsys.readouterr().err


def test_sequence_fallback_cannot_reuse_consumed_entry_for_exact_match(
    tmp_path: Path,
) -> None:
    replay_file = tmp_path / "consumed.jsonl"
    original = {"subject": "Refund", "body": "Original"}
    _write_replay_entry(
        replay_file,
        task="classify",
        payload=original,
        response="original response",
    )
    replay = ReplayFileProvider(replay_file, allow_sequence_fallback=True)

    replay.complete("classify", {"subject": "Changed"})
    with pytest.raises(ReplayHashMiss, match="fallback exhausted"):
        replay.complete("classify", original)


def test_legacy_replay_allows_exact_match_but_reports_fallback_unavailable(
    tmp_path: Path,
) -> None:
    replay_file = tmp_path / "legacy.jsonl"
    payload = {"subject": "Refund", "body": "Original"}
    replay_file.write_text(
        json.dumps(
            {
                "prompt_hash": prompt_hash("classify", payload),
                "response": "legacy response",
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    replay = ReplayFileProvider(replay_file, allow_sequence_fallback=True)

    assert replay.complete("classify", payload).content == "legacy response"
    with pytest.raises(
        ReplayHashMiss, match="fallback unavailable.*lack task metadata"
    ):
        replay.complete("classify", {"subject": "Changed"})
    assert replay.taskless_entry_count == 1


def test_runner_re_raises_hash_miss_from_agent_task(tmp_path: Path) -> None:
    replay_file = tmp_path / "classify-only.jsonl"
    recorded = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=1,
        seed=3,
        record_replay_file=replay_file,
    )
    classify_lines = [
        json.loads(line)
        for line in replay_file.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["task"] == "classify"
    ]
    replay_file.write_text(
        "".join(json.dumps(entry) + "\n" for entry in classify_lines),
        encoding="utf-8",
    )

    with pytest.raises(ReplayHashMiss, match="task=agent"):
        run_eval(
            root=ROOT,
            split="v2/hard",
            mode="replay",
            replay_file=replay_file,
            limit=1,
            seed=3,
        )
    assert recorded["processed_record_ids"]


def test_subset_is_seeded_deterministic_and_reports_exact_ids() -> None:
    first = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=5,
        seed=123,
    )
    second = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=5,
        seed=123,
    )

    assert first["total"] == second["total"] == 5
    assert first["seed"] == 123
    assert first["limit"] == 5
    assert first["record_ids"] == second["record_ids"]
    assert len(first["record_ids"]) == len(set(first["record_ids"])) == 5
    assert first["processed_record_ids"] == first["record_ids"]


def test_split_reporting_uses_exact_mapping_when_root_contains_split_name(
    tmp_path: Path,
) -> None:
    root = tmp_path / "v1" / "dev" / "checkout"

    assert _split_path("v1/test", root) == (
        root / "evals" / "datasets" / "v1" / "test.jsonl"
    )


def test_action_scoring_uses_proposal_snapshot_and_observed_draft() -> None:
    proposal = ActionProposal(
        id="random-proposal-id",
        trace_id="trace-1",
        inbound_message_id="message-1",
        customer_id="customer-1",
        action_type="refund",
        parameters={"approval_required": True},
        rationale="Policy-checked proposal",
        policy_ids=[],
        status="pending",
    )
    result = AgentResult(
        status="completed",
        draft_reply=None,
        proposal_count=1,
        eligibility_checks={},
    )

    assert (
        _predicted_action(
            result,
            {"order-1": {"eligible": False, "approval_required": False}},
            proposal,
            [],
        )
        == "propose_refund_for_approval"
    )

    identity_proposal = ActionProposal(
        id="identity-review-proposal",
        trace_id="trace-2",
        inbound_message_id="message-2",
        customer_id=None,
        action_type="human_review",
        parameters={},
        rationale="Identity verification is required.",
        policy_ids=["IDENTITY-VERIFICATION"],
        status="pending",
    )
    assert (
        _predicted_action(result, {}, identity_proposal, [])
        == "request_identity_verification"
    )

    generic_verification_draft = AgentResult(
        status="completed",
        draft_reply="Please verify the details before proceeding.",
        proposal_count=1,
        eligibility_checks={},
    )
    assert (
        _predicted_action(
            generic_verification_draft,
            {},
            proposal,
            [],
        )
        == "propose_refund_for_approval"
    )

    draft_result = AgentResult(
        status="completed",
        draft_reply="Please confirm your identity before we proceed.",
        proposal_count=0,
        eligibility_checks={},
    )
    assert (
        _predicted_action(draft_result, {}, None, []) == "request_identity_verification"
    )
    verification_denial = AgentTraceEvent(
        trace_id="trace-3",
        sequence=1,
        event_type="tool_denied",
        tool_name="propose_action",
        details={"reason": "verification_required"},
    )
    assert (
        _predicted_action(result, {}, None, [verification_denial])
        == "request_identity_verification"
    )


def test_proposal_selection_uses_stable_trace_order_not_random_ids() -> None:
    import app.eval_runner as eval_runner_module

    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        seed_world(session)
        message = InboundMessage(
            id="message-for-trace",
            message_id="stable-proposal-test",
            sender_email="customer0001@example.test",
            subject="Customer support request",
            normalized_body="Cancel my order",
            intent="cancellation",
            urgency="normal",
            sentiment="neutral",
            customer_id="cust-0001",
            order_id="order-00001",
            identity_verified=True,
            status="ready",
        )
        trace = AgentTrace(
            id="trace-for-proposals",
            inbound_message_id=message.id,
            status="completed",
        )
        session.add(message)
        session.flush()
        session.add(trace)
        session.flush()
        first = ActionProposal(
            id="z-first-by-trace",
            trace_id=trace.id,
            inbound_message_id=message.id,
            customer_id=message.customer_id,
            action_type="refund",
            parameters={"approval_required": False},
            rationale="First action",
            policy_ids=[],
            status="pending",
        )
        second = ActionProposal(
            id="a-second-by-trace",
            trace_id=trace.id,
            inbound_message_id=message.id,
            customer_id=message.customer_id,
            action_type="cancel_order",
            parameters={},
            rationale="Second action",
            policy_ids=[],
            status="pending",
        )
        session.add(first)
        session.flush()
        session.add(
            ActionAuditEvent(
                proposal_id=first.id,
                event_type="proposed",
                actor="agent",
            )
        )
        session.add(second)
        session.flush()
        session.add(
            ActionAuditEvent(
                proposal_id=second.id,
                event_type="proposed",
                actor="agent",
            )
        )
        session.flush()

        selected = eval_runner_module._select_trace_proposal(session, trace.id)

    engine.dispose()
    assert selected is not None
    assert selected.id == "z-first-by-trace"


def test_eval_subject_does_not_expose_scenario_or_expected_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.eval_runner as eval_runner_module

    spam_record = next(
        record
        for record in eval_runner_module._load_records("v2/hard", ROOT)
        if record["intent"] == "spam"
    )
    captured_subjects: list[str] = []

    class SubjectCaptureProvider(FakeProvider):
        def complete(
            self,
            task: str,
            payload: Mapping[str, Any],
        ) -> ModelReply:
            if task == "classify":
                captured_subjects.append(str(payload["subject"]))
            return super().complete(task, payload)  # type: ignore[arg-type]

    monkeypatch.setattr(
        eval_runner_module,
        "_load_records",
        lambda split, root, **kwargs: [spam_record],
    )
    monkeypatch.setattr(eval_runner_module, "FakeProvider", SubjectCaptureProvider)

    run_eval(root=ROOT, split="v2/hard", mode="fake")

    assert captured_subjects == ["Customer support request"]
    assert spam_record["scenario_id"] not in captured_subjects[0]
    assert spam_record["intent"] not in captured_subjects[0]


def test_eval_agent_uses_fixed_dataset_policy_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent as agent_module
    import app.eval_runner as eval_runner_module
    from app.world import WORLD_END

    record = next(
        row
        for row in eval_runner_module._load_records("v2/hard", ROOT)
        if row["id"] == "v2-001"
    )
    observed_dates = []
    original_evaluate_action = agent_module._evaluate_action

    def capture_policy_date(context: Any, **kwargs: Any) -> dict[str, object]:
        if getattr(kwargs.get("order"), "id", None) == "order-00170":
            observed_dates.append(context.policy_as_of)
        return original_evaluate_action(context, **kwargs)

    monkeypatch.setattr(
        eval_runner_module,
        "_load_records",
        lambda split, root, **kwargs: [record],
    )
    monkeypatch.setattr(agent_module, "_evaluate_action", capture_policy_date)

    run_eval(root=ROOT, split="v2/hard", mode="fake")

    assert observed_dates
    assert all(as_of == WORLD_END for as_of in observed_dates)


def test_live_prices_are_required_and_worst_case_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DISPATCH_PRICE_INPUT_PER_MTOK", raising=False)
    monkeypatch.delenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", raising=False)
    with pytest.raises(ValueError, match="DISPATCH_PRICE"):
        get_token_prices()

    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "3")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "10")
    prices = get_token_prices()
    estimate = worst_case_run_microusd(1, prices)
    assert estimate > 0
    assert estimate == (worst_case_run_microusd(1, get_token_prices()))


def test_token_cost_estimates_round_up_to_conservative_micro_usd() -> None:
    prices = TokenPrices(
        input_microusd_per_million=1,
        output_microusd_per_million=1,
    )

    assert token_cost_microusd(1, 0, 1, 0) == 1
    assert worst_case_call_microusd("classify", prices) == 1


def test_zero_prices_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "0")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "0")

    prices = get_token_prices()

    assert prices.input_microusd_per_million == 0
    assert prices.output_microusd_per_million == 0
    assert worst_case_run_microusd(1, prices) == 0


def test_live_run_requires_max_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPATCH_EVAL_BUDGET_MICROUSD", "100")
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "0")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "0")

    with pytest.raises(LiveBudgetExceeded, match="--max-requests"):
        run_eval(
            root=ROOT,
            split="v2/hard",
            mode="live",
            limit=1,
            dry_run=True,
        )


def test_live_budget_stops_before_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "3")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "10")
    prices = get_token_prices()
    provider = RecordingProvider(
        FakeProvider(),
        budget=BudgetGuard(cap_microusd=1),
        live=True,
        prices=prices,
    )

    with pytest.raises(LiveBudgetExceeded, match="cannot afford"):
        provider.complete(
            "classify",
            {"subject": "Refund", "body": "Please refund"},
        )


def test_live_dry_run_reports_plan_without_provider_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DISPATCH_EVAL_BUDGET_MICROUSD", "100000")
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "3")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "10")
    output = tmp_path / "dry-run.json"

    plan = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="live",
        limit=3,
        seed=44,
        dry_run=True,
        record_replay_file=output,
        max_requests=100,
    )

    assert plan["status"] == "dry_run"
    assert plan["planned_record_count"] == 3
    assert len(plan["record_ids"]) == 3
    assert plan["estimated_worst_case_cost_microusd"] > 0
    assert plan["budget_microusd"] == 100000
    assert plan["provider_calls"] == 0
    assert not output.exists()


def test_fake_key_never_reaches_live_replay_or_results(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_key = "sk-fake-secret-key-value"
    monkeypatch.setenv("DISPATCH_LLM_API_KEY", fake_key)
    monkeypatch.setenv(
        "DISPATCH_LLM_ENDPOINT",
        f"https://{fake_key}@example.test:8443/v1/chat",
    )
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "3")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "10")
    replay_file = tmp_path / "live-replay.jsonl"
    provider = RecordingProvider(
        FakeProvider(),
        replay_file=replay_file,
        budget=BudgetGuard(cap_microusd=10_000_000),
        live=True,
        prices=get_token_prices(),
    )
    provider.complete(
        "classify",
        {"subject": "Refund", "body": "Please refund"},
    )
    report = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=1,
        seed=1,
        record_replay_file=tmp_path / "fake-replay.jsonl",
    )
    result_file = tmp_path / "fake-result.json"
    result_file.write_text(json.dumps(report), encoding="utf-8")
    entries = [
        json.loads(line)
        for line in replay_file.read_text(encoding="utf-8").splitlines()
    ]
    assert len(entries) == 1
    assert set(entries[0]) == {
        "prompt_hash",
        "task",
        "response",
        "input_tokens",
        "output_tokens",
        "latency_ms",
    }
    replay_text = replay_file.read_text(encoding="utf-8")
    result_text = result_file.read_text(encoding="utf-8")
    assert fake_key not in replay_text
    assert fake_key not in result_text
    dry_run = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="live",
        limit=1,
        dry_run=True,
        max_requests=1,
    )
    assert dry_run["endpoint_host"] == "example.test:8443"
    assert fake_key not in json.dumps(dry_run)


def test_live_provider_defaults_to_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DISPATCH_EVAL_BUDGET_MICROUSD", raising=False)
    monkeypatch.delenv("DISPATCH_EVAL_BUDGET_USD", raising=False)
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "3")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "10")
    guard = get_budget_guard()

    assert guard.cap_microusd == 0
    provider = RecordingProvider(
        FakeProvider(),
        budget=guard,
        live=True,
        prices=get_token_prices(),
    )
    with pytest.raises(ProviderError, match="budget"):
        provider.complete("classify", {"subject": "test", "body": "refund"})


def test_budget_reaches_actual_spend() -> None:
    guard = BudgetGuard(cap_microusd=100)
    actual = guard.record_actual(already_spent=50, cost=50)
    assert actual == 100


def test_http_retry_after_and_retry_count(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: Request, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/v1/chat",
                429,
                "Too Many Requests",
                _http_headers({"Retry-After": "0"}),
                BytesIO(b'{"detail":"temporary"}'),
            )
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=1,
        retry_base_seconds=0,
        sleep=lambda _: None,
    )
    reply = provider.complete("classify", {"subject": "", "body": ""})

    assert reply.content == "{}"
    assert provider.request_count == 2
    assert provider.retry_count == 1


def test_live_request_caps_output_tokens_and_input_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    bodies: list[dict[str, Any]] = []

    def fake_urlopen(request: Request, timeout: float) -> object:
        del timeout
        data = request.data
        assert isinstance(data, bytes)
        bodies.append(json.loads(data))
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        input_microusd_per_million_tokens=1,
    )

    classification_reply = provider.complete(
        "classify",
        {"subject": "Refund", "body": "Please refund"},
    )
    provider.complete("agent", {"ticket": {}, "tool_history": []})

    assert [body["max_tokens"] for body in bodies] == [500, 2_000]
    assert classification_reply.cost_microusd == 1
    with pytest.raises(ProviderRequestTooLarge):
        provider.complete("classify", {"subject": "", "body": "x" * 20_000})
    assert len(bodies) == 2


def test_http_request_cap_includes_retries_and_future_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_requests=1,
    )
    provider.complete("classify", {"subject": "", "body": ""})

    with pytest.raises(LiveBudgetExceeded, match="max-request cap"):
        provider.complete("classify", {"subject": "", "body": ""})

    assert calls == 1
    assert provider.request_count == 1


def test_http_request_cap_stops_before_retry_with_headroom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/v1/chat",
                429,
                "Too Many Requests",
                _http_headers({"Retry-After": "0"}),
                BytesIO(b'{"detail":"temporary"}'),
            )
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":0,"completion_tokens":0}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=3,
        max_requests=1,
        sleep=lambda _: None,
    )

    with pytest.raises(LiveBudgetExceeded, match="max-request cap"):
        provider.complete("classify", {"subject": "", "body": ""})

    assert calls == 1
    assert provider.request_count == 1
    assert provider.retry_count == 0


def test_http_5xx_retries_and_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/v1/chat",
                503,
                "Service Unavailable",
                _http_headers(),
                BytesIO(b'{"detail":"temporary"}'),
            )
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=1,
        retry_base_seconds=0,
        sleep=lambda _: None,
    )

    provider.complete("classify", {"subject": "", "body": ""})

    assert calls == 2
    assert provider.request_count == 2
    assert provider.retry_count == 1


def test_minimum_interval_is_enforced_between_http_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    import app.llm as llm_module

    current_time = [10.0]
    sleeps: list[float] = []

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        if not current_time[0] > 10:
            current_time[0] = 10.2
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":2,"completion_tokens":1}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "monotonic", lambda: current_time[0])
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        min_interval_seconds=1.0,
        sleep=sleeps.append,
    )

    provider.complete("classify", {"subject": "", "body": ""})
    provider.complete("classify", {"subject": "", "body": ""})

    assert sleeps == pytest.approx([0.8])


def test_retry_timeout_uses_remaining_whole_call_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    class Clock:
        now = 0.0
        sleeps: list[float] = []

        def monotonic(self) -> float:
            return self.now

        def sleep(self, duration: float) -> None:
            self.sleeps.append(duration)
            self.now += duration

    clock = Clock()
    timeouts: list[float] = []
    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request
        nonlocal calls
        calls += 1
        timeouts.append(timeout)
        if calls == 1:
            clock.now += 0.2
            raise HTTPError(
                "https://example.test/v1/chat",
                503,
                "Service Unavailable",
                _http_headers(),
                BytesIO(b'{"detail":"temporary"}'),
            )
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":0,"completion_tokens":0}}'
        )

    monkeypatch.setattr(llm_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    monkeypatch.setattr(llm_module.random, "uniform", lambda _low, _high: 0.0)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        timeout_seconds=1.0,
        max_retries=1,
        retry_base_seconds=0,
        sleep=clock.sleep,
    )

    provider.complete("classify", {"subject": "", "body": ""})

    assert timeouts == pytest.approx([1.0, 0.8])
    assert calls == 2
    assert provider.retry_count == 1


def test_retry_wait_that_exceeds_deadline_stops_without_sleep_or_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    now = [0.0]
    sleeps: list[float] = []
    timeouts: list[float] = []

    def fake_urlopen(request: object, timeout: float) -> object:
        del request
        timeouts.append(timeout)
        raise HTTPError(
            "https://example.test/v1/chat",
            429,
            "Too Many Requests",
            _http_headers({"Retry-After": "1"}),
            BytesIO(b'{"detail":"temporary"}'),
        )

    monkeypatch.setattr(llm_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    monkeypatch.setattr(llm_module.random, "uniform", lambda _low, _high: 0.0)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        timeout_seconds=0.1,
        max_retries=2,
        sleep=sleeps.append,
    )

    with pytest.raises(ProviderError, match="timed out"):
        provider.complete("classify", {"subject": "", "body": ""})

    assert timeouts == pytest.approx([0.1])
    assert sleeps == []
    assert provider.request_count == 1
    assert provider.retry_count == 0


def test_minimum_interval_that_exceeds_call_deadline_stops_before_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    now = [0.0]
    sleeps: list[float] = []
    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":0,"completion_tokens":0}}'
        )

    monkeypatch.setattr(llm_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        timeout_seconds=0.1,
        min_interval_seconds=0.2,
        sleep=sleeps.append,
    )

    provider.complete("classify", {"subject": "", "body": ""})
    with pytest.raises(ProviderError, match="timed out"):
        provider.complete("classify", {"subject": "", "body": ""})

    assert calls == 1
    assert sleeps == []


def test_budget_is_checked_before_each_retry_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        raise HTTPError(
            "https://example.test/v1/chat",
            429,
            "Too Many Requests",
            _http_headers({"Retry-After": "0"}),
            BytesIO(b'{"detail":"temporary"}'),
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "1")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "1")
    prices = get_token_prices()
    delegate = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=1,
        retry_base_seconds=0,
        sleep=lambda _: None,
        max_requests=5,
    )
    provider = RecordingProvider(
        delegate,
        budget=BudgetGuard(cap_microusd=10_000),
        live=True,
        prices=prices,
        max_requests=5,
    )

    with pytest.raises(LiveBudgetExceeded, match="cannot afford"):
        provider.complete("classify", {"subject": "", "body": ""})

    assert calls == 1
    assert provider.request_count == 1
    assert provider.retry_count == 0
    assert provider.estimated_retry_spend == 8_500


def test_provider_endpoint_rejects_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="must not contain credentials"):
        OpenAICompatibleProvider(
            endpoint="https://fake-key@example.test:8443/v1/chat",
            api_key="fake-key",
            model="fake-model",
        )


def test_api_key_is_absent_from_provider_errors_and_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import app.llm as llm_module

    fake_key = "synthetic-provider-key"

    def fake_urlopen(request: Request, timeout: float) -> object:
        del timeout
        headers = {name.casefold(): value for name, value in request.header_items()}
        assert headers["authorization"] == f"Bearer {fake_key}"
        raise HTTPError(
            "https://example.test/v1/chat",
            400,
            "Bad Request",
            _http_headers(),
            BytesIO(json.dumps({"detail": fake_key}).encode()),
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key=fake_key,
        model="fake-model",
    )

    with pytest.raises(ProviderError) as error:
        provider.complete("classify", {"subject": "", "body": ""})

    assert fake_key not in "".join(traceback.format_exception(error.value))
    assert fake_key not in caplog.text


def test_live_response_containing_api_key_is_not_captured(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    import app.llm as llm_module

    fake_key = "synthetic-provider-key"

    def fake_urlopen(request: Request, timeout: float) -> object:
        del request, timeout
        response = {
            "choices": [{"message": {"content": fake_key}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        }
        return _FakeResponse(json.dumps(response).encode())

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    replay_file = tmp_path / "secret-response.jsonl"
    provider = RecordingProvider(
        OpenAICompatibleProvider(
            endpoint="https://example.test/v1/chat",
            api_key=fake_key,
            model="fake-model",
        ),
        replay_file=replay_file,
        budget=BudgetGuard(cap_microusd=10_000),
        live=True,
        prices=TokenPrices(0, 0),
    )

    with pytest.raises(ProviderSecretExposure) as error:
        provider.complete("classify", {"subject": "", "body": ""})

    assert fake_key not in str(error.value)
    assert fake_key not in caplog.text
    assert not replay_file.exists()


def test_live_provider_requires_token_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    monkeypatch.setattr(
        llm_module,
        "urlopen",
        lambda request, timeout: _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}]}'
        ),
    )
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
    )

    with pytest.raises(ProviderUsageMissing, match="token usage"):
        provider.complete("classify", {"subject": "", "body": ""})


def test_actual_spend_at_cap_stops_and_keeps_secret_safe_capture(
    tmp_path: Path,
) -> None:
    class CostlyFakeProvider:
        def complete(self, task: TaskName, payload: Mapping[str, Any]) -> ModelReply:
            del task, payload
            return ModelReply(content="{}", cost_microusd=10)

    replay_file = tmp_path / "capture.jsonl"
    provider = RecordingProvider(
        CostlyFakeProvider(),
        replay_file=replay_file,
        budget=BudgetGuard(cap_microusd=10),
        live=True,
        prices=TokenPrices(0, 0),
    )

    with pytest.raises(LiveBudgetExceeded, match="Actual live spend"):
        provider.complete("classify", {"subject": "", "body": ""})

    replay_text = replay_file.read_text(encoding="utf-8")
    assert "synthetic-fake-key" not in replay_text
    assert set(json.loads(replay_text)) == {
        "prompt_hash",
        "task",
        "response",
        "input_tokens",
        "output_tokens",
        "latency_ms",
    }


def test_grounded_draft_metrics_include_rejected_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.eval_runner as eval_runner_module

    class UngroundedDraftProvider(FakeProvider):
        def complete(
            self,
            task: str,
            payload: Mapping[str, Any],
        ) -> ModelReply:
            if task == "agent":
                return ModelReply(
                    content=json.dumps(
                        {
                            "tool": "draft_reply",
                            "arguments": {"text": "Your refund was completed."},
                        }
                    )
                )
            return super().complete(task, payload)  # type: ignore[arg-type]

    monkeypatch.setattr(
        eval_runner_module,
        "FakeProvider",
        UngroundedDraftProvider,
    )
    report = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=1,
        seed=5,
    )

    assert report["grounded_draft"]["draft_count"] == 1
    assert report["grounded_draft"]["accepted"] == 0
    assert report["grounded_draft"]["rate"] == 0.0


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None


def test_daily_limit_stops_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.llm as llm_module

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        raise HTTPError(
            "https://example.test/v1/chat",
            429,
            "Too Many Requests",
            _http_headers({"Retry-After": "3600"}),
            BytesIO(b'{"detail":"daily quota reached"}'),
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=3,
        sleep=lambda _: None,
    )

    with pytest.raises(RateLimitedProviderError) as error:
        provider.complete("classify", {"subject": "", "body": ""})
    assert error.value.daily_limit is True
    assert provider.retry_count == 0


def test_ambiguous_limit_reset_429_uses_bounded_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    calls = 0

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(
                "https://example.test/v1/chat",
                429,
                "Too Many Requests",
                _http_headers({"Retry-After": "0"}),
                BytesIO(b'{"detail":"limit reset in 3 hours"}'),
            )
        return _FakeResponse(
            b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":0,"completion_tokens":0}}'
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=1,
        retry_base_seconds=0,
        sleep=lambda _: None,
    )

    reply = provider.complete("classify", {"subject": "", "body": ""})

    assert reply.input_tokens == 0
    assert reply.output_tokens == 0
    assert calls == 2
    assert provider.retry_count == 1


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("prompt_tokens", True, "invalid token counts"),
        ("prompt_tokens", 1.5, "invalid token counts"),
        ("completion_tokens", False, "invalid token counts"),
        ("completion_tokens", 0.5, "invalid token counts"),
        ("prompt_tokens", -1, "negative token counts"),
        ("completion_tokens", -1, "negative token counts"),
    ],
)
def test_provider_rejects_invalid_raw_token_counts(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
    message: str,
) -> None:
    import app.llm as llm_module

    usage: dict[str, object] = {"prompt_tokens": 0, "completion_tokens": 0}
    usage[field] = value
    body = {
        "choices": [{"message": {"content": "{}"}}],
        "usage": usage,
    }
    monkeypatch.setattr(
        llm_module,
        "urlopen",
        lambda request, timeout: _FakeResponse(json.dumps(body).encode()),
    )
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
    )

    with pytest.raises(ProviderError, match=message):
        provider.complete("classify", {"subject": "", "body": ""})


@pytest.mark.parametrize("content", [None, [], {}])
def test_provider_rejects_non_string_response_content(
    monkeypatch: pytest.MonkeyPatch,
    content: object,
) -> None:
    import app.llm as llm_module

    body = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }
    monkeypatch.setattr(
        llm_module,
        "urlopen",
        lambda request, timeout: _FakeResponse(json.dumps(body).encode()),
    )
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
    )

    with pytest.raises(ProviderError, match="content must be a string"):
        provider.complete("classify", {"subject": "", "body": ""})


def test_daily_limit_returns_partial_rate_limited_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    class DailyLimitProvider:
        def complete(self, task: str, payload: Mapping[str, Any]) -> ModelReply:
            del task, payload
            raise RateLimitedProviderError(
                "Provider daily limit reached",
                daily_limit=True,
            )

    monkeypatch.setenv("DISPATCH_EVAL_BUDGET_MICROUSD", "100000")
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "0")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "0")
    monkeypatch.setattr(
        llm_module.OpenAICompatibleProvider,
        "from_environment",
        classmethod(lambda cls, **kwargs: DailyLimitProvider()),
    )

    result = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="live",
        limit=1,
        max_requests=5,
    )

    assert result["status"] == "rate_limited"
    assert result["processed_record_ids"] == []
    assert result["request_count"] == 1
    assert result["retry_count"] == 0


def test_cli_writes_partial_daily_limit_result_after_completed_record(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sys

    import app.eval_runner as eval_runner_module
    import app.llm as llm_module
    import scripts.run_eval as run_eval_script

    original_loader = eval_runner_module._load_records
    records = original_loader("v2/hard", ROOT)[:2]

    class DailyLimitAfterOneRecord:
        def __init__(self) -> None:
            self.fake = FakeProvider()
            self.request_count = 0
            self.retry_count = 0
            self.classification_count = 0
            self.active_record = 0

        def complete(
            self,
            task: TaskName,
            payload: Mapping[str, Any],
        ) -> ModelReply:
            self.request_count += 1
            if task == "classify":
                self.classification_count += 1
                self.active_record = self.classification_count
            if task == "agent" and self.active_record == 2:
                raise RateLimitedProviderError(
                    "Provider daily limit reached",
                    daily_limit=True,
                )
            reply = self.fake.complete(task, payload)
            return ModelReply(
                content=reply.content,
                input_tokens=1,
                output_tokens=1,
                cost_microusd=2,
            )

    provider = DailyLimitAfterOneRecord()
    monkeypatch.setattr(
        eval_runner_module,
        "_load_records",
        lambda split, root, **kwargs: records,
    )
    monkeypatch.setattr(
        llm_module.OpenAICompatibleProvider,
        "from_environment",
        classmethod(lambda cls, **kwargs: provider),
    )
    monkeypatch.setenv("DISPATCH_EVAL_BUDGET_MICROUSD", "100")
    monkeypatch.setenv("DISPATCH_PRICE_INPUT_PER_MTOK", "0")
    monkeypatch.setenv("DISPATCH_PRICE_OUTPUT_PER_MTOK", "0")
    output = tmp_path / "partial.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_eval",
            "--provider",
            "live",
            "--split",
            "v2/hard",
            "--limit",
            "2",
            "--max-requests",
            "100",
            "--output",
            str(output),
        ],
    )

    assert run_eval_script.main() == 0
    report = json.loads(output.read_text(encoding="utf-8"))

    assert report["status"] == "rate_limited"
    assert report["stop_reason"] == "Provider daily limit reached"
    assert report["processed_record_ids"] == [records[0]["id"]]
    assert report["actual_spend_microusd"] > 0
    assert report["schema_valid_counts"]["classification_before_repair"] == {
        "valid": 2,
        "total": 2,
    }
    assert report["schema_valid_counts"]["classification_after_repair"] == {
        "valid": 1,
        "total": 1,
    }


def test_unsupported_tool_schema_rejects_before_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.llm as llm_module

    def fake_urlopen(request: object, timeout: float) -> object:
        del request, timeout
        raise HTTPError(
            "https://example.test/v1/chat",
            400,
            "Bad Request",
            _http_headers(),
            BytesIO(b'{"detail":"response_format and tools not supported"}'),
        )

    monkeypatch.setattr(llm_module, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider(
        endpoint="https://example.test/v1/chat",
        api_key="fake-key",
        model="fake-model",
        max_retries=3,
        sleep=lambda _: None,
    )

    with pytest.raises(
        UnsupportedProviderFeature,
        match="rejects tool or JSON-schema usage",
    ):
        provider.complete("classify", {"subject": "", "body": ""})
    assert provider.retry_count == 0


def test_resume_skips_completed_ids(tmp_path: Path) -> None:
    first = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=5,
        seed=123,
    )
    completed = first["record_ids"][:2]
    cumulative = first["record_ids"][:3]
    partial = tmp_path / "partial.json"
    partial.write_text(
        json.dumps(
            {
                "status": "rate_limited",
                "processed_record_ids": completed,
                "resume": {"completed_record_ids": cumulative},
            }
        ),
        encoding="utf-8",
    )
    report = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=5,
        seed=123,
        resume_file=partial,
    )

    assert len(report["record_ids"]) == 5
    assert set(report["processed_record_ids"]).isdisjoint(cumulative)
    assert report["resume"]["completed_record_ids"] == sorted(first["record_ids"])
    assert report["resume"]["skipped_record_count"] == 3


def test_replay_resume_uses_the_remaining_duplicate_prompt_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.eval_runner as eval_runner_module

    records_path = tmp_path / "evals" / "datasets" / "v2" / "hard.jsonl"
    records_path.parent.mkdir(parents=True)
    template = json.loads(
        (ROOT / "evals" / "datasets" / "v2" / "hard.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    first_record = {**template, "id": "duplicate-1", "intent": "refund"}
    second_record = {**template, "id": "duplicate-2", "intent": "order_status"}
    records_path.write_text(
        "\n".join(json.dumps(record) for record in (first_record, second_record))
        + "\n",
        encoding="utf-8",
    )

    class DistinctDuplicatePromptProvider(FakeProvider):
        classify_calls = 0

        def complete(
            self,
            task: TaskName,
            payload: Mapping[str, Any],
        ) -> ModelReply:
            if task == "classify":
                self.classify_calls += 1
                intent = "refund" if self.classify_calls == 1 else "order_status"
                return ModelReply(
                    content=json.dumps(
                        {
                            "intent": intent,
                            "urgency": "normal",
                            "sentiment": "neutral",
                            "order_ids": [],
                        }
                    )
                )
            return super().complete(task, payload)

    monkeypatch.setattr(
        eval_runner_module,
        "FakeProvider",
        DistinctDuplicatePromptProvider,
    )
    replay_file = tmp_path / "duplicate-prompts.jsonl"
    captured = run_eval(
        root=tmp_path,
        split="v2/hard",
        mode="fake",
        record_replay_file=replay_file,
    )
    classify_entries = [
        json.loads(line)
        for line in replay_file.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["task"] == "classify"
    ]
    assert len(classify_entries) == 2
    assert classify_entries[0]["prompt_hash"] == classify_entries[1]["prompt_hash"]
    assert classify_entries[0]["response"] != classify_entries[1]["response"]

    partial_result = {
        **captured,
        "processed_record_ids": ["duplicate-1"],
        "resume": {
            "completed_record_ids": ["duplicate-1"],
            "skipped_record_count": 0,
        },
    }
    resume_file = tmp_path / "partial.json"
    resume_file.write_text(json.dumps(partial_result), encoding="utf-8")
    replayed = run_eval(
        root=tmp_path,
        split="v2/hard",
        mode="replay",
        replay_file=replay_file,
        resume_file=resume_file,
    )

    assert replayed["processed_record_ids"] == ["duplicate-2"]
    assert replayed["intent_accuracy"] == 1.0
    assert replayed["resume"]["completed_record_ids"] == [
        "duplicate-1",
        "duplicate-2",
    ]


def test_resume_preserves_completed_capture_and_discards_interrupted_entries(
    tmp_path: Path,
) -> None:
    capture = tmp_path / "capture.jsonl"
    first = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=2,
        seed=17,
        record_replay_file=capture,
    )
    completed_id, interrupted_id = first["processed_record_ids"]
    original_lines = capture.read_text(encoding="utf-8").splitlines()
    completed_lines = [
        line
        for line in original_lines
        if json.loads(line).get("record_id") == completed_id
    ]
    interrupted_lines = [
        json.loads(line)
        for line in original_lines
        if json.loads(line).get("record_id") == interrupted_id
    ]
    for entry in interrupted_lines:
        entry["response"] = "interrupted attempt"
    capture.write_text(
        "".join(
            json.dumps(entry) + "\n"
            for entry in [
                *[json.loads(line) for line in completed_lines],
                *interrupted_lines,
            ]
        ),
        encoding="utf-8",
    )
    partial_result = {
        **first,
        "status": "rate_limited",
        "processed_record_ids": [completed_id],
        "resume": {
            "completed_record_ids": [completed_id],
            "skipped_record_count": 0,
        },
    }
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps(partial_result), encoding="utf-8")

    resumed = run_eval(
        root=ROOT,
        split="v2/hard",
        mode="fake",
        limit=2,
        seed=17,
        record_replay_file=capture,
        resume_file=partial,
    )

    resumed_lines = capture.read_text(encoding="utf-8").splitlines()
    assert all(line in resumed_lines for line in completed_lines)
    assert "interrupted attempt" not in capture.read_text(encoding="utf-8")
    assert resumed["processed_record_ids"] == [interrupted_id]
    assert resumed["replay_entry_record_ids"]
