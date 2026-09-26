const STRADDLE_REFRESH_MS = 10000;
let straddleEnabled = false;
let selectedStraddleBacktestTimeframe = "5m";

function _structureLabel(structure) {
  return structure === "iron_condor" ? "Iron Condor" : "Straddle";
}

function _positionStrikeText(position) {
  if (position.structure === "iron_condor") {
    return `CE ${position.short_ce_strike}/${position.long_ce_strike} · PE ${position.short_pe_strike}/${position.long_pe_strike} · ${position.expiry} (${position.expiry_type})`;
  }
  return `${position.strike} · ${position.expiry} (${position.expiry_type})`;
}

function _renderCurrentRegime(regime) {
  const decisionEl = document.getElementById("straddle-current-regime");
  const detailEl = document.getElementById("straddle-regime-detail");

  if (!regime || regime.decision === null || regime.decision === undefined) {
    decisionEl.textContent = "Unavailable";
    decisionEl.className = "stat-value muted";
    detailEl.textContent = regime && regime.reason ? `(${regime.reason})` : "–";
    return;
  }

  const labels = { straddle: "Straddle", iron_condor: "Iron Condor", skip: "Skip (trending)" };
  decisionEl.textContent = labels[regime.decision] || regime.decision;
  decisionEl.className = "stat-value " + (regime.decision === "skip" ? "critical" : "good");

  const adxText = regime.adx !== null && regime.adx !== undefined ? regime.adx.toFixed(1) : "–";
  const vixText = regime.vix !== null && regime.vix !== undefined ? regime.vix.toFixed(2) : "–";
  const ivRankText = regime.iv_rank !== null && regime.iv_rank !== undefined ? regime.iv_rank.toFixed(0) + "%" : "–";
  detailEl.textContent = `${adxText} / ${vixText} / ${ivRankText}`;
}

function _renderPreviewStrikes(strikes) {
  const rowEl = document.getElementById("straddle-preview-strikes-row");
  const textEl = document.getElementById("straddle-preview-strikes");

  if (!strikes) {
    rowEl.style.display = "none";
    return;
  }
  rowEl.style.display = "grid";
  textEl.textContent = strikes.structure === "iron_condor"
    ? `SELL ${strikes.short_ce_tradingsymbol} (${strikes.short_ce_strike}) + SELL ${strikes.short_pe_tradingsymbol} ` +
      `(${strikes.short_pe_strike}) · BUY ${strikes.long_ce_tradingsymbol} (${strikes.long_ce_strike}) + ` +
      `BUY ${strikes.long_pe_tradingsymbol} (${strikes.long_pe_strike}) · ${strikes.expiry} (${strikes.expiry_type})`
    : `SELL ${strikes.ce_tradingsymbol} (${strikes.ce_strike}) + SELL ${strikes.pe_tradingsymbol} ` +
      `(${strikes.pe_strike}) · ${strikes.expiry} (${strikes.expiry_type})`;
}

async function refreshStraddleStatus() {
  try {
    const status = await apiGet("/api/straddle/status");
    straddleEnabled = status.enabled;

    const label = document.getElementById("straddle-enable-label");
    label.textContent = `Straddle: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("straddle-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("straddle-position-status");
    const strikeEl = document.getElementById("straddle-strike");
    const creditCostEl = document.getElementById("straddle-credit-cost");

    if (status.position) {
      positionEl.textContent = `OPEN (${_structureLabel(status.position.structure)})`;
      positionEl.className = "stat-value critical";
      strikeEl.textContent = _positionStrikeText(status.position);
      const costText = status.current_cost === null || status.current_cost === undefined
        ? "–" : status.current_cost.toFixed(2);
      creditCostEl.textContent = `${status.position.entry_credit.toFixed(2)} / ${costText}`;
    } else {
      positionEl.textContent = "None";
      positionEl.className = "stat-value muted";
      strikeEl.textContent = "–";
      creditCostEl.textContent = "–";
    }

    document.getElementById("straddle-rolls-today").textContent = status.rolls_today;
    _renderCurrentRegime(status.current_regime);
    _renderPreviewStrikes(status.preview_strikes);
  } catch (e) {
    document.getElementById("straddle-position-status").textContent = "Unavailable";
  }
}

async function refreshStraddleEvents() {
  const el = document.getElementById("straddle-events");
  try {
    const events = await apiGet("/api/straddle/events?limit=20");
    if (!events.length) {
      el.textContent = "No events yet.";
      return;
    }
    const rows = events
      .map((e) => {
        const structure = e.position ? _structureLabel(e.position.structure) : (e.decision || "");
        const adx = e.adx !== undefined && e.adx !== null ? e.adx.toFixed(1) : "";
        const ivRank = e.iv_rank !== undefined && e.iv_rank !== null ? e.iv_rank.toFixed(0) : "";
        return `<tr>
          <td>${e.logged_at || ""}</td>
          <td>${e.event}</td>
          <td>${e.reason || ""}</td>
          <td>${e.detail || ""}</td>
          <td>${structure}</td>
          <td>${adx}</td>
          <td>${ivRank}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr><th>Time</th><th>Event</th><th>Reason</th><th>Detail</th><th>Structure</th><th>ADX</th><th>IV Rank</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Event log unavailable";
  }
}

