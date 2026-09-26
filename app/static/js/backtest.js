let selectedBacktestBiasTimeframe = "5m";
let selectedBacktestEntryTimeframe = "1m";
let lastBacktestBiasTimeframe = "5m";
let lastBacktestEntryTimeframe = "1m"; // the timeframes the currently-shown trades were run against
let lastBacktestTrades = [];

// Equity curves are built on the same vendored TradingView lightweight-charts
// library as the main price charts (see price-chart.js's _createPriceChart) -
// one chart instance per container, cached and updated via .setData() so a
// re-run doesn't recreate it from scratch. Reuses _cssVar/_istStringToUtcSeconds
// from price-chart.js (loaded first, same global scope).
const _equityCharts = {}; // containerId -> { chart, series, zeroLine, dates }

function _createEquityChart(containerId) {
  const container = document.getElementById(containerId);
  const chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: 160,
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

  const series = chart.addAreaSeries({
    lineWidth: 2,
    priceLineVisible: false,
    lastValueVisible: true,
  });

  window.addEventListener("resize", () => chart.resize(container.clientWidth, 160));

  // Crosshair legend overlay - "Trade N (date): ±points", same pattern as
  // the main price chart's OHLC legend.
  const legendEl = document.createElement("div");
  legendEl.className = "chart-legend-overlay";
  legendEl.style.display = "none";
  container.parentElement.appendChild(legendEl);

  chart.subscribeCrosshairMove((param) => {
    const handles = _equityCharts[containerId];
    if (!handles || !param.time) {
      legendEl.style.display = "none";
      return;
    }
    const data = param.seriesData.get(handles.series);
    if (!data) {
      legendEl.style.display = "none";
      return;
    }
    const index = handles.times.indexOf(param.time);
    const dateText = index >= 0 && handles.dates[index] ? handles.dates[index] + " — " : "";
    legendEl.style.display = "block";
    legendEl.innerHTML = `${dateText}${data.value >= 0 ? "+" : ""}${data.value.toFixed(2)} pts`;
  });

  return { chart, series };
}

// `dates` is an array of "yyyy-mm-dd HH:MM:SS"-style timestamp strings, one
// per curve point, in the same field each strategy already logs a trade's
// own entry time under (VWAP/ORB/SMC: "date", Straddle: "entry_time") -
// passed in already-extracted so this function stays strategy-agnostic.
function renderEquityCurve(curve, dates, wrapId = "equity-chart-wrap", containerId = "equity-chart") {
  const wrap = document.getElementById(wrapId);

  if (!curve.length) {
    wrap.style.display = "none";
    return;
  }
  wrap.style.display = "block";

  if (!_equityCharts[containerId]) {
    _equityCharts[containerId] = _createEquityChart(containerId);
  }
  const handles = _equityCharts[containerId];

  const times = curve.map((_, i) => _istStringToUtcSeconds(dates[i]));
  const finalUp = curve[curve.length - 1] >= 0;
  const color = finalUp ? _cssVar("--good") : _cssVar("--critical");
  handles.series.applyOptions({
    lineColor: color,
    topColor: color + "38", // ~22% alpha, matching the old SVG gradient's top stop
    bottomColor: color + "00",
  });
  handles.series.setData(curve.map((v, i) => ({ time: times[i], value: v })));
  if (handles.zeroLine) handles.series.removePriceLine(handles.zeroLine);
  handles.zeroLine = handles.series.createPriceLine({
    price: 0, color: _cssVar("--text-muted"), lineWidth: 1,
    lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: false,
  });
  handles.times = times;
  handles.dates = dates;
}

function _criteriaCell(passed) {
  return `<td class="${passed ? "crit-yes" : "crit-no"}">${passed ? "Yes" : "No"}</td>`;
}

