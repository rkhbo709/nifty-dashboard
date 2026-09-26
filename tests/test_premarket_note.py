import anthropic

from app.services import premarket_note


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


class _FakeResp:
    def __init__(self, json_data=None, text=""):
        self._json = json_data
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


_INPUTS = {
    "gift_nifty": {"last_price": 24336.5, "change": 245.0, "change_pct": 1.02},
    "us_markets": {"Dow Jones": {"last_price": 40000.0, "change": 100.0, "change_pct": 0.25}},
    "prior_day": {"high": 24200.0, "low": 24000.0, "close": 24100.0},
    "key_levels": {"pivot_points": {"pivot": 24100, "r1": 24200, "r2": 24300, "s1": 24000, "s2": 23900}, "cpr": {"tc": 24120, "pivot": 24100, "bc": 24080, "width": 40}},
    "option_chain": {"expiry": "2026-08-06", "pcr": 1.05, "max_pain": 24100, "top_oi_strikes": []},
    "sentiment": {"bullish_pct": 60.0, "bearish_pct": 40.0},
    "news": [{"title": "Some headline", "source": "Economic Times"}],
}


# --- fetch_gift_nifty ---

def test_fetch_gift_nifty_parses_positive_change(monkeypatch):
    html = (
        'class="font-number">24,336<small>.50</small></span>'
        '<div class="percent"><div class="positive"><i class="fa"></i>+1.02% '
        '&nbsp;&nbsp;&nbsp;<i class="fa"></i>+245.00</div></div>'
    )
    monkeypatch.setattr(premarket_note.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(text=html))

    result = premarket_note.fetch_gift_nifty()

    assert result == {"last_price": 24336.5, "change": 245.0, "change_pct": 1.02}


def test_fetch_gift_nifty_parses_negative_change(monkeypatch):
    html = (
        'class="font-number">24,000<small>.00</small></span>'
        '<div class="percent"><div class="negative"><i class="fa"></i>+50.00% '
        '&nbsp;&nbsp;&nbsp;<i class="fa"></i>+120.00</div></div>'
    )
    monkeypatch.setattr(premarket_note.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(text=html))

    result = premarket_note.fetch_gift_nifty()

    assert result["change"] == -120.0
    assert result["change_pct"] == -50.0


def test_fetch_gift_nifty_none_on_missing_price(monkeypatch):
    monkeypatch.setattr(premarket_note.requests, "get", lambda url, headers=None, timeout=None: _FakeResp(text="<html>no price here</html>"))
    assert premarket_note.fetch_gift_nifty() is None