function renderStraddleBacktestTrades(trades) {
  const el = document.getElementById("straddle-backtest-trades");
  if (!trades.length) {
    el.textContent = "No trades in this period.";
    return;
  }
  const rows = trades
    .map((t) => {
      const cls = t.points >= 0 ? "good" : "critical";
      const sign = t.points >= 0 ? "+" : "";
      return `<tr>
        <td>${t.trade_date}</td>
        <td>${_structureLabel(t.structure)}</td>
        <td>${t.entry_time}</td>
        <td>${t.exit_time}</td>
        <td>${t.entry_credit.toFixed(2)}</td>
        <td>${t.exit_cost.toFixed(2)}</td>
        <td>${t.reason}</td>
        <td class="${cls}">${sign}${t.points.toFixed(2)}</td>
      </tr>`;
    })
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Date</th><th>Structure</th><th>Entry time</th><th>Exit time</th>
      <th>Credit</th><th>Cost to close</th><th>Reason</th><th>Points</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

document.getElementById("straddle-enable-btn").addEventListener("click", async () => {
  const next = !straddleEnabled;
  const msg = next
    ? "Enable the short straddle strategy? It WRITES options (sells both a CE and PE) - the loss on " +
      "whichever side moves against it is large/undefined, bounded only by the roll/stop-loss logic. " +
      "It will auto-fire orders through the order bot (simulated only while dry-run is on)."
    : "Disable the straddle strategy? Any already-open position will still be monitored for roll/stop-loss/EOD.";
  if (!confirm(msg)) return;
  await apiPost("/api/straddle/enable", { enabled: next });
  refreshStraddleStatus();
});

document.getElementById("straddle-backtest-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedStraddleBacktestTimeframe = btn.dataset.tf;
  document.querySelectorAll("#straddle-backtest-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("straddle-backtest-run-btn").addEventListener("click", async () => {
  const btn = document.getElementById("straddle-backtest-run-btn");
  const loading = document.getElementById("straddle-backtest-loading");

  btn.disabled = true;
  document.querySelectorAll("#straddle-backtest-timeframe-row .tf-btn").forEach((b) => { b.disabled = true; });
  loading.style.display = "block";
  loading.textContent = `Running ${selectedStraddleBacktestTimeframe} straddle backtest over the last 7 days (can take a couple of minutes)…`;

  try {
    const data = await apiGet(`/api/straddle/backtest?timeframe=${selectedStraddleBacktestTimeframe}&days=7`);

    document.getElementById("straddle-backtest-summary").style.display = "grid";
    document.getElementById("straddle-bt-total-trades").textContent = data.total_trades;
    document.getElementById("straddle-bt-win-rate").textContent =
      data.win_rate === null ? "–" : data.win_rate.toFixed(1) + "%";

    const totalPointsEl = document.getElementById("straddle-bt-total-points");
    totalPointsEl.textContent = (data.total_points >= 0 ? "+" : "") + data.total_points.toFixed(2);
    totalPointsEl.className = "stat-value " + (data.total_points >= 0 ? "good" : "critical");

    document.getElementById("straddle-bt-avg-win-loss").textContent =
      `${data.avg_win === null ? "–" : "+" + data.avg_win.toFixed(2)} / ${data.avg_loss === null ? "–" : data.avg_loss.toFixed(2)}`;

    document.getElementById("straddle-bt-days-with-data").textContent =
      `${data.trading_days_with_data} / ${data.days} (${data.skipped_days} skipped - trending)`;
    document.getElementById("straddle-bt-expiry-used").textContent =
      data.expiry ? `Expiry: ${data.expiry} (${data.expiry_type})` : "No option chain resolved";

    renderEquityCurve(data.equity_curve, data.trades.map((t) => t.entry_time), "straddle-equity-chart-wrap", "straddle-equity-chart");
    renderStraddleBacktestTrades(data.trades);
  } catch (e) {
    document.getElementById("straddle-backtest-trades").textContent = "Backtest failed: " + e.message;
  } finally {
    btn.disabled = false;
    document.querySelectorAll("#straddle-backtest-timeframe-row .tf-btn").forEach((b) => { b.disabled = false; });
    loading.style.display = "none";
  }
});

pollWhileVisible("straddle", refreshStraddleStatus, STRADDLE_REFRESH_MS);
pollWhileVisible("straddle", refreshStraddleEvents, STRADDLE_REFRESH_MS * 2);
