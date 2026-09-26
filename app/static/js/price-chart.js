// TradingView-style price + volume + VWAP + buy/sell signal chart, built on
// the vendored TradingView lightweight-charts library
// (app/static/js/vendor/lightweight-charts.standalone.production.js) -
// used by both the live Strategy card (today's candles) and the Backtest
// card (one day at a time). One chart instance is created per container and
// reused across refreshes (via .setData()) so zoom/pan state isn't reset
// on every poll.

const _priceCharts = {}; // containerId -> { chart, candleSeries, volumeSeries, vwapSeries, bollinger... }
const _oscillatorPanes = {}; // containerId -> { chart, ...series }
const CHART_HEIGHT = 320;
const OSCILLATOR_HEIGHT = 120;

// A chart's height is normally fixed (CHART_HEIGHT) - but a container inside
// an actively fullscreened .chart-panel (see chart-fullscreen.js) should
// grow to actually use the newly-available screen space, otherwise
// "fullscreen" just enlarges the blank space around an unchanged small
// chart, which looks like nothing happened at all.
function _mainChartHeightFor(container) {
  const fs = document.fullscreenElement;
  if (fs && fs.contains(container)) {
    return Math.max(window.innerHeight - 320, 400);
  }
  return CHART_HEIGHT;
}

function _cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function _formatIstFromEpoch(epochSeconds) {
  // The chart's own time axis/crosshair otherwise format the true UTC
  // instant using the VIEWER's browser-local timezone (lightweight-charts'
  // default) - correct for a viewer in Asia/Kolkata, wrong for anyone
  // else's machine. All the candle data on this page is India market data,
  // so the axis should always read IST wall-clock time regardless of the
  // browser it's viewed from - shifting by the fixed +5:30 offset and then
  // reading back with the UTC getters (immune to the browser's own zone)
  // gives that consistently.
  const shifted = new Date((epochSeconds + 5.5 * 60 * 60) * 1000);
  const hh = String(shifted.getUTCHours()).padStart(2, "0");
  const mm = String(shifted.getUTCMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function _istStringToUtcSeconds(dateStr) {
  // Kite's candle timestamps are naive IST wall-clock strings
  // ("YYYY-MM-DD HH:MM:SS"); convert to a UTC epoch (seconds) by removing
  // the fixed +5:30 offset, so the chart shows correct times regardless of
  // the viewer's own browser timezone.
  const [datePart, timePart] = dateStr.split(" ");
  const [y, m, d] = datePart.split("-").map(Number);
  const [hh, mm, ss] = (timePart || "00:00:00").split(":").map(Number);
  const utcMs = Date.UTC(y, m - 1, d, hh, mm, ss || 0) - 5.5 * 60 * 60 * 1000;
  return Math.floor(utcMs / 1000);
}

function _createPriceChart(containerId) {
  const container = document.getElementById(containerId);
  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: _mainChartHeightFor(container),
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
    rightPriceScale: {
      borderColor: _cssVar("--gridline"),
      scaleMargins: { top: 0.1, bottom: 0.3 },
    },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });

  const candleSeries = chart.addCandlestickSeries({
    upColor: _cssVar("--good"),
    downColor: _cssVar("--critical"),
    borderUpColor: _cssVar("--good"),
    borderDownColor: _cssVar("--critical"),
    wickUpColor: _cssVar("--good"),
    wickDownColor: _cssVar("--critical"),
  });

  const volumeSeries = chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "",
  });
  volumeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });

  const vwapSeries = chart.addLineSeries({
    color: _cssVar("--series-2"),
    lineWidth: 2,
  });

  // SMA20 - the other half of VWAP's bias confluence (LONG needs price above
  // BOTH VWAP and SMA20, SHORT below both) - drawn alongside VWAP so the
  // zone the strategy actually watches is visible, not just one of its two
  // boundaries. No-op (stays empty) for strategies with no SMA concept
  // (ORB/SMC), which simply never call setData on it.
  const smaSeries = chart.addLineSeries({
    color: _cssVar("--warning"),
    lineWidth: 2,
  });

  // Bollinger Bands - an overlay on the same price scale, off by default
  // (a checkbox toggles visibility) so it doesn't clutter the chart for
  // anyone who hasn't asked for it.
  const bollingerUpper = chart.addLineSeries({
    color: _cssVar("--text-muted"), lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, visible: false,
  });
  const bollingerMiddle = chart.addLineSeries({
    color: _cssVar("--text-muted"), lineWidth: 1, visible: false,
  });
  const bollingerLower = chart.addLineSeries({
    color: _cssVar("--text-muted"), lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, visible: false,
  });

  window.addEventListener("resize", () => {
    chart.resize(container.clientWidth, _mainChartHeightFor(container));
  });

  // Crosshair OHLC/volume legend - a small text overlay reading off whatever
  // candle the crosshair is hovering, like TradingView's own chart legend.
  // Looks the current main series up via _priceCharts (not a closed-over
  // variable) since setChartType() below can swap which series object is
  // "the main one" after this chart is first created.
  const legendEl = document.createElement("div");
  legendEl.className = "chart-legend-overlay";
  legendEl.style.display = "none";
  container.parentElement.appendChild(legendEl);

  chart.subscribeCrosshairMove((param) => {
    const handles = _priceCharts[containerId];
    if (!handles || !param.time || !param.point) {
      legendEl.style.display = "none";
      return;
    }
    const data = param.seriesData.get(handles.candleSeries);
    if (!data) {
      legendEl.style.display = "none";
      return;
    }
    const ohlc = data.open !== undefined ? data : { open: data.value, high: data.value, low: data.value, close: data.value };
    const volData = param.seriesData.get(handles.volumeSeries);
    const volText = volData ? ` &nbsp; Vol ${Math.round(volData.value).toLocaleString("en-IN")}` : "";
    legendEl.style.display = "block";
    legendEl.innerHTML =
      `O ${ohlc.open.toFixed(2)} H ${ohlc.high.toFixed(2)} L ${ohlc.low.toFixed(2)} C ${ohlc.close.toFixed(2)}${volText}`;
  });

  // Drawing tools (Trend Line / Horizontal Line / Parallel Channel / Fib
  // Retracement / Text) - see setDrawTool/wireDrawingToolbar below. Wired
  // here (not in wireDrawingToolbar) since chart.subscribeClick needs the
  // real chart instance, which doesn't exist until this point.
  chart.subscribeClick((param) => _handleDrawClick(containerId, param));

  return {
    chart, candleSeries, volumeSeries, vwapSeries, smaSeries,
    bollingerUpper, bollingerMiddle, bollingerLower,
    priceLines: [], priceLineSpecs: [],
    mainSeriesType: "candlestick",
    lastCandles: [], lastMarkers: [],
  };
}

