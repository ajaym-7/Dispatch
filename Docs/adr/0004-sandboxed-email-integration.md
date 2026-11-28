# ADR-0004: Signed inbound email and local sandbox outbox

- Status: Accepted
- Date: 2026-11-28

## Context

P7 calls for inbound email integration and sandboxed outbound replies. Dispatch
currently has a local demo webhook, but no provider account, external mailbox,
or safe outbound delivery service is configured. Email content remains
untrusted input and must not gain authority to trigger actions.

## Decision

- Add a provider-neutral inbound endpoint that accepts only the existing
  normalized email schema. Authenticate exact request bytes with HMAC-SHA256,
  a five-minute timestamp window, and a shared secret that is unset by default.
- Keep duplicate processing delegated to the existing message-ID idempotency
  in the pipeline. Continue rejecting attachments until they have an explicit
  safe processing design.
- Persist reply drafts only for a verified sender whose address matches the
  resolved synthetic customer.
- Provide an authenticated, idempotent sandbox capture route connected only to
  Mailpit's loopback SMTP listener. Restrict recipients to the synthetic
  `example.test` domain; do not make real SMTP or provider delivery configurable.
- Block capture while any linked proposal is incomplete. After a successful
  mock action, replace the pending-review draft with a deterministic
  action-completion notice before sending it to the local sink.
- Keep external provider credentials, live mailboxes, real customer data, and
  Slack actions outside this milestone's default configuration. Provide an
  inactive n8n example using environment-managed secrets.

## Alternatives considered

- Connect a real email provider immediately: rejected because the repository
  has no approved test mailbox or provider secret and demos must not send real
  email.
- Reuse the unauthenticated demo webhook for provider traffic: rejected because
  external callers need request authenticity and replay protection.
- Have the agent send its own draft: rejected because model output and email
  bodies are untrusted and a model-callable tool must not perform delivery.

## Consequences

The boundary can be exercised end to end using synthetic payloads, local
Mailpit, and an isolated n8n instance without external delivery. A live provider
mapping and a test-address acceptance run remain future work after a dedicated
test mailbox and credentials are explicitly provisioned. The local shared
secrets are not production identity or authorization.
