# Week 3 — Synthetic evaluation harness

**Status:** Complete.
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestone P2

## Goal

Build reproducible synthetic ticket splits, deterministic labels, and a
transparent keyword baseline.

## Progress

- [x] Generated 240 development and 60 locked test examples from distinct
  seeds and disjoint order IDs.
- [x] Added 50 hand-authored hard cases and 16 adversarial examples.
- [x] Designated a 30-record sample for review; review evidence is not
  retained. Added label/data quality gates and a dataset datasheet.
- [x] Added deterministic policy labels and scenario-to-world selection.
- [x] Recorded the baseline output at
  [baseline-v1.json](../evals/results/baseline-v1.json).

## Validation

- `uv run python -m scripts.generate_eval_datasets --check` passes.
- The 60-record synthetic locked test split reports 100% intent accuracy and
  80% correct-action rate for the ordered-keyword baseline. The perfect intent
  score suggests the split is too easy to distinguish systems because dev and
  test share templates; these are synthetic regression results, not production
  performance claims.
- Dataset tests verify split disjointness, expected record counts, unverified
  sender scoping, and duplicate-record rejection.

## Limitations

The test split shares templates with development data and is intentionally
optimistic. The datasheet documents this and prohibits tuning against the
locked test split.

## Next

Connect normalized inbound email to classification, identity resolution, and
persisted traces.
