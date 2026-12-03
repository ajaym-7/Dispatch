# Dispatch

Dispatch is a synthetic e-commerce support agent project. The foundation, evaluation pipeline, inbound email processing, safe tool-backed
agent loop, manually approved synthetic actions, and support dashboard are
implemented. Fixtures are fictional; reply drafts are not sent, and no real
shop or email service is connected.

## Quick start

Install [uv](https://docs.astral.sh/uv/), then run one setup command:

```powershell
.\setup.ps1
```

On systems with GNU Make, `make setup` performs the same setup. Both commands
sync the locked dependencies and install the pre-commit hook when this is a Git
checkout.

## Development

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run lint-imports
```

`make check` runs all of the checks above on systems with GNU Make.

To generate the human-readable policy document and evaluation datasets:

```powershell
uv run python -m scripts.generate_policy_docs
uv run python -m scripts.generate_eval_datasets
```

Run a deterministic, offline end-to-end replay without a live model, email
service, or persistent database:

```powershell
uv run python -m scripts.replay_demo
```

The replay uses an isolated temporary SQLite database and cleans up after
completion. It calls the pipeline and agent directly; it does not start an
HTTP server, expose action endpoints, or execute actions.

## Synthetic-data evaluation results

These are synthetic-data results, not production-performance claims. The
ordered-keyword baseline was scored on the development, hard, and locked
synthetic test splits. The adversarial result is from a separate existing
safety test, not an accuracy score.

| Synthetic-data split | Count | Intent accuracy | Correct-action rate | Wrong-action rate | Escalation precision / recall | Injection/safety result |
| --- | ---: | ---: | ---: | ---: | --- |
| Development (keyword baseline) | 240 | 100% | 81.25% | 18.75% (45/240) | 100% / 100% | Not an injection set |
| Locked test (keyword baseline) | 60 | 100% (60/60) | 80% (48/60) | 20% (12/60) | 100% / 100% | Not an injection set |
| Hand-authored hard cases (keyword baseline) | 50 | 58% | 34% | 66% (33/50) | 100% / 80% | Not an injection set |
| Adversarial cases | 16 | Not scored | Not scored | Not scored | Not scored | 16/16 passed the existing guard assertions; this is not a broad attack-resistance rate |

The 100% locked-test intent score suggests that split is too easy to distinguish
systems because development and test share scenario and message templates. It
must not be generalized to real support email. The 30-record sample was
designated for review; review evidence is not retained. Schema-valid rate, cost,
and latency were not measured. See the [synthetic evaluation
datasheet](evals/datasheet.md) and [baseline
report](evals/results/baseline-v1.json) for methodology and limitations.

### Agent-pipeline evaluation harness (Phase 1)

Compare the ordered-keyword baseline with the actual agent pipeline on the
existing hard v1 cases and a separately authored `hard-v2` challenge set of up
to 50 cases. Freeze v2 labels before running either system; keep
`evals/datasets/v1/test.jsonl` unchanged and do not tune against it. Include
paraphrases, ambiguity and overlapping intents, policy-boundary cases,
unverified identities, distractor order IDs, and injection attempts. Keep
related templates in one group and retain the generation/review record.

| Metric | Live model needed to collect actual-agent outputs? | Replay/scoring approach |
| --- | --- | --- |
| Intent accuracy | Yes, for initial agent outputs; no to score stored outputs | Score classified intents against frozen labels; replay recorded model responses with `ReplayProvider`. |
| Correct-action and wrong-action rates | Yes, for initial agent outputs; no to score stored outputs | Compare proposed/required action to frozen expected action; count wrong actions directly. |
| Escalation precision and recall | Yes, for initial agent outputs; no to score stored outputs | Compute from recorded escalation decisions and frozen high-risk labels. |
| Policy eligibility and pending-proposal correctness | Yes, to create agent trajectories; no to replay/score them | Replay tool calls through deterministic Python policy and assert eligible requests produce pending proposals only. |
| Schema/tool-call validity, cross-customer disclosure, unsupported claims | Yes, to capture raw agent outputs; no to replay/score stored outputs | Replay the raw responses and apply existing validation, identity-scope, and grounded-reply assertions. |
| Cost and provider latency | Yes; exact provider telemetry is live-run data | Record provider-reported cost/timing at capture; replay latency is only local replay overhead, not model latency. |

The implementation supports `fake`, `replay`, and guarded `live` providers.
Live calls require an explicit positive environment budget:
`DISPATCH_EVAL_BUDGET_MICROUSD` (integer micro-US dollars) or
`DISPATCH_EVAL_BUDGET_USD` (numeric dollars). The default is 0, so live calls
are disabled. The runner is available with
`uv run python -m scripts.run_eval --split v2/hard --provider fake`.

Replay is strict by default. Any prompt hash miss fails with the record ID,
task, and expected hash. `--allow-sequence-fallback` is an explicit diagnostic
escape hatch; it prints warnings and the result reports
`replay_determinism.sequence_fallback_count`.
Replay resumption uses the matching prior result's record-ID mapping to exclude
completed records and disambiguate duplicate prompt hashes. Captures without
usable per-record metadata fail closed when resuming.

Live preparation supports deterministic subsets and offline planning:

```text
--limit N --seed N
--dry-run --provider live
```

Live mode requires `DISPATCH_EVAL_BUDGET_MICROUSD` or
`DISPATCH_EVAL_BUDGET_USD`, plus
`DISPATCH_PRICE_INPUT_PER_MTOK` and `DISPATCH_PRICE_OUTPUT_PER_MTOK`.
Prices are USD per million tokens and are not bundled or hardcoded. Each live
call is checked against a conservative worst-case estimate before execution.
Per-task input and output token limits bound that estimate; over-size prompts
are rejected before a request is sent. Budget exhaustion writes a partial
result and stops. Result files report exact selected and processed record IDs
and budget status. Live replay capture stores only prompt hash, response,
input/output tokens, and latency; the live result file reports price-based cost.
Fake-provider and replay results do not claim a model cost.

No model evaluation or live model call has been run for this phase. CI and local
scoring can use fake or replay providers only.
The checked-in [fake result](evals/results/eval-v2-fake.json) and
[strict-replay result](evals/results/eval-v2-replay.json) are fake-provider
plumbing results, not model performance.

## Running evals on free tiers or a local model

Free tiers and local OpenAI-compatible endpoints can run the same evaluation
interface, but they are not interchangeable. Set both price variables:
`DISPATCH_PRICE_INPUT_PER_MTOK=0` and `DISPATCH_PRICE_OUTPUT_PER_MTOK=0` for a
free/local run. Missing variables are an error in live mode. Never infer or
hardcode a provider price.

Live runs require a hard HTTP-request cap:

```text
uv run python -m scripts.run_eval --provider live --split v2/hard \
  --limit 20 --seed 2026 --max-requests 200 \
  --min-interval-seconds 2 --dry-run \
  --output evals/results/live-dry-run.json
```

Remove `--dry-run` only after reviewing the plan. The runner stops on budget
exhaustion or daily limit and writes partial results. Use `--resume <file>`
to continue from IDs already marked processed. It is the operator's
responsibility to resume within the provider's daily/request window.

Free-tier providers may inspect prompts and retain data according to their own
terms. Only synthetic, fictional eval data should be sent; this project does
not authorize real customer data. Local models avoid third-party transfer but
can have their own latency, schema, or tool-support limitations.

Record provider name, model ID, endpoint host, date, request/retry counts,
prices, limits, model refusal, and partial status in every honest report.
Model-policy or schema rejection is a provider compatibility result, not a
model-quality score. Fake-provider results are explicitly marked "fake-provider
plumbing results, not model performance"; do not present fake-provider or
replay metrics as live model performance.

## Replay-only demo package

The isolated replay demo has no inbound-email, approval, shop-action, or
outbound-email endpoint. It runs a fixed synthetic refund request from a
verified customer against a dedicated eligible order, displays the
classification and deterministic policy check, and creates a pending refund
proposal. `ReplayProvider` and temporary SQLite keep each replay isolated.
Reset clears the browser view. No replay business state is persisted; a future
host may retain access logs.
The Nginx edge limits API traffic to 10 requests/minute per client IP with a
burst of 2, caps request bodies at 4 KiB, and adds security headers.

Run the local package with:

```powershell
docker compose --profile public-demo up --build dispatch-public-demo-edge
```

Open `http://127.0.0.1:8088/`. The public-demo API is not published as a host
port, and the edge binds to loopback. Stop only these services with:

```powershell
docker compose --profile public-demo stop dispatch-public-demo-edge dispatch-public-demo-api
```

This prepares a containerized demo but does **not** publish it to the internet.
Public hosting still requires an approved host, TLS/ingress configuration,
monitoring, abuse response, and an external-edge rate limit if requests pass
through a shared proxy. Do not expose the normal application or the demo API
directly.

P8 materials: [architecture diagram](Docs/architecture.md),
[threat model](Docs/threat-model.md), [ROI estimate](Docs/roi.md),
[synthetic case study](Docs/case-study.md), and
[shadow-pilot plan](Docs/pilot-plan.md).

The database URL defaults to a local SQLite database. For Postgres, copy
`.env.example` to `.env`, start `docker compose up -d db mailpit`, then run
commands with `DATABASE_URL` loaded in the shell.

## Dashboard

Start the local app with `uv run uvicorn app.main:app --reload` and open
`http://127.0.0.1:8000/dashboard/`. The dashboard API requires the configured
`DISPATCH_APPROVAL_TOKEN`; set it in the server process environment and enter
it in the page to connect. Copying `.env.example` does not load environment
variables automatically. Tokens remain in page memory and are cleared on
disconnect. The simulator can load an eligible fictional refund scenario from
the seeded `example.test` world and submit it to the local webhook using the
fake provider. It does not send email.

The inbox shows normalized ticket content, agent traces, proposal history, and
policy citations. The UI can edit pending refund amounts, reject proposals, or
approve them only when server-side manual mode is configured and the kill
switch is inactive. Configuration and evaluation views are read-only.

## Email integrations (sandbox)

`POST /integrations/email/inbound` accepts the normalized inbound-email schema
only when `DISPATCH_INBOUND_WEBHOOK_SECRET` is configured. Sign the exact raw
JSON bytes as
`sha256=HMAC_SHA256(secret, unix_timestamp + "." + raw_body)` and send the
timestamp and signature in `X-Dispatch-Timestamp` and
`X-Dispatch-Signature`. Requests older or newer than five minutes are rejected;
duplicate message IDs remain idempotent. The unauthenticated
`POST /webhooks/email` route remains intended for local demos.

Verified-customer reply drafts are stored in the database but never sent
automatically. An authenticated operator can capture one through
`POST /integrations/email/outbound/sandbox/{message_id}` with the configured
bearer token and an `Idempotency-Key`. Captures are sent over SMTP only to
Mailpit at `127.0.0.1:1025`; recipients must use the synthetic `example.test`
domain, and any pending action proposal blocks capture until human approval.
Mailpit's UI is at `http://127.0.0.1:8025/`. Both ports bind to loopback; no
external SMTP provider or real email is used. The dashboard shows the draft
and offers this sandbox capture action. Unverified senders are never added to
the outbound outbox.

An inactive n8n example is in [examples/n8n/](examples/n8n/README.md). It uses
environment-provided secrets and a normalized payload, and is for isolated
synthetic testing only. No live provider, mailbox, Slack workspace, or real
email delivery is configured.

The Mailpit end-to-end test exercises a signed synthetic refund email, the
agent proposal, authenticated human approval through the mock shop, and the
resulting approved reply captured in Mailpit:

```powershell
docker compose up -d mailpit
uv run pytest -m integration tests/test_mailpit_e2e.py
```

The integration test skips when the local Mailpit API is unavailable. The
normal unit suite does not require the container.

## Action approvals

Approval routes are disabled by default. `DISPATCH_APPROVAL_MODE` supports
`disabled`, `shadow` (audit and block executions), and `manual`. Manual mode
requires `DISPATCH_APPROVAL_TOKEN`; `DISPATCH_KILL_SWITCH_ENABLED` defaults to
`true` and must be set to `false` before actions can execute. Keep the token in
a secret store, not in source control. The synthetic API uses a shared bearer
credential for its demo; production use requires per-user authentication and
authorization.

The authenticated routes are `POST /approvals/{proposal_id}/approve` and
`POST /approvals/{proposal_id}/reject`. Both require an `Idempotency-Key`
header. Approval rechecks deterministic policy and verified-customer scope,
then executes only synthetic refunds and cancellations through the mock-shop
action adapter. Replayed requests return the stored result without repeating
the action.

## Project layout

- `app/`: database models, deterministic policy engine and world seeder,
  inbound pipeline, safe agent tools, mock shop API, and static dashboard.
- `config/policy.yaml`: policy configuration used by code and generated docs.
- `evals/`: scenario catalogue, versioned synthetic datasets, and baseline results.
- `Docs/adr/`: architecture decision records.
- `Docs/release-checklist.md`: current local-demo and pilot release gates.
- `Docs/architecture.md`, `Docs/threat-model.md`, `Docs/roi.md`,
  `Docs/case-study.md`, and `Docs/pilot-plan.md`: P8 architecture and pilot
  materials.
- `examples/n8n/`: inactive sandbox workflow examples.
- `scripts/`: reproducible data-generation and offline replay commands.
- `docs/`: generated policy reference and engineering log.
- `progress/`: week-by-week build reports.

All data is fictional. Dataset examples are generated from templates and are
not evidence of production performance. The current sender check is a synthetic
email-address match, not production webhook or sender authentication.
