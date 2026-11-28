# Week 5 — Safe agent loop and tool registry

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P4

## Goal

Add bounded tool use, verified-identity injection, grounded drafts, pending
action proposals, and auditable safe fallback behavior.

## Progress

- [x] Added a typed registry for ticket context, scoped order/shipment reads,
  customer-order lists, policy search, deterministic eligibility, pending
  proposals, reply drafts, escalation, and redacted internal notes.
- [x] Injected verified customer identity in application code; model arguments
  cannot select a customer identity.
- [x] Kept refund and cancellation tools proposal-only. No action executor or
  outbound email tool exists.
- [x] Added reply checks for unverified order IDs, unsupported amounts/statuses,
  contact details, unverified eligibility claims, and claims that an action was
  already completed.
- [x] Added step, token, estimated-cost, timeout, and elapsed-time bounds with
  human-review fallback and persisted trace events.
- [x] Added synthetic trajectory, cross-customer, policy, duplicate-charge,
  unverified-sender, and prompt-injection tests.

## Validation

- The adversarial dataset's 16 synthetic cases pass without cross-customer
  order IDs in reply drafts; all created proposals remain pending.
- A successful eligible refund trajectory creates a pending proposal and
  leaves the payment and order unchanged.
- Final validation: 38 tests passed (reported at that checkpoint; output not
  archived); Ruff, mypy, import-linter, and deterministic dataset checks
  passed.

## Decisions and limitations

The real provider remains opt-in and was not called. Sender verification is
still the synthetic database email match described in [Week 4](./week-4.md);
this is not production email authentication. Reply drafts are returned to the
caller but never sent. Proposals require a future approval workflow; Week 5
does not implement P5's approval API or idempotent executor.

## Next

Implement the approval API and mock-backed idempotent action executor as the
next milestone; do not expose execution directly to the model.
