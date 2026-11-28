# Threat model (initial)

**Scope:** the synthetic support agent and replay-only demo. This is an
engineering review, not an independent penetration test or production security
certification.

## Assets and boundaries

- Customer/order data and identity links in the application database.
- Policy decisions, action proposals, approvals, execution records, and reply
  drafts.
- Webhook secrets and demo approval credentials.
- Trust boundaries: untrusted email/model output; application and database;
  human operator; mock-shop/Mailpit sandbox; public replay edge.

## Threats and controls

| Threat | Current controls | Residual risk / not built |
| --- | --- | --- |
| Prompt injection in email or quoted content | Email is treated as data; bounded tool registry; deterministic policy; adversarial regression tests; replay demo accepts no user text | Synthetic attack set is small and not an independent red-team assessment |
| Spoofed sender or cross-customer disclosure | Signed inbound webhook; verified-customer scoping; order lookups are scoped; tests assert unverified requests do not disclose orders | Provider-specific sender authentication and a real mailbox are not configured |
| Unsafe or duplicate action | Proposal/approval/execution separation; manual approval and kill switch; idempotency keys; mock-shop only | Production identity, per-user authorization, tenant isolation, and external executor testing are absent |
| Secret exposure | Environment-based secrets; a prior run was reported clean; the current scan is not verified. Do not publish until a fresh scan report is retained. | Operational secret manager, rotation, and deployment access controls are not configured |
| Replay or webhook abuse | Signed timestamped webhook and duplicate message handling; public demo has no inbound webhook; Nginx per-IP API rate limit | Distributed rate-limit storage and provider edge controls are not configured |
| Public demo abuse or resource exhaustion | No arbitrary prompt, upload, or mutation; body-size limit; 10 requests/minute per client IP plus burst 2; one API worker; replay uses temporary SQLite | Rate limits are single-edge-instance; the hosting provider must add an edge limit if requests pass through a shared proxy |
| Data retention or outbound leakage | Synthetic fixtures only; no replay business state is persisted; a future host may retain access logs; local replies go only to loopback Mailpit and `example.test` recipients | Consent, retention, and deletion controls for real pilot data remain unimplemented |
| Malformed model output or unsupported files | Schema validation, bounded repair, safe fallback, attachment rejection | Model/provider-specific behavior has not been validated with a real provider |

## Hard limits and release gates

The public demo never accepts customer-submitted messages and cannot approve
refunds, execute shop actions, or send email. The replay API uses a fixed replay
provider and is on an internal network. The Nginx edge has ordinary bridge
egress; no host-level egress policy was verified. The normal application still
requires a dedicated threat-model review before any external pilot. Do not
introduce real customer data until written consent, retention/deletion terms,
per-user authorization, tenant scoping, provider authentication, and rollback
procedures are approved and tested.
