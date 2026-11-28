---
name: review-diff
description: Review a Dispatch change for correctness and safety
disable-model-invocation: true
---
Review the current diff against `AGENTS.md`. Prioritize correctness, data scope,
policy enforcement, money handling, tests, and unintended behavior changes.
Report only actionable findings with file and line references; do not modify
files.