function setBollingerVisible(containerId, visible) {
  const handles = _priceCharts[containerId];
  if (!handles) return;
  handles.bollingerUpper.applyOptions({ visible });
  handles.bollingerMiddle.applyOptions({ visible });
  handles.bollingerLower.applyOptions({ visible });
}

// Strategy-owned price lines (stop-loss/target/opening-range/swing levels) -
// redrawn from scratch every render (see the render*Chart functions below).
// Kept separate from user-drawn horizontal lines (_drawState's own
// "drawings" array further down), which must survive a data refresh rather
// than being wiped alongside these every poll. Specs are cached (not just
// the IPriceLine handles) so setChartType() can replay them onto a freshly
// created series after swapping chart types.
function _addPriceLine(containerId, series, spec) {
  const handles = _priceCharts[containerId];
  const line = series.createPriceLine(spec);
  handles.priceLines.push(line);
  handles.priceLineSpecs.push(spec);
  return line;
}

function _clearPriceLines(containerId) {
  const handles = _priceCharts[containerId];
  handles.priceLines.forEach((line) => handles.candleSeries.removePriceLine(line));
  handles.priceLines.length = 0;
  handles.priceLineSpecs.length = 0;
}

// --- Chart type switcher (Candlestick / Line / Area / Bar) ---

function _seriesOptionsForType(type) {
  if (type === "line") return { color: _cssVar("--series-2"), lineWidth: 2 };
  if (type === "area") {
    return { lineColor: _cssVar("--series-2"), topColor: _cssVar("--series-2"), bottomColor: "rgba(0,0,0,0)" };
  }
  if (type === "bar") {
    return { upColor: _cssVar("--good"), downColor: _cssVar("--critical"), thinBars: false };
  }
  return {
    upColor: _cssVar("--good"), downColor: _cssVar("--critical"),
    borderUpColor: _cssVar("--good"), borderDownColor: _cssVar("--critical"),
    wickUpColor: _cssVar("--good"), wickDownColor: _cssVar("--critical"),
  };
}

function _addMainSeries(chart, type) {
  const opts = _seriesOptionsForType(type);
  if (type === "line") return chart.addLineSeries(opts);
  if (type === "area") return chart.addAreaSeries(opts);
  if (type === "bar") return chart.addBarSeries(opts);
  return chart.addCandlestickSeries(opts);
}

