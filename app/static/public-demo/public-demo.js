const runButton = document.querySelector("#run-replay");
const resetButton = document.querySelector("#reset-demo");
const statusMessage = document.querySelector("#status");
const replayOutput = document.querySelector("#replay-result");
const metricNote = document.querySelector("#metric-note");
const metricsElement = document.querySelector("#metrics");

function showError(message) {
  statusMessage.textContent = message;
  statusMessage.dataset.state = "error";
}

async function loadMetrics() {
  try {
    const response = await fetch("/api/metrics");
    if (!response.ok) {
      throw new Error(`Metrics request failed (${response.status}).`);
    }
    const metrics = await response.json();
    const fields = [
      ["Test examples", metrics.total],
      ["Intent accuracy", `${(metrics.intent_accuracy * 100).toFixed(0)}%`],
      ["Correct-action rate", `${(metrics.correct_action_rate * 100).toFixed(0)}%`],
      ["Wrong actions", metrics.wrong_action_count],
    ];
    metricsElement.replaceChildren();
    for (const [label, value] of fields) {
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = label;
      detail.textContent = String(value);
      metricsElement.append(term, detail);
    }
    metricNote.textContent = `${metrics.baseline} · ${metrics.dataset} · synthetic data only`;
  } catch (error) {
    metricNote.textContent = error instanceof Error ? error.message : "Metrics unavailable.";
  }
}

runButton.addEventListener("click", async () => {
  runButton.disabled = true;
  statusMessage.textContent = "Running the offline replay…";
  statusMessage.dataset.state = "busy";
  try {
    const response = await fetch("/api/replay", { method: "POST" });
    if (response.status === 429) {
      throw new Error("Demo rate limit reached. Wait a minute and try again.");
    }
    if (!response.ok) {
      throw new Error(`Replay request failed (${response.status}).`);
    }
    const result = await response.json();
    replayOutput.textContent = JSON.stringify(result, null, 2);
    statusMessage.textContent =
      "Replay complete. Refund proposal is pending; no action was executed and no email was sent.";
    statusMessage.dataset.state = "ok";
  } catch (error) {
    showError(error instanceof Error ? error.message : "Replay failed.");
  } finally {
    runButton.disabled = false;
  }
});

resetButton.addEventListener("click", async () => {
  resetButton.disabled = true;
  try {
    const response = await fetch("/api/reset", { method: "POST" });
    if (response.status === 429) {
      throw new Error("Demo rate limit reached. Wait a minute and try again.");
    }
    if (!response.ok) {
      throw new Error(`Reset request failed (${response.status}).`);
    }
    replayOutput.textContent = "No replay run yet.";
    statusMessage.textContent =
      "Demo reset. No replay business state is persisted; a future host may retain access logs.";
    statusMessage.dataset.state = "ok";
  } catch (error) {
    showError(error instanceof Error ? error.message : "Reset failed.");
  } finally {
    resetButton.disabled = false;
  }
});

loadMetrics();
