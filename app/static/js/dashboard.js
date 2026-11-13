const REFRESH_MS = 10000;
let currentTimeframe = "1d";

function fmtRatio(ratio) {
  return ratio === null || ratio === undefined ? "–" : ratio.toFixed(2);
}

function fmtTime(epochSeconds) {
  if (!epochSeconds) return "";
  return "Updated " + new Date(epochSeconds * 1000).toLocaleTimeString();
}

async function refreshAuthStatus() {
  const kiteEl = document.getElementById("kite-status");
  const stoxkartEl = document.getElementById("stoxkart-status");
  const dhanEl = document.getElementById("dhan-status");
  try {
    const { kite_authenticated, stoxkart_authenticated, dhan_authenticated } = await apiGet("/auth/status");
    // is_authenticated() only checks that a token is stored, not that it
    // still actually works with the broker (tokens expire and this can
    // read "connected" for a while after the real session has gone stale) -
    // so the reconnect link stays available either way, not just when the
    // stored-token check fails.
    kiteEl.innerHTML = kite_authenticated
      ? '<span>Kite: connected</span> <a href="/login">Reconnect</a>'
      : '<a href="/login">Login with Zerodha</a>';
    stoxkartEl.innerHTML = stoxkart_authenticated
      ? '<span>Stoxkart: connected</span> <a href="/stoxkart/login">Reconnect</a>'
      : '<a href="/stoxkart/login">Login with Stoxkart</a>';
    // Dhan has no redirect login (see app/dhan_client.py) - the access
    // token is pasted directly into a form on the Dhan tab, so this just
    // points there instead of linking to a login route.
    dhanEl.innerHTML = dhan_authenticated
      ? '<span>Dhan: connected</span>'
      : '<span>Dhan: not connected - see Dhan tab</span>';
  } catch (e) {
    kiteEl.textContent = "Kite: status unavailable";
    stoxkartEl.textContent = "Stoxkart: status unavailable";
    dhanEl.textContent = "Dhan: status unavailable";
  }
}

function setSegment(id, count, total) {
  const seg = document.getElementById(id);
  const pct = total > 0 ? (count / total) * 100 : 0;
  seg.style.flex = String(Math.max(count, 0.0001));
  const label = seg.querySelector(".segment-label");
  // Only show the inline count when the segment is wide enough to hold it
  // comfortably - narrow slivers fall back to the legend + title tooltip.
  label.textContent = pct >= 10 ? String(count) : "";
  seg.title = `${id.replace("seg-", "")}: ${count}`;
}

function renderContributorRow(c) {
  const isGain = c.contribution_points >= 0;
  const cls = isGain ? "good" : "critical";
  const sign = isGain ? "+" : "";
  return `
    <div class="contributor-row">
      <div class="row-top">
        <span class="symbol">${c.symbol}</span>
        <span class="value">${sign}${c.contribution_points.toFixed(2)} pts (${sign}${c.pct_change.toFixed(2)}%)</span>
      </div>
      <div class="contributor-bar-track">
        <div class="contributor-bar-fill ${cls}" style="width:${Math.min(Math.abs(c.pct), 100)}%"></div>
      </div>
    </div>
  `;
}

function renderContributors(contributions) {
  const upEl = document.getElementById("contributors-up");
  const downEl = document.getElementById("contributors-down");
  if (!contributions || !contributions.length) {
    upEl.textContent = "No data yet";
    downEl.textContent = "No data yet";
    return;
  }

  const gainers = contributions.filter((c) => c.contribution_points > 0).slice(0, 5);
  const laggards = contributions
    .filter((c) => c.contribution_points < 0)
    .slice(-5)
    .reverse();

  const maxAbs = Math.max(1e-9, ...contributions.map((c) => Math.abs(c.contribution_points)));
  const withPct = (c) => ({ ...c, pct: (Math.abs(c.contribution_points) / maxAbs) * 100 });

  upEl.innerHTML = gainers.length
    ? gainers.map(withPct).map(renderContributorRow).join("")
    : "No gainers";
  downEl.innerHTML = laggards.length
    ? laggards.map(withPct).map(renderContributorRow).join("")
    : "No laggards";
}

