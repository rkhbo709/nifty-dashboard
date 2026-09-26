const VWAP_SLOPE_STRATEGY_REFRESH_MS = 10000;
let vwapSlopeEnabled = false;

function renderVwapSlopePositions(positions) {
  const el = document.getElementById("vwap-slope-positions");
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

async function refreshVwapSlopeStatus() {
  try {
    const status = await apiGet("/api/vwap-slope-strategy/status");
    vwapSlopeEnabled = status.enabled;

    const label = document.getElementById("vwap-slope-enable-label");
    label.textContent = `VWAP+Slope: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("vwap-slope-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    document.getElementById("vwap-slope-open-positions-count").textContent = status.positions.length;
    renderVwapSlopePositions(status.positions);

    document.getElementById("vwap-slope-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("vwap-slope-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("vwap-slope-open-positions-count").textContent = "Unavailable";
  }
}

async function refreshVwapSlopeSignals() {
  const el = document.getElementById("vwap-slope-events");
  try {
    const events = await apiGet("/api/vwap-slope-strategy/signals?limit=50");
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
          <td>${pointsText}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr><th>Time</th><th>Event</th><th>Dir</th><th>Reason</th><th>Points</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Event log unavailable";
  }
}

document.getElementById("vwap-slope-enable-btn").addEventListener("click", async () => {
  const next = !vwapSlopeEnabled;
  const msg = next
    ? "Enable the VWAP+Slope strategy? It only ever PAPER-trades (simulated fills, no real order ever " +
      "placed) regardless of the app-wide dry-run setting - safe to enable."
    : "Disable the VWAP+Slope strategy? Any already-open paper position will still be monitored for stop/target/EOD.";
  if (!confirm(msg)) return;
  await apiPost("/api/vwap-slope-strategy/enable", { enabled: next });
  refreshVwapSlopeStatus();
});

document.getElementById("vwap-slope-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("vwap-slope-max-trades-status");
  const value = parseInt(document.getElementById("vwap-slope-max-trades").value, 10);
  try {
    await apiPost("/api/vwap-slope-strategy/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("vwap-slope", refreshVwapSlopeStatus, VWAP_SLOPE_STRATEGY_REFRESH_MS);
pollWhileVisible("vwap-slope", refreshVwapSlopeSignals, VWAP_SLOPE_STRATEGY_REFRESH_MS * 2);
