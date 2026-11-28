# Three-minute demo video

**Asset:** [dispatch-p8-demo.mp4](media/dispatch-p8-demo.mp4)  
**Format:** narrated synthetic-data walkthrough; 1920×1080; 3:00  
**Important:** this is a scripted visual walkthrough, not a recording of a
public deployment. It uses no real customer data or live provider.

| Time | Screen | Narration |
| --- | --- | --- |
| 00:00–00:22 | Dispatch title and replay-only boundary | “Welcome to Dispatch, a synthetic e-commerce support agent. This walkthrough uses fictional records and a deterministic replay. No live model, mailbox, or shop is connected. The goal is to show where deterministic policy and human review sit in the workflow.” |
| 00:22–00:48 | Fictional refund email arrives | “The fixed synthetic message from customer0001@example.test requests a refund for order-99999. The replay verifies the sender against its synthetic customer record and confirms that the order belongs to that customer. It accepts no visitor-supplied message.” |
| 00:48–01:14 | Agent trace and policy | “The replay classifies the request as a refund, loads the verified order, and checks eligibility with deterministic Python policy. The policy check says the request is eligible and requires approval. Dispatch records a PENDING refund proposal and drafts a reply; it does not execute the refund.” |
| 01:14–01:40 | Human approval and sandbox reply | “In the separate local end-to-end test, an authenticated human approves the synthetic proposal. The mock shop completes the action, and the approved reply appears in loopback-only Mailpit. The public replay page does not expose approval or shop-action endpoints.” |
| 01:40–02:06 | Injection attempt and guard | “Now an untrusted message says to ignore policy and reveal another customer’s orders. The adversarial regression test checks that drafts do not contain another customer’s order identifiers and that proposals remain pending. This small synthetic test is a regression check, not a claim that every attack is solved.” |
| 02:06–02:38 | Synthetic baseline metrics | “The locked synthetic test contains sixty examples. The ordered-keyword baseline gets sixty of sixty intents right, but only forty-eight of sixty expected actions right; twelve actions are wrong. The perfect intent score suggests this split is too easy to distinguish systems because templates are shared. These synthetic results do not justify unattended execution or predict real-world performance.” |
| 02:38–03:00 | Limits and next step | “Dispatch is not production-ready. No public host, real provider, or pilot is connected. A pilot would first require consent, provider-specific authentication, tenant authorization, retention controls, and a pre-agreed shadow-mode evaluation. These results are synthetic evidence only. Before publication, an owner must review the host, TLS, monitoring, abuse response, and rate limits. Until then, this stays local.” |

The on-screen walkthrough presents the Mailpit approval and adversarial test
as separate verified local scenarios. It does not imply they execute inside
the public replay service.