async function refreshBreadth() {
  try {
    const data = await apiGet(`/api/breadth?timeframe=${currentTimeframe}`);
    document.getElementById("tile-advances").textContent = data.advances;
    document.getElementById("tile-declines").textContent = data.declines;
    document.getElementById("tile-unchanged").textContent = data.unchanged;
    document.getElementById("tile-ratio").textContent = fmtRatio(data.advance_decline_ratio);

    setSegment("seg-advances", data.advances, data.total);
    setSegment("seg-unchanged", data.unchanged, data.total);
    setSegment("seg-declines", data.declines, data.total);

    renderBreadthChart(data.advances, data.declines, data.unchanged);
    renderContributors(data.contributions);

    document.getElementById("breadth-updated").textContent = fmtTime(data.updated_at);
  } catch (e) {
    document.getElementById("breadth-updated").textContent = "Data unavailable: " + e.message;
  }
}

function setTimeframeButtonsEnabled(enabled) {
  document.querySelectorAll(".tf-btn").forEach((btn) => { btn.disabled = !enabled; });
}

async function selectTimeframe(tf) {
  if (tf === currentTimeframe) return;
  currentTimeframe = tf;

  document.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tf === tf);
  });

  const loadingEl = document.getElementById("tf-loading");
  const isIntraday = tf !== "1d";
  if (isIntraday) {
    loadingEl.style.display = "block";
    loadingEl.textContent = `Loading ${tf} breadth (~15-20s on the first switch)…`;
    setTimeframeButtonsEnabled(false);
  }

  await refreshBreadth();

  loadingEl.style.display = "none";
  setTimeframeButtonsEnabled(true);
}

document.getElementById("timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (btn) selectTimeframe(btn.dataset.tf);
});

async function refreshNifty500Breadth() {
  try {
    const data = await apiGet("/api/breadth/nifty500");
    document.getElementById("n500-tile-advances").textContent = data.advances;
    document.getElementById("n500-tile-declines").textContent = data.declines;
    document.getElementById("n500-tile-unchanged").textContent = data.unchanged;
    document.getElementById("n500-tile-ratio").textContent = fmtRatio(data.advance_decline_ratio);

    setSegment("n500-seg-advances", data.advances, data.total);
    setSegment("n500-seg-unchanged", data.unchanged, data.total);
    setSegment("n500-seg-declines", data.declines, data.total);

    document.getElementById("n500-breadth-updated").textContent = fmtTime(data.updated_at);
  } catch (e) {
    document.getElementById("n500-breadth-updated").textContent = "Data unavailable: " + e.message;
  }
}

function renderSectorBreadthRow(s) {
  const total = Math.max(s.total, 0.0001);
  const advPct = (s.advances / total) * 100;
  const unchPct = (s.unchanged / total) * 100;
  const decPct = (s.declines / total) * 100;
  return `
    <div class="sector-breadth-row">
      <span class="sector-breadth-name">${s.sector}</span>
      <div class="sector-breadth-bar" title="${s.sector}: ${s.advances} up, ${s.declines} down, ${s.unchanged} unchanged">
        <div class="segment good" style="flex:${Math.max(advPct, 0.01)}"></div>
        <div class="segment muted-seg" style="flex:${Math.max(unchPct, 0.01)}"></div>
        <div class="segment critical" style="flex:${Math.max(decPct, 0.01)}"></div>
      </div>
      <span class="sector-breadth-ratio">${fmtRatio(s.advance_decline_ratio)}</span>
    </div>
  `;
}

async function refreshSectorBreadth() {
  const tableEl = document.getElementById("sector-breadth-table");
  try {
    const data = await apiGet("/api/breadth/sectors");
    tableEl.innerHTML = data.sectors.map(renderSectorBreadthRow).join("");
    document.getElementById("sector-breadth-updated").textContent = fmtTime(data.updated_at);
  } catch (e) {
    document.getElementById("sector-breadth-updated").textContent = "Data unavailable: " + e.message;
  }
}

let currentPcrTimeframe = "1d";

function fmtChange(value, decimals = 2) {
  if (value === null || value === undefined) return "–";
  const sign = value >= 0 ? "+" : "";
  return sign + value.toFixed(decimals);
}

