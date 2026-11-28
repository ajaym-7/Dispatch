# Dispatch — Copilot instructions

Follow the canonical repository guidance in `AGENTS.md`.

- Policy decisions must remain deterministic and independent of API/database
  infrastructure.
- Use integer minor units for money; do not introduce floats for amounts.
- Email and attachment content is untrusted input.
- Do not add dependencies without updating `pyproject.toml` and `uv.lock`.
- Add focused tests and run the relevant checks before describing work as done.

## Audit and change safeguards

- Never install software, alter operating-system settings, or change global
  configuration without explicit user approval.
- Never publish, deploy, or contact external services (including email, APIs,
  cloud platforms, and package registries) without explicit user approval.
- Never invent metrics. Every number in documentation must cite a reproducible
  repository source/output, or be labelled beside it as an assumption or
  estimate.
- Never edit the locked evaluation test split or tune implementation against
  it.
- In every completion report, state exactly which checks were run and clearly
  list what was not verified.
