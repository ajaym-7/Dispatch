# Engineering log

## 2026-11-27 — Week 1 foundation

- Established the Python project, development checks, CI workflow, and
  repository-specific agent guidance.
- Added the initial deterministic policy configuration, scenario catalogue,
  synthetic world, mock shop API, and generated email samples.
- Validation reported 16 tests at that checkpoint (output not archived), plus
  lint, formatting, type checks, import boundaries, and generated artifacts.
  Seeder tests assert 300 customers, 80 products, 2,000 orders, and 400
  tickets; exact item, shipment, and payment counts are not retained in a
  saved command output.
- Docker Compose Postgres starts healthy. Host-side access to port 5432 failed,
  so the published host port was changed to 5433. The application then
  authenticated and seeded the Postgres database successfully. SQLite checks
  pass as well.

## 2026-11-28 — Weeks 2–5 delivery

- Completed mock-shop fault injection and generated reproducible synthetic
  development, locked test, hard, and adversarial datasets with a 30-record
  sample designated for review; review evidence is not retained.
- Added the inbound webhook, normalization, classification adapters, bounded
  schema repair, verified identity/order resolution, deduplication, and trace
  persistence.
- Added the bounded tool-backed agent loop. Customer reads are scoped to
  verified identity; policy checks are deterministic; irreversible actions are
  proposal-only; reply drafts are validated and never sent.
- Added the Week 5 architecture decision in
  [ADR-0002](../Docs/adr/0002-safe-agent-tool-loop.md).
- Validation: 38 tests passed (reported at that checkpoint; output not
  archived); Ruff, mypy, import-linter, and generated dataset checks passed.
  The 16-case synthetic adversarial trajectory check produced no
  cross-customer order disclosures or executed actions.

## 2026-11-28 — Week 6 actions and approvals

- Added bearer-authenticated approval and rejection endpoints, fail-closed
  `disabled`/`shadow`/`manual` modes, and an engaged-by-default kill switch.
- Revalidate identity, customer ownership, risk routing, and deterministic
  policy before approving and executing a proposal. Execution remains outside
  the model-callable tool registry.
- Added transactional synthetic refund/cancellation operations with a durable
  idempotency ledger and append-only action audit events. Retrying after
  rate-limit, timeout-after-commit, and partial-failure-after-commit faults does
  not duplicate an action.
- Added [ADR-0003](../Docs/adr/0003-action-approval-execution.md) and the
  [Week 6 report](../progress/week-6.md).
- Validation: 52 tests passed (reported at that checkpoint; output not
  archived); Ruff, mypy, import-linter, and generated dataset checks passed.
  Real shop integrations, outbound email, production user
  authentication, and a remote kill-switch control plane remain future work.

## 2026-11-28 — Week 7 dashboard

- Added authenticated dashboard APIs for inbox and ticket detail, trace and
  action audit history, operations metrics, policy/configuration, and the
  synthetic baseline evaluation report.
- Built a dependency-free browser UI for ticket review, policy citations,
  proposal approve/edit/reject, metrics, configuration, evaluation, and the
  local synthetic email simulator. Proposal edits revalidate policy and are
  recorded; the approval controls remain gated by manual mode and the kill
  switch.
- Added an eligible seeded scenario loader and verified the complete fake
  provider → webhook → proposal → dashboard inspection flow in a browser.
- Fixed pipeline flush ordering and enabled SQLite foreign keys in its tests
  after the end-to-end walkthrough exposed a record/trace foreign-key failure.
- Validation: 54 tests passed (reported at that checkpoint; output not
  archived); Ruff, mypy, import-linter, formatting, generated dataset checks,
  and JavaScript syntax check passed. Production auth, tenant
  scoping, external integrations, and outbound email remain future work.

## 2026-11-28 — Week 8 P7 integration foundation

- Added a provider-neutral signed email webhook. The HMAC-SHA256 signature
  covers the raw JSON body and timestamp; requests outside the five-minute
  window fail, and the route is unavailable unless a strong shared secret is
  configured.
- Persisted agent reply drafts only for a verified sender/customer match. Added
  a bearer-authenticated, idempotent sandbox capture route and dashboard
  control; capture is now wired to the loopback-only Mailpit sink, not an
  external email service.
