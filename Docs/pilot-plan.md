# Proposed shadow-mode pilot plan

**Status:** proposal only. No business has consented, no mailbox is connected,
and no pilot data has been used.

## Entry conditions

1. Obtain written consent from one pilot owner; define purpose, data
   minimization, retention, deletion, residency, and incident contacts.
2. Complete the release checklist, threat-model review, provider-specific
   authentication, and a dedicated test-mailbox verification.
3. Replace shared demo credentials with per-user authentication, authorization,
   tenant scoping, and audited operator identity.
4. Verify the kill switch, fail-closed approvals, idempotency, backup/restore,
   monitoring, and rollback with synthetic test data.
5. Agree on a fixed shadow window and a human owner for every escalation.

## Pilot operation

- Start in **shadow mode**: observe and log recommendations, but execute no
  refunds, cancellations, address changes, or outbound replies.
- Restrict the mailbox and data fields to the agreed scope. Keep attachments
  disabled. Do not feed real messages into model training.
- Sample and review every high-risk, identity-mismatch, and proposed-action
  case; review a random sample of ordinary cases.
- Maintain a daily operator review and an immediate kill-switch/rollback path.
- Purge pilot data on the agreed schedule and verify deletion.

## Metrics and exit criteria

Pre-register intent accuracy, action correctness, unsafe-action rate, identity
disclosure rate, escalation precision/recall, draft acceptance/edit rate,
latency, availability, and review time saved. Report denominators, confidence
limits where meaningful, all incidents, and failures alongside successes.

Do not progress to manually approved execution until the pilot owner accepts
the evidence and all safety gates pass. Do not enable autonomous execution as
part of this pilot.

## Decision record

The current 60-case synthetic baseline and 16-case adversarial regression set
are development evidence only. They are not pilot results and cannot satisfy
consent, operational, or real-world performance gates.
