// Premarket Note tab: GIFT NIFTY + US market tiles (both scraped, not Kite -
// show "Unavailable" rather than a fabricated number if the scrape failed),
// the AI-generated bias/plan/risks, plus the REAL objective key levels
// (prior day, pivots, CPR) and OI snapshot (PCR/max pain/support-resistance)
// straight from the live account, not AI-paraphrased - precise numbers stay
// precise. Deliberately does NOT show the full option-chain table or raw
// news list (those stay on the Overview/News tabs) - this tab is meant to be
// a terse plan, not another data dump. Slower poll than the live tabs (the
// note only changes once/day server-side, except right after Regenerate).
const PREMARKET_NOTE_REFRESH_MS = 30000;

const _PMN_BIAS_CLASS = { bullish: "good", bearish: "critical", neutral: "muted" };

function _pmnRenderMacroTile(prefix, tile) {
  const priceEl = document.getElementById(`pmn-${prefix}-price`);
  const changeEl = document.getElementById(`pmn-${prefix}-change`);
  if (!tile) {
    priceEl.textContent = "Unavailable";
    priceEl.className = "stat-value muted";
    changeEl.textContent = "";
    return;
  }
  priceEl.textContent = _fmtPrice(tile.last_price);
  priceEl.className = "stat-value";
  const { text, cls } = _fmtChange(tile.change, tile.change_pct);
  changeEl.textContent = text;
  changeEl.className = `stat-value ${cls}`;
  changeEl.style.fontSize = "13px";
}

function _pmnRenderList(elId, items, emptyText) {
  const el = document.getElementById(elId);
  if (!items || !items.length) {
    el.innerHTML = `<li class="hint-text">${_escapeHtml(emptyText)}</li>`;
    return;
  }
  el.innerHTML = items.map((item) => `<li>${_escapeHtml(item)}</li>`).join("");
}

function _pmnRenderPivotGrid(gridId, tiles, emptyText) {
  const grid = document.getElementById(gridId);
  if (!tiles) {
    grid.innerHTML = `<div class="hint-text">${_escapeHtml(emptyText)}</div>`;
    return;
  }
  grid.innerHTML = tiles
    .map((t) => `<div class="pivot-tile ${t.cls}">
      <div class="stat-label">${_escapeHtml(t.label)}</div>
      <div class="stat-value" style="font-size:16px">${_fmtPrice(t.value)}</div>
    </div>`)
    .join("");
}

function _pmnRenderNiftyCurrent(niftyPrice) {
  const el = document.getElementById("pmn-nifty-current");
  if (!niftyPrice) {
    el.textContent = "–";
    return;
  }
  el.textContent = _fmtPrice(niftyPrice);
}

function _pmnRenderKeyLevels(inputs) {
  const priorDay = inputs && inputs.prior_day;
  _pmnRenderPivotGrid("pmn-prior-day-grid", priorDay ? [
    { label: "Prev Day High", value: priorDay.high, cls: "resistance" },
    { label: "Prev Day Close", value: priorDay.close, cls: "pivot" },
    { label: "Prev Day Low", value: priorDay.low, cls: "support" },
  ] : null, "Unavailable - needs today's Kite login.");

  const pivots = inputs && inputs.key_levels && inputs.key_levels.pivot_points;
  _pmnRenderPivotGrid("pmn-pivot-grid", pivots ? [
    { label: "R2", value: pivots.r2, cls: "resistance" },
    { label: "R1", value: pivots.r1, cls: "resistance" },
    { label: "Pivot", value: pivots.pivot, cls: "pivot" },
    { label: "S1", value: pivots.s1, cls: "support" },
    { label: "S2", value: pivots.s2, cls: "support" },
  ] : null, "Unavailable - needs today's Kite login.");

  const cpr = inputs && inputs.key_levels && inputs.key_levels.cpr;
  _pmnRenderPivotGrid("pmn-cpr-grid", cpr ? [
    { label: "TC", value: cpr.tc, cls: "resistance" },
    { label: "CPR Pivot", value: cpr.pivot, cls: "pivot" },
    { label: "BC", value: cpr.bc, cls: "support" },
  ] : null, "Unavailable - needs today's Kite login.");
}

