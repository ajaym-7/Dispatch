# ADR-0003: Authenticated and idempotent action approvals

- Status: Accepted
- Date: 2026-11-28

## Context

The agent can create pending refund and cancellation proposals, but must not
perform irreversible actions. Week 6 needs a human approval boundary that
survives retries, stale policy facts, and injected service faults.

## Decision

- Keep approvals disabled by default. Support `disabled`, `shadow`, and
  `manual` modes; manual mode requires a configured bearer token. A kill switch
  is engaged by default and blocks new execution.
- Expose authenticated approve and reject routes. Require an idempotency key
  for each request and persist proposal transitions in an append-only audit
  event table.
- Recheck inbound identity, customer scope, current deterministic eligibility,
  policy IDs, risk flags, and proposal parameters before approving and again
  before execution.
- Keep execution outside the model tool registry. Execute only synthetic
  refunds and cancellations through the mock-shop action adapter. Use a stable
  proposal-derived key in both the execution record and mock-shop operation
  ledger so retries cannot apply an action twice.
- Commit the mock-shop operation, execution result, proposal state, and
  completion audit together. Record retryable failures and return a cached
  result after an ambiguous response.

## Alternatives considered

- Let the model execute a refund or cancellation: rejected because model output
  and inbound email are untrusted.
- Trust the original eligibility result: rejected because order state, customer
  risk, or policy may change before approval or execution.
- Retry without durable idempotency: rejected because a timeout may happen after
  the shop operation was applied.
- Enable execution by default: rejected; the demo requires explicit mode,
  credentials, and kill-switch configuration.

## Consequences

The demo can exercise approval, rejection, risk routing, safe retries, and
auditing without real customer data or external services. The bearer token is a
shared demo credential, not production user identity; production requires
per-user authentication, authorization, a managed secret, and an operational
kill-switch control plane. Sender verification remains the synthetic email
match documented in Week 4.
