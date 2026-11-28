# ROI estimate (synthetic data only)

## Evidence from the current run

The ordered-keyword baseline scored the **synthetic locked test split**:

- 60 synthetic cases
- Intent accuracy: 60/60 (100%)
- Correct-action rate: 48/60 (80%)
- Wrong-action rate: 12/60 (20%)

These are not results for a production model or live support operation. The
synthetic development and test sets share scenario and message templates, so
the intent score is optimistic. The 20% wrong-action rate is a reason to keep
human approval mandatory; it is not safe to use this score to justify
autonomous execution.

## Illustrative estimate — assumptions, not measured savings

The following is a sensitivity example, not a financial claim:

| Input | Value | Source |
| --- | ---: | --- |
| Monthly ticket volume | 1,000 | Assumption |
| Correct-action rate used in example | 80% | Synthetic keyword-baseline test result |
| Net staff time saved per correctly assisted case | 3 minutes | Assumption; not measured |
| Fully loaded staff cost | $30/hour | Assumption; not measured |
| Estimated capacity released | 40 hours/month | `1,000 × 0.80 × 3 ÷ 60` |
| Illustrative gross labor value | $1,200/month | `40 × $30` |

This estimate assumes the synthetic score transfers unchanged to real traffic,
that every correctly assisted case saves three minutes, and that incorrect
cases consume no additional time. None of those assumptions has been
validated. It excludes hosting, model, integration, review, escalation,
training, and incident-response costs. It must not be presented as realized
savings or as a payback claim.

## What is needed for a real estimate

Before calculating ROI, collect an approved pilot baseline: ticket volume by
intent, current handling and escalation time, review time, correction/reopen
rate, and the cost of the deployed service. Report shadow-mode results and
failures, use a pre-agreed evaluation protocol, and compare equivalent
workloads. No such pilot has been performed.
