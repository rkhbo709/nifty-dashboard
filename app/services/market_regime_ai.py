"""AI market regime tile: periodically asks the Claude API to FORECAST what
NIFTY is likely to do next - continue its current directional bias, reverse
it, or go flat - from the same real indicators the dashboard already computes
(VWAP/SMA20/volume-surge off the current NIFTY future; PCR/OI, OI change over
MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME, max pain, and the option chain's own
OI-derived resistance/support strikes from the live option chain - see
pcr_calc.compute/compute_oi_by_strike/summarize_oi_by_strike, the same
helpers the PCR dashboard and vwap_credit_strategy's OI-level gate already
use). Purely informational/suggestion-only - shown as a dashboard
tile alongside the existing ADX-based market_regime.py, PCR, and breadth
reads. Does NOT gate or place any real strategy's entries; the accompanying
strategy suggestion (_suggest_strategy) is a deterministic, auditable mapping
in THIS code, not something the LLM decides - the LLM's job is only the
forecast judgment call.

This is deliberately a FORECAST, not a description of already-observed data -
the prompt asks "what happens NEXT", not "what does this data show". A
"continuation" or "reversal" call is a claim about the near future and should
be read (and validated) as one - see the real forward-looking backtest this
was checked against before shipping, which fed only data available as of
each point in time and compared the forecast to what NIFTY actually did in
the following window. The prompt's own horizon was later tightened from
15-30 minutes to 5-15 minutes (to match the dashboard's "Next 5-15 min"
column) - that tighter horizon has NOT been independently re-validated
against a fresh forward-looking backtest the way the original 15-30 minute
one was.

Degrades gracefully, never raises: no ANTHROPIC_API_KEY configured, outside
market hours, missing candle/quote data, or a failed API call all just leave
the cached result at whatever it last was (None before the first successful
tick) - this is not load-bearing for any real trade, so a bad tick should
never take down the strategy loops running alongside it.

VWAP/SMA20/volume are computed off the FUTURE's own candles (same primitives
vwap_strategy.py's own strategy loop uses - compute_vwap_series/
compute_sma_series/compute_volume_average_series), not the NIFTY index -
compute_vwap_series' own docstring notes NSE index candles report zero
volume, which would silently turn "VWAP" into a plain TWAP.
"""
import asyncio
import json
import logging

from app import ist_time, kite_client, state_store
from app.config import (
    ANTHROPIC_API_KEY,
    MARKET_REGIME_AI_LOOP_SECONDS,
    MARKET_REGIME_AI_MODEL,
    MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME,
    MARKET_REGIME_AI_TIMEFRAME,
    NIFTY_INDEX_KEY,
    TIMEFRAMES,
)
from app.services import historical_pcr, instruments, market_data, pcr_calc, vwap_strategy

logger = logging.getLogger(__name__)

_cache: dict = {
    "forecast": None, "trend": None, "confidence": None, "reasoning": None,
    "suggestion": None, "inputs": None, "fetched_at": None,
}

_FORECAST_SCHEMA = {
    "type": "object",
    "properties": {
        "forecast": {"type": "string", "enum": ["continuation", "reversal", "flat"]},
        "confidence": {"type": "integer"},
        "reasoning": {
            "type": "string",
            "description": (
                "2-3 short numbered pointers, not sentences or a paragraph - "
                "e.g. '1. Price above VWAP+SMA. 2. Put OI rising near support.'"
            ),
        },
    },
    "required": ["forecast", "confidence", "reasoning"],
    "additionalProperties": False,
}


def get_cached_market_regime() -> dict:
    return _cache


def _current_direction(inputs: dict) -> str:
    return "up" if inputs["spot"] >= inputs["vwap"] else "down"


def _trend_label(forecast: str, current_direction: str) -> str:
    """Absolute bullish/bearish/sideways read, for display - derived
    deterministically from the LLM's own forecast (continuation/reversal/
    flat, which is only ever relative to the CURRENT bias) plus that current
    bias itself, rather than asking the LLM for a second, separate label that
    could end up contradicting its own forecast/reasoning."""
    if forecast == "flat":
        return "sideways"
    if forecast == "continuation":
        return "bullish" if current_direction == "up" else "bearish"
    return "bearish" if current_direction == "up" else "bullish"  # reversal


