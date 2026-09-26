import pytest

from app.services import fundamentals


# --- parse_fundamentals ---

def test_parse_fundamentals_extracts_known_fields():
    raw = {
        "symbol": "RELIANCE.NS", "trailingPE": 21.78, "forwardPE": 18.09,
        "priceToBook": 1.94, "marketCap": 17577328771072, "regularMarketVolume": 3708332,
        "averageDailyVolume3Month": 17567794, "epsTrailingTwelveMonths": 59.64, "bookValue": 668.045,
    }
    result = fundamentals.parse_fundamentals(raw)
    assert result == {
        "pe": 21.78, "pb": 1.94, "market_cap": 17577328771072,
        "volume": 3708332, "avg_volume_3m": 17567794,
    }


def test_parse_fundamentals_missing_fields_come_back_none():
    result = fundamentals.parse_fundamentals({"symbol": "XYZ.NS"})
    assert result == {"pe": None, "pb": None, "market_cap": None, "volume": None, "avg_volume_3m": None}


# --- screen_by_fundamentals ---

def test_screen_by_fundamentals_keeps_at_or_below_median():
    data = {
        "CHEAP": {"pe": 10, "pb": 1},
        "MID": {"pe": 20, "pb": 2},
        "EXPENSIVE": {"pe": 30, "pb": 3},
    }
    result = fundamentals.screen_by_fundamentals(data, pe_percentile=50, pb_percentile=50)
    assert "CHEAP" in result
    assert "MID" in result  # sits exactly at the median - "at or below" keeps it
    assert "EXPENSIVE" not in result


def test_screen_by_fundamentals_requires_both_pe_and_pb_to_pass():
    data = {
        "CHEAP_PE_EXPENSIVE_PB": {"pe": 5, "pb": 100},
        "EXPENSIVE_PE_CHEAP_PB": {"pe": 100, "pb": 1},
        "BOTH_CHEAP": {"pe": 5, "pb": 1},
    }
    result = fundamentals.screen_by_fundamentals(data, pe_percentile=50, pb_percentile=50)
    assert result == {"BOTH_CHEAP"}


def test_screen_by_fundamentals_excludes_symbols_missing_pe_or_pb():
    data = {
        "HAS_BOTH": {"pe": 10, "pb": 1},
        "MISSING_PB": {"pe": 10, "pb": None},
        "MISSING_PE": {"pe": None, "pb": 1},
    }
    result = fundamentals.screen_by_fundamentals(data)
    assert result == {"HAS_BOTH"}


def test_screen_by_fundamentals_empty_when_nothing_valid():
    assert fundamentals.screen_by_fundamentals({}) == set()
    assert fundamentals.screen_by_fundamentals({"X": {"pe": None, "pb": None}}) == set()


# --- fetch_yahoo_quotes ---

class _FakeResponse:
    def __init__(self, status_code, json_data=None, text=""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json_data


def test_fetch_yahoo_quotes_returns_empty_when_crumb_handshake_fails(monkeypatch):
    monkeypatch.setattr(fundamentals, "_get_crumb_session", lambda: None)
    assert fundamentals.fetch_yahoo_quotes(["RELIANCE"]) == {}


def test_fetch_yahoo_quotes_keys_by_plain_symbol(monkeypatch):
    class FakeSession:
        def get(self, url, params=None, timeout=None):
            return _FakeResponse(200, {
                "quoteResponse": {"result": [
                    {"symbol": "RELIANCE.NS", "trailingPE": 21.0},
                    {"symbol": "TCS.NS", "trailingPE": 15.0},
                ]},
            })

    monkeypatch.setattr(fundamentals, "_get_crumb_session", lambda: (FakeSession(), "fake-crumb"))
    result = fundamentals.fetch_yahoo_quotes(["RELIANCE", "TCS"])
    assert set(result.keys()) == {"RELIANCE", "TCS"}
    assert result["RELIANCE"]["trailingPE"] == 21.0


def test_fetch_yahoo_quotes_batches_large_symbol_lists(monkeypatch):
    calls = []

    class FakeSession:
        def get(self, url, params=None, timeout=None):
            calls.append(params["symbols"])
            return _FakeResponse(200, {"quoteResponse": {"result": []}})

    monkeypatch.setattr(fundamentals, "_get_crumb_session", lambda: (FakeSession(), "fake-crumb"))
    monkeypatch.setattr(fundamentals, "YAHOO_BATCH_SIZE", 2)
    fundamentals.fetch_yahoo_quotes(["A", "B", "C", "D", "E"])
    assert len(calls) == 3  # ceil(5/2)


def test_fetch_yahoo_quotes_one_failed_batch_does_not_drop_the_others(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.call_count = 0

        def get(self, url, params=None, timeout=None):
            self.call_count += 1
            if self.call_count == 1:
                raise RuntimeError("network error")
            return _FakeResponse(200, {"quoteResponse": {"result": [{"symbol": "B.NS", "trailingPE": 1.0}]}})

    monkeypatch.setattr(fundamentals, "_get_crumb_session", lambda: (FakeSession(), "fake-crumb"))
    monkeypatch.setattr(fundamentals, "YAHOO_BATCH_SIZE", 1)
    result = fundamentals.fetch_yahoo_quotes(["A", "B"])
    assert result == {"B": {"symbol": "B.NS", "trailingPE": 1.0}}


# --- get_cached_fundamentals ---

def test_get_cached_fundamentals_caches_within_ttl(monkeypatch):
    fundamentals._cache["fundamentals"] = {}
    fundamentals._cache["fetched_at"] = None
    calls = []
    monkeypatch.setattr(
        fundamentals, "fetch_yahoo_quotes",
        lambda symbols: calls.append(1) or {"X": {"symbol": "X.NS", "trailingPE": 10}},
    )

    fundamentals.get_cached_fundamentals(["X"])
    fundamentals.get_cached_fundamentals(["X"])
    assert len(calls) == 1


def test_get_cached_fundamentals_keeps_last_good_snapshot_on_failed_refresh(monkeypatch):
    fundamentals._cache["fundamentals"] = {"OLD": {"pe": 5, "pb": 1, "market_cap": None, "volume": None, "avg_volume_3m": None}}
    fundamentals._cache["fetched_at"] = 0  # force expiry
    monkeypatch.setattr(fundamentals, "fetch_yahoo_quotes", lambda symbols: {})

    result = fundamentals.get_cached_fundamentals(["X"])
    assert result == {"OLD": {"pe": 5, "pb": 1, "market_cap": None, "volume": None, "avg_volume_3m": None}}
