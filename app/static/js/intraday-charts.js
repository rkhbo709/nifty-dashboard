// A candlestick chart for NIFTY spot, plus intraday line charts for market
// breadth (advances/declines), PCR, and the max Call/Put OI strike. Two data
// sources render into the same four chart containers: the live sampler
// (app/services/intraday_history.py, once a
// minute from whenever it started) via refreshIntradayHistory(), or a
// one-off "simulate a recent trading day" preview (real historical data,
// not persisted) via the button handler below - only one is ever driving
// the charts at a time, toggled by pausing/resuming the live poll interval.
// Reuses the lightweight-charts instance-per-container pattern from
// price-chart.js (_cssVar, _istStringToUtcSeconds are defined there and
// loaded first).
const INTRADAY_HISTORY_REFRESH_MS = 60000;
const INTRADAY_CHART_HEIGHT = 160;
const _intradayCharts = {}; // containerId -> { chart, seriesByKey }
let _intradaySimulating = false;
let _intradayRefreshTimer = null;

function _createMultiLineChart(containerId, height, seriesSpecs) {
  const container = document.getElementById(containerId);
  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height,
    layout: {
      background: { color: _cssVar("--surface-1") },
      textColor: _cssVar("--text-secondary"),
    },
    grid: {
      vertLines: { color: _cssVar("--gridline") },
      horzLines: { color: _cssVar("--gridline") },
    },
    timeScale: {
      borderColor: _cssVar("--gridline"),
      timeVisible: true,
      secondsVisible: false,
      tickMarkFormatter: _formatIstFromEpoch,
    },
    localization: { timeFormatter: _formatIstFromEpoch },
    rightPriceScale: { borderColor: _cssVar("--gridline") },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });
  window.addEventListener("resize", () => chart.resize(container.clientWidth, height));

  const seriesByKey = {};
  seriesSpecs.forEach((spec) => {
    seriesByKey[spec.key] = chart.addLineSeries({ color: spec.color, lineWidth: 2 });
  });
  return { chart, seriesByKey };
}

function _createIntradayCandleChart(containerId, height) {
  const container = document.getElementById(containerId);
  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height,
    layout: {
      background: { color: _cssVar("--surface-1") },
      textColor: _cssVar("--text-secondary"),
    },
    grid: {
      vertLines: { color: _cssVar("--gridline") },
      horzLines: { color: _cssVar("--gridline") },
    },
    timeScale: {
      borderColor: _cssVar("--gridline"),
      timeVisible: true,
      secondsVisible: false,
      tickMarkFormatter: _formatIstFromEpoch,
    },
    localization: { timeFormatter: _formatIstFromEpoch },
    rightPriceScale: { borderColor: _cssVar("--gridline") },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });
  window.addEventListener("resize", () => chart.resize(container.clientWidth, height));

  const series = chart.addCandlestickSeries({
    upColor: _cssVar("--good"),
    downColor: _cssVar("--critical"),
    borderUpColor: _cssVar("--good"),
    borderDownColor: _cssVar("--critical"),
    wickUpColor: _cssVar("--good"),
    wickDownColor: _cssVar("--critical"),
  });
  return { chart, series, priceLines: [] };
}

// The opening range: NSE's first 15 minutes (09:15-09:29 inclusive, i.e. the
// "first 15-minute candle" if you aggregated the 1-minute samples up to
// 09:30) - a level a lot of intraday setups key off. Computed from whatever
// 1-minute samples fall in that window rather than requesting a real 15m
// candle, since the sampler already produces exactly the data needed.
function _openingRangeHighLow(samples) {
  const inRange = samples.filter((s) => s.time >= "09:15" && s.time < "09:30");
  const highs = inRange.map((s) => s.nifty_spot_high).filter((v) => v !== null && v !== undefined);
  const lows = inRange.map((s) => s.nifty_spot_low).filter((v) => v !== null && v !== undefined);
  if (!highs.length || !lows.length) return null;
  return { high: Math.max(...highs), low: Math.min(...lows) };
}

