const ORB_REFRESH_MS = 10000;
let orbEnabled = false;
let orbChartViewTimeframe = "";

function renderOrbPositions(positions) {
  const el = document.getElementById("orb-positions");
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

async function refreshOrbStatus() {
  try {
    const status = await apiGet("/api/orb/status");
    orbEnabled = status.enabled;

    const label = document.getElementById("orb-enable-label");
    label.textContent = `ORB: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("orb-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    document.querySelectorAll("#orb-timeframe-row .tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === status.timeframe);
    });

    document.getElementById("orb-open-positions-count").textContent = status.positions.length;
    renderOrbPositions(status.positions);

    document.getElementById("orb-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("orb-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("orb-open-positions-count").textContent = "Unavailable";
  }
}

async function refreshOrbChart() {
  const statusEl = document.getElementById("orb-chart-empty");
  const optionStatusEl = document.getElementById("orb-option-chart-empty");
  try {
    const query = orbChartViewTimeframe ? `?view_timeframe=${orbChartViewTimeframe}` : "";
    const data = await apiGet(`/api/orb/chart${query}`);
    const rendered = renderOrbChart("orb-chart-container", data);
    statusEl.textContent = rendered ? "" : "No candles yet today.";
    refreshVisibleIndicators("orb-indicator-toggles", "orb-chart-container", "orb-rsi-pane", "orb-macd-pane", "orb-adx-pane");

    const optionRendered = renderOptionChart("orb-option-chart-container", data.option);
    optionStatusEl.textContent = optionRendered ? "" : "No open position right now.";
  } catch (e) {
    statusEl.textContent = "Chart unavailable: " + e.message;
    optionStatusEl.textContent = "";
  }
}

function _orbCritCell(value) {
  if (value === undefined) return "<td>–</td>";
  return `<td class="${value ? "crit-yes" : "crit-no"}">${value ? "Yes" : "No"}</td>`;
}

async function refreshOrbSignals() {
  const el = document.getElementById("orb-signals");
  try {
    const signals = await apiGet("/api/orb/signals?limit=20");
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
          ${_orbCritCell(criteria.range_breakout)}
          ${_orbCritCell(criteria.volume_surge)}
          ${_orbCritCell(criteria.candle_color)}
          ${_orbCritCell(criteria.entry_window)}
          <td>${s.reason || ""}</td>
          <td>${s.detail || ""}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Event</th><th>Dir</th><th>Breakout</th><th>Volume</th><th>Candle</th><th>Window</th><th>Reason</th><th>Detail</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Signal log unavailable";
  }
}

let selectedOrbBacktestTimeframe = "5m";

function _orbBtCriteriaCell(passed) {
  return `<td class="${passed ? "crit-yes" : "crit-no"}">${passed ? "Yes" : "No"}</td>`;
}

function renderOrbBacktestTrades(trades) {
  const el = document.getElementById("orb-backtest-trades");
  if (!trades.length) {
    el.textContent = "No trades in this period.";
    return;
  }
  const rows = trades
    .map((t) => {
      const cls = t.points >= 0 ? "good" : "critical";
      const sign = t.points >= 0 ? "+" : "";
      const c = t.criteria || {};
      const optionText = t.option_tradingsymbol
        ? `${t.option_tradingsymbol} (${t.option_delta.toFixed(2)})`
        : "–";
      return `<tr>
        <td>${t.date}</td>
        <td class="${t.direction === "LONG" ? "good" : "critical"}">${t.direction}</td>
        <td>${optionText}</td>
        <td>${t.entry_price.toFixed(2)}</td>
        <td>${t.exit_price.toFixed(2)}</td>
        <td>${t.exit_reason}</td>
        <td class="${cls}">${sign}${t.points.toFixed(2)}</td>
        <td>${t.stop_loss.toFixed(2)}</td>
        <td>${t.target.toFixed(2)}</td>
        ${_orbBtCriteriaCell(c.range_breakout)}
        ${_orbBtCriteriaCell(c.volume_surge)}
        ${_orbBtCriteriaCell(c.candle_color)}
      </tr>`;
    })
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Time</th><th>Dir</th><th>Option (delta)</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Points</th>
      <th>Premium SL</th><th>Premium TP</th><th>Breakout</th><th>Volume</th><th>Candle</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

document.getElementById("orb-backtest-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedOrbBacktestTimeframe = btn.dataset.tf;
  document.querySelectorAll("#orb-backtest-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("orb-backtest-run-btn").addEventListener("click", async () => {
  const btn = document.getElementById("orb-backtest-run-btn");
  const loading = document.getElementById("orb-backtest-loading");

  btn.disabled = true;
  document.querySelectorAll("#orb-backtest-timeframe-row .tf-btn").forEach((b) => { b.disabled = true; });
  loading.style.display = "block";
  loading.textContent = `Running ${selectedOrbBacktestTimeframe} ORB backtest over the last 7 days (can take a couple of minutes)…`;

  try {
    const data = await apiGet(`/api/orb/backtest?timeframe=${selectedOrbBacktestTimeframe}&days=7`);

    document.getElementById("orb-backtest-summary").style.display = "grid";
    document.getElementById("orb-bt-total-trades").textContent = data.total_trades;
    document.getElementById("orb-bt-win-rate").textContent =
      data.win_rate === null ? "–" : data.win_rate.toFixed(1) + "%";

    const totalPointsEl = document.getElementById("orb-bt-total-points");
    totalPointsEl.textContent = (data.total_points >= 0 ? "+" : "") + data.total_points.toFixed(2);
    totalPointsEl.className = "stat-value " + (data.total_points >= 0 ? "good" : "critical");

    document.getElementById("orb-bt-avg-win-loss").textContent =
      `${data.avg_win === null ? "–" : "+" + data.avg_win.toFixed(2)} / ${data.avg_loss === null ? "–" : data.avg_loss.toFixed(2)}`;

    document.getElementById("orb-bt-days-with-data").textContent = `${data.trading_days_with_data} / ${data.days}`;
    document.getElementById("orb-bt-expiry-used").textContent =
      data.expiry ? `Expiry: ${data.expiry} (${data.expiry_type})` : "No option chain resolved";

    renderEquityCurve(data.equity_curve, data.trades.map((t) => t.date), "orb-equity-chart-wrap", "orb-equity-chart");
    renderOrbBacktestTrades(data.trades);
  } catch (e) {
    document.getElementById("orb-backtest-trades").textContent = "Backtest failed: " + e.message;
  } finally {
    btn.disabled = false;
    document.querySelectorAll("#orb-backtest-timeframe-row .tf-btn").forEach((b) => { b.disabled = false; });
    loading.style.display = "none";
  }
});

document.getElementById("orb-timeframe-row").addEventListener("click", async (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#orb-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  await apiPost("/api/orb/timeframe", { timeframe: btn.dataset.tf });
});

document.getElementById("orb-chart-view-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#orb-chart-view-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  orbChartViewTimeframe = btn.dataset.viewTf;
  refreshOrbChart();
});

document.getElementById("orb-enable-btn").addEventListener("click", async () => {
  const next = !orbEnabled;
  const msg = next
    ? "Enable the ORB strategy? It will auto-fire orders through the order bot on a detected opening-range " +
      "breakout (simulated only while dry-run is on)."
    : "Disable the ORB strategy? Any already-open position will still be monitored for stop-loss/EOD square-off.";
  if (!confirm(msg)) return;
  await apiPost("/api/orb/enable", { enabled: next });
  refreshOrbStatus();
});

document.getElementById("orb-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("orb-max-trades-status");
  const value = parseInt(document.getElementById("orb-max-trades").value, 10);
  try {
    await apiPost("/api/orb/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

wireIndicatorToggles("orb-indicator-toggles", "orb-chart-container", "orb-rsi-pane", "orb-macd-pane", "orb-adx-pane");
setupChartFullscreen("orb-chart-panel", "orb-chart-fullscreen-btn", "orb-chart-view-switch");
wireChartTypeSelector("orb-chart-type", "orb-chart-container");
wireDrawingToolbar("orb-draw-tools", "orb-chart-container");

pollWhileVisible("orb", refreshOrbStatus, ORB_REFRESH_MS);
pollWhileVisible("orb", refreshOrbSignals, ORB_REFRESH_MS * 2);
pollWhileVisible("orb", refreshOrbChart, ORB_REFRESH_MS * 2);
