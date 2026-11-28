---
applyTo: "app/policy.py,config/policy.yaml"
---

- Keep eligibility decisions deterministic; no LLM, database, or API calls.
- Preserve policy IDs in eligibility results so decisions can be explained.
- Amounts are integer minor units and refunds cannot exceed the captured balance.
- Update policy tests and regenerate `docs/policies.md` when rules change.
