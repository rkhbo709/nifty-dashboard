const ORB_CREDIT_REFRESH_MS = 10000;
let orbCreditEnabled = false;

async function refreshOrbCreditStatus() {
  try {
    const status = await apiGet("/api/orb-credit/status");
    orbCreditEnabled = status.enabled;

    const label = document.getElementById("orb-credit-enable-label");
    label.textContent = `ORB Credit: ${status.enabled ? "ON" : "OFF"}`;
    label.className = "strategy-enable-label " + (status.enabled ? "on" : "off");
    document.getElementById("orb-credit-enable-btn").textContent = status.enabled ? "Disable" : "Enable";

    const positionEl = document.getElementById("orb-credit-position-status");
    const positionDetails = document.getElementById("orb-credit-position-details");

    if (status.position) {
      positionEl.textContent = `OPEN`;
      positionEl.className = "stat-value critical";
      positionDetails.style.display = "block";

      const entryCredit = status.position.entry_credit || 0;
      const currentCost = status.position.current_cost;
      const pnl = currentCost !== null ? entryCredit - currentCost : null;
      const maxLoss = status.position.max_loss || 0;

      document.getElementById("orb-credit-entry-credit").textContent = entryCredit.toFixed(2);
      document.getElementById("orb-credit-current-cost").textContent = currentCost !== null ? currentCost.toFixed(2) : "–";

      const pnlEl = document.getElementById("orb-credit-pnl");
      if (pnl !== null) {
        pnlEl.textContent = (pnl >= 0 ? "+" : "") + pnl.toFixed(2);
        pnlEl.className = "stat-value " + (pnl >= 0 ? "good" : "critical");
      } else {
        pnlEl.textContent = "–";
      }

      document.getElementById("orb-credit-max-loss").textContent = maxLoss.toFixed(2);

      const buyLeg = status.position.buy_leg || {};
      const sellLeg = status.position.sell_leg || {};
      document.getElementById("orb-credit-buy-leg").textContent =
        `${buyLeg.tradingsymbol || "–"} (${buyLeg.premium?.toFixed(2) || "–"})`;
      document.getElementById("orb-credit-sell-leg").textContent =
        `${sellLeg.tradingsymbol || "–"} (${sellLeg.premium?.toFixed(2) || "–"})`;
    } else {
      positionEl.textContent = "None";
      positionEl.className = "stat-value muted";
      positionDetails.style.display = "none";
      document.getElementById("orb-credit-entry-credit").textContent = "–";
      document.getElementById("orb-credit-current-cost").textContent = "–";
      document.getElementById("orb-credit-pnl").textContent = "–";
      document.getElementById("orb-credit-max-loss").textContent = "–";
    }

    document.getElementById("orb-credit-trades-today").textContent =
      `${status.trades_today} / ${status.max_trades_per_day}`;

    const maxTradesInput = document.getElementById("orb-credit-max-trades");
    if (document.activeElement !== maxTradesInput) {
      maxTradesInput.value = status.max_trades_per_day;
    }
  } catch (e) {
    document.getElementById("orb-credit-position-status").textContent = "Unavailable";
  }
}

async function refreshOrbCreditEvents() {
  const el = document.getElementById("orb-credit-events");
  try {
    const events = await apiGet("/api/orb-credit/events?limit=20");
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

document.getElementById("orb-credit-enable-btn").addEventListener("click", async () => {
  const next = !orbCreditEnabled;
  const msg = next
    ? "Enable ORB Credit Spread strategy? It WRITES (sells) credit spreads — buy hedge + sell income leg — defined-risk spreads whenever ORB's breakout signal fires."
    : "Disable ORB Credit Spread strategy? Any already-open position will still be monitored.";
  if (!confirm(msg)) return;
  await apiPost("/api/orb-credit/enable", { enabled: next });
  refreshOrbCreditStatus();
});

document.getElementById("orb-credit-max-trades-save-btn").addEventListener("click", async () => {
  const status = document.getElementById("orb-credit-max-trades-status");
  const value = parseInt(document.getElementById("orb-credit-max-trades").value, 10);
  try {
    await apiPost("/api/orb-credit/max-trades-per-day", { max_trades_per_day: value });
    status.textContent = "Saved.";
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
});

pollWhileVisible("orb-credit", refreshOrbCreditStatus, ORB_CREDIT_REFRESH_MS);
pollWhileVisible("orb-credit", refreshOrbCreditEvents, ORB_CREDIT_REFRESH_MS * 2);
