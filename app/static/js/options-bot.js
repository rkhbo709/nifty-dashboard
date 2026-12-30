let optionsBotCache = { nifty: null, banknifty: null };

document.getElementById("options-bot-trigger-btn").addEventListener("click", async () => {
  const btn = document.getElementById("options-bot-trigger-btn");
  const status = document.getElementById("options-bot-trigger-status");

  btn.disabled = true;
  status.textContent = "Analyzing...";

  try {
    const response = await apiGet("/api/options-scanner/all");
    optionsBotCache.nifty = response.nifty || {};
    optionsBotCache.banknifty = response.banknifty || {};

    status.textContent = "✓ Analysis complete";
    renderOptionsBotResults();
  } catch (e) {
    status.textContent = `✗ Scan failed: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
});

function renderOptionsBotResults() {
  // NIFTY
  if (optionsBotCache.nifty) {
    const nifty = optionsBotCache.nifty;
    document.getElementById("options-bot-nifty-setup").textContent = nifty.setup || "–";
    document.getElementById("options-bot-nifty-price").textContent =
      nifty.current_price ? `₹${nifty.current_price.toFixed(2)}` : "–";
    document.getElementById("options-bot-nifty-vwap").textContent =
      nifty.vwap ? `₹${nifty.vwap.toFixed(2)}` : "–";
    document.getElementById("options-bot-nifty-near-vwap").textContent =
      nifty.near_vwap ? "✓ YES" : "✗ NO";

    renderNiftyDetails(nifty);
  }

  // BANKNIFTY
  if (optionsBotCache.banknifty) {
    const bn = optionsBotCache.banknifty;
    document.getElementById("options-bot-bn-setup").textContent = bn.setup || "–";
    document.getElementById("options-bot-bn-price").textContent =
      bn.current_price ? `₹${bn.current_price.toFixed(2)}` : "–";
    document.getElementById("options-bot-bn-vwap").textContent =
      bn.vwap ? `₹${bn.vwap.toFixed(2)}` : "–";
    document.getElementById("options-bot-bn-near-vwap").textContent =
      bn.near_vwap ? "✓ YES" : "✗ NO";

    renderBankNiftyDetails(bn);
  }

  document.getElementById("options-bot-updated-at").textContent =
    optionsBotCache.nifty?.timestamp ? `Last updated: ${new Date(optionsBotCache.nifty.timestamp).toLocaleString()}` : "";
}

function renderNiftyDetails(nifty) {
  const container = document.getElementById("options-bot-nifty-details");

  const html = `
    <div class="stat-row">
      <div class="stat-tile">
        <div class="stat-label">Previous Day High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${nifty.previous_day?.high?.toFixed(2) || "–"} / ${nifty.previous_day?.low?.toFixed(2) || "–"}
        </div>
      </div>
      <div class="stat-tile">
        <div class="stat-label">First 30-min High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${nifty.first_30min?.high?.toFixed(2) || "–"} / ${nifty.first_30min?.low?.toFixed(2) || "–"}
        </div>
      </div>
      <div class="stat-tile">
        <div class="stat-label">Swing High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${nifty.swings?.swing_high?.toFixed(2) || "–"} / ${nifty.swings?.swing_low?.toFixed(2) || "–"}
        </div>
      </div>
    </div>
  `;

  container.innerHTML = html;
}

function renderBankNiftyDetails(bn) {
  const container = document.getElementById("options-bot-bn-details");

  const html = `
    <div class="stat-row">
      <div class="stat-tile">
        <div class="stat-label">Previous Day High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${bn.previous_day?.high?.toFixed(2) || "–"} / ${bn.previous_day?.low?.toFixed(2) || "–"}
        </div>
      </div>
      <div class="stat-tile">
        <div class="stat-label">First 30-min High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${bn.first_30min?.high?.toFixed(2) || "–"} / ${bn.first_30min?.low?.toFixed(2) || "–"}
        </div>
      </div>
      <div class="stat-tile">
        <div class="stat-label">Swing High / Low</div>
        <div class="stat-value" style="font-size:14px">
          ${bn.swings?.swing_high?.toFixed(2) || "–"} / ${bn.swings?.swing_low?.toFixed(2) || "–"}
        </div>
      </div>
    </div>
  `;

  container.innerHTML = html;
}
