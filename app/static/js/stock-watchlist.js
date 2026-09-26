// Signal-only stock watchlist tab: auto-scans the full wide universe
// (NIFTY 500 + sectors) once a day for Golden Cross/Death Cross (50/200
// SMA) and near-52-week-low reversal setups (app.services.stock_watchlist
// on the backend) - no manual stock picking, no real orders involved.
// value_swing signals (app.services.value_swing) live on their own "Value
// Swing" tab (see value-swing.js) - a fundamentals-screened scan over the
// same universe, so this endpoint excludes them (see routers/stock_watchlist.py).
const WATCHLIST_SIGNALS_REFRESH_MS = 10000;

function _strategyTagClass(strategy) {
  if (strategy === "golden_cross") return "tag-golden-cross";
  if (strategy === "death_cross") return "tag-death-cross";
  if (strategy === "near_low_reversal") return "tag-near-low";
  return "";
}

function _strategyLabel(strategy) {
  if (strategy === "golden_cross") return "GOLDEN CROSS";
  if (strategy === "death_cross") return "DEATH CROSS";
  if (strategy === "near_low_reversal") return "NEAR LOW";
  return strategy.toUpperCase();
}

function _outcomeCell(s) {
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

function _renderWatchlistSummary(stats) {
  document.getElementById("watchlist-total-signals").textContent = stats.total;
  document.getElementById("watchlist-resolved-count").textContent = stats.resolved;

  const winRateEl = document.getElementById("watchlist-win-rate");
  winRateEl.textContent = stats.resolved ? `${((stats.target_hits / stats.resolved) * 100).toFixed(0)}%` : "–";

  const netPointsEl = document.getElementById("watchlist-net-points");
  const sign = stats.net_points >= 0 ? "+" : "";
  netPointsEl.textContent = stats.resolved ? `${sign}${stats.net_points.toFixed(2)}` : "–";
  netPointsEl.className = "stat-value " + (stats.resolved ? (stats.net_points >= 0 ? "good" : "critical") : "");
}

async function refreshWatchlistSignals() {
  const el = document.getElementById("watchlist-signals-table");
  try {
    const { signals, stats } = await apiGet("/api/stock-watchlist/signals?limit=100");
    _renderWatchlistSummary(stats);
    if (!signals.length) {
      el.textContent = "No signals detected yet.";
      return;
    }
    const rowsHtml = signals
      .map((s) => `<tr>
        <td>${s.logged_at || ""}</td>
        <td>${s.symbol}</td>
        <td><span class="strategy-tag ${_strategyTagClass(s.strategy)}">${_strategyLabel(s.strategy)}</span></td>
        <td>${s.direction}</td>
        <td>${s.entry_price.toFixed(2)}</td>
        <td>${s.current_price == null ? "–" : s.current_price.toFixed(2)}</td>
        <td>${s.stop_loss.toFixed(2)}</td>
        <td>${s.target.toFixed(2)}</td>
        <td>${s.pe == null ? "–" : s.pe.toFixed(2)}</td>
        <td>${s.pb == null ? "–" : s.pb.toFixed(2)}</td>
        ${_outcomeCell(s)}
      </tr>`)
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Stock</th><th>Strategy</th><th>Direction</th><th>Entry</th><th>Current Price</th><th>Stop Loss</th><th>Target</th>
        <th>P/E</th><th>P/B</th>
        <th>Outcome</th><th>Net gain/loss</th><th>Exit time</th>
      </tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Watchlist signals unavailable";
  }
}

pollWhileVisible("watchlist", refreshWatchlistSignals, WATCHLIST_SIGNALS_REFRESH_MS);
