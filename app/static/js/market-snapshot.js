// Nifty 50 Overview snapshot section, folded into the Overview tab (not its
// own tab - the Advance/Decline breadth and sector performance this data
// would otherwise duplicate already have their own, more complete sections
// further down that same tab): spot/Sensex/Gold/Crude tiles, a VIX-based
// Fear/Greed gauge, pivot points, and an option-chain snapshot (max pain,
// PCR, top OI strikes). All real data from the already-warm market_data
// cache (app.services.market_overview) - FII/DII flows are omitted entirely
// (not available via any broker API) rather than faked, and Sensex/Gold/
// Crude show "unavailable" if those segments aren't active on the account
// instead of a placeholder number.
const SNAPSHOT_REFRESH_MS = 10000;

function _fmtPrice(n) {
  return n == null ? "–" : n.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

function _fmtChange(change, changePct) {
  if (change == null) return { text: "–", cls: "" };
  const sign = change >= 0 ? "+" : "";
  const pctText = changePct != null ? ` (${sign}${changePct.toFixed(2)}%)` : "";
  return { text: `${sign}${change.toFixed(2)}${pctText}`, cls: change >= 0 ? "good" : "critical" };
}

function _renderQuoteTile(prefix, tile, unavailableLabel) {
  const priceEl = document.getElementById(`snap-${prefix}-price`);
  const changeEl = document.getElementById(`snap-${prefix}-change`);
  if (!tile) {
    priceEl.textContent = unavailableLabel;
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

function _renderFearGreed(fearGreed) {
  const pointer = document.getElementById("snap-feargreed-pointer");
  const label = document.getElementById("snap-feargreed-label");
  const vixEl = document.getElementById("snap-feargreed-vix");
  const tileVixEl = document.getElementById("tile-vix");
  if (!fearGreed) {
    pointer.style.left = "0%";
    label.textContent = "–";
    vixEl.textContent = "";
    if (tileVixEl) tileVixEl.textContent = "–";
    return;
  }
  pointer.style.left = `${fearGreed.score}%`;
  label.textContent = fearGreed.label;
  vixEl.textContent = `India VIX ${fearGreed.vix.toFixed(2)}`;
  if (tileVixEl) tileVixEl.textContent = fearGreed.vix.toFixed(2);
}

function _renderPivots(pivots) {
  const grid = document.getElementById("snap-pivot-grid");
  if (!pivots) {
    grid.innerHTML = `<div class="hint-text">Pivot points unavailable (no prior-day data resolved yet).</div>`;
    return;
  }
  const tiles = [
    { label: "R2", value: pivots.r2, cls: "resistance" },
    { label: "R1", value: pivots.r1, cls: "resistance" },
    { label: "Pivot", value: pivots.pivot, cls: "pivot" },
    { label: "S1", value: pivots.s1, cls: "support" },
    { label: "S2", value: pivots.s2, cls: "support" },
  ];
  grid.innerHTML = tiles
    .map((t) => `<div class="pivot-tile ${t.cls}">
      <div class="stat-label">${t.label}</div>
      <div class="stat-value" style="font-size:16px">${_fmtPrice(t.value)}</div>
    </div>`)
    .join("");
}

function _renderPriorDay(priorDay) {
  const grid = document.getElementById("snap-prior-day-grid");
  if (!priorDay) {
    grid.innerHTML = `<div class="hint-text">Previous day high/low/close unavailable (no prior-day data resolved yet).</div>`;
    return;
  }
  const tiles = [
    { label: "Prev Day High", value: priorDay.high, cls: "resistance" },
    { label: "Prev Day Close", value: priorDay.close, cls: "pivot" },
    { label: "Prev Day Low", value: priorDay.low, cls: "support" },
  ];
  grid.innerHTML = tiles
    .map((t) => `<div class="pivot-tile ${t.cls}">
      <div class="stat-label">${t.label}</div>
      <div class="stat-value" style="font-size:16px">${_fmtPrice(t.value)}</div>
    </div>`)
    .join("");
}

function _renderCpr(cpr) {
  const grid = document.getElementById("snap-cpr-grid");
  if (!cpr) {
    grid.innerHTML = `<div class="hint-text">CPR unavailable (no prior-day data resolved yet).</div>`;
    return;
  }
  const tiles = [
    { label: "TC", value: cpr.tc, cls: "resistance" },
    { label: "CPR Pivot", value: cpr.pivot, cls: "pivot" },
    { label: "BC", value: cpr.bc, cls: "support" },
  ];
  grid.innerHTML = tiles
    .map((t) => `<div class="pivot-tile ${t.cls}">
      <div class="stat-label">${t.label}</div>
      <div class="stat-value" style="font-size:16px">${_fmtPrice(t.value)}</div>
    </div>`)
    .join("")
    + `<div class="hint-text" style="margin-top:6px">CPR width: ${cpr.width.toFixed(2)} pts - narrower often means a more likely breakout/trend day, wider often means more likely range-bound.</div>`;
}

function _renderOptionChain(chain) {
  const el = document.getElementById("snap-option-chain-table");
  if (!chain) {
    el.textContent = "Option chain snapshot unavailable.";
    return;
  }
  const topRows = (chain.top_oi_strikes || [])
    .map((r) => `<tr>
      <td>${r.strike}</td>
      <td>${(r.call_oi || 0).toLocaleString("en-IN")}</td>
      <td>${(r.put_oi || 0).toLocaleString("en-IN")}</td>
    </tr>`)
    .join("");

  const atm = chain.atm;
  el.innerHTML = `
    <div class="stat-row">
      <div class="stat-tile"><div class="stat-label">Expiry</div><div class="stat-value" style="font-size:16px">${chain.expiry || "–"}</div></div>
      <div class="stat-tile"><div class="stat-label">ATM Strike</div><div class="stat-value" style="font-size:16px">${chain.atm_strike ?? "–"}</div></div>
      <div class="stat-tile"><div class="stat-label">Max Pain</div><div class="stat-value" style="font-size:16px">${chain.max_pain ?? "–"}</div></div>
      <div class="stat-tile"><div class="stat-label">PCR (OI)</div><div class="stat-value" style="font-size:16px">${chain.pcr != null ? chain.pcr.toFixed(2) : "–"}</div></div>
    </div>
    ${atm ? `<div class="hint-text" style="margin:8px 0">ATM ${atm.strike}: Call OI ${(atm.call_oi || 0).toLocaleString("en-IN")}${atm.call_iv != null ? `, IV ${(atm.call_iv * 100).toFixed(1)}%` : ""} &middot; Put OI ${(atm.put_oi || 0).toLocaleString("en-IN")}${atm.put_iv != null ? `, IV ${(atm.put_iv * 100).toFixed(1)}%` : ""}</div>` : ""}
    <table class="criteria-table">
      <thead><tr><th>Strike</th><th>Call OI</th><th>Put OI</th></tr></thead>
      <tbody>${topRows || '<tr><td colspan="3">No OI data yet</td></tr>'}</tbody>
    </table>
  `;
}

const _FORECAST_LABELS = { continuation: "CONTINUATION", reversal: "REVERSAL", flat: "FLAT / RANGE-BOUND" };
const _TREND_LABELS = { bullish: "BULLISH", bearish: "BEARISH", sideways: "SIDEWAYS" };
const _TREND_CLASS = { bullish: "good", bearish: "critical", sideways: "muted" };

// Short forward-looking phrase for the "Next 5-15 min" column/tile - purely
// derived from trend+forecast (both already deterministic from the LLM's
// own forecast, see market_regime_ai._trend_label), not a separate LLM call.
function _outlookPhrase(trend, forecast) {
  const trendLabel = _TREND_LABELS[trend] || trend || "";
  if (forecast === "flat") return "Range-bound / sideways";
  if (forecast === "continuation") return `Continue ${trendLabel}`;
  if (forecast === "reversal") return `Reverse to ${trendLabel}`;
  return trendLabel;
}

function _renderRegimeAi(regimeAi) {
  const labelEl = document.getElementById("snap-regime-ai-label");
  const reasoningEl = document.getElementById("snap-regime-ai-reasoning");
  const suggestionEl = document.getElementById("snap-regime-ai-suggestion");
  if (!regimeAi || !regimeAi.forecast) {
    labelEl.textContent = "Unavailable";
    labelEl.className = "stat-value muted";
    reasoningEl.textContent = "";
    suggestionEl.textContent = "";
    return;
  }
  const outlook = _outlookPhrase(regimeAi.trend, regimeAi.forecast);
  labelEl.textContent = `Next 5-15 min: ${outlook} (${regimeAi.confidence}% confidence)`;
  labelEl.className = "stat-value " + (_TREND_CLASS[regimeAi.trend] || "");
  reasoningEl.textContent = regimeAi.reasoning || "";
  const suggestion = regimeAi.suggestion;
  suggestionEl.textContent = suggestion
    ? `Suggests: ${suggestion.strategies.join(" / ")} - ${suggestion.rationale}`
    : "";
}

async function refreshMarketRegimeAi() {
  try {
    const data = await apiGet("/api/market-regime-ai");
    _renderRegimeAi(data);
  } catch (e) {
    _renderRegimeAi(null);
  }
}

async function refreshMarketRegimeAiEvents() {
  const el = document.getElementById("regime-ai-events");
  try {
    const events = await apiGet("/api/market-regime-ai/events?limit=50");
    if (!events.length) {
      el.textContent = "No forecasts logged yet.";
      return;
    }
    const rows = events
      .map((e) => {
        const trendLabel = _TREND_LABELS[e.trend] || e.trend || "";
        const trendCls = _TREND_CLASS[e.trend] || "";
        const label = _FORECAST_LABELS[e.forecast] || e.forecast || "";
        const outlook = _outlookPhrase(e.trend, e.forecast);
        const suggestion = e.suggestion ? e.suggestion.strategies.join(" / ") : "";
        const inputs = e.inputs || {};
        return `<tr>
          <td>${_escapeHtml(e.logged_at || "")}</td>
          <td class="${trendCls}">${_escapeHtml(outlook)}</td>
          <td class="${trendCls}">${_escapeHtml(trendLabel)}</td>
          <td>${_escapeHtml(label)}</td>
          <td>${e.confidence !== undefined && e.confidence !== null ? e.confidence + "%" : ""}</td>
          <td>${_escapeHtml(e.reasoning || "")}</td>
          <td>${_escapeHtml(suggestion)}</td>
          <td>${inputs.resistance_strike ?? ""}</td>
          <td>${inputs.support_strike ?? ""}</td>
          <td>${inputs.max_pain ?? ""}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Next 5-15 min</th><th>Trend</th><th>Forecast</th><th>Confidence</th><th>Reasoning</th>
        <th>Suggested</th><th>Resistance</th><th>Support</th><th>Max Pain</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "Signal history unavailable";
  }
}

async function refreshMarketSnapshot() {
  try {
    const data = await apiGet("/api/market-overview");

    if (data.nifty) {
      document.getElementById("snap-nifty-price").textContent = _fmtPrice(data.nifty.last_price);
      const { text, cls } = _fmtChange(data.nifty.change, data.nifty.change_pct);
      const changeEl = document.getElementById("snap-nifty-change");
      changeEl.textContent = text;
      changeEl.className = `stat-value ${cls}`;
      changeEl.style.fontSize = "14px";
      document.getElementById("snap-nifty-range").textContent =
        data.nifty.day_range != null ? `Day range: ${data.nifty.day_range.toFixed(2)} pts` : "";
    }

    const commodities = data.commodities || {};
    _renderQuoteTile("sensex", data.sensex, "Unavailable");
    _renderQuoteTile("banknifty", data.banknifty, "Unavailable");
    _renderQuoteTile("gold", commodities["GOLD"], "Unavailable");
    _renderQuoteTile("crude", commodities["CRUDEOIL"], "Unavailable");

    _renderFearGreed(data.fear_greed);
    _renderPriorDay(data.prior_day);
    _renderPivots(data.pivot_points);
    _renderCpr(data.cpr);
    _renderOptionChain(data.option_chain);

    document.getElementById("snap-updated-at").textContent =
      data.updated_at ? `Updated ${new Date(data.updated_at * 1000).toLocaleTimeString("en-IN")}` : "";
  } catch (e) {
    document.getElementById("snap-updated-at").textContent = "Market snapshot unavailable: " + e.message;
  }
}

pollWhileVisible("overview", refreshMarketSnapshot, SNAPSHOT_REFRESH_MS);
// Slower poll than the live quote tiles above - the AI regime reading only
// changes server-side every MARKET_REGIME_AI_LOOP_SECONDS (5 min default),
// so polling every 10s like the rest of this tab would be pure waste.
pollWhileVisible("overview", refreshMarketRegimeAi, 60000);
pollWhileVisible("overview", refreshMarketRegimeAiEvents, 60000);