function renderBacktestTrades(trades) {
  lastBacktestTrades = trades;
  const el = document.getElementById("backtest-trades");
  if (!trades.length) {
    el.textContent = "No trades in this period.";
    return;
  }
  const rows = trades
    .map((t, i) => {
      const cls = t.points >= 0 ? "good" : "critical";
      const sign = t.points >= 0 ? "+" : "";
      const c = t.criteria || {};
      const optionText = t.option_tradingsymbol
        ? `${t.option_tradingsymbol} (${t.option_delta.toFixed(2)})`
        : "–";
      return `<tr class="clickable-row" data-date="${t.trade_date}" data-index="${i}">
        <td>${t.date}</td>
        <td class="${t.direction === "LONG" ? "good" : "critical"}">${t.direction}</td>
        <td>${optionText}</td>
        <td>${t.entry_price.toFixed(2)}</td>
        <td>${t.exit_price.toFixed(2)}</td>
        <td>${t.exit_reason}</td>
        <td class="${cls}">${sign}${t.points.toFixed(2)}</td>
        <td>${t.stop_loss.toFixed(2)}</td>
        <td>${t.target.toFixed(2)}</td>
        ${_criteriaCell(c.bias)}
        ${_criteriaCell(c.rejection_candle)}
        ${_criteriaCell(c.volume_surge)}
        ${_criteriaCell(c.breakout)}
        ${_criteriaCell(c.near_vwap)}
        ${_criteriaCell(c.strong_trend)}
        ${_criteriaCell(c.entry_window)}
      </tr>`;
    })
    .join("");
  el.innerHTML = `<table class="criteria-table">
    <thead><tr>
      <th>Time</th><th>Dir</th><th>Option (delta)</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Points</th>
      <th>Premium SL</th><th>Premium TP</th><th>Bias</th><th>Rejection</th><th>Volume</th><th>Breakout</th><th>Near VWAP</th><th>Strong Trend</th><th>Window</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

async function loadBacktestDayChart(date, trade) {
  const statusEl = document.getElementById("backtest-day-chart-status");
  const optionStatusEl = document.getElementById("backtest-option-chart-status");
  statusEl.textContent = `Loading ${date} chart…`;
  try {
    const tokenParam = trade && trade.option_instrument_token
      ? `&instrument_token=${trade.option_instrument_token}`
      : "";
    const data = await apiGet(
      `/api/backtest/day?date=${encodeURIComponent(date)}&bias_timeframe=${lastBacktestBiasTimeframe}` +
      `&entry_timeframe=${lastBacktestEntryTimeframe}${tokenParam}`
    );
    const rendered = renderPriceVwapChart("backtest-day-chart-container", data);
    statusEl.textContent = rendered ? `Showing ${date} (${lastBacktestEntryTimeframe})` : `No candles for ${date}.`;
    refreshVisibleIndicators("backtest-indicator-toggles", "backtest-day-chart-container", "backtest-rsi-pane", "backtest-macd-pane");

    const optionData = data.option && trade
      ? {
          ...data.option,
          entry: { date: trade.date, price: trade.entry_price, direction: trade.direction },
          exit: { date: trade.exit_time, price: trade.exit_price, reason: trade.exit_reason },
        }
      : null;
    const optionRendered = renderOptionChart("backtest-option-chart-container", optionData);
    optionStatusEl.textContent = optionRendered ? "" : "No option data for this day.";
  } catch (e) {
    statusEl.textContent = "Chart failed: " + e.message;
    optionStatusEl.textContent = "";
  }
}

document.getElementById("backtest-trades").addEventListener("click", (e) => {
  const row = e.target.closest(".clickable-row");
  if (!row) return;
  const trade = lastBacktestTrades[Number(row.dataset.index)];
  loadBacktestDayChart(row.dataset.date, trade);
});

document.getElementById("backtest-bias-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedBacktestBiasTimeframe = btn.dataset.tf;
  document.querySelectorAll("#backtest-bias-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("backtest-entry-timeframe-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  selectedBacktestEntryTimeframe = btn.dataset.tf;
  document.querySelectorAll("#backtest-entry-timeframe-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
});

document.getElementById("backtest-run-btn").addEventListener("click", async () => {
  const btn = document.getElementById("backtest-run-btn");
  const loading = document.getElementById("backtest-loading");

  btn.disabled = true;
  document.querySelectorAll("#backtest-bias-timeframe-row .tf-btn, #backtest-entry-timeframe-row .tf-btn")
    .forEach((b) => { b.disabled = true; });
  loading.style.display = "block";
  loading.textContent =
    `Running ${selectedBacktestBiasTimeframe}/${selectedBacktestEntryTimeframe} backtest over the last 7 days ` +
    `(strike is re-selected per trade from that day's own option chain - can take a couple of minutes)…`;

  lastBacktestBiasTimeframe = selectedBacktestBiasTimeframe;
  lastBacktestEntryTimeframe = selectedBacktestEntryTimeframe;
  const skipVolumeFilter = document.getElementById("backtest-skip-volume-filter").checked;
  const volumeParam = skipVolumeFilter ? "&volume_surge_multiplier=0" : "";
  const stoplossBuffer = document.getElementById("backtest-stoploss-buffer").value;
  const targetRr = document.getElementById("backtest-target-rr").value;
  const paramSuffix = `${volumeParam}&stoploss_buffer=${stoplossBuffer}&target_rr=${targetRr}`;

  try {
    const data = await apiGet(
      `/api/backtest?bias_timeframe=${selectedBacktestBiasTimeframe}&entry_timeframe=${selectedBacktestEntryTimeframe}&days=7${paramSuffix}`
    );

    document.getElementById("backtest-summary").style.display = "grid";
    document.getElementById("bt-total-trades").textContent = data.total_trades;
    document.getElementById("bt-win-rate").textContent =
      data.win_rate === null ? "–" : data.win_rate.toFixed(1) + "%";

    const totalPointsEl = document.getElementById("bt-total-points");
    totalPointsEl.textContent = (data.total_points >= 0 ? "+" : "") + data.total_points.toFixed(2);
    totalPointsEl.className = "stat-value " + (data.total_points >= 0 ? "good" : "critical");

    document.getElementById("bt-avg-win-loss").textContent =
      `${data.avg_win === null ? "–" : "+" + data.avg_win.toFixed(2)} / ${data.avg_loss === null ? "–" : data.avg_loss.toFixed(2)}`;

    document.getElementById("bt-days-with-data").textContent = `${data.trading_days_with_data} / ${data.days}`;

    const expiryText = data.expiry ? `${data.expiry} (${data.expiry_type})` : "none resolved";
    const volumeText = data.volume_surge_multiplier > 0
      ? `volume filter ${data.volume_surge_multiplier}x average`
      : "volume filter OFF (test)";
    const paramsText = `SL buffer ${data.stoploss_buffer}pts · target RR 1:${data.target_rr}`;
    document.getElementById("bt-options-used").textContent =
      `Expiry: ${expiryText} · strike re-selected per trade (see Option column) · ${volumeText} · ${paramsText}`;

    renderEquityCurve(data.equity_curve, data.trades.map((t) => t.date));
    renderBacktestTrades(data.trades);
  } catch (e) {
    document.getElementById("backtest-trades").textContent = "Backtest failed: " + e.message;
  } finally {
    btn.disabled = false;
    document.querySelectorAll("#backtest-bias-timeframe-row .tf-btn, #backtest-entry-timeframe-row .tf-btn")
      .forEach((b) => { b.disabled = false; });
    loading.style.display = "none";
  }
});

wireIndicatorToggles("backtest-indicator-toggles", "backtest-day-chart-container", "backtest-rsi-pane", "backtest-macd-pane");