function _renderNiftySpotCandles(containerId, date, samples, emptyElId) {
  const emptyEl = document.getElementById(emptyElId);
  const usable = samples.filter((s) =>
    s.nifty_spot_open !== null && s.nifty_spot_open !== undefined &&
    s.nifty_spot_close !== null && s.nifty_spot_close !== undefined
  );
  if (!usable.length) {
    if (emptyEl) emptyEl.textContent = "No intraday samples yet today - check back once the market's been open a few minutes.";
    return;
  }
  if (emptyEl) emptyEl.textContent = "";

  if (!_intradayCharts[containerId]) {
    _intradayCharts[containerId] = _createIntradayCandleChart(containerId, INTRADAY_CHART_HEIGHT);
  }
  const { series, priceLines } = _intradayCharts[containerId];

  series.setData(usable.map((s) => ({
    time: _istStringToUtcSeconds(`${date} ${s.time}:00`),
    open: s.nifty_spot_open,
    high: s.nifty_spot_high,
    low: s.nifty_spot_low,
    close: s.nifty_spot_close,
  })));

  // Redraw from scratch each render - no "update in place" for price lines
  // (same pattern as price-chart.js's SL/TP/swing-low-high lines).
  priceLines.forEach((line) => series.removePriceLine(line));
  priceLines.length = 0;
  const openingRange = _openingRangeHighLow(usable);
  if (openingRange) {
    priceLines.push(series.createPriceLine({
      price: openingRange.high,
      color: _cssVar("--good"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `OR High ${openingRange.high.toFixed(2)}`,
    }));
    priceLines.push(series.createPriceLine({
      price: openingRange.low,
      color: _cssVar("--critical"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `OR Low ${openingRange.low.toFixed(2)}`,
    }));
  }
}

function _createOiChangeChart(containerId, height) {
  const container = document.getElementById(containerId);
  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height,
    layout: {
      background: { color: _cssVar("--surface-1") },
      textColor: _cssVar("--text-secondary"),
    },
    grid: {
      vertLines: { color: _cssVar("--gridline") },
      horzLines: { color: _cssVar("--gridline") },
    },
    timeScale: {
      borderColor: _cssVar("--gridline"),
      timeVisible: true,
      secondsVisible: false,
      tickMarkFormatter: _formatIstFromEpoch,
    },
    localization: { timeFormatter: _formatIstFromEpoch },
    rightPriceScale: { borderColor: _cssVar("--gridline") },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });
  window.addEventListener("resize", () => chart.resize(container.clientWidth, height));

  const callSeries = chart.addHistogramSeries({ color: _cssVar("--critical"), base: 0 });
  const putSeries = chart.addHistogramSeries({ color: _cssVar("--good"), base: 0 });
  return { chart, callSeries, putSeries };
}

// Groups samples into buckets of `minutes` wall-clock width (e.g. every 5
// completed minutes), keeping only the LAST sample in each completed bucket
// - the same "resample then diff consecutive buckets" approach as choosing
// a coarser candle size, done client-side since every 1-minute sample is
// already loaded in memory (no extra Kite call needed, unlike the by-strike
// snapshot's timeframe selector which has to fetch a new reference OI).
function _bucketSamplesByMinutes(samples, minutes) {
  if (minutes <= 1) return samples;
  const buckets = new Map();
  for (const s of samples) {
    const [hh, mm] = s.time.split(":").map(Number);
    const bucketKey = Math.floor((hh * 60 + mm) / minutes);
    buckets.set(bucketKey, s); // last sample seen for this bucket wins
  }
  return [...buckets.keys()].sort((a, b) => a - b).map((k) => buckets.get(k));
}

let _oiChangeTimeframeMinutes = 5;
let _lastIntradayDate = null;
let _lastIntradaySamples = null;

// Bucket-over-bucket (not cumulative-since-open) change in total OI across
// the nearest-expiry chain - each bar is one bucket's total minus the
// previous bucket's, mirroring the "Open Interest Change" bar chart pattern
// (Call OI Chg / Put OI Chg, both signed, above/below a zero baseline)
// rather than the already-existing "max strike over time" line chart above it.
function _renderOiChangeChart(containerId, date, samples, emptyElId) {
  const emptyEl = document.getElementById(emptyElId);
  const usable = samples.filter((s) => s.total_call_oi !== null && s.total_call_oi !== undefined
    && s.total_put_oi !== null && s.total_put_oi !== undefined);
  const bucketed = _bucketSamplesByMinutes(usable, _oiChangeTimeframeMinutes);
  if (bucketed.length < 2) {
    if (emptyEl) emptyEl.textContent = "No intraday samples yet today - check back once the market's been open a few minutes.";
    return;
  }
  if (emptyEl) emptyEl.textContent = "";

  if (!_intradayCharts[containerId]) {
    _intradayCharts[containerId] = _createOiChangeChart(containerId, INTRADAY_CHART_HEIGHT);
  }
  const { callSeries, putSeries } = _intradayCharts[containerId];

  const callData = [];
  const putData = [];
  for (let i = 1; i < bucketed.length; i++) {
    const time = _istStringToUtcSeconds(`${date} ${bucketed[i].time}:00`);
    callData.push({ time, value: bucketed[i].total_call_oi - bucketed[i - 1].total_call_oi });
    putData.push({ time, value: bucketed[i].total_put_oi - bucketed[i - 1].total_put_oi });
  }
  callSeries.setData(callData);
  putSeries.setData(putData);
}

