# Week 4 — Inbound processing pipeline

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P3

## Goal

Implement the first inbound email path with schema-checked classification,
verified customer scoping, and durable processing traces.

## Progress

- [x] Added email normalization for HTML, quoted replies, email addresses, and
  phone numbers; unsupported attachments are explicitly rejected.
- [x] Added fake, replay, and optional OpenAI-compatible provider adapters.
- [x] Added strict classification output validation and one bounded repair
  attempt.
- [x] Resolved sender identity against synthetic customer records and restricted
  order resolution to that verified customer.
- [x] Added inbound-message idempotency, webhook handling, and persisted trace
  and trace-event records.

## Validation

- Focused pipeline tests cover normalized HTML, quote and PII removal,
  cross-customer order rejection, unverified senders, duplicate IDs, bounded
  repair, malformed responses, and attachment rejection.
- The fake and replay providers make no network calls; the real adapter was not
  used in these checks.

## Decisions and limitations

Attachments are rejected rather than parsed. Classification does not authorize
actions; the later agent loop uses deterministic policy code and verified
identity. For this synthetic webhook, verification currently means an exact
sender-email match in the demo database; production webhook authentication and
anti-spoof verification are still required.

## Next

Add a bounded, tool-backed agent loop whose tools cannot execute irreversible
actions or send mail.