function _candlesToSeriesData(type, candles, times) {
  if (type === "line" || type === "area") {
    return candles.map((c, i) => ({ time: times[i], value: c.close }));
  }
  return candles.map((c, i) => ({ time: times[i], open: c.open, high: c.high, low: c.low, close: c.close }));
}

// Swaps the main series to a different rendering (candles/line/area/bars),
// replaying whatever data/markers/price-lines that series last had - the
// underlying candle data never changes, only how it's drawn.
function setChartType(containerId, type) {
  const handles = _priceCharts[containerId];
  if (!handles || handles.mainSeriesType === type) return;

  const candles = handles.lastCandles;
  const times = candles.map((c) => _istStringToUtcSeconds(c.date));
  const markers = handles.lastMarkers;
  const specs = handles.priceLineSpecs.slice();

  handles.chart.removeSeries(handles.candleSeries);
  const newSeries = _addMainSeries(handles.chart, type);
  newSeries.setData(_candlesToSeriesData(type, candles, times));
  newSeries.setMarkers(markers);

  handles.candleSeries = newSeries;
  handles.mainSeriesType = type;
  handles.priceLines = [];
  handles.priceLineSpecs = [];
  specs.forEach((spec) => _addPriceLine(containerId, newSeries, spec));
}

function wireChartTypeSelector(selectId, containerId) {
  const select = document.getElementById(selectId);
  if (!select) return;
  select.addEventListener("change", () => setChartType(containerId, select.value));
}

// --- Drawing tools (Trend Line / Horizontal Line / Parallel Channel / Fib
// Retracement / Text) - hand-built on top of lightweight-charts, which ships
// none of these; a scoped subset of TradingView's own drawing toolbar.
// Trend line/horizontal line/channel/fib are all just independent 2(+)-point
// line series (never attached to the main series, so switching chart type
// via setChartType above can't delete them by removing/replacing that
// series) - text is the one exception, a plain positioned HTML overlay,
// since lightweight-charts has no arbitrary-text primitive. Every drawing
// lives only in-memory per chart instance (lost on page reload); "Clear
// all" is the only way to remove one (no per-drawing delete/drag-to-edit -
// out of scope for a first version).

const _drawState = {}; // containerId -> { tool, pendingPoints: [{time,price}], drawings: [] }
const TOOL_POINTS_NEEDED = { trendline: 2, hline: 1, text: 1, channel: 3, fib: 2 };
const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

function _drawStateFor(containerId) {
  if (!_drawState[containerId]) {
    _drawState[containerId] = { tool: null, pendingPoints: [], drawings: [] };
  }
  return _drawState[containerId];
}

function _drawColor() {
  return _cssVar("--accent") || _cssVar("--series-2");
}

function _addTrendLine(chart, points) {
  const [p1, p2] = points[0].time <= points[1].time ? points : [points[1], points[0]];
  const series = chart.addLineSeries({ color: _drawColor(), lineWidth: 2 });
  series.setData([{ time: p1.time, value: p1.price }, { time: p2.time, value: p2.price }]);
  return { type: "series", series: [series] };
}

// A flat 2-point line spanning the chart's currently-loaded data range at
// the clicked price - deliberately NOT series.createPriceLine(), which is
// tied to (and destroyed alongside) whichever series it was created on;
// this stays independent of chart-type switching, same as every other
// drawing here.
function _addHorizontalLine(chart, containerId, point) {
  const handles = _priceCharts[containerId];
  const candles = handles.lastCandles;
  const times = candles.map((c) => _istStringToUtcSeconds(c.date));
  const from = times.length ? times[0] : point.time;
  const to = times.length ? times[times.length - 1] : point.time;
  const series = chart.addLineSeries({ color: _drawColor(), lineWidth: 2 });
  series.setData([{ time: from, value: point.price }, { time: to, value: point.price }]);
  return { type: "series", series: [series] };
}

function _addParallelChannel(chart, points) {
  const [p1, p2, p3] = points;
  const [a, b] = p1.time <= p2.time ? [p1, p2] : [p2, p1];
  const offset = p3.price - a.price;
  const main = chart.addLineSeries({ color: _drawColor(), lineWidth: 2 });
  main.setData([{ time: a.time, value: a.price }, { time: b.time, value: b.price }]);
  const parallel = chart.addLineSeries({ color: _drawColor(), lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed });
  parallel.setData([{ time: a.time, value: a.price + offset }, { time: b.time, value: b.price + offset }]);
  return { type: "series", series: [main, parallel] };
}