async function refreshPcr() {
  try {
    const data = await apiGet(`/api/pcr?timeframe=${currentPcrTimeframe}`);
    const pcrEl = document.getElementById("tile-pcr");
    const labelEl = document.getElementById("pcr-label");
    pcrEl.textContent = data.pcr === null || data.pcr === undefined ? "–" : data.pcr.toFixed(2);

    if (data.pcr === null || data.pcr === undefined) {
      labelEl.textContent = "";
    } else if (data.pcr > 1.0) {
      labelEl.textContent = "High (more puts than calls)";
      labelEl.style.color = "var(--critical)";
    } else if (data.pcr < 0.7) {
      labelEl.textContent = "Low (more calls than puts)";
      labelEl.style.color = "var(--good)";
    } else {
      labelEl.textContent = "Neutral range";
      labelEl.style.color = "var(--text-secondary)";
    }

    document.getElementById("pcr-detail").textContent = data.expiry
      ? `Expiry ${data.expiry} · Call OI ${data.call_oi.toLocaleString()} · Put OI ${data.put_oi.toLocaleString()}`
      : "No option chain data yet";

    const changeRow = document.getElementById("pcr-change-row");
    if (data.timeframe !== "1d" && data.pcr_reference !== undefined) {
      changeRow.style.display = "grid";
      const pcrChangeEl = document.getElementById("pcr-change");
      pcrChangeEl.textContent = fmtChange(data.pcr_change);
      pcrChangeEl.className = "stat-value " + (data.pcr_change > 0 ? "critical" : data.pcr_change < 0 ? "good" : "");

      document.getElementById("pcr-call-oi-change").textContent =
        data.call_oi_change === undefined ? "–" : fmtChange(data.call_oi_change, 0);
      document.getElementById("pcr-put-oi-change").textContent =
        data.put_oi_change === undefined ? "–" : fmtChange(data.put_oi_change, 0);
    } else {
      changeRow.style.display = "none";
    }

    document.getElementById("pcr-updated").textContent = fmtTime(data.updated_at);
  } catch (e) {
    document.getElementById("pcr-updated").textContent = "Data unavailable: " + e.message;
  }
}

function setPcrTimeframeButtonsEnabled(enabled) {
  document.querySelectorAll("#pcr-timeframe-row .tf-btn").forEach((btn) => { btn.disabled = !enabled; });
}

async function selectPcrTimeframe(tf) {
  if (tf === currentPcrTimeframe) return;
  currentPcrTimeframe = tf;

  document.querySelectorAll("#pcr-timeframe-row .tf-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tf === tf);
  });

  const loadingEl = document.getElementById("pcr-tf-loading");
  const isIntraday = tf !== "1d";
  if (isIntraday) {
    loadingEl.style.display = "block";
    loadingEl.textContent = `Loading ${tf} PCR change (~15-30s on the first switch)…`;
    setPcrTimeframeButtonsEnabled(false);
  }

  await refreshPcr();

  loadingEl.style.display = "none";
  setPcrTimeframeButtonsEnabled(true);
}

document.getElementById("pcr-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (btn) selectPcrTimeframe(btn.dataset.tf);
});

function _fmtIndianOi(value) {
  const abs = Math.abs(value);
  if (abs >= 1e7) return (value / 1e7).toFixed(abs >= 1e8 ? 1 : 2).replace(/\.0+$/, "") + "Cr";
  if (abs >= 1e5) return (value / 1e5).toFixed(abs >= 1e6 ? 1 : 2).replace(/\.0+$/, "") + "L";
  return value.toLocaleString("en-IN");
}

function _oiHoverText(row, side) {
  const label = side === "call" ? "Call" : "Put";
  const parts = [`${row.strike} ${label}`, `OI ${row[`${side}_oi`].toLocaleString("en-IN")}`];
  const change = row[`${side}_oi_change`];
  if (change !== undefined) parts.push(`Chg ${change >= 0 ? "+" : ""}${change.toLocaleString("en-IN")}`);
  const delta = row[`${side}_delta`];
  const iv = row[`${side}_iv`];
  if (delta !== undefined) parts.push(`Δ${delta.toFixed(2)}`);
  if (iv !== undefined) parts.push(`IV ${(iv * 100).toFixed(0)}%`);
  if (row[`${side}_gamma`] !== undefined) {
    parts.push(`Γ${row[`${side}_gamma`].toFixed(4)}`, `Θ${row[`${side}_theta`].toFixed(2)}/day`, `V${row[`${side}_vega`].toFixed(2)}`);
  }
  return parts.join(" · ");
}

