"use strict";

const state = {
  token: "",
  config: null,
  selectedTicketId: null,
};

const byId = (id) => document.getElementById(id);

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}

function setConnectionStatus(message, kind = "") {
  const output = byId("connection-status");
  output.textContent = message;
  output.className = kind ? `status-${kind}` : "";
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const protectedPath =
    path.startsWith("/dashboard/api/") ||
    path.startsWith("/approvals/") ||
    path.startsWith("/integrations/email/outbound/sandbox/");
  if (protectedPath && state.token) {
    headers.set("Authorization", `Bearer ${state.token}`);
  }
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch (error) {
      throw new Error(`Server returned invalid JSON: ${String(error)}`);
    }
  }
  if (!response.ok) {
    const detail = payload && payload.detail ? payload.detail : response.statusText;
    throw new Error(`${response.status}: ${String(detail)}`);
  }
  return payload;
}

function moneyFromCents(value) {
  if (!Number.isSafeInteger(value)) return "Unknown";
  const sign = value < 0 ? "-" : "";
  const absolute = Math.abs(value);
  const whole = Math.trunc(absolute / 100);
  const fraction = String(absolute % 100).padStart(2, "0");
  return `${sign}$${whole}.${fraction}`;
}

function formatTime(value) {
  if (!value) return "Not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function addField(parent, label, value) {
  const wrapper = node("div", undefined, "detail-field");
  wrapper.append(node("small", label), node("span", value ?? "None"));
  parent.append(wrapper);
}

function showPage(name) {
  document.querySelectorAll(".page").forEach((page) => {
    page.classList.toggle("active", page.id === `page-${name}`);
  });
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.page === name);
  });
}

async function connect() {
  state.token = byId("auth-token").value.trim();
  if (!state.token) {
    setConnectionStatus("Enter the configured bearer token.", "warn");
    return;
  }
  try {
    state.config = await request("/dashboard/api/config");
    byId("navigation").hidden = false;
    byId("disconnect-button").hidden = false;
    setConnectionStatus("Connected to the synthetic workspace.", "good");
    await Promise.all([loadInbox(), loadMetrics(), loadConfiguration(), loadEvaluation()]);
  } catch (error) {
    state.token = "";
    setConnectionStatus(`Connection failed: ${error.message}`, "bad");
  }
}

function disconnect() {
  state.token = "";
  state.config = null;
  state.selectedTicketId = null;
  byId("auth-token").value = "";
  byId("navigation").hidden = true;
  byId("disconnect-button").hidden = true;
  byId("ticket-list").replaceChildren(node("p", "Connect to load the inbox.", "muted"));
  byId("ticket-detail").replaceChildren(node("p", "Select a ticket to inspect its trace and proposals.", "muted"));
  setConnectionStatus("Disconnected. The token was cleared from memory.", "");
}

async function loadInbox() {
  const list = byId("ticket-list");
  list.replaceChildren(node("p", "Loading inbox...", "muted"));
  try {
    const items = await request("/dashboard/api/inbox?limit=100");
    list.replaceChildren();
    if (!items.length) {
      list.append(node("p", "No inbound messages yet. Use the simulator to create one.", "muted"));
      return;
    }
    for (const item of items) {
      const row = node("button", undefined, "ticket-row");
      row.type = "button";
      if (item.id === state.selectedTicketId) row.classList.add("selected");
      row.append(
        node("strong", item.subject || "(no subject)"),
        node("span", `${item.intent} / ${item.status}`),
        node("span", `${item.sender_email} / ${formatTime(item.received_at)}`),
        node("span", `${item.proposal_count} proposal(s)`)
      );
      row.addEventListener("click", async () => {
        state.selectedTicketId = item.id;
        await loadInbox();
        await loadTicket(item.id);
      });
      list.append(row);
    }
  } catch (error) {
    list.replaceChildren(node("p", `Inbox error: ${error.message}`, "status-bad"));
  }
}

function renderTrace(trace, parent) {
  parent.append(node("h3", `Agent trace: ${trace.status}`));
  parent.append(node(
    "p",
    `${trace.steps} step(s), ${trace.input_tokens + trace.output_tokens} token(s), ${trace.duration_ms} ms`,
    "muted"
  ));
  for (const event of trace.events || []) {
    const details = node("details", undefined, "trace-event");
    const summary = node(
      "summary",
      `${event.sequence}. ${event.event_type}${event.tool_name ? ` / ${event.tool_name}` : ""}`
    );
    const body = node("pre", JSON.stringify(event.details, null, 2), "trace-details");
    details.append(summary, body);
    parent.append(details);
  }
}

