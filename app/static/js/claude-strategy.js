// Claude Strategy (Paper) tab: unlike every other paper strategy, Claude
// itself decides entry/exit/adjust - this tab surfaces its reasoning
// prominently, not just the resulting action.
const CLAUDE_STRATEGY_REFRESH_MS = 10000;
let claudeStrategyEnabled = false;

const CLAUDE_STRUCTURE_LABELS = {
  directional_option: "Directional Option", credit_spread: "Credit Spread", iron_condor: "Iron Condor",
  straddle: "Straddle", strangle: "Strangle", bull_call_spread: "Bull Call Spread",
  bear_put_spread: "Bear Put Spread", ratio_spread: "Ratio Spread", butterfly: "Butterfly",
  calendar_spread: "Calendar Spread", diagonal_spread: "Diagonal Spread",
};

function _claudeLegLots(leg) {
  // Positions opened before the 2026-08-10 lot_size field was added to each
  // leg won't have it yet (an already-open position at deploy time) - fall
  // back to showing the raw quantity rather than a NaN from dividing by an
  // undefined lot_size.
  return leg.lot_size ? Math.round(leg.quantity / leg.lot_size) : null;
}

function _claudeStructureLabel(position) {
  if (!position) return "";
  const name = CLAUDE_STRUCTURE_LABELS[position.structure] || position.structure;
  const dir = position.direction ? ` (${position.direction})` : " (neutral)";
  const legsSummary = (position.legs || [])
    .map((l) => {
      const lots = _claudeLegLots(l);
      return `${l.transaction_type} ${l.strike}${l.option_type}${lots != null ? ` x${lots}` : ` (qty ${l.quantity})`}`;
    })
    .join(", ");
  return `${name}${dir}${legsSummary ? " - " + legsSummary : ""}`;
}

function _claudeTotalLots(position) {
  const legs = position && position.legs;
  if (!legs || !legs.length) return "–";
  const perLeg = legs.map(_claudeLegLots);
  if (perLeg.some((n) => n == null)) return "unavailable (opened before lot tracking)";
  const allSame = perLeg.every((n) => n === perLeg[0]);
  return allSame ? `${perLeg[0]} lot${perLeg[0] === 1 ? "" : "s"} / leg` : perLeg.join(" / ") + " (per leg)";
}

function _fmtPnl(pnl) {
  if (pnl == null) return "–";
  const sign = pnl >= 0 ? "+" : "";
  return `${sign}₹${pnl.toFixed(2)}`;
}

async function refreshClaudeStrategyStatus() {
  try {
    const status = await apiGet("/api/claude-strategy/status");
    claudeStrategyEnabled = status.enabled;

    const label = document.getElementById("claude-strategy-enable-label");
    label.textContent = `Claude Strategy: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("claude-strategy-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("claude-strategy-position-status");
    const structureEl = document.getElementById("claude-strategy-structure");
    const reasoningEl = document.getElementById("claude-strategy-latest-reasoning");
    const pnlEl = document.getElementById("claude-strategy-pnl");

    const p = status.position;
    if (p) {
      positionEl.textContent = p.direction ? `OPEN (${p.direction})` : "OPEN (neutral)";
      positionEl.className = "stat-value " + (p.direction === "SHORT" ? "critical" : "good");
      structureEl.textContent = _claudeStructureLabel(p);
      const log = p.decision_log || [];
      const latest = log.length ? log[log.length - 1] : null;
      reasoningEl.textContent = latest ? `[${latest.action}] ${latest.reasoning || ""}` : "–";
      pnlEl.textContent = _fmtPnl(status.pnl_inr);
      pnlEl.className = "stat-value " + (status.pnl_inr == null ? "" : status.pnl_inr >= 0 ? "good" : "critical");
      document.getElementById("claude-strategy-lots").textContent = _claudeTotalLots(p);
    } else {
      positionEl.textContent = "None";
      positionEl.className = "stat-value muted";
      structureEl.textContent = "–";
      reasoningEl.textContent = "–";
      pnlEl.textContent = "–";
      pnlEl.className = "stat-value";
      document.getElementById("claude-strategy-lots").textContent = "–";
    }

    document.getElementById("claude-strategy-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("claude-strategy-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("claude-strategy-position-status").textContent = "Unavailable";
  }
}

async function refreshClaudeStrategyEvents() {
  const el = document.getElementById("claude-strategy-events");
  try {
    const events = await apiGet("/api/claude-strategy/events?limit=50");
    if (!events.length) {
      el.textContent = "No events yet.";
      return;
    }
    const rows = events
      .map((e) => {
        const pointsText = e.points !== undefined && e.points !== null
          ? `<span class="${e.points >= 0 ? "good" : "critical"}">${e.points >= 0 ? "+" : ""}${e.points.toFixed(2)}</span>`
          : "";
        const decision = e.decision || {};
        const reasoning = decision.reasoning || e.reasoning || "";
        return `<tr>
          <td>${e.logged_at || ""}</td>
          <td>${e.event}</td>
          <td>${decision.direction || (e.position ? e.position.direction : "") || ""}</td>
          <td>${decision.structure || (e.position ? e.position.structure : "") || ""}</td>
          <td>${e.reason || ""}</td>
          <td style="max-width:420px;white-space:pre-wrap">${_escapeHtml(reasoning)}</td>
          <td>${pointsText}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr><th>Time</th><th>Event</th><th>Dir</th><th>Structure</th><th>Reason</th><th>Reasoning</th><th>Points</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Event log unavailable";
  }
}

document.getElementById("claude-strategy-enable-btn").addEventListener("click", async () => {
  const next = !claudeStrategyEnabled;
  const msg = next
    ? "Enable the Claude strategy? It only ever PAPER-trades (simulated fills, no real order ever " +
      "placed) regardless of the app-wide dry-run setting - Claude decides entries/exits itself, " +
      "but a mechanical hard stop-loss always runs underneath as a backstop. Safe to enable."
    : "Disable the Claude strategy? Any already-open paper position will still be monitored (hard " +
      "stop-loss + re-consultation) until it closes.";
  if (!confirm(msg)) return;
  await apiPost("/api/claude-strategy/enable", { enabled: next });
  refreshClaudeStrategyStatus();
});

document.getElementById("claude-strategy-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("claude-strategy-max-trades-status");
  const value = parseInt(document.getElementById("claude-strategy-max-trades").value, 10);
  try {
    await apiPost("/api/claude-strategy/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("claude-strategy", refreshClaudeStrategyStatus, CLAUDE_STRATEGY_REFRESH_MS);
pollWhileVisible("claude-strategy", refreshClaudeStrategyEvents, CLAUDE_STRATEGY_REFRESH_MS * 2);