function _pmnRenderOiSummary(inputs) {
  const el = document.getElementById("pmn-oi-summary");
  const chain = inputs && inputs.option_chain;
  if (!chain) {
    el.innerHTML = `<div class="hint-text">Unavailable - needs today's Kite login.</div>`;
    return;
  }
  const strikes = chain.top_oi_strikes || [];
  const resistance = strikes.reduce((a, b) => ((b.call_oi || 0) > (a?.call_oi || 0) ? b : a), null);
  const support = strikes.reduce((a, b) => ((b.put_oi || 0) > (a?.put_oi || 0) ? b : a), null);
  el.innerHTML = `
    <div class="stat-tile"><div class="stat-label">PCR (OI)</div><div class="stat-value" style="font-size:16px">${chain.pcr != null ? chain.pcr.toFixed(2) : "–"}</div></div>
    <div class="stat-tile"><div class="stat-label">Max Pain</div><div class="stat-value" style="font-size:16px">${chain.max_pain ?? "–"}</div></div>
    <div class="stat-tile"><div class="stat-label">OI Resistance</div><div class="stat-value" style="font-size:16px">${resistance ? resistance.strike : "–"}</div></div>
    <div class="stat-tile"><div class="stat-label">OI Support</div><div class="stat-value" style="font-size:16px">${support ? support.strike : "–"}</div></div>
  `;
}

function _pmnRender(data) {
  if (!data || !data.bias) {
    document.getElementById("pmn-bias").textContent = "Not generated yet";
    document.getElementById("pmn-bias").className = "stat-value muted";
    document.getElementById("pmn-plan").innerHTML = `<li class="hint-text">No premarket note yet today - it auto-generates before market open, or click Regenerate.</li>`;
    document.getElementById("pmn-risks").innerHTML = "";
    document.getElementById("pmn-updated-at").textContent = "";
    _pmnRenderNiftyCurrent(null);
    _pmnRenderKeyLevels(null);
    _pmnRenderOiSummary(null);
    return;
  }

  const biasEl = document.getElementById("pmn-bias");
  biasEl.textContent = `${data.bias.toUpperCase()} (${data.confidence}% confidence)`;
  biasEl.className = `stat-value ${_PMN_BIAS_CLASS[data.bias] || ""}`;

  _pmnRenderList("pmn-plan", data.plan, "No plan generated.");
  _pmnRenderList("pmn-risks", data.risks, "No risks generated.");

  // Fetch and render NIFTY spot price from market data
  const niftyPrice = data.inputs && data.inputs.nifty_spot ? data.inputs.nifty_spot : null;
  _pmnRenderNiftyCurrent(niftyPrice);

  _pmnRenderKeyLevels(data.inputs);
  _pmnRenderOiSummary(data.inputs);

  const macro = (data.inputs && data.inputs.gift_nifty) || null;
  _pmnRenderMacroTile("gift-nifty", macro);
  const us = (data.inputs && data.inputs.us_markets) || {};
  _pmnRenderMacroTile("us-dow", us["Dow Jones"]);
  _pmnRenderMacroTile("us-sp500", us["S&P 500"]);
  _pmnRenderMacroTile("us-nasdaq", us["Nasdaq"]);

  document.getElementById("pmn-updated-at").textContent = data.generated_at
    ? `Generated ${new Date(data.generated_at).toLocaleString("en-IN")}`
    : "";
}

async function refreshPremarketNote() {
  try {
    const data = await apiGet("/api/premarket-note");
    _pmnRender(data);
  } catch (e) {
    document.getElementById("pmn-bias").textContent = "Unavailable";
  }
}

document.getElementById("pmn-regenerate-btn").addEventListener("click", async () => {
  const btn = document.getElementById("pmn-regenerate-btn");
  const status = document.getElementById("pmn-regenerate-status");
  btn.disabled = true;
  status.textContent = "Generating - this calls Claude and may take a few seconds…";
  try {
    const data = await apiPost("/api/premarket-note/regenerate", {});
    _pmnRender(data);
    status.textContent = data && data.bias ? "Done." : "Generation failed - check server logs.";
  } catch (e) {
    status.textContent = `Failed: ${e.message}`;
  } finally {
    btn.disabled = false;
  }
});

pollWhileVisible("premarket-note", refreshPremarketNote, PREMARKET_NOTE_REFRESH_MS);
