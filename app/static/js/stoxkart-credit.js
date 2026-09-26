const STOXKART_CREDIT_REFRESH_MS = 10000;
let stoxkartCreditEnabled = false;

function _stoxkartCreditStrikesText(position) {
  return `SELL token ${_escapeHtml(position.short_token)} (${position.short_strike}) + BUY token ` +
    `${_escapeHtml(position.long_token)} (${position.long_strike}) · ${position.expiry} (${position.expiry_type})`;
}

async function refreshStoxkartCreditStatus() {
  try {
    const status = await apiGet("/api/stoxkart-credit/status");
    stoxkartCreditEnabled = status.enabled;

    const label = document.getElementById("stoxkart-credit-enable-label");
    label.textContent = `Stoxkart Credit: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("stoxkart-credit-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("stoxkart-credit-position-status");
    const strikesEl = document.getElementById("stoxkart-credit-strikes");
    const creditCostEl = document.getElementById("stoxkart-credit-credit-cost");
    const deltaEl = document.getElementById("stoxkart-credit-delta");

    if (status.position) {
      positionEl.textContent = `OPEN (${status.position.direction})`;
      positionEl.className = "stat-value critical";
      strikesEl.textContent = _stoxkartCreditStrikesText(status.position);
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

    document.getElementById("stoxkart-credit-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("stoxkart-credit-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("stoxkart-credit-position-status").textContent = "Unavailable";
  }
}

async function refreshStoxkartCreditEvents() {
  const el = document.getElementById("stoxkart-credit-events");
  try {
    const events = await apiGet("/api/stoxkart-credit/events?limit=20");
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
          <td>${_escapeHtml(e.logged_at || "")}</td>
          <td>${_escapeHtml(e.event)}</td>
          <td>${_escapeHtml(e.reason || "")}</td>
          <td>${_escapeHtml(e.position ? e.position.direction : "")}</td>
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

document.getElementById("stoxkart-credit-enable-btn").addEventListener("click", async () => {
  const next = !stoxkartCreditEnabled;
  const msg = next
    ? "Enable the Stoxkart Credit Spread strategy? It WRITES (sells) real options on your Stoxkart " +
      "account - a defined-risk credit spread (short leg + protective long wing) whenever VWAP's own " +
      "signal fires. It will auto-fire orders (simulated only while Stoxkart dry-run is on)."
    : "Disable the Stoxkart Credit Spread strategy? Any already-open position will still be monitored for stop/target/EOD.";
  if (!confirm(msg)) return;
  await apiPost("/api/stoxkart-credit/enable", { enabled: next });
  refreshStoxkartCreditStatus();
});

document.getElementById("stoxkart-credit-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("stoxkart-credit-max-trades-status");
  const value = parseInt(document.getElementById("stoxkart-credit-max-trades").value, 10);
  try {
    await apiPost("/api/stoxkart-credit/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("stoxkart", refreshStoxkartCreditStatus, STOXKART_CREDIT_REFRESH_MS);
pollWhileVisible("stoxkart", refreshStoxkartCreditEvents, STOXKART_CREDIT_REFRESH_MS * 2);
