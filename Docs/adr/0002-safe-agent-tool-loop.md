# ADR-0002: Safe tool-backed agent loop

- Status: Accepted
- Date: 2026-11-28

## Context

Dispatch needs to let a model assist with support tickets without letting
untrusted email instructions control customer-data access, policy eligibility,
or irreversible actions.

## Decision

Use an application-owned registry of typed tools. Inject verified customer
identity from the persisted inbound message, and scope every customer-data
lookup to that identity. Keep eligibility checks in deterministic Python policy
functions. The model may create a pending, logged action proposal or a validated
reply draft, but no model-callable tool executes an action or sends email.
Bound tool steps, tokens, estimated cost, and elapsed time; record trace events
without storing raw tool arguments; and route invalid or over-budget runs to
human review.

## Alternatives considered

- Let the model return arbitrary customer IDs: rejected because the model and
  inbound email are untrusted.
- Allow direct refund, cancellation, or email tools: rejected because these
  actions require separate approval and idempotent execution work.
- Ask the model whether an action is policy-eligible: rejected because policy
  decisions must be deterministic and independently testable.

## Consequences

The loop can safely produce scoped order facts, pending proposals, and reply
drafts while keeping execution outside model-callable tools. The separate
approval and execution boundary is defined in
[ADR-0003](./0003-action-approval-execution.md). The synthetic webhook's
sender-email match is not production authentication; a real ingress must
establish sender identity before marking a customer verified.
