"""Market-regime classification that gates which structure (if any) the
short straddle strategy's daily entry uses:

- ADX(14) on the NIFTY future's daily candles >= MARKET_REGIME_ADX_HIGH_THRESHOLD
  -> "skip": trending, so selling premium risks losing more to the trend
  than theta can make back, regardless of volatility level.
- ADX below that (range-bound) and IV Rank >= MARKET_REGIME_IV_RANK_THRESHOLD
  -> "straddle": a confirmed range with still-decent premium.
- ADX below that but IV Rank also low -> "iron_condor": premium is thin, so
  the defined-risk structure suits the reduced reward better than a naked
  straddle.

IV Rank here is a proxy: India VIX's own percentile within its trailing
MARKET_REGIME_IV_RANK_LOOKBACK_DAYS range, since fetching and inverting
NIFTY's own historical option-chain IV over a year isn't practical. This is
an approximation worth knowing about - VIX is NIFTY's expected volatility,
not any single strike's actual IV, but it's the standard easily-available
stand-in.
"""
import datetime
import logging
import time

from app.config import (
    MARKET_REGIME_ADX_HIGH_THRESHOLD,
    MARKET_REGIME_IV_RANK_LOOKBACK_DAYS,
    MARKET_REGIME_IV_RANK_THRESHOLD,
)
from app.services import indicators, instruments

logger = logging.getLogger(__name__)

# How long a cached classify_regime() result is reused for the read-only
# "what would today's regime be right now" dashboard display - without this,
# every status poll (every ~15s from the browser) would trigger two more
# historical_data calls (ADX + VIX), on top of whatever the strategy's own
# tick loop is doing. The regime itself doesn't move fast enough to need
# fresher data than this.
REGIME_PREVIEW_TTL_SECONDS = 300
_regime_preview_cache: dict = {}

# Calendar days of daily candles to fetch for ADX - comfortably more trading
# days than ADX(14) needs to stabilize past its initial seeding.
ADX_LOOKBACK_DAYS = 60


def _fetch_daily_candles(kite, token: int, lookback_days: int) -> list[dict]:
    to_dt = datetime.datetime.now()
    from_dt = to_dt - datetime.timedelta(days=lookback_days)
    try:
        return kite.historical_data(token, from_dt, to_dt, "day")
    except Exception:
        logger.exception("daily historical_data fetch failed for token %s", token)
        return []


def compute_adx_level(kite) -> float | None:
    future = instruments.current_nifty_future(kite)
    if not future:
        return None
    candles = _fetch_daily_candles(kite, future["instrument_token"], ADX_LOOKBACK_DAYS)
    if len(candles) < 15:  # need at least period+1 candles for a real ADX(14) reading
        return None
    return indicators.compute_adx(candles, period=14)[-1]


def compute_intraday_adx_level(candles: list[dict], period: int = 14) -> float | None:
    """ADX(period) computed from the CALLER's own intraday-timeframe candles
    (VWAP/ORB/SMC's per-tick trend gate) - a finer granularity than
    compute_adx_level()'s daily-bar version (Straddle's once-a-day regime
    call), which barely moves within a single session since today's
    still-forming daily candle is only 1 of ~14 bars in that calculation.
    Callers pass a rolling multi-day window of these intraday candles (see
    vwap_strategy.fetch_recent_candles/TREND_ADX_LOOKBACK_DAYS,
    smc_strategy.fetch_bias_candles/SMC_BIAS_LOOKBACK_DAYS), not just
    today's - Wilder's smoothing is meant to carry across the day boundary
    the same way a real charting platform's ADX does, rather than reset to
    zero every market open. None means the series passed in is too short to
    seed the smoothing at all ("unknown, don't gate on it"), same convention
    compute_adx_level's None already uses at every call site."""
    if len(candles) < period + 1:
        return None
    return indicators.compute_adx(candles, period=period)[-1]


_adx_cache: dict = {}


def get_cached_adx_level(kite) -> float | None:
    """Same value as compute_adx_level(), cached for REGIME_PREVIEW_TTL_SECONDS.
    Daily ADX barely moves within a single trading day (it's built from
    daily bars, and today's still-forming bar is only one of the 14+ in the
    window), so this is safe to reuse across every tick of VWAP/ORB/SMC's
    entry checks without hammering Kite's historical_data endpoint 3x per
    strategy loop."""
    cached = _adx_cache.get("result")
    if cached and time.time() - cached["fetched_at"] < REGIME_PREVIEW_TTL_SECONDS:
        return cached["adx"]

    adx = compute_adx_level(kite)
    _adx_cache["result"] = {"adx": adx, "fetched_at": time.time()}
    return adx


def compute_iv_rank(kite) -> tuple[float, float] | None:
    """Returns (current_vix, iv_rank) or None if VIX data can't be
    resolved. iv_rank is today's VIX's percentile within its own trailing
    MARKET_REGIME_IV_RANK_LOOKBACK_DAYS range - 100 = the highest VIX
    reading in that window, 0 = the lowest."""
    token = instruments.vix_instrument_token(kite)
    if not token:
        return None
    candles = _fetch_daily_candles(kite, token, MARKET_REGIME_IV_RANK_LOOKBACK_DAYS)
    if not candles:
        return None

    closes = [c["close"] for c in candles]
    current_vix = closes[-1]
    vix_min, vix_max = min(closes), max(closes)
    if vix_max == vix_min:
        return current_vix, 50.0  # no range to rank against - treat as neutral
    iv_rank = (current_vix - vix_min) / (vix_max - vix_min) * 100
    return current_vix, iv_rank


def classify_regime(kite) -> dict:
    """Returns {"decision", "reason", "adx", "vix", "iv_rank"}. decision is
    one of "straddle" / "iron_condor" / "skip" / None - None means the
    underlying ADX or VIX data couldn't be resolved at all (a data
    availability gap, not a considered "skip" - the caller should retry
    later rather than treat it as today's decision)."""
    adx = compute_adx_level(kite)
    if adx is None:
        return {"decision": None, "reason": "no_adx_data", "adx": None, "vix": None, "iv_rank": None}

    if adx >= MARKET_REGIME_ADX_HIGH_THRESHOLD:
        return {"decision": "skip", "reason": "trending", "adx": adx, "vix": None, "iv_rank": None}

    iv_result = compute_iv_rank(kite)
    if iv_result is None:
        return {"decision": None, "reason": "no_vix_data", "adx": adx, "vix": None, "iv_rank": None}
    vix, iv_rank = iv_result

    if iv_rank >= MARKET_REGIME_IV_RANK_THRESHOLD:
        return {
            "decision": "straddle", "reason": "range_bound_decent_premium",
            "adx": adx, "vix": vix, "iv_rank": iv_rank,
        }

    return {
        "decision": "iron_condor", "reason": "range_bound_thin_premium",
        "adx": adx, "vix": vix, "iv_rank": iv_rank,
    }


def get_cached_regime_preview(kite) -> dict:
    """Same result as classify_regime(), cached for REGIME_PREVIEW_TTL_SECONDS
    - for a read-only dashboard display of "what would the strategy do right
    now", so the Iron Condor/straddle/skip logic is visible on the page at
    all times (not just when a position happens to be open or an entry has
    actually been attempted today)."""
    cached = _regime_preview_cache.get("result")
    if cached and time.time() - cached["fetched_at"] < REGIME_PREVIEW_TTL_SECONDS:
        return cached["regime"]

    regime = classify_regime(kite)
    _regime_preview_cache["result"] = {"regime": regime, "fetched_at": time.time()}
    return regime
