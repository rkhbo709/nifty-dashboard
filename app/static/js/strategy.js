const STRATEGY_REFRESH_MS = 10000;
let strategyEnabled = false;
let strategyPaperMode = false;
let strategyChartViewTimeframe = "";

function renderStrategyPositions(positions) {
  const el = document.getElementById("strategy-positions");
  if (!positions.length) {
    el.textContent = "No open positions.";
    return;
  }
  const rows = positions
    .map((p) => `<tr>
      <td class="${p.direction === "LONG" ? "good" : "critical"}">${p.direction}</td>
      <td>${p.option_tradingsymbol} (${p.entry_delta.toFixed(2)}, ${p.option_expiry_type})</td>
      <td>${p.entry_price.toFixed(2)}</td>
      <td>${p.stop_loss.toFixed(2)}</td>
      <td>${p.target.toFixed(2)}</td>
      <td>${p.entry_time}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Dir</th><th>Option (delta, expiry)</th><th>Entry premium</th>
      <th>Premium SL</th><th>Premium TP</th><th>Entry time</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

async function refreshStrategyStatus() {
  try {
    const status = await apiGet("/api/strategy/status");
    strategyEnabled = status.enabled;

    const label = document.getElementById("strategy-enable-label");
    label.textContent = `Strategy: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("strategy-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    strategyPaperMode = status.paper_mode;
    const paperLabel = document.getElementById("strategy-paper-mode-label");
    paperLabel.textContent = status.paper_mode ? "Paper Trading: ON (simulated)" : "Paper Trading: OFF (real orders)";
    paperLabel.className = "strategy-enable-label " + (status.paper_mode ? "on" : "real");
    document.getElementById("strategy-paper-mode-btn").textContent = status.paper_mode ? "Switch to real orders" : "Enable Paper Trading";

    document.querySelectorAll("#strategy-bias-timeframe-row .tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === status.bias_timeframe);
    });
    document.querySelectorAll("#strategy-entry-timeframe-row .tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === status.entry_timeframe);
    });

    document.getElementById("strategy-open-positions-count").textContent = status.positions.length;
    renderStrategyPositions(status.positions);

    document.getElementById("strategy-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("strategy-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("strategy-open-positions-count").textContent = "Unavailable";
  }
}

async function refreshStrategyChart() {
  const statusEl = document.getElementById("strategy-chart-empty");
  const optionStatusEl = document.getElementById("strategy-option-chart-empty");
  try {
    const query = strategyChartViewTimeframe ? `?view_timeframe=${strategyChartViewTimeframe}` : "";
    const data = await apiGet(`/api/strategy/chart${query}`);
    const rendered = renderPriceVwapChart("strategy-chart-container", data);
    statusEl.textContent = rendered ? "" : "No candles yet today.";
    refreshVisibleIndicators("strategy-indicator-toggles", "strategy-chart-container", "strategy-rsi-pane", "strategy-macd-pane", "strategy-adx-pane");

    const optionRendered = renderOptionChart("strategy-option-chart-container", data.option);
    optionStatusEl.textContent = optionRendered ? "" : "No open position right now.";
  } catch (e) {
    statusEl.textContent = "Chart unavailable: " + e.message;
    optionStatusEl.textContent = "";
  }
}

function _critCell(value) {
  if (value === undefined) return "<td>–</td>";
  return `<td class="${value ? "crit-yes" : "crit-no"}">${value ? "Yes" : "No"}</td>`;
}

async function refreshStrategySignals() {
  const el = document.getElementById("strategy-signals");
  try {
    const signals = await apiGet("/api/strategy/signals?limit=20");
    if (!signals.length) {
      el.textContent = "No signals yet.";
      return;
    }
    const rows = signals
      .map((s) => {
        const dir = s.signal ? s.signal.direction : (s.position ? s.position.direction : "");
        const criteria = (s.signal && s.signal.criteria) || {};
        return `<tr>
          <td>${s.logged_at || ""}</td>
          <td>${s.event}</td>
          <td class="${dir === "LONG" ? "good" : dir === "SHORT" ? "critical" : ""}">${dir}</td>
          ${_critCell(criteria.bias)}
          ${_critCell(criteria.rejection_candle)}
          ${_critCell(criteria.volume_surge)}
          ${_critCell(criteria.breakout)}
          ${_critCell(criteria.near_vwap)}
          ${_critCell(criteria.strong_trend)}
          ${_critCell(criteria.entry_window)}
          <td>${s.reason || ""}</td>
          <td>${_escapeHtml(s.ai_explanation || "")}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Event</th><th>Dir</th><th>Bias</th><th>Rejection</th><th>Volume</th><th>Breakout</th><th>Near VWAP</th><th>Strong Trend</th><th>Window</th><th>Reason</th><th>AI Explanation</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Signal log unavailable";
  }
}

document.getElementById("strategy-bias-timeframe-row").addEventListener("click", async (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#strategy-bias-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  await apiPost("/api/strategy/bias-timeframe", { timeframe: btn.dataset.tf });
});

document.getElementById("strategy-entry-timeframe-row").addEventListener("click", async (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#strategy-entry-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  await apiPost("/api/strategy/entry-timeframe", { timeframe: btn.dataset.tf });
});

document.getElementById("strategy-chart-view-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#strategy-chart-view-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  strategyChartViewTimeframe = btn.dataset.viewTf;
  refreshStrategyChart();
});

document.getElementById("strategy-enable-btn").addEventListener("click", async () => {
  const next = !strategyEnabled;
  const msg = next
    ? "Enable the VWAP strategy? It will auto-fire orders through the order bot on a detected signal " +
      "(simulated only while dry-run is on)."
    : "Disable the VWAP strategy? Any already-open position will still be monitored for stop-loss/EOD square-off.";
  if (!confirm(msg)) return;
  await apiPost("/api/strategy/enable", { enabled: next });
  refreshStrategyStatus();
});

document.getElementById("strategy-paper-mode-btn").addEventListener("click", async () => {
  const next = !strategyPaperMode;
  const msg = next
    ? "Switch VWAP to paper trading? New entries from now on will be simulated only, using real live " +
      "prices but never placing a real order - independent of the app-wide dry-run setting. Any " +
      "already-open real position keeps closing for real, unaffected."
    : "Switch VWAP back to real orders? New entries from now on will place real orders through the " +
      "order bot (subject to the app-wide dry-run setting).";
  if (!confirm(msg)) return;
  await apiPost("/api/strategy/paper-mode", { enabled: next });
  refreshStrategyStatus();
});

document.getElementById("strategy-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("strategy-max-trades-status");
  const value = parseInt(document.getElementById("strategy-max-trades").value, 10);
  try {
    await apiPost("/api/strategy/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

wireIndicatorToggles("strategy-indicator-toggles", "strategy-chart-container", "strategy-rsi-pane", "strategy-macd-pane", "strategy-adx-pane");
setupChartFullscreen("vwap-chart-panel", "vwap-chart-fullscreen-btn", "vwap-chart-view-switch");
wireChartTypeSelector("strategy-chart-type", "strategy-chart-container");
wireDrawingToolbar("strategy-draw-tools", "strategy-chart-container");

pollWhileVisible("vwap", refreshStrategyStatus, STRATEGY_REFRESH_MS);
pollWhileVisible("vwap", refreshStrategySignals, STRATEGY_REFRESH_MS * 2);
pollWhileVisible("vwap", refreshStrategyChart, STRATEGY_REFRESH_MS * 2);
