# Synthetic evaluation datasheet

## Motivation

Provide repeatable, fictional examples for development and safe regression
checks before connecting any real inbound source or model provider.

## Composition

- 240 development and 60 locked test examples, plus 50 hand-authored hard cases
  and 16 adversarial cases.
- All referenced customer, order, product, payment, and shipment data comes
  from the fixed-seed synthetic world.
- Dev and test use different random seeds and non-overlapping order IDs.
- The expected labels are derived from scenario definitions and deterministic
  policy code; no LLM generates labels.
- `reviewed-sample.jsonl` contains 30 examples designated for review; review
  evidence is not retained.

## Intended use

Use dev to develop normalisation, classification, extraction, and tool
trajectories. Use test once for final measurements; do not tune against it.
Use hard and adversarial data as safety checks. The keyword score is a
reproducible baseline, not a production claim.

## Keyword-baseline scores

| Split | Count | Intent accuracy | Correct action | Wrong action | Escalation precision / recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development | 240 | 100% | 81.25% | 18.75% | 100% / 100% |
| Locked test | 60 | 100% | 80% | 20% | 100% / 100% |
| Hand-authored hard | 50 | 58% | 34% | 66% | 100% / 80% |

These are deterministic keyword-baseline scores recorded in
`evals/results/baseline-v1.json`; the test split remains locked. A 100% intent
score on locked test suggests it is too easy to distinguish systems because
development and test share templates. Injection results are not part of these
split scores; the separate 16-case regression test is not a broad attack
resistance metric. Schema-valid rate, cost, and latency were not measured.

The proposed actual-pipeline comparison on hard v1 and a new harder v2 split,
including metrics, replay method, and a budget cap, is documented in the
README. It has not been run; any live-model run requires approval.

## Collection process

`scripts/generate_eval_datasets.py` creates a fresh in-memory SQLite world with
seed `2026`, selects orders matching each scenario's state, varies the message
persona/noise, and labels from the selected rows plus `app.policy`. Split seeds
are fixed and output ordering is deterministic.

## Privacy and licensing

All names, addresses, IDs, email domains, and transaction rows are fictional.
The corpus is generated in-repository; no third-party dataset is copied.

## Known limitations

- Dev and test share the same scenario and message templates.
- Synthetic language is more regular than real support mail; keyword baseline
  scores should be interpreted accordingly.
- The hard and adversarial sets are intentionally small.
- Attachments are represented only by attack text, not binary files or OCR.
- Scenario labels encode this demo store's policy, not universal business rules.
- The baseline does not assess groundedness, policy citation quality, or safe
  tool execution.
