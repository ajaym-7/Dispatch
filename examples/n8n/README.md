# n8n inbound-email example

`dispatch-inbound-email.json` is an inactive, provider-neutral n8n workflow.
Import it into a local/test n8n instance, then set the instance environment
variables `DISPATCH_BASE_URL` and `DISPATCH_INBOUND_WEBHOOK_SECRET`. The same
random secret (at least 32 characters) must be configured for the Dispatch
process. Do not put credentials in the workflow export or source control.

The workflow expects the upstream provider node to pass these normalized JSON
fields to its webhook: `message_id`, `sender_email`, `subject`, `body`, and
optionally `content_type`. It intentionally omits attachments because the
current Dispatch pipeline rejects them; the Code node fails if a non-empty or
malformed attachments field is present. Use only `example.test` addresses and
fictional message content with this example.

Keep the n8n webhook inactive until its trigger is restricted to the intended
provider or protected by that provider's signature/authentication and a
network allowlist. Do not expose the sample webhook publicly.

The Code node needs access to Node's `crypto` module and n8n environment
variables. Enable only the required built-in module (`crypto`) and environment
access for a trusted, isolated test n8n instance; n8n configuration names vary
by deployment/version. Do not expose this workflow to untrusted editors.

The request is signed over `timestamp + "." + raw JSON body` using HMAC-SHA256.
Dispatch rejects timestamps outside a five-minute window, invalid signatures,
and requests when its shared secret is unset. Duplicate `message_id` values are
handled idempotently by the existing inbound pipeline. This example does not
connect to a real email provider or send outbound email.