function _hatchPatternDef(svgns, id, color) {
  const pattern = document.createElementNS(svgns, "pattern");
  pattern.setAttribute("id", id);
  pattern.setAttribute("patternUnits", "userSpaceOnUse");
  pattern.setAttribute("width", "6");
  pattern.setAttribute("height", "6");
  pattern.setAttribute("patternTransform", "rotate(45)");
  const bg = document.createElementNS(svgns, "rect");
  bg.setAttribute("width", "6");
  bg.setAttribute("height", "6");
  bg.setAttribute("fill", color);
  bg.setAttribute("fill-opacity", "0.30");
  const line = document.createElementNS(svgns, "line");
  line.setAttribute("x1", "0");
  line.setAttribute("y1", "0");
  line.setAttribute("x2", "0");
  line.setAttribute("y2", "6");
  line.setAttribute("stroke", color);
  line.setAttribute("stroke-width", "3");
  pattern.appendChild(bg);
  pattern.appendChild(line);
  return pattern;
}

// Vertical grouped-bar "OI wall" chart - one Put (green) + Call (red) bar
// pair per strike, bar height always the absolute OI level (same axis
// whether or not a timeframe is selected - never a second "change
// magnitude" scale). When a timeframe IS selected, each bar's fill switches
// from solid to a diagonal hatch (built up since the reference point) or a
// hollow outline (unwound since then) - texture carries the "change"
// information as a secondary encoding on the same bars, not a separate
// chart. A dashed vertical line marks current spot, interpolated between
// whichever two strikes it falls between.
function renderOiByStrikeChart(strikes, spot, showChange) {
  const wrap = document.getElementById("oi-by-strike-chart-wrap");
  const svg = document.getElementById("oi-by-strike-svg");
  const tooltip = document.getElementById("oi-by-strike-tooltip");

  if (!strikes.length) {
    wrap.style.display = "none";
    return;
  }
  wrap.style.display = "block";

  const width = 700;
  const height = 220;
  const padLeft = 46;
  const padRight = 12;
  const padTop = 10;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const n = strikes.length;
  const groupW = plotW / n;
  const barW = Math.max(2, groupW * 0.38);
  const gap = groupW * 0.06;

  const maxOi = Math.max(1, ...strikes.map((r) => Math.max(r.call_oi, r.put_oi)));
  const xForIndex = (i) => padLeft + i * groupW;
  const yFor = (v) => padTop + plotH - (v / maxOi) * plotH;

  const svgns = "http://www.w3.org/2000/svg";
  svg.innerHTML = "";
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

  const defs = document.createElementNS(svgns, "defs");
  defs.appendChild(_hatchPatternDef(svgns, "oi-hatch-good", "var(--good)"));
  defs.appendChild(_hatchPatternDef(svgns, "oi-hatch-critical", "var(--critical)"));
  svg.appendChild(defs);

  // Recessive horizontal gridlines, labeled in Indian Lakh/Crore notation.
  const gridSteps = 4;
  for (let i = 0; i <= gridSteps; i++) {
    const value = (maxOi * i) / gridSteps;
    const y = yFor(value);
    const grid = document.createElementNS(svgns, "line");
    grid.setAttribute("x1", padLeft);
    grid.setAttribute("y1", y.toFixed(1));
    grid.setAttribute("x2", width - padRight);
    grid.setAttribute("y2", y.toFixed(1));
    grid.setAttribute("stroke", "var(--gridline)");
    grid.setAttribute("stroke-width", "1");
    svg.appendChild(grid);

    const label = document.createElementNS(svgns, "text");
    label.setAttribute("x", padLeft - 6);
    label.setAttribute("y", (y + 3).toFixed(1));
    label.setAttribute("text-anchor", "end");
    label.setAttribute("font-size", "9");
    label.setAttribute("fill", "var(--text-muted)");
    label.textContent = _fmtIndianOi(value);
    svg.appendChild(label);
  }

  // One label every so many strikes, to avoid overlapping text on a chain
  // that can run 15-20 strikes wide.
  const labelEvery = Math.max(1, Math.ceil(n / 8));
  strikes.forEach((row, i) => {
    if (i % labelEvery !== 0) return;
    const label = document.createElementNS(svgns, "text");
    label.setAttribute("x", (xForIndex(i) + groupW / 2).toFixed(1));
    label.setAttribute("y", height - padBottom + 14);
    label.setAttribute("text-anchor", "middle");
    label.setAttribute("font-size", "9");
    label.setAttribute("fill", "var(--text-muted)");
    label.textContent = row.strike;
    svg.appendChild(label);
  });

  const addBar = (x, value, changeValue, colorVar, hatchId) => {
    const barHeight = plotH - (yFor(value) - padTop);
    const y = yFor(value);
    const bar = document.createElementNS(svgns, "rect");
    bar.setAttribute("x", x.toFixed(1));
    bar.setAttribute("y", y.toFixed(1));
    bar.setAttribute("width", barW.toFixed(1));
    bar.setAttribute("height", Math.max(0, barHeight).toFixed(1));
    if (!showChange) {
      bar.setAttribute("fill", colorVar);
    } else if ((changeValue || 0) >= 0) {
      bar.setAttribute("fill", `url(#${hatchId})`);
      bar.setAttribute("stroke", colorVar);
      bar.setAttribute("stroke-width", "1");
    } else {
      bar.setAttribute("fill", "none");
      bar.setAttribute("stroke", colorVar);
      bar.setAttribute("stroke-width", "1.5");
    }
    svg.appendChild(bar);
    return bar;
  };

  const addHit = (bar, x, y, w, text) => {
    const hit = document.createElementNS(svgns, "rect");
    hit.setAttribute("x", x.toFixed(1));
    hit.setAttribute("y", padTop);
    hit.setAttribute("width", w.toFixed(1));
    hit.setAttribute("height", plotH.toFixed(1));
    hit.setAttribute("fill", "transparent");
    hit.setAttribute("class", "oi-strike-hit");
    hit.addEventListener("mousemove", (e) => {
      tooltip.style.display = "block";
      tooltip.textContent = text;
      tooltip.style.left = e.clientX + "px";
      tooltip.style.top = e.clientY + "px";
    });
    hit.addEventListener("mouseleave", () => { tooltip.style.display = "none"; });
    svg.appendChild(hit);
  };

  strikes.forEach((row, i) => {
    const centerX = xForIndex(i) + groupW / 2;
    const putX = centerX - gap / 2 - barW;
    const callX = centerX + gap / 2;

    addBar(putX, row.put_oi, row.put_oi_change, "var(--good)", "oi-hatch-good");
    addHit(null, putX, padTop, barW, _oiHoverText(row, "put"));

    addBar(callX, row.call_oi, row.call_oi_change, "var(--critical)", "oi-hatch-critical");
    addHit(null, callX, padTop, barW, _oiHoverText(row, "call"));
  });

  // Spot price marker - interpolated between whichever two strikes it
  // falls between (clamped to the plotted range), not snapped to the
  // nearest bar.
  if (spot !== null && spot !== undefined) {
    let spotX;
    if (spot <= strikes[0].strike) {
      spotX = xForIndex(0) + groupW / 2;
    } else if (spot >= strikes[n - 1].strike) {
      spotX = xForIndex(n - 1) + groupW / 2;
    } else {
      let lo = 0;
      while (lo < n - 1 && strikes[lo + 1].strike < spot) lo++;
      const s0 = strikes[lo].strike, s1 = strikes[lo + 1].strike;
      const frac = s1 > s0 ? (spot - s0) / (s1 - s0) : 0;
      spotX = xForIndex(lo) + groupW / 2 + frac * groupW;
    }

    const spotLine = document.createElementNS(svgns, "line");
    spotLine.setAttribute("x1", spotX.toFixed(1));
    spotLine.setAttribute("y1", padTop);
    spotLine.setAttribute("x2", spotX.toFixed(1));
    spotLine.setAttribute("y2", (padTop + plotH).toFixed(1));
    spotLine.setAttribute("stroke", "var(--text-secondary)");
    spotLine.setAttribute("stroke-width", "1");
    spotLine.setAttribute("stroke-dasharray", "3,3");
    svg.appendChild(spotLine);

    const spotLabel = document.createElementNS(svgns, "text");
    spotLabel.setAttribute("x", spotX.toFixed(1));
    spotLabel.setAttribute("y", height - 6);
    spotLabel.setAttribute("text-anchor", "middle");
    spotLabel.setAttribute("font-size", "9");
    spotLabel.setAttribute("font-weight", "600");
    spotLabel.setAttribute("fill", "var(--text-primary)");
    spotLabel.textContent = `NIFTY ${spot.toFixed(2)}`;
    svg.appendChild(spotLabel);
  }
}