def _suggest_strategy(forecast: str, inputs: dict) -> dict:
    """Deterministic, auditable mapping from the LLM's forecast + the
    CURRENT directional bias (spot vs VWAP - already in `inputs`, not
    something the LLM needs to also judge) to which of the app's own real
    strategies fits: continuation favors the directional, momentum-style
    strategies (VWAP/ORB/SMC) in whichever direction is already in play;
    reversal favors them in the OPPOSITE direction, since the bias that's
    been playing out is judged likely to flip; flat favors the market-
    neutral premium-selling structures (Straddle/Iron Condor/Credit Spread),
    which want chop, not a directional move either way. Suggestion only -
    does not place or gate any real order."""
    current_direction = _current_direction(inputs)

    if forecast == "flat":
        return {
            "strategies": ["Straddle", "Iron Condor", "Credit Spread"],
            "rationale": "Forecast is flat/range-bound - premium-selling structures profit from chop, not direction.",
        }

    direction = current_direction if forecast == "continuation" else ("down" if current_direction == "up" else "up")
    option_side = "CE (calls)" if direction == "up" else "PE (puts)"
    verb = "continuing" if forecast == "continuation" else "reversing into"
    return {
        "strategies": ["VWAP", "ORB", "SMC"],
        "rationale": f"Forecast is {forecast} - directional momentum strategies buying {option_side} fit a market {verb} the {direction} direction.",
    }


def _build_inputs(kite) -> dict | None:
    future = instruments.current_nifty_future(kite)
    if not future:
        return None
    candles = vwap_strategy.fetch_today_candles(kite, future, MARKET_REGIME_AI_TIMEFRAME)
    if len(candles) < 2:
        return None

    vwap_series = vwap_strategy.compute_vwap_series(candles)
    sma_series = vwap_strategy.compute_sma_series(candles)
    volume_avg_series = vwap_strategy.compute_volume_average_series(candles)
    i = len(candles) - 1
    recent_volume = vwap_strategy._recent_volume_sum(candles, i, window=5)

    cache = market_data.get_cache()
    option_meta = cache.get("option_meta", {})
    option_quotes = cache.get("option_quotes", {})
    index_quote = cache.get("equity_quotes", {}).get(NIFTY_INDEX_KEY)
    spot = index_quote["last_price"] if index_quote else None

    # Reference OI for the call_oi_change/put_oi_change reading - same
    # historical_pcr.get_reference_oi the PCR dashboard's own "change over
    # timeframe" column uses, narrowed to the strikes near spot (see
    # nearby_strike_tokens - fetching the WHOLE chain's OI history took ~85s
    # against Kite's rate limit in practice, for strikes that were never
    # going to be the resistance/support/max-pain levels near spot anyway).
    reference_oi = {}
    if option_meta.get("strikes_by_key"):
        tokens = pcr_calc.nearby_strike_tokens(option_meta, spot)
        try:
            reference_oi = historical_pcr.get_reference_oi(
                kite, MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME, TIMEFRAMES[MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME], tokens,
            )
        except Exception:
            logger.exception("market_regime_ai: reference OI fetch failed")

    pcr_result = pcr_calc.compute(option_quotes, option_meta, reference_oi_by_token=reference_oi or None)
    oi_strikes = pcr_calc.compute_oi_by_strike(option_quotes, option_meta, spot=spot)
    oi_summary = pcr_calc.summarize_oi_by_strike(oi_strikes, pcr=pcr_result.get("pcr"), spot=spot)

    return {
        "spot": candles[-1]["close"],
        "index_spot": spot,
        "vwap": vwap_series[-1],
        "sma20": sma_series[-1],
        "recent_volume": recent_volume,
        "volume_average": volume_avg_series[-1],
        "pcr": pcr_result.get("pcr"),
        "call_oi": pcr_result.get("call_oi"),
        "put_oi": pcr_result.get("put_oi"),
        "call_oi_change": pcr_result.get("call_oi_change"),
        "put_oi_change": pcr_result.get("put_oi_change"),
        "resistance_strike": oi_summary["resistance_strike"] if oi_summary else None,
        "support_strike": oi_summary["support_strike"] if oi_summary else None,
        "max_pain": oi_summary["max_pain"] if oi_summary else None,
    }