def test_fetch_gift_nifty_none_on_exception(monkeypatch):
    def _raise(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(premarket_note.requests, "get", _raise)
    assert premarket_note.fetch_gift_nifty() is None


# --- fetch_us_markets ---

def test_fetch_us_markets_computes_change(monkeypatch):
    def fake_get(url, headers=None, timeout=None):
        return _FakeResp(json_data={"chart": {"result": [{"meta": {"regularMarketPrice": 110.0, "previousClose": 100.0}}]}})
    monkeypatch.setattr(premarket_note.requests, "get", fake_get)

    result = premarket_note.fetch_us_markets()

    assert set(result.keys()) == {"Dow Jones", "S&P 500", "Nasdaq"}
    for name in result:
        assert result[name] == {"last_price": 110.0, "change": 10.0, "change_pct": 10.0}


def test_fetch_us_markets_partial_failure_isolated(monkeypatch):
    calls = {"n": 0}

    def fake_get(url, headers=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("timeout")
        return _FakeResp(json_data={"chart": {"result": [{"meta": {"regularMarketPrice": 50.0, "previousClose": 50.0}}]}})

    monkeypatch.setattr(premarket_note.requests, "get", fake_get)

    result = premarket_note.fetch_us_markets()

    values = list(result.values())
    assert values.count(None) == 1
    assert sum(1 for v in values if v is not None) == 2


# --- _build_inputs ---

def test_build_inputs_skips_overview_when_not_authenticated(monkeypatch):
    monkeypatch.setattr(premarket_note.kite_client, "is_authenticated", lambda: False)
    monkeypatch.setattr(premarket_note, "fetch_gift_nifty", lambda: {"last_price": 100.0})
    monkeypatch.setattr(premarket_note, "fetch_us_markets", lambda: {})
    monkeypatch.setattr(premarket_note.news_feed, "get_cache", lambda: {"items": []})

    result = premarket_note._build_inputs()

    assert result["gift_nifty"] == {"last_price": 100.0}
    assert result["key_levels"] is None
    assert result["prior_day"] is None
    assert result["option_chain"] is None


def test_build_inputs_includes_overview_when_authenticated(monkeypatch):
    monkeypatch.setattr(premarket_note.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(premarket_note.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(premarket_note, "fetch_gift_nifty", lambda: None)
    monkeypatch.setattr(premarket_note, "fetch_us_markets", lambda: {})
    monkeypatch.setattr(premarket_note.news_feed, "get_cache", lambda: {"items": [{"title": "T", "source": "S", "link": "x"}]})
    monkeypatch.setattr(
        premarket_note.market_overview, "build_overview",
        lambda kite: {
            "pivot_points": {"pivot": 1}, "cpr": {"tc": 1},
            "prior_day": {"high": 1, "low": 2, "close": 3},
            "option_chain": {"pcr": 1.1}, "sentiment": {"bullish_pct": 55},
        },
    )

    result = premarket_note._build_inputs()

    assert result["key_levels"] == {"pivot_points": {"pivot": 1}, "cpr": {"tc": 1}}
    assert result["prior_day"] == {"high": 1, "low": 2, "close": 3}
    assert result["option_chain"] == {"pcr": 1.1}
    assert result["news"] == [{"title": "T", "source": "S"}]


def test_build_inputs_degrades_gracefully_on_overview_exception(monkeypatch):
    monkeypatch.setattr(premarket_note.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(premarket_note.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(premarket_note, "fetch_gift_nifty", lambda: None)
    monkeypatch.setattr(premarket_note, "fetch_us_markets", lambda: {})
    monkeypatch.setattr(premarket_note.news_feed, "get_cache", lambda: {"items": []})

    def _raise(kite):
        raise RuntimeError("kite error")
    monkeypatch.setattr(premarket_note.market_overview, "build_overview", _raise)

    result = premarket_note._build_inputs()

    assert result["key_levels"] is None


# --- _classify ---

def test_classify_parses_valid_response(monkeypatch):
    response = _FakeResponse(
        '{"bias": "bullish", "confidence": 70, "plan": ["1. Watch GIFT NIFTY."], '
        '"risks": ["Gap fade"]}',
    )
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    result = premarket_note._classify(_INPUTS)

    assert result["bias"] == "bullish"
    assert result["confidence"] == 70
    assert result["plan"] == ["1. Watch GIFT NIFTY."]


def test_classify_none_on_refusal(monkeypatch):
    response = _FakeResponse("", stop_reason="refusal")
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))
    assert premarket_note._classify(_INPUTS) is None


def test_classify_none_on_exception(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(raise_exc=RuntimeError("boom"))))
    assert premarket_note._classify(_INPUTS) is None


# --- _tick / _generate / force_regenerate ---

_EMPTY_CACHE = {
    "date": None, "bias": None, "confidence": None, "plan": None,
    "risks": None, "inputs": None, "generated_at": None,
}


def test_tick_noop_when_no_api_key(monkeypatch):
    monkeypatch.setattr(premarket_note, "ANTHROPIC_API_KEY", None)
    premarket_note._cache.update(_EMPTY_CACHE)
    premarket_note._tick()
    assert premarket_note._cache["date"] is None


def test_tick_noop_before_generate_time(monkeypatch):
    monkeypatch.setattr(premarket_note, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(premarket_note.ist_time, "is_past_ist_time", lambda hh_mm: False)
    premarket_note._cache.update(_EMPTY_CACHE)
    premarket_note._tick()
    assert premarket_note._cache["date"] is None


def test_tick_noop_when_already_generated_today(monkeypatch):
    monkeypatch.setattr(premarket_note, "ANTHROPIC_API_KEY", "sk-test")
    today = premarket_note.ist_time.now_ist().date().isoformat()
    premarket_note._cache.update({**_EMPTY_CACHE, "date": today})
    called = []
    monkeypatch.setattr(premarket_note, "_generate", lambda d: called.append(d))
    premarket_note._tick()
    assert called == []


def test_tick_generates_when_past_time_and_not_yet_today(monkeypatch):
    monkeypatch.setattr(premarket_note, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(premarket_note.ist_time, "is_past_ist_time", lambda hh_mm: True)
    premarket_note._cache.update(_EMPTY_CACHE)
    called = []
    monkeypatch.setattr(premarket_note, "_generate", lambda d: called.append(d))
    premarket_note._tick()
    assert len(called) == 1


def test_generate_updates_cache_and_logs_on_success(monkeypatch):
    monkeypatch.setattr(premarket_note, "_build_inputs", lambda: _INPUTS)
    monkeypatch.setattr(
        premarket_note, "_classify",
        lambda inputs: {"bias": "bullish", "confidence": 75, "plan": ["1. Go long."], "risks": ["News risk"]},
    )
    logged = []
    monkeypatch.setattr(premarket_note.state_store, "log_premarket_note", lambda note: logged.append(note))
    premarket_note._cache.update(_EMPTY_CACHE)

    result = premarket_note._generate("2026-07-28")

    assert result["date"] == "2026-07-28"
    assert result["bias"] == "bullish"
    assert result["confidence"] == 75
    assert result["generated_at"] is not None
    assert len(logged) == 1


def test_generate_leaves_cache_unchanged_on_classify_failure(monkeypatch):
    monkeypatch.setattr(premarket_note, "_build_inputs", lambda: _INPUTS)
    monkeypatch.setattr(premarket_note, "_classify", lambda inputs: None)
    premarket_note._cache.update({**_EMPTY_CACHE, "date": "2026-07-27", "bias": "bearish"})

    result = premarket_note._generate("2026-07-28")

    assert result["date"] == "2026-07-27"
    assert result["bias"] == "bearish"


def test_force_regenerate_always_calls_generate(monkeypatch):
    called = []
    monkeypatch.setattr(premarket_note, "_generate", lambda d: called.append(d) or {"date": d})
    premarket_note.force_regenerate()
    assert len(called) == 1


def test_get_cached_note_returns_cache_dict():
    assert premarket_note.get_cached_note() is premarket_note._cache
