# ADR 0005: Isolate a replay-only public demo

- **Status:** Accepted for local packaging; public publication pending review.
- **Date:** 2026-11-28

## Context

The project needs a safe public-facing demonstration while no test mailbox,
deployment account, or production provider is available. The existing
application includes approval and inbound routes and therefore must not be
exposed as an unauthenticated demo.

## Decision

Provide a separate FastAPI application exposing only a deterministic replay,
synthetic baseline metrics, stateless reset, and health check. Run each replay
against temporary SQLite with `ReplayProvider`; do not accept user-supplied
email or execute actions. Disable OpenAPI and keep the API on a private Compose
network behind an unprivileged Nginx edge with per-IP rate limiting,
body-size limits, and security headers. Bind the local edge to loopback.

## Consequences

- The demo has no live provider credentials, uses synthetic customer data, and
  has no persistent replay business state, action endpoint, or email sender.
  A future host may retain access logs.
- The replay and safety walkthrough are demonstrative; they are not a live
  pilot or proof of production performance.
- A real public deployment still needs host-specific ingress/rate-limit
  configuration, monitoring, abuse response, and an explicit release review.
- The normal application remains separate and is not exposed by this profile.
