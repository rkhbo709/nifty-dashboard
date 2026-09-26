"""Generic technical indicators, decoupled from any specific strategy - pure
functions over a candle list (the same {"high","low","close",...} shape used
throughout this project), so they're usable on any chart (live strategy,
backtest day view) without depending on vwap_strategy's own state. Values
line up index-for-index with the candles they were computed from, matching
the convention compute_vwap_series()/compute_ema_series() already use.
"""


def compute_bollinger_bands(candles: list[dict], period: int = 20, num_std: float = 2.0) -> dict:
    """Middle band = simple moving average of closes; upper/lower = that
    average +/- num_std standard deviations, both over the trailing
    `period` closes (or however many are available so far, like the
    volume-average filter does) - not a full look-back-only-when-full
    window, so bands exist from the very first candle."""
    closes = [c["close"] for c in candles]
    upper, middle, lower = [], [], []
    for i in range(len(closes)):
        window = closes[max(0, i - period + 1):i + 1]
        mean = sum(window) / len(window)
        variance = sum((x - mean) ** 2 for x in window) / len(window)
        std = variance ** 0.5
        middle.append(mean)
        upper.append(mean + num_std * std)
        lower.append(mean - num_std * std)
    return {"upper": upper, "middle": middle, "lower": lower}


def compute_rsi(candles: list[dict], period: int = 14) -> list[float]:
    """Wilder's RSI: the first `period` gains/losses are simple-averaged to
    seed avg_gain/avg_loss, then smoothed thereafter
    (avg = (avg*(period-1) + latest) / period) - the standard RSI
    definition. Candles before enough history exists to compute a real
    value read as a neutral 50, rather than an arbitrary early spike."""
    closes = [c["close"] for c in candles]
    if not closes:
        return []

    rsis = [50.0]
    gains, losses = [], []
    avg_gain = avg_loss = None

    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        if avg_gain is None:
            gains.append(gain)
            losses.append(loss)
            if len(gains) == period:
                avg_gain = sum(gains) / period
                avg_loss = sum(losses) / period
            else:
                rsis.append(50.0)
                continue
        else:
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period

        if avg_loss == 0:
            rsis.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsis.append(100 - 100 / (1 + rs))

    return rsis


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2 / (period + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(v * alpha + result[-1] * (1 - alpha))
    return result


def compute_macd(candles: list[dict], fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    """Standard MACD: EMA(fast) - EMA(slow) is the MACD line, its own
    EMA(signal) is the signal line, and their difference is the histogram."""
    closes = [c["close"] for c in candles]
    fast_ema = _ema_series(closes, fast)
    slow_ema = _ema_series(closes, slow)
    macd_line = [f - s for f, s in zip(fast_ema, slow_ema)]
    signal_line = _ema_series(macd_line, signal)
    histogram = [m - s for m, s in zip(macd_line, signal_line)]
    return {"macd": macd_line, "signal": signal_line, "histogram": histogram}


def compute_adx(candles: list[dict], period: int = 14) -> list[float]:
    """Wilder's ADX - measures trend STRENGTH regardless of direction (used
    here as a regime filter: low ADX = range-bound/mean-reverting, favoring
    a straddle/condor; high ADX = trending, where selling premium against a
    directional move is the wrong trade). Needs high/low/close per candle
    (unlike the others above, which only need close).

    Per-candle true range and directional movement are Wilder-smoothed
    (avg = (avg*(period-1) + latest) / period, the same recurrence RSI's
    avg_gain/avg_loss uses) into +DI/-DI, whose normalized difference (DX) is
    itself Wilder-smoothed into ADX. Candles before enough history exists to
    seed the smoothing read as 0 (no trend signal yet) rather than an
    arbitrary early value."""
    if len(candles) < 2:
        return [0.0] * len(candles)

    trs, plus_dms, minus_dms = [0.0], [0.0], [0.0]
    for i in range(1, len(candles)):
        high, low, prev_high, prev_low, prev_close = (
            candles[i]["high"], candles[i]["low"],
            candles[i - 1]["high"], candles[i - 1]["low"], candles[i - 1]["close"],
        )
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0) else 0.0
        trs.append(tr)
        plus_dms.append(plus_dm)
        minus_dms.append(minus_dm)

    adx = [0.0] * len(candles)
    atr = avg_plus_dm = avg_minus_dm = prev_adx = None
    dx_values = []

    for i in range(1, len(candles)):
        if atr is None:
            if i < period:
                continue
            atr = sum(trs[1:period + 1]) / period
            avg_plus_dm = sum(plus_dms[1:period + 1]) / period
            avg_minus_dm = sum(minus_dms[1:period + 1]) / period
        else:
            atr = (atr * (period - 1) + trs[i]) / period
            avg_plus_dm = (avg_plus_dm * (period - 1) + plus_dms[i]) / period
            avg_minus_dm = (avg_minus_dm * (period - 1) + minus_dms[i]) / period

        if atr == 0:
            continue

        plus_di = 100 * avg_plus_dm / atr
        minus_di = 100 * avg_minus_dm / atr
        di_sum = plus_di + minus_di
        dx = 100 * abs(plus_di - minus_di) / di_sum if di_sum else 0.0
        dx_values.append(dx)

        if len(dx_values) < period:
            continue
        if prev_adx is None:
            prev_adx = sum(dx_values[-period:]) / period
        else:
            prev_adx = (prev_adx * (period - 1) + dx) / period
        adx[i] = prev_adx

    return adx
