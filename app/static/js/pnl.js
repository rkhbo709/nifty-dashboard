// Activity & P&L tab: daily/weekly/monthly/yearly rollups plus a reason
// breakdown ("why we win/lose"), both from /api/pnl/summary (exit events
// only). The chronological activity feed - every event from all four
// strategies (VWAP/ORB/SMC/Straddle: entries, skips, failures, AND exits,
// with exit rows enriched with the option's own tradingsymbol, entry/exit
// value, and entry delta - None for Straddle/Iron Condor, no single delta
// across multiple legs, see app.services.pnl_report) - lives on the Overview
// tab instead (see refreshActivityFeed below), fetching each strategy's own
// raw event log directly, same as the old Log tab did.
const PNL_REFRESH_MS = 30000;
let pnlSelectedPeriod = "daily";
let pnlPaperSelectedPeriod = "daily";
let pnlLastSummary = null;

function _pnlFmtPnl(value) {
  const sign = value >= 0 ? "+" : "";
  return sign + value.toFixed(2);
}

function _pnlCellClass(value) {
  return value >= 0 ? "good" : "critical";
}

function renderPnlRollup(rollup, tableElId = "pnl-rollup-table", emptyElId = "pnl-rollup-empty") {
  const el = document.getElementById(tableElId);
  const emptyEl = document.getElementById(emptyElId);
  if (!rollup || !rollup.length) {
    el.innerHTML = "";
    emptyEl.textContent = "No closed trades yet for this period.";
    return;
  }
  emptyEl.textContent = "";

  const rows = rollup
    .map((r) => `<tr>
      <td>${r.period_label}</td>
      <td>${r.trade_count}</td>
      <td>${r.wins}</td>
      <td>${r.losses}</td>
      <td>${r.win_rate === null ? "–" : r.win_rate.toFixed(1) + "%"}</td>
      <td class="${_pnlCellClass(r.net_points)}">${_pnlFmtPnl(r.net_points)}</td>
      <td class="${_pnlCellClass(r.net_pnl_inr)}">₹${_pnlFmtPnl(r.net_pnl_inr)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Period</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win rate</th><th>Net points</th><th>Net ₹</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderPnlReasonBreakdown(byReason, tableElId = "pnl-reason-table") {
  const el = document.getElementById(tableElId);
  if (!byReason || !byReason.length) {
    el.textContent = "No closed trades yet.";
    return;
  }
  const rows = byReason
    .map((r) => `<tr>
      <td>${r.reason}</td>
      <td>${r.trade_count}</td>
      <td>${r.wins}</td>
      <td>${r.losses}</td>
      <td>${r.win_rate === null ? "–" : r.win_rate.toFixed(1) + "%"}</td>
      <td class="${_pnlCellClass(r.net_points)}">${_pnlFmtPnl(r.net_points)}</td>
      <td class="${_pnlCellClass(r.net_pnl_inr)}">₹${_pnlFmtPnl(r.net_pnl_inr)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Exit reason</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win rate</th><th>Net points</th><th>Net ₹</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderPnlStrategyBreakdown(byStrategy, tableElId = "pnl-strategy-table") {
  const el = document.getElementById(tableElId);
  if (!byStrategy || !byStrategy.length) {
    el.textContent = "No closed trades yet.";
    return;
  }
  const rows = byStrategy
    .map((r) => `<tr>
      <td>${r.strategy}</td>
      <td>${r.trade_count}</td>
      <td>${r.wins}</td>
      <td>${r.losses}</td>
      <td>${r.win_rate === null ? "–" : r.win_rate.toFixed(1) + "%"}</td>
      <td class="${_pnlCellClass(r.net_points)}">${_pnlFmtPnl(r.net_points)}</td>
      <td class="${_pnlCellClass(r.net_pnl_inr)}">₹${_pnlFmtPnl(r.net_pnl_inr)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Strategy</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win rate</th><th>Net points</th><th>Net ₹</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderPnlStrategyReasonBreakdown(byStrategyReason, tableElId = "pnl-strategy-reason-table") {
  const el = document.getElementById(tableElId);
  if (!byStrategyReason || !byStrategyReason.length) {
    el.textContent = "No closed trades yet.";
    return;
  }
  const rows = byStrategyReason
    .map((r) => `<tr>
      <td>${r.strategy}</td>
      <td>${r.reason}</td>
      <td>${r.trade_count}</td>
      <td>${r.wins}</td>
      <td>${r.losses}</td>
      <td>${r.win_rate === null ? "–" : r.win_rate.toFixed(1) + "%"}</td>
      <td class="${_pnlCellClass(r.net_points)}">${_pnlFmtPnl(r.net_points)}</td>
      <td class="${_pnlCellClass(r.net_pnl_inr)}">₹${_pnlFmtPnl(r.net_pnl_inr)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Strategy</th><th>Exit reason</th><th>Trades</th><th>Wins</th><th>Losses</th><th>Win rate</th><th>Net points</th><th>Net ₹</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function _pnlStrategyTag(strategy, tagClass) {
  return `<span class="strategy-tag ${tagClass}">${strategy}</span>`;
}

// Exit-only fields (option/entry/exit/delta) - same shape as
// app.services.pnl_report.normalize_trade, computed client-side here since
// the activity feed needs every event, not just exits (see module comment).
function _positionFields(event) {
  const position = event.position || {};
  if (position.legs) {
    return {
      option_label: position.legs.map((l) => l.tradingsymbol).join(", "),
      entry_value: position.entry_credit,
      exit_value: event.exit_cost,
      delta: null,
    };
  }
  return {
    option_label: position.option_tradingsymbol || null,
    entry_value: position.entry_price,
    exit_value: event.exit_price,
    delta: position.entry_delta,
  };
}

function _activityRow(event, strategyLabel, tagClass) {
  const position = event.position || {};
  const signal = event.signal || {};
  const detail = position.direction || position.structure || signal.direction || event.decision || "";
  const isExit = event.event === "exit" && event.points != null && event.pnl_inr != null;
  const fields = isExit ? _positionFields(event) : {};
  return {
    logged_at: event.logged_at,
    strategy: strategyLabel,
    tag: tagClass,
    event: event.event || event.decision || "",
    detail,
    reason: event.reason || "",
    option_label: isExit ? fields.option_label : null,
    entry_value: isExit ? fields.entry_value : null,
    exit_value: isExit ? fields.exit_value : null,
    delta: isExit ? fields.delta : null,
    points: isExit ? event.points : null,
    pnl_inr: isExit ? event.pnl_inr : null,
  };
}

function _fmtCell(value, decimals) {
  return value == null ? "–" : value.toFixed(decimals);
}

function renderActivityFeed(rows) {
  const el = document.getElementById("pnl-trades-table");
  if (!rows.length) {
    el.textContent = "No strategy activity yet.";
    return;
  }
  const rowsHtml = rows
    .map((r) => `<tr>
      <td>${r.logged_at || ""}</td>
      <td>${_pnlStrategyTag(r.strategy, r.tag)}</td>
      <td>${r.event}</td>
      <td>${r.detail}</td>
      <td>${r.reason}</td>
      <td>${r.option_label || "–"}</td>
      <td>${_fmtCell(r.entry_value, 2)}</td>
      <td>${_fmtCell(r.exit_value, 2)}</td>
      <td>${_fmtCell(r.delta, 3)}</td>
      <td class="${r.points == null ? "" : _pnlCellClass(r.points)}">${r.points == null ? "–" : _pnlFmtPnl(r.points)}</td>
      <td class="${r.pnl_inr == null ? "" : _pnlCellClass(r.pnl_inr)}">${r.pnl_inr == null ? "–" : "₹" + _pnlFmtPnl(r.pnl_inr)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Time</th><th>Strategy</th><th>Event</th><th>Detail</th><th>Reason</th>
      <th>Option</th><th>Entry</th><th>Exit</th><th>Delta</th><th>Points</th><th>₹ P&amp;L</th>
    </tr></thead>
    <tbody>${rowsHtml}</tbody>
  </table>`;
}

async function refreshPnlReport() {
  try {
    const summary = await apiGet("/api/pnl/summary");
    pnlLastSummary = summary;
    renderPnlRollup(summary[pnlSelectedPeriod]);
    renderPnlReasonBreakdown(summary.by_reason);
    renderPnlStrategyBreakdown(summary.by_strategy);
    renderPnlStrategyReasonBreakdown(summary.by_strategy_reason);
    const paper = summary.paper || {};
    renderPnlRollup(paper[pnlPaperSelectedPeriod], "pnl-paper-rollup-table", "pnl-paper-rollup-empty");
    renderPnlReasonBreakdown(paper.by_reason, "pnl-paper-reason-table");
    renderPnlStrategyBreakdown(paper.by_strategy, "pnl-paper-strategy-table");
    renderPnlStrategyReasonBreakdown(paper.by_strategy_reason, "pnl-paper-strategy-reason-table");
  } catch (e) {
    document.getElementById("pnl-rollup-empty").textContent = "P&L report unavailable: " + e.message;
  }
}

async function refreshActivityFeed() {
  try {
    const [vwapSignals, orbSignals, smcSignals, straddleEvents] = await Promise.all([
      apiGet("/api/strategy/signals?limit=50"),
      apiGet("/api/orb/signals?limit=50"),
      apiGet("/api/smc/signals?limit=50"),
      apiGet("/api/straddle/events?limit=50"),
    ]);
    const rows = [
      ...vwapSignals.map((e) => _activityRow(e, "VWAP", "tag-vwap")),
      ...orbSignals.map((e) => _activityRow(e, "ORB", "tag-orb")),
      ...smcSignals.map((e) => _activityRow(e, "SMC", "tag-smc")),
      ...straddleEvents.map((e) => _activityRow(e, "Straddle", "tag-straddle")),
    ].sort((a, b) => (a.logged_at < b.logged_at ? 1 : a.logged_at > b.logged_at ? -1 : 0));
    renderActivityFeed(rows);
  } catch (e) {
    document.getElementById("pnl-trades-table").textContent = "Activity feed unavailable: " + e.message;
  }
}

document.getElementById("pnl-period-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  pnlSelectedPeriod = btn.dataset.period;
  document.querySelectorAll("#pnl-period-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  if (pnlLastSummary) renderPnlRollup(pnlLastSummary[pnlSelectedPeriod]);
});

document.getElementById("pnl-paper-period-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  pnlPaperSelectedPeriod = btn.dataset.period;
  document.querySelectorAll("#pnl-paper-period-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  if (pnlLastSummary) {
    renderPnlRollup((pnlLastSummary.paper || {})[pnlPaperSelectedPeriod], "pnl-paper-rollup-table", "pnl-paper-rollup-empty");
  }
});

pollWhileVisible("pnl", refreshPnlReport, PNL_REFRESH_MS);
pollWhileVisible("overview", refreshActivityFeed, PNL_REFRESH_MS);