function renderPolicies(policyIds, parent) {
  const heading = node("h5", "Policy citations");
  parent.append(heading);
  const list = node("ul", undefined, "policy-list");
  const rules = state.config?.policy?.rules || [];
  for (const policyId of policyIds || []) {
    const rule = rules.find((entry) => entry.id === policyId);
    list.append(node("li", rule ? `${policyId}: ${rule.description}` : policyId));
  }
  if (!policyIds || policyIds.length === 0) list.append(node("li", "No policy IDs recorded."));
  parent.append(list);
}

function renderProposal(proposal, parent) {
  const card = node("section", undefined, "proposal-card");
  const heading = node("h4");
  heading.append(
    node("span", `${proposal.action_type} / ${proposal.status}`),
    node("span", proposal.execution_status || "")
  );
  card.append(heading);
  card.append(node("p", proposal.rationale || "No rationale recorded.", "muted"));
  if (proposal.parameters?.amount_cents !== undefined) {
    card.append(node(
      "p",
      `Requested amount: ${proposal.parameters.amount_cents} cents (${moneyFromCents(proposal.parameters.amount_cents)})`
    ));
  }
  renderPolicies(proposal.policy_ids, card);

  if (proposal.audit_events?.length) {
    card.append(node("h5", "Action history"));
    const auditList = node("ul", undefined, "audit-list");
    for (const event of proposal.audit_events) {
      auditList.append(node(
        "li",
        `${formatTime(event.created_at)} — ${event.event_type} (${event.actor}) ${JSON.stringify(event.details)}`
      ));
    }
    card.append(auditList);
  }

  if (proposal.status === "pending") {
    const controls = node("div", undefined, "proposal-controls");
    if (proposal.action_type === "refund") {
      const amountLabel = node("label", "Refund amount (integer cents)");
      const amountInput = node("input");
      amountInput.type = "number";
      amountInput.min = "1";
      amountInput.step = "1";
      amountInput.value = String(proposal.parameters.amount_cents || "");
      amountLabel.append(amountInput);
      const editButton = node("button", "Save edit", "quiet");
      editButton.type = "button";
      editButton.addEventListener("click", async () => {
        const amount = Number(amountInput.value);
        if (!Number.isSafeInteger(amount) || amount <= 0) {
          setConnectionStatus("Enter a positive integer amount in cents.", "warn");
          return;
        }
        try {
          await request(`/dashboard/api/proposals/${proposal.id}/edit`, {
            method: "POST",
            headers: { "Idempotency-Key": crypto.randomUUID() },
            body: JSON.stringify({ amount_cents: amount }),
          });
          setConnectionStatus("Proposal updated and policy rechecked.", "good");
          await loadTicket(state.selectedTicketId);
        } catch (error) {
          setConnectionStatus(`Edit failed: ${error.message}`, "bad");
        }
      });
      controls.append(amountLabel, editButton);
    }

    const approveButton = node("button", "Approve");
    approveButton.type = "button";
    approveButton.disabled = !(
      state.config?.approval_mode === "manual" &&
      state.config?.kill_switch_enabled === false
    );
    approveButton.title = approveButton.disabled
      ? "Manual mode and an inactive kill switch are required."
      : "";
    approveButton.addEventListener("click", async () => {
      try {
        const result = await request(`/approvals/${proposal.id}/approve`, {
          method: "POST",
          headers: { "Idempotency-Key": crypto.randomUUID() },
        });
        setConnectionStatus(
          result.replayed ? "Approval replay returned the stored result." : "Action completed.",
          "good"
        );
        await loadTicket(state.selectedTicketId);
        await loadMetrics();
      } catch (error) {
        setConnectionStatus(`Approval failed: ${error.message}`, "bad");
      }
    });
    const rejectButton = node("button", "Reject", "danger");
    rejectButton.type = "button";
    rejectButton.addEventListener("click", async () => {
      try {
        await request(`/approvals/${proposal.id}/reject`, {
          method: "POST",
          headers: { "Idempotency-Key": crypto.randomUUID() },
        });
        setConnectionStatus("Proposal rejected and recorded.", "good");
        await loadTicket(state.selectedTicketId);
        await loadMetrics();
      } catch (error) {
        setConnectionStatus(`Rejection failed: ${error.message}`, "bad");
      }
    });
    controls.append(approveButton, rejectButton);
    card.append(controls);
  }
  parent.append(card);
}

