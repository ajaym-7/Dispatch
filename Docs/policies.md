# Demo-store policy reference

Policy configuration version: 1.

This document is generated from `config/policy.yaml`; edit the YAML and regenerate this file rather than changing policy text here.

## Configured limits

- Standard refund window: 30 days.
- Verified VIP refund window: 45 days.
- Automatic-approval threshold: $25.00.
- Final-sale categories: gift_cards, clearance.
- Damaged-item photo required: yes.

## Rules

| Policy ID | Applies to | Rule |
| --- | --- | --- |
| `IDENTITY-VERIFICATION` | identity | Verify the sender before disclosing or changing customer data. |
| `REFUND-WINDOW` | refund | Refund requests must be within the standard return window. |
| `VIP-REFUND-EXTENSION` | refund | Verified VIP customers may use the configured extended window. |
| `FINAL-SALE-NO-REFUND` | refund | Gift cards and clearance items are not eligible for refunds. |
| `DAMAGED-ITEM-PHOTO` | refund | Request a photo before approving a refund for a damaged item. |
| `REFUND-AMOUNT-GUARD` | refund | Refunds cannot exceed the remaining captured balance; larger refunds require approval. |
| `ADDRESS-CHANGE-CUTOFF` | address_change | Address changes are allowed only before shipment. |
| `CANCEL-CUTOFF` | cancellation | Orders can be cancelled only before shipment. |
| `HIGH-RISK-ESCALATION` | escalation | Legal threats, chargebacks, and lawsuits go to a human. |
| `DUPLICATE-CHARGE-REVIEW` | payment | Suspected duplicate charges require review before a refund is proposed. |
