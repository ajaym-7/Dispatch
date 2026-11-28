# Week 8 — Signed email integration and sandbox outbox

**Status:** In progress.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P7

## Goal

Add a safe external integration boundary for inbound email, persist verified
reply drafts, and demonstrate webhook orchestration without sending real email
or using live customer data.

## Progress

- [x] Added `POST /integrations/email/inbound`, a provider-neutral normalized
  payload endpoint authenticated by HMAC-SHA256 over the exact request body and
  a five-minute timestamp window. It fails closed when no 32-character secret
  is configured, bounds payload size, and reuses pipeline message-ID
  deduplication.
- [x] Persisted reply drafts only when sender identity is verified and matches
  the resolved customer record.
- [x] Added an authenticated, idempotent sandbox capture endpoint and dashboard
  control. Captures now go only to a local Mailpit sink; unverified recipients
  are rejected and action-linked replies require completed human approval.
- [x] Added an inactive n8n workflow example that normalizes a synthetic
  provider event and signs it using environment-managed configuration.
- [x] Recorded the integration boundary in
  [ADR-0004](../Docs/adr/0004-sandboxed-email-integration.md).

## Validation

- `uv run pytest`: 60 passed (reported at that checkpoint; output not archived).
- Ruff, formatting, mypy, import-linter, evaluation dataset checks, JavaScript
  syntax, and lockfile validation pass.
- n8n workflow JSON and Code-node JavaScript syntax validate; the workflow is
  inactive and contains no credentials.
- Browser walkthrough processed a seeded synthetic refund, showed the verified
  customer's persisted draft, captured it in the local sandbox, and confirmed
  the dashboard reports that no email was sent outside the local sink.

## Decisions and limitations

This is a provider-neutral foundation; provider-specific integration has not
been tested. No live email provider, real test address, or Slack workspace is
configured. The outbound transport is the local-only Mailpit sink, not a real
delivery service. The current pipeline rejects attachments. Production
authentication and provider-specific signature mapping remain future work.

## Next

Complete P7 only after a dedicated test mailbox and provider secret are
explicitly provisioned; then add and test a provider-specific inbound adapter
without enabling real outbound delivery. Slack approval buttons remain an
optional extension and are not enabled in this phase.
