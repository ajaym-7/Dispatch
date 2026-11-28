# Week 1 — Setup and guardrails

**Status:** Implementation complete.
**Started:** 2026-11-27
**Plan:** [Dispatch build plan](../Docs/Dispatch%20%E2%80%94%20Inbox-to-Action%20Ops%20Agent%20Build%20Plan.md), milestones P0–P1 and §10

## Goal

Establish a repeatable, guarded development environment for Dispatch, then begin
the seeded synthetic shop world. Week 1's primary milestone is P0; P1 continues
into Week 2.

## Baseline

- The repository currently contains `app/` and `Docs/`; `app/` has starter
  `models.py` and `__init__.py`.
- No project setup, CI, policy, seed data, or weekly progress tracking was
  present at kickoff.
- The product direction and first-week sequence are documented in the build
  plan.

## Progress

- [x] Reviewed the build plan and identified Week 1 scope.
- [x] Recorded the initial repository baseline.
- [x] Created the weekly progress report structure.
- [x] Configured the Python project and development tools (`uv`, Ruff, type
  checker, pre-commit, and import-linter).
- [x] Added repository guidance, an ADR template, and an engineering log.
- [x] Added CI and Docker Compose with Postgres.
- [x] Defined 10 policy rules and the 16-scenario catalogue.
- [x] Added the deterministic world schema and seeded data generator.
- [x] Implemented the deterministic policy engine and generated policy reference.
- [x] Added the mock shop API with an injectable rate-limit fault.
- [x] Generated 30 synthetic sample emails designated for review; review
  evidence is not retained.

## Validation

- `.\setup.ps1` completed successfully from the initialized Git repository.
- 16 tests passed (reported at that checkpoint; output not archived); Ruff,
  mypy, import-linter, and generated-file checks passed.
- Seeder tests assert 300 customers, 80 products, 2,000 orders, and 400
  tickets. Exact order-item, shipment, and payment counts are not retained in a
  saved command output.
- Docker Compose started `dispatch-db-1`; its health check and in-container
  `pg_isready` pass. Host-side access works on port 5433, and the application
  seeded and queried the Postgres database successfully.
- Gitleaks rejected a temporary fake credential, and import-linter rejected a
  planted forbidden dependency in a temporary project copy.
- The sample dataset has 30 records designated for review across the
  scenarios; review evidence is not retained. Its known limitations are
  recorded in
  [the dataset review](../evals/datasets/v1/README.md).

## Acceptance criteria

- [x] A clean checkout can be set up with the documented `.\setup.ps1` command.
- [x] Gitleaks and import-linter reject planted violations; both run in CI.
- [x] Postgres starts and becomes healthy from Docker Compose.
- [x] The application connects to Postgres and seeds the synthetic world.
- [x] Initial policy and scenario definitions are deterministic and reviewed.
- [x] The world seeder is repeatable with a fixed seed.

## Decisions and blockers

- Keep the plan's default vertical: synthetic e-commerce customer support.
- Publish Postgres on host port 5433 to avoid the failing host endpoint on
  port 5432. The database still listens on port 5432 inside Docker.

## Next

See [Week 2](./week-2.md) through [Week 5](./week-5.md) for the completed
fault-injection, evaluation, inbound-pipeline, and safe-agent milestones.