document.getElementById("oi-change-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  const minutes = Number(btn.dataset.tf);
  if (minutes === _oiChangeTimeframeMinutes) return;
  _oiChangeTimeframeMinutes = minutes;

  document.querySelectorAll("#oi-change-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.tf) === minutes);
  });

  if (_lastIntradaySamples) {
    _renderOiChangeChart("oi-change-intraday-chart", _lastIntradayDate, _lastIntradaySamples, "oi-change-intraday-empty");
  }
});

function _renderMultiLine(containerId, seriesSpecs, date, samples, emptyElId) {
  const emptyEl = document.getElementById(emptyElId);
  if (!samples.length) {
    if (emptyEl) emptyEl.textContent = "No intraday samples yet today - check back once the market's been open a few minutes.";
    return;
  }
  if (emptyEl) emptyEl.textContent = "";

  if (!_intradayCharts[containerId]) {
    _intradayCharts[containerId] = _createMultiLineChart(containerId, INTRADAY_CHART_HEIGHT, seriesSpecs);
  }
  const { seriesByKey } = _intradayCharts[containerId];

  seriesSpecs.forEach((spec) => {
    const points = samples
      .filter((s) => s[spec.key] !== null && s[spec.key] !== undefined)
      .map((s) => ({ time: _istStringToUtcSeconds(`${date} ${s.time}:00`), value: s[spec.key] }));
    seriesByKey[spec.key].setData(points);
  });
}

function _renderAllIntradayCharts(date, samples) {
  _lastIntradayDate = date;
  _lastIntradaySamples = samples;

  _renderNiftySpotCandles("nifty-spot-intraday-chart", date, samples, "nifty-spot-intraday-empty");

  _renderMultiLine("breadth-intraday-chart", [
    { key: "advances", color: _cssVar("--good") },
    { key: "declines", color: _cssVar("--critical") },
  ], date, samples, "breadth-intraday-empty");

  _renderMultiLine("n500-breadth-intraday-chart", [
    { key: "n500_advances", color: _cssVar("--good") },
    { key: "n500_declines", color: _cssVar("--critical") },
  ], date, samples, "n500-breadth-intraday-empty");

  _renderMultiLine("pcr-intraday-chart", [
    { key: "pcr", color: _cssVar("--series-1") },
  ], date, samples, "pcr-intraday-empty");

  _renderMultiLine("vix-intraday-chart", [
    { key: "vix", color: _cssVar("--series-1") },
  ], date, samples, "vix-intraday-empty");

  _renderOiChangeChart("oi-change-intraday-chart", date, samples, "oi-change-intraday-empty");
}

async function refreshIntradayHistory() {
  if (_intradaySimulating || !isTabVisible("overview")) return;
  try {
    const { date, samples } = await apiGet("/api/intraday-history");
    _renderAllIntradayCharts(date, samples);
  } catch (e) {
    ["nifty-spot-intraday-empty", "breadth-intraday-empty", "n500-breadth-intraday-empty", "pcr-intraday-empty", "vix-intraday-empty", "oi-change-intraday-empty"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = "Intraday history unavailable";
    });
  }
}

document.getElementById("intraday-simulate-btn").addEventListener("click", async () => {
  const btn = document.getElementById("intraday-simulate-btn");
  const statusEl = document.getElementById("intraday-simulate-status");

  if (_intradaySimulating) {
    _intradaySimulating = false;
    btn.textContent = "Simulate a recent trading day";
    statusEl.textContent = "";
    refreshIntradayHistory();
    return;
  }

  clearInterval(_intradayRefreshTimer);
  btn.disabled = true;
  statusEl.textContent = "Fetching a recent trading day's real historical data (~30-50s, please wait)...";

  try {
    const data = await apiGet("/api/intraday-history/simulate");
    _renderAllIntradayCharts(data.date, data.samples);
    _intradaySimulating = true;
    btn.textContent = "Show live data";
    statusEl.textContent = `Showing SIMULATED data from ${data.date} (not live, not saved) - click again to return to today's real samples.`;
  } catch (e) {
    statusEl.textContent = "Simulation failed: " + e.message;
  } finally {
    btn.disabled = false;
    _intradayRefreshTimer = setInterval(refreshIntradayHistory, INTRADAY_HISTORY_REFRESH_MS);
  }
});

refreshIntradayHistory();
onTabVisible("overview", refreshIntradayHistory);
_intradayRefreshTimer = setInterval(refreshIntradayHistory, INTRADAY_HISTORY_REFRESH_MS);
