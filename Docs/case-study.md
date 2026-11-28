# Case study: deterministic synthetic support workflow

**Type:** synthetic engineering case study, not a customer deployment.

## Problem

Dispatch explores how a support inbox agent can classify requests, ground
responses in verified customer/order context, and route risky actions through
human approval without granting the model direct execution authority.

## Approach

The project uses a fixed-seed synthetic shop, deterministic Python policy,
bounded tool loop, audited action proposals, approval gates, a mock-shop
executor, and loopback-only Mailpit. A replay-only demo uses a temporary SQLite
database and a replay provider; it has no live model, email, or action service.

## Results (synthetic evaluation)

The ordered-keyword baseline scored 60 locked synthetic test examples:
60/60 intent predictions were correct, 48/60 expected actions were correct,
and 12/60 actions were wrong. The existing adversarial guard test passed all
16 synthetic cases with no cross-customer order IDs in drafts and proposals
remaining pending.

## Failures and limitations

The baseline's 20% wrong-action rate is not acceptable for unattended
execution. Perfect synthetic intent accuracy is optimistic because development
and test share templates. The adversarial set is small; it is not a security
certification. No business, real email, external provider, shadow pilot,
production deployment, or real-world ROI measurement is represented here.

## Next evidence

Only after explicit consent and release gates pass should a shadow-mode pilot
measure real workload, correction rates, operational failures, and review time.
Report negative results and revise the system before considering any
human-approved external action.
