// Value Swing tab: signal-only fundamentals + technical swing scan
// (app.services.value_swing on the backend) - a daily-bar scan across the
// full NIFTY 500 + sectors universe, entirely separate from the Watchlist
// tab's checkbox-selected VWAP/ORB/SMC signals (see stock-watchlist.js).
// No real orders involved.
const VALUE_SWING_SIGNALS_REFRESH_MS = 10000;

function _fundamentalsCell(s) {
  const pe = s.pe != null ? s.pe.toFixed(1) : "–";
  const pb = s.pb != null ? s.pb.toFixed(1) : "–";
  return `<td>P/E ${pe} · P/B ${pb}</td>`;
}

function _valueSwingOutcomeCell(s) {
  if (!s.outcome) {
    return `<td class="hint-text">Pending</td><td>–</td><td>–</td>`;
  }
  const cls = s.outcome === "target_hit" ? "good" : "critical";
  const label = s.outcome === "target_hit" ? "Target hit" : "Stop hit";
  const sign = s.points >= 0 ? "+" : "";
  return `
    <td class="${cls}">${label}</td>
    <td class="${cls}">${sign}${s.points.toFixed(2)}${s.points_pct != null ? ` (${sign}${s.points_pct.toFixed(2)}%)` : ""}</td>
    <td>${s.exit_date || ""}</td>
  `;
}

function _renderValueSwingSummary(signals) {
  const resolved = signals.filter((s) => s.outcome);
  const targetHits = resolved.filter((s) => s.outcome === "target_hit").length;
  const netPoints = resolved.reduce((sum, s) => sum + s.points, 0);

  document.getElementById("value-swing-total-signals").textContent = signals.length;
  document.getElementById("value-swing-resolved-count").textContent = resolved.length;

  const winRateEl = document.getElementById("value-swing-win-rate");
  winRateEl.textContent = resolved.length ? `${((targetHits / resolved.length) * 100).toFixed(0)}%` : "–";

  const netPointsEl = document.getElementById("value-swing-net-points");
  const sign = netPoints >= 0 ? "+" : "";
  netPointsEl.textContent = resolved.length ? `${sign}${netPoints.toFixed(2)}` : "–";
  netPointsEl.className = "stat-value " + (resolved.length ? (netPoints >= 0 ? "good" : "critical") : "");
}

async function refreshValueSwingSignals() {
  const el = document.getElementById("value-swing-signals-table");
  try {
    const { signals } = await apiGet("/api/value-swing/signals?limit=100");
    _renderValueSwingSummary(signals);
    if (!signals.length) {
      el.textContent = "No Value Swing signals detected yet.";
      return;
    }
    const rowsHtml = signals
      .map((s) => `<tr>
        <td>${s.logged_at || ""}</td>
        <td>${s.symbol}</td>
        <td>${s.direction}</td>
        <td>${s.entry_price.toFixed(2)}</td>
        <td>${s.current_price == null ? "–" : s.current_price.toFixed(2)}</td>
        <td>${s.stop_loss.toFixed(2)}</td>
        <td>${s.target.toFixed(2)}</td>
        ${_fundamentalsCell(s)}
        ${_valueSwingOutcomeCell(s)}
      </tr>`)
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Stock</th><th>Direction</th><th>Entry</th><th>Current Price</th><th>Stop Loss</th><th>Target</th>
        <th>Fundamentals</th><th>Outcome</th><th>Net gain/loss</th><th>Exit time</th>
      </tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Value Swing signals unavailable";
  }
}

pollWhileVisible("value-swing", refreshValueSwingSignals, VALUE_SWING_SIGNALS_REFRESH_MS);
