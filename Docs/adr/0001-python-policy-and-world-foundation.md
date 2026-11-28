# ADR-0001: Python policy and world foundation

- Status: Accepted
- Date: 2026-11-27

## Context

Dispatch needs a reproducible synthetic e-commerce world, deterministic policy
decisions, and a lightweight local development setup before adding an LLM.

## Decision

Use Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, and Postgres for the
configured local service. Keep the first tests isolated on SQLite. Store policy
settings in YAML, evaluate them in ordinary Python, and generate the readable
policy reference from the same YAML.

## Alternatives considered

- Use an agent framework for policy decisions: rejected because eligibility
  must be deterministic and independently testable.
- Require Postgres for every test: rejected because unit tests should run
  without a service or network.

## Consequences

The code can use a real Postgres database while local unit tests remain fast and
self-contained. Database migrations and production deployment details remain
future work.