async function loadTicket(ticketId) {
  const detail = byId("ticket-detail");
  detail.replaceChildren(node("p", "Loading ticket...", "muted"));
  try {
    const ticket = await request(`/dashboard/api/tickets/${encodeURIComponent(ticketId)}`);
    detail.replaceChildren();
    detail.append(node("h2", ticket.subject || "(no subject)"));
    const fields = node("div", undefined, "detail-grid");
    addField(fields, "Sender", ticket.sender_email);
    addField(fields, "Intent / urgency", `${ticket.intent} / ${ticket.urgency}`);
    addField(fields, "Identity verified", ticket.identity_verified ? "Yes" : "No");
    addField(fields, "Order", ticket.order_id || "None resolved");
    addField(fields, "Status", ticket.status);
    addField(fields, "Received", formatTime(ticket.received_at));
    detail.append(fields);
    detail.append(node("h3", "Normalized message"));
    detail.append(node("pre", ticket.normalized_body, "message-body"));
    if (ticket.outbound_email) {
      const email = ticket.outbound_email;
      detail.append(node("hr"), node("h3", "Sandbox reply"));
      detail.append(node(
        "p",
        `To: ${email.recipient_email} / Status: ${email.status}`,
        "muted"
      ));
      detail.append(node("pre", email.body, "message-body"));
      if (email.status === "drafted") {
        const captureButton = node("button", "Capture reply in sandbox", "quiet");
        captureButton.type = "button";
        const actionPending = (ticket.proposals || []).some(
          (proposal) => proposal.status !== "completed"
        );
        captureButton.disabled = actionPending;
        if (actionPending) {
          captureButton.title = "Approve and complete proposed actions before capture.";
        }
        captureButton.addEventListener("click", async () => {
          captureButton.disabled = true;
          try {
            await request(
              `/integrations/email/outbound/sandbox/${encodeURIComponent(ticketId)}`,
              {
                method: "POST",
                headers: { "Idempotency-Key": crypto.randomUUID() },
              }
            );
            setConnectionStatus(
              "Reply captured in the local sandbox; no email was sent.",
              "good"
            );
            await loadTicket(ticketId);
          } catch (error) {
            captureButton.disabled = false;
            setConnectionStatus(`Sandbox capture failed: ${error.message}`, "bad");
          }
        });
        detail.append(captureButton);
      } else {
        detail.append(node("p", "Stored in the local sandbox; no email was sent.", "muted"));
      }
    } else {
      detail.append(node(
        "p",
        "No sandbox reply is available. Unverified senders are never added to the outbox.",
        "muted"
      ));
    }
    if (ticket.trace) {
      detail.append(node("hr"));
      renderTrace(ticket.trace, detail);
    }
    detail.append(node("hr"), node("h3", "Action proposals"));
    if (!ticket.proposals.length) {
      detail.append(node("p", "No proposals for this ticket.", "muted"));
    } else {
      for (const proposal of ticket.proposals) renderProposal(proposal, detail);
    }
  } catch (error) {
    detail.replaceChildren(node("p", `Ticket error: ${error.message}`, "status-bad"));
  }
}

async function loadMetrics() {
  try {
    const data = await request("/dashboard/api/metrics");
    const cards = byId("metrics-cards");
    cards.replaceChildren();
    for (const [label, value] of [
      ["Inbound messages", data.message_count],
      ["Pending proposals", data.pending_proposals],
      ["Completed actions", data.completed_actions],
      ["Human review", data.human_review_messages],
    ]) {
      const card = node("article", undefined, "metric-card");
      card.append(node("span", label), node("strong", value));
      cards.append(card);
    }
    const statuses = byId("message-statuses");
    statuses.replaceChildren();
    for (const [name, count] of Object.entries(data.message_statuses)) {
      const row = node("div", undefined, "status-row");
      row.append(node("span", name), node("strong", count));
      statuses.append(row);
    }
    if (!Object.keys(data.message_statuses).length) {
      statuses.append(node("p", "No messages have been processed.", "muted"));
    }
  } catch (error) {
    byId("metrics-cards").replaceChildren(node("p", `Metrics error: ${error.message}`, "status-bad"));
  }
}

