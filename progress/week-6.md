# Week 6 — Action approvals and idempotent execution

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P5

## Goal

Add a human approval boundary and safe execution for synthetic refund and
cancellation proposals, including audit history, risk routing, retry handling,
and an operator kill switch.

## Progress

- [x] Added authenticated approve and reject routes. Both require a bearer
  credential and `Idempotency-Key`; the model still has no execution tool.
- [x] Added `disabled`, `shadow`, and `manual` modes. Approvals are disabled
  and the kill switch is engaged by default; manual mode requires a configured
  approval token.
- [x] Revalidate persisted sender identity, customer ownership, risk flags,
  deterministic eligibility, policy IDs, and proposal values before approval
  and again before a new shop operation.
- [x] Added durable action execution and append-only proposal audit events for
  proposals, approvals, rejections, risk routing, blocked operations, and
  execution outcomes.
- [x] Added a mock-shop action adapter with a stable proposal-derived operation
  key. Refunds update integer-cent payment balances; cancellations only affect
  processing orders.
- [x] Added injected rate-limit, timeout-after-commit, and partial-failure
  after-commit cases. Replays return the stored result and do not apply the
  operation twice.

## Validation

- `uv run pytest`: 52 passed (reported at that checkpoint; output not archived).
- Ruff lint and formatting, mypy, import-linter, and
  `uv run python -m scripts.generate_eval_datasets --check`: passed.
- Focused action tests cover authentication, disabled defaults, kill-switch
  recovery, rejection, policy becoming stale, risk routing, duplicate
  approvals, mock-shop idempotency, and retry behavior for all three injected
  faults.

## Decisions and limitations

Approval is a human-operated boundary; no automatic execution mode is enabled.
The shared bearer token is a synthetic demo credential, not production
per-user authentication. Production still needs per-user authorization,
trusted inbound sender verification, secret management, and an operational
kill-switch control plane. Only refund and cancellation proposals are
executable; address changes, outbound email, and real shop integrations remain
out of scope. See [ADR-0003](../Docs/adr/0003-action-approval-execution.md).

## Next

Proceed to Week 8 / P7 integrations, keeping the approval boundary and
synthetic-only checks in place.
