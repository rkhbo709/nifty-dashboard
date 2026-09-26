const SMC_REFRESH_MS = 10000;
let smcEnabled = false;
let smcChartViewTimeframe = "";

function renderSmcPositions(positions) {
  const el = document.getElementById("smc-positions");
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

async function refreshSmcStatus() {
  try {
    const status = await apiGet("/api/smc/status");
    smcEnabled = status.enabled;

    const label = document.getElementById("smc-enable-label");
    label.textContent = `SMC: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("smc-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    document.querySelectorAll("#smc-bias-timeframe-row .tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === status.bias_timeframe);
    });
    document.querySelectorAll("#smc-entry-timeframe-row .tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tf === status.entry_timeframe);
    });

    document.getElementById("smc-open-positions-count").textContent = status.positions.length;
    renderSmcPositions(status.positions);

    document.getElementById("smc-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("smc-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("smc-open-positions-count").textContent = "Unavailable";
  }
}

async function refreshSmcChart() {
  const statusEl = document.getElementById("smc-chart-empty");
  const optionStatusEl = document.getElementById("smc-option-chart-empty");
  try {
    const query = smcChartViewTimeframe ? `?view_timeframe=${smcChartViewTimeframe}` : "";
    const data = await apiGet(`/api/smc/chart${query}`);
    const rendered = renderPriceVwapChart("smc-chart-container", data);
    statusEl.textContent = rendered ? "" : "No candles yet today.";
    refreshVisibleIndicators("smc-indicator-toggles", "smc-chart-container", "smc-rsi-pane", "smc-macd-pane", "smc-adx-pane");

    const optionRendered = renderOptionChart("smc-option-chart-container", data.option);
    optionStatusEl.textContent = optionRendered ? "" : "No open position right now.";
  } catch (e) {
    statusEl.textContent = "Chart unavailable: " + e.message;
    optionStatusEl.textContent = "";
  }
}

function _smcCritCell(value) {
  if (value === undefined) return "<td>–</td>";
  return `<td class="${value ? "crit-yes" : "crit-no"}">${value ? "Yes" : "No"}</td>`;
}

async function refreshSmcSignals() {
  const el = document.getElementById("smc-signals");
  try {
    const signals = await apiGet("/api/smc/signals?limit=20");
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
          ${_smcCritCell(criteria.liquidity_sweep)}
          ${_smcCritCell(criteria.choch)}
          ${_smcCritCell(criteria.order_block_or_fvg)}
          ${_smcCritCell(criteria.premium_discount)}
          ${_smcCritCell(criteria.retest_confirmed)}
          <td>${s.reason || ""}</td>
          <td>${s.detail || ""}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Event</th><th>Dir</th><th>Sweep</th><th>CHoCH</th><th>OB/FVG</th><th>Prem/Disc</th><th>Retest</th><th>Reason</th><th>Detail</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Signal log unavailable";
  }
}

document.getElementById("smc-bias-timeframe-row").addEventListener("click", async (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#smc-bias-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  await apiPost("/api/smc/bias-timeframe", { timeframe: btn.dataset.tf });
});

document.getElementById("smc-entry-timeframe-row").addEventListener("click", async (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#smc-entry-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  await apiPost("/api/smc/entry-timeframe", { timeframe: btn.dataset.tf });
});

document.getElementById("smc-chart-view-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#smc-chart-view-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  smcChartViewTimeframe = btn.dataset.viewTf;
  refreshSmcChart();
});

document.getElementById("smc-enable-btn").addEventListener("click", async () => {
  const next = !smcEnabled;
  const msg = next
    ? "Enable the SMC strategy? It will auto-fire orders through the order bot on a detected " +
      "liquidity-sweep + CHoCH + order-block/FVG retest setup (simulated only while dry-run is on)."
    : "Disable the SMC strategy? Any already-open position will still be monitored for stop-loss/EOD square-off.";
  if (!confirm(msg)) return;
  await apiPost("/api/smc/enable", { enabled: next });
  refreshSmcStatus();
});

document.getElementById("smc-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("smc-max-trades-status");
  const value = parseInt(document.getElementById("smc-max-trades").value, 10);
  try {
    await apiPost("/api/smc/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

wireIndicatorToggles("smc-indicator-toggles", "smc-chart-container", "smc-rsi-pane", "smc-macd-pane", "smc-adx-pane");
setupChartFullscreen("smc-chart-panel", "smc-chart-fullscreen-btn", "smc-chart-view-switch");
wireChartTypeSelector("smc-chart-type", "smc-chart-container");
wireDrawingToolbar("smc-draw-tools", "smc-chart-container");

pollWhileVisible("smc", refreshSmcStatus, SMC_REFRESH_MS);
pollWhileVisible("smc", refreshSmcSignals, SMC_REFRESH_MS * 2);
pollWhileVisible("smc", refreshSmcChart, SMC_REFRESH_MS * 2);

// --- Backtest subtab ---

let selectedSmcBiasTimeframe = "15m";
let selectedSmcEntryTimeframe = "5m";

function _smcBtCriteriaCell(passed) {
  return `<td class="${passed ? "crit-yes" : "crit-no"}">${passed ? "Yes" : "No"}</td>`;
}

function renderSmcBacktestTrades(trades) {
  const el = document.getElementById("smc-backtest-trades");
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
        ${_smcBtCriteriaCell(c.liquidity_sweep)}
        ${_smcBtCriteriaCell(c.choch)}
        ${_smcBtCriteriaCell(c.premium_discount)}
      </tr>`;
    })
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Time</th><th>Dir</th><th>Option (delta)</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Points</th>
      <th>Premium SL</th><th>Premium TP</th><th>Sweep</th><th>CHoCH</th><th>Prem/Disc</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

document.getElementById("smc-backtest-bias-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedSmcBiasTimeframe = btn.dataset.tf;
  document.querySelectorAll("#smc-backtest-bias-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("smc-backtest-entry-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedSmcEntryTimeframe = btn.dataset.tf;
  document.querySelectorAll("#smc-backtest-entry-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("smc-backtest-run-btn").addEventListener("click", async () => {
  const btn = document.getElementById("smc-backtest-run-btn");
  const loading = document.getElementById("smc-backtest-loading");

  btn.disabled = true;
  document.querySelectorAll("#smc-backtest-bias-timeframe-row .tf-btn, #smc-backtest-entry-timeframe-row .tf-btn")
    .forEach((b) => { b.disabled = true; });
  loading.style.display = "block";
  loading.textContent = `Running ${selectedSmcBiasTimeframe}/${selectedSmcEntryTimeframe} SMC backtest over the last 7 days (can take a couple of minutes)…`;

  try {
    const data = await apiGet(
      `/api/smc/backtest?bias_timeframe=${selectedSmcBiasTimeframe}&entry_timeframe=${selectedSmcEntryTimeframe}&days=7`
    );

    document.getElementById("smc-backtest-summary").style.display = "grid";
    document.getElementById("smc-bt-total-trades").textContent = data.total_trades;
    document.getElementById("smc-bt-win-rate").textContent =
      data.win_rate === null ? "–" : data.win_rate.toFixed(1) + "%";

    const totalPointsEl = document.getElementById("smc-bt-total-points");
    totalPointsEl.textContent = (data.total_points >= 0 ? "+" : "") + data.total_points.toFixed(2);
    totalPointsEl.className = "stat-value " + (data.total_points >= 0 ? "good" : "critical");

    document.getElementById("smc-bt-avg-win-loss").textContent =
      `${data.avg_win === null ? "–" : "+" + data.avg_win.toFixed(2)} / ${data.avg_loss === null ? "–" : data.avg_loss.toFixed(2)}`;

    document.getElementById("smc-bt-days-with-data").textContent = `${data.trading_days_with_data} / ${data.days}`;
    document.getElementById("smc-bt-expiry-used").textContent =
      data.expiry ? `Expiry: ${data.expiry} (${data.expiry_type})` : "No option chain resolved";

    renderEquityCurve(data.equity_curve, data.trades.map((t) => t.date), "smc-equity-chart-wrap", "smc-equity-chart");
    renderSmcBacktestTrades(data.trades);
  } catch (e) {
    document.getElementById("smc-backtest-trades").textContent = "Backtest failed: " + e.message;
  } finally {
    btn.disabled = false;
    document.querySelectorAll("#smc-backtest-bias-timeframe-row .tf-btn, #smc-backtest-entry-timeframe-row .tf-btn")
      .forEach((b) => { b.disabled = false; });
    loading.style.display = "none";
  }
});