let currentOiTimeframe = "1d";

let _oiByStrikeHasRenderedOnce = false;

function _renderOiByStrikeSummary(summary) {
  const el = document.getElementById("oi-by-strike-summary");
  if (!summary) {
    el.textContent = "";
    return;
  }
  const pcrText = summary.pcr == null ? "–" : summary.pcr.toFixed(2);
  el.innerHTML =
    `<strong>Resistance</strong> near ${summary.resistance_strike} (heaviest Call OI, ${summary.resistance_call_oi.toLocaleString("en-IN")}) · ` +
    `<strong>Support</strong> near ${summary.support_strike} (heaviest Put OI, ${summary.support_put_oi.toLocaleString("en-IN")}) · ` +
    `<strong>Max pain</strong> ${summary.max_pain ?? "–"} · <strong>PCR</strong> ${pcrText}`;
}

async function refreshOiByStrike(isExplicitSwitch = false) {
  const emptyEl = document.getElementById("oi-by-strike-empty");
  const expiryEl = document.getElementById("oi-by-strike-expiry");
  const chartWrap = document.getElementById("oi-by-strike-chart-wrap");
  try {
    const data = await apiGet(`/api/oi-by-strike?timeframe=${currentOiTimeframe}`);
    if (!data.strikes.length) {
      chartWrap.style.display = "none";
      emptyEl.textContent = "No option chain data yet";
      return;
    }
    chartWrap.style.display = "";
    emptyEl.textContent = "";
    expiryEl.textContent = data.expiry ? `Expiry: ${data.expiry}` : "";
    _renderOiByStrikeSummary(data.summary);

    renderOiByStrikeChart(data.strikes, data.spot, currentOiTimeframe !== "1d");
    _oiByStrikeHasRenderedOnce = true;
  } catch (e) {
    // A fetch failure never leaves a chart on screen that contradicts its
    // own error message - if this was the user explicitly switching
    // timeframe (nothing valid to show for THIS selection yet) or there's
    // no prior successful render at all, hide the chart outright rather
    // than leaving a stale/different timeframe's bars up. A background
    // auto-refresh failure (e.g. a deploy restart's ~10-15s gap) instead
    // just flags the still-displayed chart as stale, since briefly-old data
    // from the SAME timeframe is still meaningful, unlike showing nothing.
    if (isExplicitSwitch || !_oiByStrikeHasRenderedOnce) {
      chartWrap.style.display = "none";
    }
    const staleNote = _oiByStrikeHasRenderedOnce && !isExplicitSwitch
      ? " (chart above is from the last successful update, may be stale)"
      : "";
    emptyEl.textContent = "OI by strike unavailable: " + e.message + staleNote;
  }
}

