# Week 7 — Support dashboard and simulator

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P6

## Goal

Give support operators a simple way to inspect tickets, traces, policy
citations, proposals, evaluation results, and synthetic end-to-end scenarios.

## Progress

- [x] Added an authenticated dashboard API for inbox summaries, ticket detail,
  trace events, proposal audit history, metrics, runtime guardrails, policy
  configuration, and the locked synthetic evaluation baseline.
- [x] Added a dependency-free browser dashboard with inbox, ticket detail,
  metrics, configuration, evaluation, and simulator views.
- [x] Added proposal editing for pending refunds. Amounts remain integer cents;
  edits recheck current eligibility, update policy citations, and are audited.
- [x] Added approve/edit/reject controls. Approval is unavailable in the UI
  unless manual mode is active and the kill switch is off; the API still
  performs all authorization and policy checks.
- [x] Added a synthetic scenario loader that finds an eligible seeded
  `example.test` refund case and submits it through the existing local webhook.
  The fake provider is used by default; no email is sent.
- [x] Fixed inbound record insertion order so the pipeline works with SQLite
  foreign-key enforcement enabled.

## Validation

- `uv run pytest`: 54 passed (reported at that checkpoint; output not archived).
- Ruff lint and formatting, mypy, import-linter, and
  `uv run python -m scripts.generate_eval_datasets --check`: passed.
- `node --check app/static/dashboard.js`: passed.
- Browser walkthrough: connected with a local synthetic token, loaded the
  seeded scenario, processed a refund email, inspected the generated trace and
  policy citations, edited the proposal, confirmed approval stayed blocked
  while the kill switch was engaged, and verified simulator activity refreshes
  inbox metrics immediately.

## Decisions and limitations

Dashboard API reads use the configured shared bearer token. This is a local
demo credential, not production user/role authentication. The configuration
page is read-only; the kill switch remains an operator/server configuration,
not a client-side override. The simulator only targets the existing inbound
webhook and does not send outbound email. Production authorization, tenant
scoping, and operational controls remain future work.

## Next

Proceed to Week 8 / P7 integration planning without connecting real customer
mail or production shop systems by default.