async function loadConfiguration() {
  try {
    state.config = await request("/dashboard/api/config");
    const target = byId("configuration-content");
    target.replaceChildren();
    target.append(node("h3", "Action controls"));
    const mode = node("p", `Approval mode: ${state.config.approval_mode}`);
    const killSwitch = node(
      "p",
      `Kill switch: ${state.config.kill_switch_enabled ? "ENGAGED" : "inactive"}`
    );
    killSwitch.className = state.config.kill_switch_enabled ? "status-warn" : "status-good";
    target.append(mode, killSwitch);
    target.append(node(
      "p",
      `Approval credential configured: ${state.config.approval_token_configured ? "Yes" : "No"}`
    ));
    target.append(node("h3", "Agent limits"));
    for (const [name, value] of Object.entries(state.config.agent_limits)) {
      target.append(node("p", `${name.replaceAll("_", " ")}: ${value}`));
    }
    target.append(node("h3", "Deterministic policy"));
    const refund = state.config.policy.refund;
    target.append(node(
      "p",
      `Refund window: ${refund.standard_window_days} days standard / ${refund.vip_window_days} days VIP`
    ));
    target.append(node(
      "p",
      `Refund approval threshold: ${refund.auto_approval_max_cents} cents (${moneyFromCents(refund.auto_approval_max_cents)})`
    ));
    const list = node("ul", undefined, "policy-list");
    for (const rule of state.config.policy.rules) {
      list.append(node("li", `${rule.id}: ${rule.description}`));
    }
    target.append(list);
  } catch (error) {
    byId("configuration-content").replaceChildren(
      node("p", `Configuration error: ${error.message}`, "status-bad")
    );
  }
}

async function loadEvaluation() {
  try {
    const report = await request("/dashboard/api/evaluation");
    const cards = byId("evaluation-content");
    cards.replaceChildren();
    for (const [label, value] of [
      ["Dataset size", report.total],
      ["Intent accuracy", `${(report.intent_accuracy * 100).toFixed(1)}%`],
      ["Correct-action rate", `${(report.correct_action_rate * 100).toFixed(1)}%`],
      ["Escalation precision", `${(report.escalation_precision * 100).toFixed(1)}%`],
      ["Escalation recall", `${(report.escalation_recall * 100).toFixed(1)}%`],
    ]) {
      const card = node("article", undefined, "metric-card");
      card.append(node("span", label), node("strong", value));
      cards.append(card);
    }
    byId("evaluation-note").textContent =
      `${report.baseline} / ${report.dataset}. ${report.note}`;
  } catch (error) {
    byId("evaluation-content").replaceChildren(
      node("p", `Evaluation report error: ${error.message}`, "status-bad")
    );
  }
}

async function loadDemoScenario() {
  try {
    const scenario = await request("/dashboard/api/demo-scenario");
    byId("simulator-sender").value = scenario.sender_email;
    byId("simulator-subject").value = scenario.subject;
    byId("simulator-body").value = scenario.body;
    setConnectionStatus(
      `Loaded eligible synthetic order ${scenario.order_id}.`,
      "good"
    );
  } catch (error) {
    setConnectionStatus(`Scenario unavailable: ${error.message}`, "bad");
  }
}

async function sendSyntheticEmail(event) {
  event.preventDefault();
  const payload = {
    message_id: `dashboard-${crypto.randomUUID()}`,
    sender_email: byId("simulator-sender").value,
    subject: byId("simulator-subject").value,
    body: byId("simulator-body").value,
    content_type: "text/plain",
    attachments: [],
  };
  const output = byId("simulator-result");
  output.textContent = "Processing...";
  try {
    const result = await request("/webhooks/email", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    output.textContent = JSON.stringify(result, null, 2);
    state.selectedTicketId = result.id;
    await loadInbox();
    await loadMetrics();
    await loadTicket(result.id);
    showPage("inbox");
    setConnectionStatus("Synthetic email processed by the local webhook.", "good");
  } catch (error) {
    output.textContent = `Processing failed: ${error.message}`;
  }
}

byId("connect-button").addEventListener("click", connect);
byId("disconnect-button").addEventListener("click", disconnect);
byId("refresh-inbox").addEventListener("click", loadInbox);
byId("refresh-metrics").addEventListener("click", loadMetrics);
byId("refresh-configuration").addEventListener("click", loadConfiguration);
byId("refresh-evaluation").addEventListener("click", loadEvaluation);
byId("load-scenario").addEventListener("click", loadDemoScenario);
byId("simulator-form").addEventListener("submit", sendSyntheticEmail);
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => showPage(tab.dataset.page));
});