def _classify(inputs: dict) -> dict | None:
    import anthropic

    current_direction = _current_direction(inputs)
    prompt = (
        f"NIFTY future spot: {inputs['spot']:.2f}\n"
        f"VWAP: {inputs['vwap']:.2f}\n"
        f"SMA20: {inputs['sma20']:.2f}\n"
        f"Recent volume (last 5 candles): {inputs['recent_volume']:.0f}, "
        f"rolling average volume per candle: {inputs['volume_average']:.0f}\n"
        f"Put/Call ratio: {inputs['pcr']}\n"
        f"Total Call OI: {inputs['call_oi']}, Total Put OI: {inputs['put_oi']}\n"
        f"Call OI change ({MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME}): {inputs['call_oi_change']}, "
        f"Put OI change ({MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME}): {inputs['put_oi_change']}\n"
        f"Nearest resistance (heaviest Call OI strike): {inputs['resistance_strike']}, "
        f"nearest support (heaviest Put OI strike): {inputs['support_strike']}\n"
        f"Max pain: {inputs['max_pain']}\n\n"
        f"The market's current directional bias (spot vs VWAP) is {current_direction}. "
        "Based on these real intraday indicators, predict what NIFTY is likely to do NEXT "
        "over the following 5-15 minutes - not what the data already shows, but where it's "
        "headed: will the current directional bias CONTINUE, REVERSE, or go FLAT "
        "(range-bound, no clear direction)? Weigh the OI buildup (rising call OI near "
        "resistance / rising put OI near support suggests that level holds; OI unwinding "
        "suggests it's more likely to give way), where spot sits relative to max pain, and "
        "how close spot already is to the resistance/support levels, alongside the VWAP/SMA/ "
        "volume picture. Give a confidence 0-100 and reasoning as 2-3 short numbered pointers "
        "(e.g. \"1. ... 2. ...\") - not full sentences or a paragraph."
    )
    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=MARKET_REGIME_AI_MODEL,
            max_tokens=300,
            output_config={"format": {"type": "json_schema", "schema": _FORECAST_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            logger.warning("market_regime_ai: classification request refused")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception:
        logger.exception("market_regime_ai: classification call failed")
        return None


def _during_market_hours() -> bool:
    return not ist_time.before_market_open_today() and not ist_time.is_past_ist_time("15:30")


def _tick() -> None:
    if not ANTHROPIC_API_KEY:
        return
    if not kite_client.is_authenticated():
        return
    if not _during_market_hours():
        return

    kite = kite_client.get_kite()
    inputs = _build_inputs(kite)
    if inputs is None:
        return

    result = _classify(inputs)
    if result is None:
        return

    trend = _trend_label(result["forecast"], _current_direction(inputs))
    suggestion = _suggest_strategy(result["forecast"], inputs)
    _cache.update({
        "forecast": result["forecast"],
        "trend": trend,
        "confidence": result["confidence"],
        "reasoning": result["reasoning"],
        "suggestion": suggestion,
        "inputs": inputs,
        "fetched_at": ist_time.now_ist().isoformat(),
    })
    state_store.log_market_regime_ai_event({
        "forecast": result["forecast"],
        "trend": trend,
        "confidence": result["confidence"],
        "reasoning": result["reasoning"],
        "suggestion": suggestion,
        "inputs": inputs,
    })


async def refresh_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("market_regime_ai tick failed")
        await asyncio.sleep(MARKET_REGIME_AI_LOOP_SECONDS)