function _addFibRetracement(chart, points) {
  const [p1, p2] = points;
  const [from, to] = p1.time <= p2.time ? [p1, p2] : [p2, p1];
  const high = Math.max(p1.price, p2.price);
  const low = Math.min(p1.price, p2.price);
  const series = FIB_LEVELS.map((level) => {
    const price = high - (high - low) * level;
    const s = chart.addLineSeries({
      color: _cssVar("--text-muted"), lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed,
      lastValueVisible: false, priceLineVisible: false,
      title: `${(level * 100).toFixed(1)}%`,
    });
    s.setData([{ time: from.time, value: price }, { time: to.time, value: price }]);
    return s;
  });
  return { type: "series", series };
}

function _addTextAnnotation(chart, containerId, point) {
  const label = window.prompt("Annotation text:");
  if (!label) return null;

  const container = document.getElementById(containerId);
  const handles = _priceCharts[containerId];
  const el = document.createElement("div");
  el.className = "chart-text-annotation";
  el.textContent = label;
  container.parentElement.appendChild(el);

  const reposition = () => {
    const x = chart.timeScale().timeToCoordinate(point.time);
    const y = handles.candleSeries.priceToCoordinate(point.price);
    if (x === null || y === null) {
      el.style.display = "none";
      return;
    }
    el.style.display = "block";
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
  };
  reposition();
  chart.timeScale().subscribeVisibleLogicalRangeChange(reposition);

  return {
    type: "text", el,
    unsubscribe: () => chart.timeScale().unsubscribeVisibleLogicalRangeChange(reposition),
  };
}

function _removeDrawing(chart, drawing) {
  if (drawing.type === "series") drawing.series.forEach((s) => chart.removeSeries(s));
  else if (drawing.type === "text") {
    drawing.unsubscribe();
    drawing.el.remove();
  }
}

function _handleDrawClick(containerId, param) {
  const state = _drawStateFor(containerId);
  if (!state.tool || !param.point || param.time === undefined) return;

  const handles = _priceCharts[containerId];
  const price = handles.candleSeries.coordinateToPrice(param.point.y);
  if (price === null) return;
  state.pendingPoints.push({ time: param.time, price });

  const needed = TOOL_POINTS_NEEDED[state.tool];
  if (state.pendingPoints.length < needed) return;

  const points = state.pendingPoints;
  const chart = handles.chart;
  let drawing = null;
  if (state.tool === "trendline") drawing = _addTrendLine(chart, points);
  else if (state.tool === "hline") drawing = _addHorizontalLine(chart, containerId, points[0]);
  else if (state.tool === "channel") drawing = _addParallelChannel(chart, points);
  else if (state.tool === "fib") drawing = _addFibRetracement(chart, points);
  else if (state.tool === "text") drawing = _addTextAnnotation(chart, containerId, points[0]);

  if (drawing) state.drawings.push(drawing);
  state.pendingPoints = [];
  state.tool = null;
  _updateDrawToolbarUi(containerId);
}

function _updateDrawToolbarUi(containerId) {
  const state = _drawStateFor(containerId);
  const toolbar = document.querySelector(`[data-draw-toolbar-for="${containerId}"]`);
  if (!toolbar) return;
  toolbar.querySelectorAll("[data-draw-tool]").forEach((b) => {
    b.classList.toggle("active", b.dataset.drawTool === (state.tool || "cursor"));
  });
}

function wireDrawingToolbar(toolbarId, containerId) {
  const toolbar = document.getElementById(toolbarId);
  if (!toolbar) return;
  toolbar.dataset.drawToolbarFor = containerId;

  toolbar.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-draw-tool]");
    if (!btn) return;
    const tool = btn.dataset.drawTool;
    const state = _drawStateFor(containerId);

    if (tool === "clear") {
      const handles = _priceCharts[containerId];
      if (handles) state.drawings.forEach((d) => _removeDrawing(handles.chart, d));
      state.drawings = [];
      return;
    }

    state.pendingPoints = [];
    state.tool = tool === "cursor" ? null : (state.tool === tool ? null : tool); // click active tool again to cancel
    _updateDrawToolbarUi(containerId);
  });
}

function _createOscillatorChart(containerId, height) {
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
  return chart;
}