function setOiTimeframeButtonsEnabled(enabled) {
  document.querySelectorAll("#oi-by-strike-timeframe-row .tf-btn").forEach((btn) => { btn.disabled = !enabled; });
}

async function selectOiTimeframe(tf) {
  if (tf === currentOiTimeframe) return;
  currentOiTimeframe = tf;

  document.querySelectorAll("#oi-by-strike-timeframe-row .tf-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tf === tf);
  });

  const loadingEl = document.getElementById("oi-by-strike-tf-loading");
  const isIntraday = tf !== "1d";
  if (isIntraday) {
    loadingEl.style.display = "block";
    loadingEl.textContent = `Loading ${tf} OI change (~15-30s on the first switch)…`;
    setOiTimeframeButtonsEnabled(false);
  }

  await refreshOiByStrike(true);

  loadingEl.style.display = "none";
  setOiTimeframeButtonsEnabled(true);
}

document.getElementById("oi-by-strike-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (btn) selectOiTimeframe(btn.dataset.tf);
});

document.getElementById("pcr-by-timeframe-interval-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn || btn.dataset.interval === currentPcrByTimeInterval) return;
  currentPcrByTimeInterval = btn.dataset.interval;
  document.querySelectorAll("#pcr-by-timeframe-interval-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  refreshPcrByTimeframe();
});

