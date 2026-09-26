const FUTURE_STRATEGY_REFRESH_MS = 10000;
let futureStrategyEnabled = false;

async function refreshFutureStrategyStatus() {
  try {
    const status = await apiGet("/api/future-strategy/status");
    futureStrategyEnabled = status.enabled;

    const label = document.getElementById("future-enable-label");
    label.textContent = `Future Strategy: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("future-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("future-position-status");
    const levelsEl = document.getElementById("future-levels");

    if (status.positions.length) {
      const p = status.positions[0];
      positionEl.textContent = `OPEN (${p.direction})`;
      positionEl.className = "stat-value " + (p.direction === "LONG" ? "good" : "critical");
      levelsEl.textContent = `${p.entry_price.toFixed(2)} / ${p.stop_loss.toFixed(2)} / ${p.target.toFixed(2)}`;
    } else {
      positionEl.textContent = "None";
      positionEl.className = "stat-value muted";
      levelsEl.textContent = "–";
    }

    document.getElementById("future-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("future-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("future-position-status").textContent = "Unavailable";
  }
}

async function refreshFutureStrategySignals() {
  const el = document.getElementById("future-events");
  try {
    const events = await apiGet("/api/future-strategy/signals?limit=50");
    if (!events.length) {
      el.textContent = "No events yet.";
      return;
    }
    const rows = events
      .map((e) => {
        const dir = e.signal ? e.signal.direction : (e.position ? e.position.direction : "");
        const pointsText = e.points !== undefined && e.points !== null
          ? `<span class="${e.points >= 0 ? "good" : "critical"}">${e.points >= 0 ? "+" : ""}${e.points.toFixed(2)}</span>`
          : "";
        return `<tr>
          <td>${e.logged_at || ""}</td>
          <td>${e.event}</td>
          <td class="${dir === "LONG" ? "good" : dir === "SHORT" ? "critical" : ""}">${dir}</td>
          <td>${e.reason || ""}</td>
          <td>${e.detail || ""}</td>
          <td>${pointsText}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr><th>Time</th><th>Event</th><th>Dir</th><th>Reason</th><th>Detail</th><th>Points</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Event log unavailable";
  }
}

document.getElementById("future-enable-btn").addEventListener("click", async () => {
  const next = !futureStrategyEnabled;
  const msg = next
    ? "Enable the Future strategy? It only ever PAPER-trades (simulated fills, no real order ever placed) " +
      "regardless of the app-wide dry-run setting - safe to enable."
    : "Disable the Future strategy? Any already-open paper position will still be monitored for stop/target/EOD.";
  if (!confirm(msg)) return;
  await apiPost("/api/future-strategy/enable", { enabled: next });
  refreshFutureStrategyStatus();
});

document.getElementById("future-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("future-max-trades-status");
  const value = parseInt(document.getElementById("future-max-trades").value, 10);
  try {
    await apiPost("/api/future-strategy/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("future", refreshFutureStrategyStatus, FUTURE_STRATEGY_REFRESH_MS);
pollWhileVisible("future", refreshFutureStrategySignals, FUTURE_STRATEGY_REFRESH_MS * 2);