- Added an inactive n8n example workflow and
  [ADR-0004](../Docs/adr/0004-sandboxed-email-integration.md).
- Browser-verified the signed integration foundation's dashboard flow: the
  seeded simulator creates a verified-customer draft, the authenticated
  sandbox action captures it locally, and no outbound email is delivered
  externally.
- Validation: 60 tests passed (reported at that checkpoint; output not
  archived); Ruff, formatting, mypy, import-linter, dataset, JavaScript, n8n
  workflow, and lockfile checks passed.
- No live provider, test mailbox, Slack workspace, or outbound service was
  configured. P7 remains in progress pending a provider-specific end-to-end
  test after an authorized test mailbox is provisioned.

## 2026-11-28 — Week 9 P8 offline packaging

- Added `uv run python -m scripts.replay_demo`, which exercises inbound
  normalization, classification, customer verification, and a grounded reply
  using `ReplayProvider` and a temporary synthetic SQLite database. It calls
  no live model, HTTP server, action executor, or email service.
- Added a test for deterministic replay results and no action/email execution,
  an ADR index, and a staged local-demo/pilot release checklist.
- Validation: 61 tests passed (reported at that checkpoint; output not
  archived); Ruff, formatting, mypy, import-linter, dataset, JavaScript, n8n
  workflow, and lockfile checks passed.
- P7 remains incomplete pending a provider-specific end-to-end test with an
  explicitly authorized test mailbox. No deployment, external pilot, or real
  customer data is part of this work.

## 2026-11-28 — Local Mailpit approval-to-reply flow

- Added the pinned Mailpit development service to Docker Compose. SMTP and UI
  ports bind only to `127.0.0.1`; the app's sender connects only to loopback
  SMTP and refuses recipients outside the fictional `example.test` domain.
- Sandbox capture is blocked while any linked action proposal is incomplete.
  After approved mock execution it replaces the pending-review draft with a
  grounded completion notice before sending it to the local sink.
- Added a Mailpit-backed integration test covering signed inbound delivery,
  agent proposal, authenticated human approval, blocked early capture,
  idempotent sandbox capture, and message content in Mailpit.
- Validation: 63 tests passed (reported at that checkpoint; output not
  archived) with Mailpit running; Ruff, formatting, mypy, import-linter,
  generated dataset, dashboard JavaScript, and Compose configuration checks
  passed.

## 2026-11-28 — P8 packaging and evidence

- Added an architecture diagram, initial threat model, clearly qualified ROI
  estimate, synthetic case study, and proposed shadow-mode pilot plan.
- Added a separate replay-only FastAPI app with no mutating/action routes,
  disabled API docs, temporary SQLite, a stateless reset, and checked-in
  synthetic baseline metrics.
- Added a container profile with an unprivileged Nginx edge, per-IP rate
  limiting, request-size cap, security headers, private internal networking,
  read-only containers, and loopback-only host binding. This is a local
  deployment package, not a public deployment.
- Kept the API only on the internal network and attached Nginx to a separate
  bridge network so Docker publishes the loopback-bound host port. Verified the
  page, static asset, replay, metrics, reset, security headers, and rate-limit
  response locally.
- Rendered a three-minute synthetic walkthrough. No real provider, mailbox,
  customer data, or external pilot was used. Sampled the final video frame and
  confirmed the slide text is readable; the MP4 is H.264/AAC and 180 seconds.
- A prior run was reported clean; the current scan is not verified. Do not
  publish until a fresh scan report is retained. The deterministic dataset
  check passed.

## 2026-12-03 — Evaluation runner typing and provider checks

- Corrected strict mypy annotations in test helpers to use concrete SQLAlchemy
  engines, HTTPX responses, and awaited callback return types; corrected the
  replay-demo test import and result typing.
- Validation: mypy passed for all 39 checked files; Ruff lint/format and
  import-linter passed; `pytest -q` passed 91 tests with one Mailpit E2E test
  skipped because Mailpit was not running. No live model call or dependency
  installation was performed.
- P7 and external-facing P8 gates remain open as recorded in the release
  checklist: provider-specific test-mailbox verification, approved public
  hosting, focused threat-model review, and a consented shadow pilot.
