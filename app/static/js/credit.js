const CREDIT_REFRESH_MS = 10000;
let creditEnabled = false;

function _creditStrikesText(position) {
  return `SELL ${position.short_tradingsymbol} (${position.short_strike}) + BUY ${position.long_tradingsymbol} ` +
    `(${position.long_strike}) · ${position.expiry} (${position.expiry_type})`;
}

async function refreshCreditStatus() {
  try {
    const status = await apiGet("/api/credit/status");
    creditEnabled = status.enabled;

    const label = document.getElementById("credit-enable-label");
    label.textContent = `VWAP Credit: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("credit-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("credit-position-status");
    const strikesEl = document.getElementById("credit-strikes");
    const creditCostEl = document.getElementById("credit-credit-cost");
    const deltaEl = document.getElementById("credit-delta");

    if (status.position) {
      positionEl.textContent = `OPEN (${status.position.direction})`;
      positionEl.className = "stat-value critical";
      strikesEl.textContent = _creditStrikesText(status.position);
      const costText = status.current_cost === null || status.current_cost === undefined
        ? "–" : status.current_cost.toFixed(2);
      creditCostEl.textContent = `${status.position.entry_credit.toFixed(2)} / ${costText}`;
      const currentDeltaText = status.current_delta === null || status.current_delta === undefined
        ? "–" : Math.abs(status.current_delta).toFixed(3);
      deltaEl.textContent = `${Math.abs(status.position.entry_delta).toFixed(3)} / ${currentDeltaText}`;
    } else {
      positionEl.textContent = "None";
      positionEl.className = "stat-value muted";
      strikesEl.textContent = "–";
      creditCostEl.textContent = "–";
      deltaEl.textContent = "–";
    }

    document.getElementById("credit-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("credit-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("credit-position-status").textContent = "Unavailable";
  }
}

async function refreshCreditEvents() {
  const el = document.getElementById("credit-events");
  try {
    const events = await apiGet("/api/credit/events?limit=20");
    if (!events.length) {
      el.textContent = "No events yet.";
      return;
    }
    const rows = events
      .map((e) => {
        const pointsText = e.points !== undefined && e.points !== null
          ? `<span class="${e.points >= 0 ? "good" : "critical"}">${e.points >= 0 ? "+" : ""}${e.points.toFixed(2)}</span>`
          : "";
        return `<tr>
          <td>${e.logged_at || ""}</td>
          <td>${e.event}</td>
          <td>${e.reason || ""}</td>
          <td>${e.position ? e.position.direction : ""}</td>
          <td>${pointsText}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr><th>Time</th><th>Event</th><th>Reason</th><th>Direction</th><th>Points</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Event log unavailable";
  }
}

document.getElementById("credit-enable-btn").addEventListener("click", async () => {
  const next = !creditEnabled;
  const msg = next
    ? "Enable the VWAP Credit Spread strategy? It WRITES (sells) real options - a defined-risk credit " +
      "spread (short leg + protective long wing) whenever VWAP's own signal fires. It will auto-fire " +
      "orders through the order bot (simulated only while dry-run is on)."
    : "Disable the VWAP Credit Spread strategy? Any already-open position will still be monitored for stop/target/EOD.";
  if (!confirm(msg)) return;
  await apiPost("/api/credit/enable", { enabled: next });
  refreshCreditStatus();
});

document.getElementById("credit-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("credit-max-trades-status");
  const value = parseInt(document.getElementById("credit-max-trades").value, 10);
  try {
    await apiPost("/api/credit/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

document.getElementById("credit-clear-position-btn").addEventListener("click", async () => {
  const status = document.getElementById("credit-clear-position-status");
  if (!confirm("Clear the stale position? This is only for positions already closed at the broker.")) return;
  try {
    await apiPost("/api/credit/clear-position", {});
    status.textContent = "Position cleared. Refreshing...";
    setTimeout(refreshCreditStatus, 500);
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("credit", refreshCreditStatus, CREDIT_REFRESH_MS);
pollWhileVisible("credit", refreshCreditEvents, CREDIT_REFRESH_MS * 2);
