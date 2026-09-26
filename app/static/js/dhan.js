// Dhan tab (Phase 1): real, read-only account view - positions, holdings,
// funds. No order placement wired in yet. Field names below are Dhan's own
// real v2 API response fields (confirmed via docs.dhanhq.co, including the
// "availabelBalance" field's own real typo - not corrected here since it
// has to match Dhan's actual response key to read anything at all).
const DHAN_REFRESH_MS = 30000;

function _dhanFmt(value) {
  const n = Number(value);
  return Number.isFinite(n) ? `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : "–";
}

function _dhanRenderFunds(funds) {
  document.getElementById("dhan-available-balance").textContent = _dhanFmt(funds && funds.availabelBalance);
  document.getElementById("dhan-utilized-margin").textContent = _dhanFmt(funds && funds.utilizedAmount);
  document.getElementById("dhan-sod-limit").textContent = _dhanFmt(funds && funds.sodLimit);
}

function _dhanRenderPositions(positions) {
  const el = document.getElementById("dhan-positions-table");
  if (!positions || !positions.length) {
    el.textContent = "No open positions.";
    return;
  }
  const rows = positions
    .map((p) => `<tr>
      <td>${_escapeHtml(p.tradingSymbol)}</td>
      <td>${_escapeHtml(p.exchangeSegment)}</td>
      <td>${_escapeHtml(p.positionType)}</td>
      <td>${_escapeHtml(p.netQty)}</td>
      <td>${_escapeHtml(p.productType)}</td>
      <td>${_dhanFmt(p.unrealizedProfit)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr><th>Symbol</th><th>Exchange</th><th>Type</th><th>Net qty</th><th>Product</th><th>Unrealized P&amp;L</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function _dhanRenderHoldings(holdings) {
  const el = document.getElementById("dhan-holdings-table");
  if (!holdings || !holdings.length) {
    el.textContent = "No holdings.";
    return;
  }
  const rows = holdings
    .map((h) => `<tr>
      <td>${_escapeHtml(h.tradingSymbol)}</td>
      <td>${_escapeHtml(h.exchange)}</td>
      <td>${_escapeHtml(h.totalQty)}</td>
      <td>${_dhanFmt(h.avgCostPrice)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr><th>Symbol</th><th>Exchange</th><th>Qty</th><th>Avg cost</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

async function refreshDhan() {
  try {
    const data = await apiGet("/api/dhan/account");
    _dhanRenderFunds(data.funds);
    _dhanRenderPositions(data.positions);
    _dhanRenderHoldings(data.holdings);
    document.getElementById("dhan-updated-at").textContent = `Updated ${new Date().toLocaleTimeString("en-IN")}`;
  } catch (e) {
    document.getElementById("dhan-positions-table").textContent =
      e.message && e.message.includes("409") ? "Not connected - use the form above." : "Unavailable: " + e.message;
    document.getElementById("dhan-holdings-table").textContent = "";
  }
}

document.getElementById("dhan-login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const statusEl = document.getElementById("dhan-login-status");
  const accessToken = document.getElementById("dhan-access-token-input").value.trim();
  const clientId = document.getElementById("dhan-client-id-input").value.trim();
  if (!accessToken || !clientId) {
    statusEl.textContent = "Enter both fields.";
    return;
  }
  statusEl.textContent = "Connecting…";
  try {
    await apiPost("/api/dhan/login", { access_token: accessToken, client_id: clientId });
    document.getElementById("dhan-access-token-input").value = "";
    statusEl.textContent = "Connected.";
    refreshDhan();
    refreshAuthStatus();
  } catch (e) {
    statusEl.textContent = "Failed: " + e.message;
  }
});

pollWhileVisible("dhan", refreshDhan, DHAN_REFRESH_MS);
