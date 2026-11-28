# Dispatch release checklist

This checklist is for the current synthetic demo and any later pilot. An
unchecked pilot gate means the project is not ready to handle real customer
data or send email.

## Local synthetic demo

- [x] `uv run python -m scripts.replay_demo` completes using `ReplayProvider`.
- [x] Replay uses temporary SQLite and does not call a live model, shop, email,
  or Slack service.
- [x] Action approval defaults are disabled and the kill switch is engaged.
- [x] Outbound replies are captured by Mailpit bound only to loopback, and
  recipients are restricted to `example.test`.
- [x] Replies tied to action proposals cannot be captured until the proposals
  have completed human approval and mock execution.
- [x] Mailpit end-to-end test covers signed inbound, proposal, approval, and
  reply appearance in the local sink.
- [x] Synthetic eval split and limitations are documented; scores are not
  presented as production performance.
- [x] Run `uv run pytest`, Ruff lint/format, mypy, and `uv run lint-imports`
  against the final release candidate.
- [x] Run `docker compose up -d mailpit` and
  `uv run pytest -m integration tests/test_mailpit_e2e.py`.
- [x] Gitleaks 8.30.1 (2026-11-28), commit `3994218f715d3e97fec82cdba96c933beb218cd9`: `gitleaks git . --log-opts="--all" --redact --verbose --report-format json --report-path C:\Projects\_scan-reports\new-history.json`; 0 findings. Old-history and copied-tree scans also reported 0 findings; reports are retained outside the repo.
- [x] Document the architecture, initial threat model, synthetic ROI estimate,
  and synthetic-only case study.
- [x] Package a replay-only demo behind a loopback-bound Nginx edge with
  per-client rate limiting; no replay business state is persisted, and a
  future host may retain access logs.
- [x] Create and verify a three-minute synthetic-data demo video.
- [ ] Publish the replay-only demo on an approved public host; verify TLS,
  ingress, monitoring, and host-level abuse controls.

## Before any external pilot

- [ ] Obtain explicit written consent and define data handling, retention, and
  deletion with the pilot owner.
- [ ] Provision a dedicated test mailbox and provider credentials; rotate and
  store credentials outside source control.
- [ ] Implement and test the selected provider's inbound signature/auth scheme
  and map only supported fields. Keep attachment processing disabled.
- [ ] Confirm sandbox outbound delivery with the provider's test mode; do not
  enable production delivery by default.
- [ ] Replace the shared demo bearer token with per-user authentication,
  authorization, tenant scoping, and audited operator identity.
- [ ] Verify the kill switch is operational, approvals fail closed, and
  provider failures/retries remain idempotent.
- [ ] Run a threat-model review and document mitigations for spoofed sender
  identity, prompt injection, data exposure, replay, and unsafe actions.
- [ ] Define pilot metrics and an evaluation protocol before using pilot data;
  report limitations and failures alongside successes.

## Release status

Local P8 packaging and evidence are complete. The replay-only demo has not
been published to a public host; an approved host and public ingress are still
required. P7 remains incomplete pending an explicitly authorized test mailbox
and provider-specific end-to-end test. No external pilot has been performed.