async function refreshTradesToday() {
  const el = document.getElementById("trades-today-row");
  try {
    const [vwap, orb, smc, straddle] = await Promise.all([
      apiGet("/api/strategy/status"),
      apiGet("/api/orb/status"),
      apiGet("/api/smc/status"),
      apiGet("/api/straddle/status"),
    ]);
    const straddleTrades = straddle.entered_today ? 1 + (straddle.rolls_today || 0) : 0;

    document.getElementById("trades-today-vwap").textContent =
      `${vwap.trades_today} / ${vwap.max_trades_per_day}`;
    document.getElementById("trades-today-orb").textContent =
      `${orb.trades_today} / ${orb.max_trades_per_day}`;
    document.getElementById("trades-today-smc").textContent =
      `${smc.trades_today} / ${smc.max_trades_per_day}`;
    document.getElementById("trades-today-straddle").textContent = String(straddleTrades);
  } catch (e) {
    if (el) el.textContent = "Trade counts unavailable";
  }

  const paperEl = document.getElementById("trades-today-paper-row");
  try {
    const [future, claudeStrategy, vwapSlope] = await Promise.all([
      apiGet("/api/future-strategy/status"),
      apiGet("/api/claude-strategy/status"),
      apiGet("/api/vwap-slope-strategy/status"),
    ]);

    document.getElementById("trades-today-future").textContent =
      `${future.trades_today} / ${future.max_trades_per_day}`;
    document.getElementById("trades-today-claude-strategy").textContent =
      `${claudeStrategy.trades_today} / ${claudeStrategy.max_trades_per_day}`;
    document.getElementById("trades-today-vwap-slope").textContent =
      `${vwapSlope.trades_today} / ${vwapSlope.max_trades_per_day}`;
  } catch (e) {
    if (paperEl) paperEl.textContent = "Trade counts unavailable";
  }

  try {
    const { today, paper } = await apiGet("/api/pnl/summary");
    const pointsEl = document.getElementById("today-net-points");
    const pnlEl = document.getElementById("today-net-pnl-inr");
    if (today && today.trade_count > 0) {
      const sign = today.net_points >= 0 ? "+" : "";
      pointsEl.textContent = `${sign}${today.net_points.toFixed(2)}`;
      pointsEl.className = "stat-value " + (today.net_points >= 0 ? "good" : "critical");
      pnlEl.textContent = `${sign}₹${today.net_pnl_inr.toFixed(2)}`;
      pnlEl.className = "stat-value " + (today.net_pnl_inr >= 0 ? "good" : "critical");
    } else {
      pointsEl.textContent = "–";
      pointsEl.className = "stat-value";
      pnlEl.textContent = "–";
      pnlEl.className = "stat-value";
    }

    const paperPnlEl = document.getElementById("today-paper-net-pnl-inr");
    const paperToday = paper && paper.today;
    if (paperToday && paperToday.trade_count > 0) {
      const paperSign = paperToday.net_pnl_inr >= 0 ? "+" : "";
      paperPnlEl.textContent = `${paperSign}₹${paperToday.net_pnl_inr.toFixed(2)}`;
      paperPnlEl.className = "stat-value " + (paperToday.net_pnl_inr >= 0 ? "good" : "critical");
    } else {
      paperPnlEl.textContent = "–";
      paperPnlEl.className = "stat-value";
    }
  } catch (e) {
    const pointsEl = document.getElementById("today-net-points");
    const pnlEl = document.getElementById("today-net-pnl-inr");
    const paperPnlEl = document.getElementById("today-paper-net-pnl-inr");
    if (pointsEl) pointsEl.textContent = "unavailable";
    if (pnlEl) pnlEl.textContent = "unavailable";
    if (paperPnlEl) paperPnlEl.textContent = "unavailable";
  }
}

function _fmtOiChange(value) {
  if (value === null || value === undefined) return "–";
  const sign = value >= 0 ? "+" : "";
  return sign + value.toLocaleString("en-IN");
}

function _signalCellClass(signal) {
  if (signal === "BUY") return "good";
  if (signal === "SELL") return "critical";
  return "";
}

let currentPcrByTimeInterval = "30m";