// Keeps a sub-pane's time axis (RSI/MACD) panning/zooming in lockstep with
// the main price chart above it - the standard lightweight-charts pattern
// for multi-pane indicators, since panes are separate chart instances.
function _syncTimeScales(chartA, chartB) {
  let syncing = false;
  chartA.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (syncing || !range) return;
    syncing = true;
    chartB.timeScale().setVisibleLogicalRange(range);
    syncing = false;
  });
  chartB.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (syncing || !range) return;
    syncing = true;
    chartA.timeScale().setVisibleLogicalRange(range);
    syncing = false;
  });
}

function hideOscillatorPane(paneContainerId) {
  const container = document.getElementById(paneContainerId);
  if (!container) return;
  container.innerHTML = "";
  container.style.display = "none";
  delete _oscillatorPanes[paneContainerId];
}

function renderRsiPane(paneContainerId, mainContainerId, times, rsiValues) {
  const container = document.getElementById(paneContainerId);
  const mainHandles = _priceCharts[mainContainerId];
  if (!mainHandles || !times.length) return;
  container.style.display = "block";

  if (!_oscillatorPanes[paneContainerId]) {
    const chart = _createOscillatorChart(paneContainerId, OSCILLATOR_HEIGHT);
    const line = chart.addLineSeries({ color: _cssVar("--series-2"), lineWidth: 2 });
    line.createPriceLine({
      price: 70, color: _cssVar("--critical"), lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: "70",
    });
    line.createPriceLine({
      price: 30, color: _cssVar("--good"), lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: "30",
    });
    _oscillatorPanes[paneContainerId] = { chart, line };
    _syncTimeScales(mainHandles.chart, chart);
  }

  _oscillatorPanes[paneContainerId].line.setData(
    rsiValues.map((v, i) => ({ time: times[i], value: v }))
  );
}

function renderMacdPane(paneContainerId, mainContainerId, times, macdData) {
  const container = document.getElementById(paneContainerId);
  const mainHandles = _priceCharts[mainContainerId];
  if (!mainHandles || !times.length) return;
  container.style.display = "block";

  if (!_oscillatorPanes[paneContainerId]) {
    const chart = _createOscillatorChart(paneContainerId, OSCILLATOR_HEIGHT);
    const histogram = chart.addHistogramSeries({ priceFormat: { type: "price", precision: 2 } });
    const macdLine = chart.addLineSeries({ color: _cssVar("--series-2"), lineWidth: 2 });
    const signalLine = chart.addLineSeries({ color: _cssVar("--critical"), lineWidth: 1 });
    _oscillatorPanes[paneContainerId] = { chart, histogram, macdLine, signalLine };
    _syncTimeScales(mainHandles.chart, chart);
  }

  const { histogram, macdLine, signalLine } = _oscillatorPanes[paneContainerId];
  histogram.setData(
    macdData.histogram.map((v, i) => ({
      time: times[i], value: v, color: v >= 0 ? _cssVar("--good") : _cssVar("--critical"),
    }))
  );
  macdLine.setData(macdData.macd.map((v, i) => ({ time: times[i], value: v })));
  signalLine.setData(macdData.signal.map((v, i) => ({ time: times[i], value: v })));
}

// ADX values are null for candles before the continuous multi-day series has
// enough history to seed Wilder's smoothing (see
// vwap_strategy.align_adx_to_candles) - those points are dropped rather than
// plotted as 0, so the line simply starts once real data exists instead of
// implying "definitely not trending" for a stretch that's actually just
// unknown. threshold draws a reference line at the live entry gate's own
// cutoff (config.TREND_STRATEGY_MIN_ADX) so it's visually obvious whether
// a given moment would have passed or failed the real gate.
function renderAdxPane(paneContainerId, mainContainerId, times, adxValues, threshold) {
  const container = document.getElementById(paneContainerId);
  const mainHandles = _priceCharts[mainContainerId];
  if (!mainHandles || !times.length) return;
  container.style.display = "block";

  if (!_oscillatorPanes[paneContainerId]) {
    const chart = _createOscillatorChart(paneContainerId, OSCILLATOR_HEIGHT);
    const line = chart.addLineSeries({ color: _cssVar("--series-2"), lineWidth: 2 });
    _oscillatorPanes[paneContainerId] = { chart, line, thresholdLine: null };
    _syncTimeScales(mainHandles.chart, chart);
  }

  const pane = _oscillatorPanes[paneContainerId];
  const points = adxValues
    .map((v, i) => ({ time: times[i], value: v }))
    .filter((p) => p.value !== null && p.value !== undefined);
  pane.line.setData(points);

  if (pane.thresholdLine) {
    pane.line.removePriceLine(pane.thresholdLine);
    pane.thresholdLine = null;
  }
  if (threshold != null) {
    pane.thresholdLine = pane.line.createPriceLine({
      price: threshold, color: _cssVar("--warning"), lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: `min ${threshold}`,
    });
  }
}

