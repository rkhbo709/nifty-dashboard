// EOD Summary tab: real P&L stat row (shown directly, not AI-paraphrased -
// same "precise numbers stay precise" convention as Premarket Note) plus the
// AI-generated recap (what happened, why orders did/didn't fire, what to
// improve). Slower poll than the live tabs - this only changes once/day
// server-side, except right after a manual Regenerate.
const EOD_SUMMARY_REFRESH_MS = 30000;

function _eodFmtPnl(value) {
  if (value == null) return "–";
  const sign = value >= 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}`;
}

function _eodPnlClass(value) {
  if (value == null) return "";
  return value >= 0 ? "good" : "critical";
}

function _eodRenderList(elId, items, emptyText) {
  const el = document.getElementById(elId);
  if (!items || !items.length) {
    el.innerHTML = `<li class="hint-text">${_escapeHtml(emptyText)}</li>`;
    return;
  }
  el.innerHTML = items.map((item) => `<li>${_escapeHtml(item)}</li>`).join("");
}

function _eodRender(data) {
  const inputs = data && data.inputs;

  const realCountEl = document.getElementById("eod-real-trade-count");
  const realPnlEl = document.getElementById("eod-real-net-pnl");
  const paperCountEl = document.getElementById("eod-paper-trade-count");
  const paperPnlEl = document.getElementById("eod-paper-net-pnl");

  realCountEl.textContent = inputs ? inputs.real_trade_count : "–";
  realPnlEl.textContent = inputs ? `₹${_eodFmtPnl(inputs.real_net_pnl_inr)}` : "–";
  realPnlEl.className = `stat-value ${inputs ? _eodPnlClass(inputs.real_net_pnl_inr) : ""}`;
  paperCountEl.textContent = inputs ? inputs.paper_trade_count : "–";
  paperPnlEl.textContent = inputs ? `₹${_eodFmtPnl(inputs.paper_net_pnl_inr)}` : "–";
  paperPnlEl.className = `stat-value ${inputs ? _eodPnlClass(inputs.paper_net_pnl_inr) : ""}`;

  if (!data || !data.summary) {
    document.getElementById("eod-summary-list").innerHTML =
      `<li class="hint-text">No EOD summary yet today - it auto-generates after market close, or click Regenerate.</li>`;
    document.getElementById("eod-why-list").innerHTML = "";
    document.getElementById("eod-improvements-list").innerHTML = "";
    document.getElementById("eod-updated-at").textContent = "";
    return;
  }

  _eodRenderList("eod-summary-list", data.summary, "No summary generated.");
  _eodRenderList("eod-why-list", data.why_orders_fired_or_not, "No breakdown generated.");
  _eodRenderList("eod-improvements-list", data.improvements, "No suggestions generated.");

  document.getElementById("eod-updated-at").textContent = data.generated_at
    ? `Generated ${new Date(data.generated_at).toLocaleString("en-IN")}`
    : "";
}

async function refreshEodSummary() {
  try {
    const data = await apiGet("/api/eod-summary");
    _eodRender(data);
  } catch (e) {
    document.getElementById("eod-summary-list").textContent = "Unavailable";
  }
}

document.getElementById("eod-regenerate-btn").addEventListener("click", async () => {
  const btn = document.getElementById("eod-regenerate-btn");
  const status = document.getElementById("eod-regenerate-status");
  btn.disabled = true;
  status.textContent = "Generating - this calls Claude and may take a few seconds…";
  try {
    const data = await apiPost("/api/eod-summary/regenerate", {});
    _eodRender(data);
    status.textContent = data && data.summary ? "Done." : "Generation failed - check server logs.";
  } catch (e) {
    status.textContent = `Failed: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
});

pollWhileVisible("eod-summary", refreshEodSummary, EOD_SUMMARY_REFRESH_MS);