async function refreshPcrByTimeframe() {
  const el = document.getElementById("pcr-by-timeframe-table");
  const emptyEl = document.getElementById("pcr-by-timeframe-empty");
  try {
    const data = await apiGet(`/api/pcr/by-timeframe?interval=${currentPcrByTimeInterval}`);
    if (!data.rows || !data.rows.length) {
      el.innerHTML = "";
      emptyEl.textContent = "No option chain data yet.";
      return;
    }
    emptyEl.textContent = data.expiry ? `Expiry ${data.expiry}` : "";
    const rows = data.rows
      .map((r) => `<tr>
        <td>${r.time}</td>
        <td class="${r.call_oi_change >= 0 ? "critical" : "good"}">${_fmtOiChange(r.call_oi_change)}</td>
        <td class="${r.put_oi_change >= 0 ? "good" : "critical"}">${_fmtOiChange(r.put_oi_change)}</td>
        <td>${r.pcr == null ? "–" : r.pcr.toFixed(2)}</td>
        <td>${r.pcr_now == null ? "–" : r.pcr_now.toFixed(2)}</td>
        <td class="${r.pcr_change >= 0 ? "good" : "critical"}">${r.pcr_change == null ? "–" : (r.pcr_change >= 0 ? "+" : "") + r.pcr_change.toFixed(3)}</td>
        <td class="${_signalCellClass(r.signal)}">${r.signal || "–"}</td>
      </tr>`)
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Time</th><th>Call OI Δ</th><th>Put OI Δ</th><th>PCR then</th><th>PCR now</th><th>PCR Δ</th><th>Signal</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (e) {
    el.innerHTML = "";
    emptyEl.textContent = "PCR by timeframe unavailable: " + e.message;
  }
}

function _mostActiveRows(rows, cls) {
  if (!rows.length) return `<tr><td colspan="4" class="hint-text">None traded yet</td></tr>`;
  return rows
    .map((r) => `<tr>
      <td class="${cls}">${r.tradingsymbol}</td>
      <td>${r.strike}</td>
      <td>${r.volume.toLocaleString("en-IN")}</td>
      <td>${r.oi.toLocaleString("en-IN")}</td>
      <td>${r.ltp == null ? "–" : r.ltp.toFixed(2)}</td>
    </tr>`)
    .join("");
}

async function refreshMostActiveOptions() {
  const el = document.getElementById("most-active-options-table");
  const emptyEl = document.getElementById("most-active-options-empty");
  try {
    const data = await apiGet("/api/most-active-options");
    if ((!data.calls || !data.calls.length) && (!data.puts || !data.puts.length)) {
      el.innerHTML = "";
      emptyEl.textContent = "No option chain data yet.";
      return;
    }
    emptyEl.textContent = data.expiry ? `Expiry ${data.expiry}` : "";
    el.innerHTML = `
      <table class="criteria-table">
        <thead><tr><th colspan="5">Most active Calls</th></tr>
          <tr><th>Symbol</th><th>Strike</th><th>Volume</th><th>OI</th><th>LTP</th></tr>
        </thead>
        <tbody>${_mostActiveRows(data.calls || [], "critical")}</tbody>
      </table>
      <table class="criteria-table" style="margin-top:10px">
        <thead><tr><th colspan="5">Most active Puts</th></tr>
          <tr><th>Symbol</th><th>Strike</th><th>Volume</th><th>OI</th><th>LTP</th></tr>
        </thead>
        <tbody>${_mostActiveRows(data.puts || [], "good")}</tbody>
      </table>`;
  } catch (e) {
    el.innerHTML = "";
    emptyEl.textContent = "Most active options unavailable: " + e.message;
  }
}

function refreshAll() {
  refreshBreadth();
  // refreshNifty500Breadth();  // Disabled - removed from Overview
  // refreshSectorBreadth();     // Disabled - removed from Overview
  refreshPcr();
  refreshMostActiveOptions();
  refreshOiByStrike();
  refreshPcrByTimeframe();
  refreshTradesToday();
}

// The header Kite status is visible on every tab, not just Overview - this
// polls unconditionally, unlike refreshAll below (which is Overview-tab
// content and should pause while looking at a different tab).
refreshAuthStatus();
setInterval(refreshAuthStatus, REFRESH_MS);

pollWhileVisible("overview", refreshAll, REFRESH_MS);
