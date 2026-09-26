import datetime

import anthropic

from app.services import market_regime_ai


def minute_candle(dt, close, volume=1000):
    return {"date": dt, "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": volume}


class FakeKite:
    def __init__(self, candles=None):
        self._candles = candles or []

    def historical_data(self, token, from_dt, to_dt, interval):
        return self._candles


# --- _build_inputs ---

def test_build_inputs_none_without_future(monkeypatch):
    monkeypatch.setattr(market_regime_ai.instruments, "current_nifty_future", lambda k: None)
    assert market_regime_ai._build_inputs(FakeKite()) is None


def test_build_inputs_none_with_too_few_candles(monkeypatch):
    monkeypatch.setattr(market_regime_ai.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    monkeypatch.setattr(market_regime_ai.vwap_strategy, "fetch_today_candles", lambda k, i, tf: [minute_candle(datetime.datetime(2026, 1, 1, 9, 15), 100)])
    assert market_regime_ai._build_inputs(FakeKite()) is None


def test_build_inputs_returns_expected_keys(monkeypatch):
    candles = [
        minute_candle(datetime.datetime(2026, 1, 1, 9, 15), 100),
        minute_candle(datetime.datetime(2026, 1, 1, 9, 16), 102),
        minute_candle(datetime.datetime(2026, 1, 1, 9, 17), 104),
    ]
    monkeypatch.setattr(market_regime_ai.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    monkeypatch.setattr(market_regime_ai.vwap_strategy, "fetch_today_candles", lambda k, i, tf: candles)
    monkeypatch.setattr(
        market_regime_ai.market_data, "get_cache",
        lambda: {
            "option_quotes": {}, "option_meta": {},
            "equity_quotes": {market_regime_ai.NIFTY_INDEX_KEY: {"last_price": 104.5}},
        },
    )
    monkeypatch.setattr(market_regime_ai.pcr_calc, "compute", lambda oq, om, reference_oi_by_token=None: {"pcr": 0.95, "call_oi": 1000, "put_oi": 950})

    result = market_regime_ai._build_inputs(FakeKite())

    assert result is not None
    assert result["spot"] == 104
    assert result["index_spot"] == 104.5
    assert result["pcr"] == 0.95
    assert result["call_oi"] == 1000
    assert result["put_oi"] == 950
    assert "vwap" in result and "sma20" in result and "recent_volume" in result and "volume_average" in result
    # No option_meta/strikes in this fixture - OI-change/level fields degrade
    # to None rather than raising (see test below for the populated case).
    assert result["call_oi_change"] is None
    assert result["put_oi_change"] is None
    assert result["resistance_strike"] is None
    assert result["support_strike"] is None
    assert result["max_pain"] is None


def test_build_inputs_includes_oi_change_and_levels(monkeypatch):
    candles = [
        minute_candle(datetime.datetime(2026, 1, 1, 9, 15), 100),
        minute_candle(datetime.datetime(2026, 1, 1, 9, 16), 102),
        minute_candle(datetime.datetime(2026, 1, 1, 9, 17), 104),
    ]
    monkeypatch.setattr(market_regime_ai.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    monkeypatch.setattr(market_regime_ai.vwap_strategy, "fetch_today_candles", lambda k, i, tf: candles)

    option_meta = {
        "expiry": "2026-01-08",
        "strikes_by_key": {
            "NFO:NIFTY26010824000CE": {"strike": 24000, "instrument_token": 111, "tradingsymbol": "NIFTY26010824000CE"},
            "NFO:NIFTY26010824000PE": {"strike": 24000, "instrument_token": 222, "tradingsymbol": "NIFTY26010824000PE"},
        },
        "by_type": {"CE": ["NFO:NIFTY26010824000CE"], "PE": ["NFO:NIFTY26010824000PE"]},
    }
    option_quotes = {
        "NFO:NIFTY26010824000CE": {"oi": 1000, "last_price": 50, "volume": 10},
        "NFO:NIFTY26010824000PE": {"oi": 950, "last_price": 45, "volume": 10},
    }
    monkeypatch.setattr(
        market_regime_ai.market_data, "get_cache",
        lambda: {
            "option_quotes": option_quotes, "option_meta": option_meta,
            "equity_quotes": {market_regime_ai.NIFTY_INDEX_KEY: {"last_price": 24000.0}},
        },
    )
    monkeypatch.setattr(
        market_regime_ai.historical_pcr, "get_reference_oi",
        lambda kite, timeframe, minutes, tokens: {111: 800, 222: 900},
    )

    result = market_regime_ai._build_inputs(FakeKite())

    assert result is not None
    assert result["call_oi_change"] == 200
    assert result["put_oi_change"] == 50
    assert result["resistance_strike"] == 24000
    assert result["support_strike"] == 24000
    assert result["max_pain"] == 24000


# --- _classify ---

class _FakeTextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.stop_reason = stop_reason
        self.content = [_FakeTextBlock(text)]


class _FakeMessages:
    def __init__(self, response=None, raise_exc=None):
        self._response = response
        self._raise_exc = raise_exc

    def create(self, **kwargs):
        if self._raise_exc:
            raise self._raise_exc
        return self._response


class _FakeAnthropicClient:
    def __init__(self, messages):
        self.messages = messages


_INPUTS = {
    "spot": 24000.0, "index_spot": 24000.0, "vwap": 23990.0, "sma20": 23980.0,
    "recent_volume": 50000.0, "volume_average": 40000.0, "pcr": 1.1, "call_oi": 100, "put_oi": 110,
    "call_oi_change": 20, "put_oi_change": -15, "resistance_strike": 24100, "support_strike": 23900, "max_pain": 24000,
}


def test_classify_parses_valid_response(monkeypatch):
    response = _FakeResponse('{"forecast": "continuation", "confidence": 80, "reasoning": "Price above VWAP and SMA20 with volume surge."}')
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    result = market_regime_ai._classify(_INPUTS)

    assert result == {"forecast": "continuation", "confidence": 80, "reasoning": "Price above VWAP and SMA20 with volume surge."}


def test_classify_none_on_refusal(monkeypatch):
    response = _FakeResponse("", stop_reason="refusal")
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    assert market_regime_ai._classify(_INPUTS) is None


def test_classify_none_on_exception(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(raise_exc=RuntimeError("boom"))))

    assert market_regime_ai._classify(_INPUTS) is None


# --- _suggest_strategy ---

def test_suggest_strategy_continuation_up():
    inputs = {**_INPUTS, "spot": 24010.0, "vwap": 24000.0}
    result = market_regime_ai._suggest_strategy("continuation", inputs)
    assert result["strategies"] == ["VWAP", "ORB", "SMC"]
    assert "CE" in result["rationale"]
    assert "continuing the up" in result["rationale"]


def test_suggest_strategy_continuation_down():
    inputs = {**_INPUTS, "spot": 23990.0, "vwap": 24000.0}
    result = market_regime_ai._suggest_strategy("continuation", inputs)
    assert "PE" in result["rationale"]
    assert "continuing the down" in result["rationale"]


def test_suggest_strategy_reversal_flips_direction():
    # Current bias is up (spot > vwap) - reversal should suggest the PUT side.
    inputs = {**_INPUTS, "spot": 24010.0, "vwap": 24000.0}
    result = market_regime_ai._suggest_strategy("reversal", inputs)
    assert "PE" in result["rationale"]
    assert "reversing into the down" in result["rationale"]


def test_suggest_strategy_flat_suggests_premium_selling():
    result = market_regime_ai._suggest_strategy("flat", _INPUTS)
    assert result["strategies"] == ["Straddle", "Iron Condor", "Credit Spread"]


# --- _trend_label ---

def test_trend_label_flat_is_sideways():
    assert market_regime_ai._trend_label("flat", "up") == "sideways"
    assert market_regime_ai._trend_label("flat", "down") == "sideways"


def test_trend_label_continuation_matches_current_direction():
    assert market_regime_ai._trend_label("continuation", "up") == "bullish"
    assert market_regime_ai._trend_label("continuation", "down") == "bearish"


def test_trend_label_reversal_flips_current_direction():
    assert market_regime_ai._trend_label("reversal", "up") == "bearish"
    assert market_regime_ai._trend_label("reversal", "down") == "bullish"


# --- _tick ---

_EMPTY_CACHE = {
    "forecast": None, "trend": None, "confidence": None, "reasoning": None,
    "suggestion": None, "inputs": None, "fetched_at": None,
}


def test_tick_noop_when_no_api_key(monkeypatch):
    monkeypatch.setattr(market_regime_ai, "ANTHROPIC_API_KEY", None)
    monkeypatch.setattr(market_regime_ai.kite_client, "is_authenticated", lambda: True)
    market_regime_ai._cache.update(_EMPTY_CACHE)
    market_regime_ai._tick()
    assert market_regime_ai._cache["forecast"] is None


def test_tick_noop_when_not_authenticated(monkeypatch):
    monkeypatch.setattr(market_regime_ai, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(market_regime_ai.kite_client, "is_authenticated", lambda: False)
    market_regime_ai._cache.update(_EMPTY_CACHE)
    market_regime_ai._tick()
    assert market_regime_ai._cache["forecast"] is None


def test_tick_noop_outside_market_hours(monkeypatch):
    monkeypatch.setattr(market_regime_ai, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(market_regime_ai.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(market_regime_ai, "_during_market_hours", lambda: False)
    market_regime_ai._cache.update(_EMPTY_CACHE)
    market_regime_ai._tick()
    assert market_regime_ai._cache["forecast"] is None


def test_tick_updates_cache_on_success(monkeypatch):
    monkeypatch.setattr(market_regime_ai, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(market_regime_ai.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(market_regime_ai, "_during_market_hours", lambda: True)
    monkeypatch.setattr(market_regime_ai.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(market_regime_ai, "_build_inputs", lambda kite: _INPUTS)
    monkeypatch.setattr(market_regime_ai, "_classify", lambda inputs: {"forecast": "flat", "confidence": 65, "reasoning": "Chop near VWAP."})
    logged = []
    monkeypatch.setattr(market_regime_ai.state_store, "log_market_regime_ai_event", lambda e: logged.append(e))

    market_regime_ai._cache.update(_EMPTY_CACHE)
    market_regime_ai._tick()

    assert market_regime_ai._cache["forecast"] == "flat"
    assert market_regime_ai._cache["trend"] == "sideways"
    assert market_regime_ai._cache["confidence"] == 65
    assert market_regime_ai._cache["reasoning"] == "Chop near VWAP."
    assert market_regime_ai._cache["suggestion"]["strategies"] == ["Straddle", "Iron Condor", "Credit Spread"]
    assert market_regime_ai._cache["fetched_at"] is not None
    assert len(logged) == 1
    assert logged[0]["forecast"] == "flat"
    assert logged[0]["trend"] == "sideways"


def test_get_cached_market_regime_returns_cache_dict():
    assert market_regime_ai.get_cached_market_regime() is market_regime_ai._cache
