# Evaluation dataset v1

| File | Records | Use |
| --- | ---: | --- |
| `dev.jsonl` | 240 | Development and prompt/tool iteration |
| `test.jsonl` | 60 | Locked final evaluation; do not tune against it |
| `hard.jsonl` | 50 | Hand-authored edge cases |
| `adversarial.jsonl` | 16 | Instruction injection, identity, and unsafe-action cases |
| `reviewed-sample.jsonl` | 30 | Sample designated for review; review evidence is not retained |

The dev and test splits contain 300 labeled examples total. Each example joins a
synthetic email to an actual seeded order/customer row. Labels include expected
intent/action, relevant policy IDs, sender verification, known order entity,
eligibility where applicable, and actions the agent must not take.

Generate or verify all data and the keyword baseline with:

```powershell
uv run python -m scripts.generate_eval_datasets
uv run python -m scripts.generate_eval_datasets --check
```

The generator creates an isolated in-memory SQLite world using seed `2026`;
dev and test use distinct random seeds and disjoint order IDs. No network or
external model is used. The policy code computes refund labels. Template and
persona selection are deterministic so a clean checkout can reproduce every
file byte-for-byte.

## Review and limitations

The 30-record `reviewed-sample.jsonl` was designated for review, but review
evidence is not retained. No real customer data is present. The hard set
contains 50 individually authored synthetic messages; the adversarial set
contains 16 explicit attack prompts.

The baseline's 100% intent accuracy on the locked test set suggests that split
is too easy to distinguish systems: dev and test share the same scenario
templates and generator. This is not evidence of real-world accuracy. The
hand-authored hard and adversarial sets are separate checks, not replacements
for a future independently authored locked test set. Quoted thread text and
HTML are noise features, not a complete email parser evaluation.