const _lastIndicatorData = {}; // containerId -> { times, bollinger, rsi, macd, adx, adxThreshold } - for indicator toggle checkboxes

function getLastIndicatorData(containerId) {
  return _lastIndicatorData[containerId] || null;
}

function renderPriceVwapChart(containerId, data) {
  const candles = data.candles || [];
  const vwap = data.vwap || [];
  const sma = data.sma || [];
  const signals = data.signals || [];

  const container = document.getElementById(containerId);
  if (!candles.length) {
    container.innerHTML = "";
    delete _priceCharts[containerId];
    delete _lastIndicatorData[containerId];
    return false;
  }

  if (!_priceCharts[containerId]) {
    _priceCharts[containerId] = _createPriceChart(containerId);
  }
  const handles = _priceCharts[containerId];
  const { candleSeries, volumeSeries, vwapSeries, smaSeries, bollingerUpper, bollingerMiddle, bollingerLower } = handles;

  const times = candles.map((c) => _istStringToUtcSeconds(c.date));
  _lastIndicatorData[containerId] = {
    times,
    bollinger: data.bollinger || { upper: [], middle: [], lower: [] },
    rsi: data.rsi || [],
    macd: data.macd || { macd: [], signal: [], histogram: [] },
    adx: data.adx || [],
    adxThreshold: data.adx_threshold,
  };

  candleSeries.setData(_candlesToSeriesData(handles.mainSeriesType, candles, times));
  handles.lastCandles = candles;

  volumeSeries.setData(
    candles.map((c, i) => ({
      time: times[i],
      value: c.volume || 0,
      color: c.close >= c.open ? _cssVar("--good") : _cssVar("--critical"),
    }))
  );

  vwapSeries.setData(
    vwap.length === candles.length ? vwap.map((v, i) => ({ time: times[i], value: v })) : []
  );
  smaSeries.setData(
    sma.length === candles.length ? sma.map((v, i) => ({ time: times[i], value: v })) : []
  );

  const bollinger = data.bollinger || { upper: [], middle: [], lower: [] };
  const bollingerReady = bollinger.upper.length === candles.length;
  bollingerUpper.setData(bollingerReady ? bollinger.upper.map((v, i) => ({ time: times[i], value: v })) : []);
  bollingerMiddle.setData(bollingerReady ? bollinger.middle.map((v, i) => ({ time: times[i], value: v })) : []);
  bollingerLower.setData(bollingerReady ? bollinger.lower.map((v, i) => ({ time: times[i], value: v })) : []);

  const dateToTime = {};
  candles.forEach((c, i) => { dateToTime[c.date] = times[i]; });

  const markers = signals
    .filter((s) => dateToTime[s.date] !== undefined)
    .map((s) => ({
      time: dateToTime[s.date],
      position: s.direction === "LONG" ? "belowBar" : "aboveBar",
      color: s.direction === "LONG" ? _cssVar("--good") : _cssVar("--critical"),
      shape: s.direction === "LONG" ? "arrowUp" : "arrowDown",
      text: `${s.direction} @ ${s.entry_price.toFixed(2)}`,
    }));
  candleSeries.setMarkers(markers);
  handles.lastMarkers = markers;

  // Redraw stop-loss/target lines from scratch each render - the library
  // has no "update in place" for price lines, so clear the previous set
  // before adding the current signals'.
  _clearPriceLines(containerId);
  signals.forEach((s) => {
    _addPriceLine(containerId, candleSeries, {
      price: s.stop_loss,
      color: _cssVar("--critical"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `SL ${s.stop_loss.toFixed(2)}`,
    });
    _addPriceLine(containerId, candleSeries, {
      price: s.target,
      color: _cssVar("--good"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `TP ${s.target.toFixed(2)}`,
    });
  });

  return true;
}

// Same shape as renderPriceVwapChart, for the ORB strategy's chart - the
// only real difference is there's no VWAP line; instead the opening range
// high/low are drawn as two dashed price lines (the actual breakout levels
// this strategy trades off), redrawn from scratch alongside the signal
// stop-loss/target lines each render.
function renderOrbChart(containerId, data) {
  const candles = data.candles || [];
  const openingRange = data.opening_range || null;
  const signals = data.signals || [];

  const container = document.getElementById(containerId);
  if (!candles.length) {
    container.innerHTML = "";
    delete _priceCharts[containerId];
    delete _lastIndicatorData[containerId];
    return false;
  }

  if (!_priceCharts[containerId]) {
    _priceCharts[containerId] = _createPriceChart(containerId);
  }
  const handles = _priceCharts[containerId];
  const { candleSeries, volumeSeries, vwapSeries, smaSeries, bollingerUpper, bollingerMiddle, bollingerLower } = handles;

  const times = candles.map((c) => _istStringToUtcSeconds(c.date));
  _lastIndicatorData[containerId] = {
    times,
    bollinger: data.bollinger || { upper: [], middle: [], lower: [] },
    rsi: data.rsi || [],
    macd: data.macd || { macd: [], signal: [], histogram: [] },
    adx: data.adx || [],
    adxThreshold: data.adx_threshold,
  };

  candleSeries.setData(_candlesToSeriesData(handles.mainSeriesType, candles, times));
  handles.lastCandles = candles;

  volumeSeries.setData(
    candles.map((c, i) => ({
      time: times[i],
      value: c.volume || 0,
      color: c.close >= c.open ? _cssVar("--good") : _cssVar("--critical"),
    }))
  );

  vwapSeries.setData([]); // no VWAP concept on this chart
  smaSeries.setData([]); // no SMA concept on this chart

  const bollinger = data.bollinger || { upper: [], middle: [], lower: [] };
  const bollingerReady = bollinger.upper.length === candles.length;
  bollingerUpper.setData(bollingerReady ? bollinger.upper.map((v, i) => ({ time: times[i], value: v })) : []);
  bollingerMiddle.setData(bollingerReady ? bollinger.middle.map((v, i) => ({ time: times[i], value: v })) : []);
  bollingerLower.setData(bollingerReady ? bollinger.lower.map((v, i) => ({ time: times[i], value: v })) : []);

  const dateToTime = {};
  candles.forEach((c, i) => { dateToTime[c.date] = times[i]; });

  const markers = signals
    .filter((s) => dateToTime[s.date] !== undefined)
    .map((s) => ({
      time: dateToTime[s.date],
      position: s.direction === "LONG" ? "belowBar" : "aboveBar",
      color: s.direction === "LONG" ? _cssVar("--good") : _cssVar("--critical"),
      shape: s.direction === "LONG" ? "arrowUp" : "arrowDown",
      text: `${s.direction} @ ${s.entry_price.toFixed(2)}`,
    }));
  candleSeries.setMarkers(markers);
  handles.lastMarkers = markers;

  _clearPriceLines(containerId);
  if (openingRange) {
    _addPriceLine(containerId, candleSeries, {
      price: openingRange.high,
      color: _cssVar("--series-2"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `OR High ${openingRange.high.toFixed(2)}`,
    });
    _addPriceLine(containerId, candleSeries, {
      price: openingRange.low,
      color: _cssVar("--series-2"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `OR Low ${openingRange.low.toFixed(2)}`,
    });
  }
  signals.forEach((s) => {
    _addPriceLine(containerId, candleSeries, {
      price: s.stop_loss,
      color: _cssVar("--critical"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `SL ${s.stop_loss.toFixed(2)}`,
    });
    _addPriceLine(containerId, candleSeries, {
      price: s.target,
      color: _cssVar("--good"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `TP ${s.target.toFixed(2)}`,
    });
  });

  return true;
}

// The option actually bought/sold has its own price series, a different
// scale to the underlying future - no VWAP concept applies to it, and its
// stop-loss/target can't be projected in premium terms ahead of time (since
// premium doesn't move linearly with the underlying), so instead this marks
// the swing low/high the option's own price has actually reached, plus its
// real entry/exit points.
function renderOptionChart(containerId, optionData) {
  const container = document.getElementById(containerId);
  if (!optionData || !optionData.candles || !optionData.candles.length) {
    container.innerHTML = "";
    delete _priceCharts[containerId];
    return false;
  }

  if (!_priceCharts[containerId]) {
    _priceCharts[containerId] = _createPriceChart(containerId);
  }
  const handles = _priceCharts[containerId];
  const { candleSeries, volumeSeries, vwapSeries } = handles;
  const candles = optionData.candles;
  const times = candles.map((c) => _istStringToUtcSeconds(c.date));

  candleSeries.setData(_candlesToSeriesData(handles.mainSeriesType, candles, times));
  handles.lastCandles = candles;

  volumeSeries.setData(
    candles.map((c, i) => ({
      time: times[i],
      value: c.volume || 0,
      color: c.close >= c.open ? _cssVar("--good") : _cssVar("--critical"),
    }))
  );
  vwapSeries.setData([]); // no VWAP concept on the option's own chart

  const dateToTime = {};
  candles.forEach((c, i) => { dateToTime[c.date] = times[i]; });

  const markers = [];
  if (optionData.entry && dateToTime[optionData.entry.date] !== undefined) {
    markers.push({
      time: dateToTime[optionData.entry.date],
      position: "belowBar",
      color: _cssVar("--good"),
      shape: "arrowUp",
      text: `BUY @ ${optionData.entry.price.toFixed(2)}`,
    });
  }
  if (optionData.exit && dateToTime[optionData.exit.date] !== undefined) {
    markers.push({
      time: dateToTime[optionData.exit.date],
      position: "aboveBar",
      color: _cssVar("--critical"),
      shape: "arrowDown",
      text: `SELL @ ${optionData.exit.price.toFixed(2)} (${optionData.exit.reason})`,
    });
  }
  candleSeries.setMarkers(markers);
  handles.lastMarkers = markers;

  _clearPriceLines(containerId);
  if (optionData.swing_low != null) {
    _addPriceLine(containerId, candleSeries, {
      price: optionData.swing_low,
      color: _cssVar("--critical"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `Swing Low ${optionData.swing_low.toFixed(2)}`,
    });
  }
  if (optionData.swing_high != null) {
    _addPriceLine(containerId, candleSeries, {
      price: optionData.swing_high,
      color: _cssVar("--good"),
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `Swing High ${optionData.swing_high.toFixed(2)}`,
    });
  }

  return true;
}

// Wires the three indicator checkboxes (Bollinger/RSI/MACD) for one chart -
// shared between the live Strategy chart and the Backtest day chart, since
// both need identical toggle behavior. Call this once per toggle row at
// page load; it reads whatever indicator data was last stored for
// mainContainerId by renderPriceVwapChart, so toggling doesn't need a
// fresh fetch - just re-renders from data already in hand.
function wireIndicatorToggles(toggleRowId, mainContainerId, rsiPaneId, macdPaneId, adxPaneId) {
  const row = document.getElementById(toggleRowId);
  if (!row) return;

  row.addEventListener("change", (e) => {
    const checkbox = e.target.closest("input[data-indicator]");
    if (!checkbox) return;
    const indicator = checkbox.dataset.indicator;
    const checked = checkbox.checked;

    if (indicator === "bollinger") {
      setBollingerVisible(mainContainerId, checked);
      return;
    }

    const paneId = indicator === "rsi" ? rsiPaneId : indicator === "macd" ? macdPaneId : adxPaneId;
    if (!checked) {
      hideOscillatorPane(paneId);
      return;
    }

    const stored = getLastIndicatorData(mainContainerId);
    if (!stored) return;
    if (indicator === "rsi") {
      renderRsiPane(paneId, mainContainerId, stored.times, stored.rsi);
    } else if (indicator === "macd") {
      renderMacdPane(paneId, mainContainerId, stored.times, stored.macd);
    } else {
      renderAdxPane(paneId, mainContainerId, stored.times, stored.adx, stored.adxThreshold);
    }
  });
}

// Re-applies whatever indicators are currently checked, using the latest
// data just stored for mainContainerId - call this right after every
// renderPriceVwapChart() so a checked RSI/MACD/ADX/Bollinger stays live
// across refreshes instead of freezing at whatever it showed when first
// toggled on.
function refreshVisibleIndicators(toggleRowId, mainContainerId, rsiPaneId, macdPaneId, adxPaneId) {
  const row = document.getElementById(toggleRowId);
  if (!row) return;
  const stored = getLastIndicatorData(mainContainerId);
  if (!stored) return;

  row.querySelectorAll("input[data-indicator]").forEach((checkbox) => {
    if (!checkbox.checked) return;
    if (checkbox.dataset.indicator === "bollinger") {
      setBollingerVisible(mainContainerId, true);
    } else if (checkbox.dataset.indicator === "rsi") {
      renderRsiPane(rsiPaneId, mainContainerId, stored.times, stored.rsi);
    } else if (checkbox.dataset.indicator === "macd") {
      renderMacdPane(macdPaneId, mainContainerId, stored.times, stored.macd);
    } else if (checkbox.dataset.indicator === "adx" && adxPaneId) {
      renderAdxPane(adxPaneId, mainContainerId, stored.times, stored.adx, stored.adxThreshold);
    }
  });
}
