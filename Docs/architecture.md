# Dispatch architecture

```mermaid
flowchart LR
    Email["Untrusted inbound email"] --> Webhook["Signed webhook<br/>generic interface; no provider connected"]
    Webhook --> Normalize["Validate and normalize"]
    Normalize --> Pipeline["Inbound pipeline"]
    Pipeline --> Model["LLM adapter<br/>generic interface; no provider connected<br/>fake/replay by default"]
    Model --> Agent["Bounded agent loop"]
    Agent --> Tools["Scoped tool registry"]
    Tools --> World["Verified synthetic customer/order context"]
    Agent --> Policy["Deterministic Python policy"]
    Policy --> Proposal["Audited action proposal"]
    Proposal --> Human["Authenticated human approval"]
    Human --> MockShop["Synthetic mock-shop executor"]
    Agent --> Draft["Grounded reply draft"]
    Draft --> Mailpit["Loopback-only Mailpit sandbox"]

    subgraph LocalDemo["Replay-only public-demo package"]
        Browser["Static demo page"] --> Edge["Nginx edge<br/>per-IP rate limit"]
        Edge --> ReplayAPI["Replay API"]
        ReplayAPI --> TempDB["Temporary SQLite"]
        ReplayAPI --> ReplayProvider["ReplayProvider"]
        ReplayAPI --> Metrics["Checked-in synthetic baseline"]
    end
```

The live-capable application path and replay-only demo are intentionally
separate. The public-demo API exposes only a fixed replay, a stateless reset,
synthetic metrics, and health check; it has no inbound email, approval, action,
or outbound-email routes. Its SQLite file exists only in a temporary directory
for one replay request. The Compose profile exposes only the Nginx edge on
loopback and keeps the API on a private internal network. The replay API uses
a fixed replay provider and is on an internal network. The Nginx edge has
ordinary bridge egress; no host-level egress policy was verified. No replay
business state is persisted; a future host may retain access logs.

Policy eligibility and action parameters are produced by deterministic Python
code, not by the model. The model can request bounded tools, but action
execution remains behind an audited proposal and human approval. The mock shop
is synthetic; Mailpit is the only outbound sink in local development.

## Trust boundaries

1. Email bodies, attachment metadata, and model output are untrusted input.
2. The normalizer and schema validation constrain input before application
   processing; attachments remain unsupported.
3. Verified customer context is scoped before tools can read order data.
4. Deterministic policy and risk routing constrain proposals independently of
   the model or database availability.
5. Approval, mock execution, and sandbox delivery are separate auditable steps.
6. The public replay container has no secrets, external-provider configuration,
   persistent customer database, or mutation endpoint.
