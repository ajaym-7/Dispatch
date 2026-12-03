# Week 9 — Offline replay demo and release readiness

**Status:** In progress.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P8

## Goal

Begin hardening and packaging with a deterministic demo path and clear release
gates, without connecting live providers or using real customer data.

## Progress

- [x] Added `uv run python -m scripts.replay_demo`, which seeds an isolated
  temporary SQLite database and exercises a synthetic refund request,
  verified-customer/order resolution, deterministic policy, a pending proposal,
  and a grounded draft with `ReplayProvider`.
- [x] The replay creates one pending refund proposal but exposes no approve or
  action route, executes no action, sends no email, and removes its temporary
  database after the run.
- [x] Added an ADR index and a release checklist separating local demo
  readiness from prerequisites for any external pilot.
- [x] Added a loopback-only Mailpit Compose service and end-to-end test. The
  test drives a signed synthetic refund through proposal, authenticated human
  approval, and local Mailpit capture, then asserts the approved reply is
  present.
- [x] Added P8 architecture, threat model, assumption-labeled synthetic ROI
  estimate, synthetic case study, and a proposed shadow-mode pilot plan.
- [x] Recorded deterministic keyword-baseline scores for dev, hard, and locked
  test splits; documented a budget-capped agent comparison plan without calling
  a live model.
- [x] Added an isolated replay-only demo package with Nginx rate limiting,
  local reset, and no public mutation or action endpoints.
- [x] Verified the loopback HTTP edge, replay/metrics/reset routes, security
  headers, and configured rate-limit response. The API remains on the internal
  network; only the Nginx edge publishes a host port.
- [x] Updated the video narration source to describe the synthetic refund
  replay. The existing MP4 was intentionally not regenerated, so its
  narration-to-replay alignment is not verified.
- [ ] Publish the replay-only demo through an approved public host; no hosting
  account or public ingress has been configured.
- [x] Added the Phase 1 synthetic agent evaluation harness: v2 hard split,
  fake/replay/live provider adapter, replay response recording, hard budget
  guard defaulting to zero, and per-split metrics. No live model call was made.
- [x] Tightened replay: strict SHA-256 prompt matching is the default, runtime
  `timeout_seconds` and `_propose_action` `proposal_id` UUID values are excluded
  from hashing, and opt-in task-sequence fallback is counted in reports.
- [x] Prepared the live evaluation path without calling a model: deterministic
  `--limit`/`--seed`, live dry-run estimates, environment-configured token prices,
  pre-call conservative budget checks, partial result status, exact record-ID
  reporting, and secret-safe replay capture.
- [x] Added free-tier/local-provider controls: zero-valued prices are accepted
  when explicitly configured, live requests have a required hard cap and
  minimum interval, retry attempts respect request and budget limits, rate
  limits produce partial results, and resume skips previously processed IDs.

## Validation

- Latest local validation (2026-12-03): 91 tests passed and the Mailpit E2E was
  skipped because Mailpit was not running; Ruff check/format, mypy across
  `app`, `tests`, and `scripts`, import-linter, and `git diff --check` passed.
  No dependency installation or live model call was performed.
- At an earlier checkpoint, eval artifact `--check` and JavaScript syntax
  checks passed; Compose configuration was not checked in that run.
- An earlier local public-demo smoke test was recorded as returning 200 for
  the page and static asset, exercising replay/metrics/reset, returning
  security headers, and rate-limiting a fourth rapid API request. It was not
  rerun in this validation.
- `uv run python -m scripts.replay_demo`: verifies refund classification,
  customer and order ownership, eligible policy result, a pending refund
  proposal, and a draft. The payment remains unchanged; the database is
  temporary and removed at process exit.
- `tests/test_replay_demo.py`: confirms repeatable classification, policy
  result, pending proposal, no action execution, and no email delivery.
- `tests/test_public_demo.py`: confirms replay-only endpoints, pending refund
  proposal, deterministic output, stateless reset, synthetic metrics, and edge
  rate-limit config.
- The Mailpit E2E test covers proposal, authenticated approval, and local
  Mailpit capture. It was skipped in the current validation because Mailpit
  was not running, so that flow was not verified in this pass.

## Decisions and limitations

Local P8 packaging is complete while P7 remains incomplete.
The replay and synthetic metrics are not production-performance claims. The
container profile is loopback-only and no public deployment, external pilot,
live provider, or real customer data is part of this work. Local HTTP smoke
checks confirm that the host port is reachable while the replay API remains
on its internal network.

## Next

Remaining gates: provider-specific test-mailbox verification for P7; approved
public hosting; a focused threat-model review; and a consented, measured
shadow-mode pilot before any real customer data or provider credentials are
introduced.
