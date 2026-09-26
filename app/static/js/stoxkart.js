// Stoxkart tab (Phase 1): real, read-only account view - positions,
// holdings, funds. No order placement wired in yet. Fields come straight
// from Stoxkart's own Superr API response as strings (their API returns
// numeric fields as strings) - parsed with Number() before display.
const STOXKART_REFRESH_MS = 30000;

function _stoxkartNum(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function _stoxkartFmt(value) {
  const n = _stoxkartNum(value);
  return n == null ? "–" : `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function _stoxkartRenderFunds(funds) {
  document.getElementById("stoxkart-available-limit").textContent = _stoxkartFmt(funds && funds.available_limit);
  document.getElementById("stoxkart-utilized-limit").textContent = _stoxkartFmt(funds && funds.utilized_limit);
  document.getElementById("stoxkart-net").textContent = _stoxkartFmt(funds && funds.net);
  document.getElementById("stoxkart-realised-profit").textContent = _stoxkartFmt(funds && funds.realised_profit);
}

function _stoxkartRenderPositions(positions) {
  const el = document.getElementById("stoxkart-positions-table");
  if (!positions || !positions.length) {
    el.textContent = "No open positions.";
    return;
  }
  const rows = positions
    .map((p) => `<tr>
      <td>${_escapeHtml(p.token)}</td>
      <td>${_escapeHtml(p.exchange)}</td>
      <td>${_escapeHtml(p.inst_type)}</td>
      <td>${_escapeHtml(p.net_quantity)}</td>
      <td>${_escapeHtml(p.product_type)}</td>
      <td>${_stoxkartFmt(p.last_trade_price)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr><th>Token</th><th>Exchange</th><th>Type</th><th>Net qty</th><th>Product</th><th>LTP</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function _stoxkartRenderHoldings(holdings) {
  const el = document.getElementById("stoxkart-holdings-table");
  if (!holdings || !holdings.length) {
    el.textContent = "No holdings.";
    return;
  }
  const rows = holdings
    .map((h) => `<tr>
      <td>${_escapeHtml(h.symbol)}</td>
      <td>${_escapeHtml(h.exchange)}</td>
      <td>${_escapeHtml(h.quantity)}</td>
      <td>${_stoxkartFmt(h.average_price)}</td>
      <td>${_stoxkartFmt(h.last_trade_price)}</td>
      <td>${_stoxkartFmt(h.market_value)}</td>
    </tr>`)
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr><th>Symbol</th><th>Exchange</th><th>Qty</th><th>Avg price</th><th>LTP</th><th>Market value</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

async function refreshStoxkart() {
  try {
    const data = await apiGet("/api/stoxkart/account");
    _stoxkartRenderFunds(data.funds);
    _stoxkartRenderPositions(data.positions);
    _stoxkartRenderHoldings(data.holdings);
    document.getElementById("stoxkart-updated-at").textContent = `Updated ${new Date().toLocaleTimeString("en-IN")}`;
  } catch (e) {
    document.getElementById("stoxkart-positions-table").textContent =
      e.message && e.message.includes("409") ? "Not connected - log in via the top bar." : "Unavailable: " + e.message;
    document.getElementById("stoxkart-holdings-table").textContent = "";
  }
}

pollWhileVisible("stoxkart", refreshStoxkart, STOXKART_REFRESH_MS);
