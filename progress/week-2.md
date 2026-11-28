# Week 2 — Fault injection and evaluation data foundation

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P1 and start of P2

## Goal

Finish mock-shop fault injection and begin reproducible synthetic evaluation
data generation.

## Progress

- [x] Added mock API fault modes for rate limiting, timeout responses, partial
  failure responses, and stale reads.
- [x] Kept the normal mock API response unchanged when fault injection is not
  requested.
- [x] Started scenario-to-synthetic-world matching and dataset generation.
- [x] Kept policy eligibility in deterministic Python and fixtures fictional.

## Validation

- The mock-shop test exercises normal reads, 404 handling, each supported fault
  mode, and rejection of an unknown fault mode.
- The evaluation datasets are reproducible from the fixed-seed synthetic world;
  final record counts and quality checks are reported in [Week 3](./week-3.md).

## Decisions and limitations

Fault modes are explicit test headers and do not alter persisted order state.
The partial-failure mode is an injected service-error response, not a network
transport that truncates a response mid-stream.

## Next

Complete P2 splits, labels, and quality gates; designate a sample for review
and retain review evidence before claiming it was reviewed.
