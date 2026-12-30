let stockScannerCache = { results: [], positions: [] };

document.getElementById("stock-scanner-trigger-btn").addEventListener("click", async () => {
  const btn = document.getElementById("stock-scanner-trigger-btn");
  const status = document.getElementById("stock-scanner-trigger-status");

  btn.disabled = true;
  status.textContent = "Scanning...";

  try {
    const response = await apiGet("/api/stock-scanner/scan");
    stockScannerCache.results = response.results || [];
    status.textContent = `✓ Found ${stockScannerCache.results.length} candidates`;

    renderStockScannerResults();
  } catch (e) {
    status.textContent = `✗ Scan failed: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
});

function renderStockScannerResults() {
  const container = document.getElementById("stock-scanner-results");
  const countEl = document.getElementById("stock-scanner-count");

  if (!stockScannerCache.results.length) {
    container.innerHTML = "<p>No candidates found. Click 'Scan Now' to run the scanner.</p>";
    countEl.textContent = "0";
    return;
  }

  countEl.textContent = stockScannerCache.results.length;

  const rows = stockScannerCache.results.map(r => `
    <tr>
      <td><strong>${r.symbol}</strong></td>
      <td>₹${r.current_price?.toFixed(2) || "–"}</td>
      <td>${r.dma200?.toFixed(2) || "–"}</td>
      <td>${r.dma_range || "–"}</td>
      <td>${r.volume?.toLocaleString() || "–"}</td>
      <td>₹${r.target?.toFixed(2) || "–"}</td>
      <td>₹${r.stop_loss?.toFixed(2) || "–"}</td>
    </tr>
  `).join("");

  container.innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Price</th>
          <th>200 DMA</th>
          <th>Range</th>
          <th>Volume</th>
          <th>Target (20%)</th>
          <th>Stop Loss</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

// Load results on page load
function refreshStockScanner() {
  apiGet("/api/stock-scanner/results")
    .then(data => {
      stockScannerCache.results = data.results || [];
      document.getElementById("stock-scanner-count").textContent = data.count || 0;
      document.getElementById("stock-scanner-updated-at").textContent =
        data.last_scan ? `Last scanned: ${new Date(data.last_scan).toLocaleString()}` : "";
    })
    .catch(() => {});
}

refreshStockScanner();
setInterval(refreshStockScanner, 30000);
