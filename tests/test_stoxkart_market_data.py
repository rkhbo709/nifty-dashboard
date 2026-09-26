from app.services import stoxkart_market_data


def _reset_cache():
    stoxkart_market_data._cache = {
        "credit_option_quotes": {}, "credit_option_meta": {}, "future_last_price": None, "updated_at": None,
    }


def test_fetch_ltp_batch_skips_entries_with_empty_token(monkeypatch):
    _reset_cache()
    captured = []

    def fake_post(path, json_body):
        captured.append((path, json_body))
        return [
            {"exchange": "NFO", "token": "1", "last_trade_price": "578.30"},
            {"exchange": "NFO", "token": "", "last_trade_price": "0.00"},
            {"exchange": "NFO", "token": "3", "last_trade_price": "0.35"},
        ]

    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "post", fake_post)

    result = stoxkart_market_data._fetch_ltp_batch(["1", "2", "3"])

    assert result == {
        "NFO:1": {"last_price": 578.30},
        "NFO:3": {"last_price": 0.35},
    }
    assert captured == [("/quotes/ltp", {"exchange": "NFO", "tokens": ["1", "2", "3"]})]


def test_fetch_ltp_batch_chunks_over_batch_size(monkeypatch):
    _reset_cache()
    calls = []

    def fake_post(path, json_body):
        calls.append(list(json_body["tokens"]))
        return [{"exchange": "NFO", "token": t, "last_trade_price": "1.0"} for t in json_body["tokens"]]

    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "post", fake_post)

    tokens = [str(i) for i in range(1, 61)]  # 60 tokens, batch size is 50
    result = stoxkart_market_data._fetch_ltp_batch(tokens)

    assert len(calls) == 2
    assert len(calls[0]) == 50
    assert len(calls[1]) == 10
    assert len(result) == 60


def test_refresh_once_skips_when_not_authenticated(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "is_authenticated", lambda: False)
    called = []
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "nearest_expiry_nifty_options",
        lambda **kwargs: called.append(kwargs) or {},
    )

    stoxkart_market_data._refresh_once()

    assert called == []


def test_refresh_once_populates_cache_from_option_chain(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(stoxkart_market_data.stoxkart_instruments, "current_nifty_future", lambda: None)

    option_meta = {
        "expiry": "2026-09-08", "keys": ["NFO:1", "NFO:2"],
        "strikes_by_key": {
            "NFO:1": {"strike": 24700.0, "lot_size": 65, "token": "1"},
            "NFO:2": {"strike": 24600.0, "lot_size": 65, "token": "2"},
        },
    }
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "nearest_expiry_nifty_options",
        lambda min_days_to_expiry: option_meta,
    )
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_client, "post",
        lambda path, json_body: [{"token": t, "last_trade_price": "10.5"} for t in json_body["tokens"]],
    )

    stoxkart_market_data._refresh_once()

    assert stoxkart_market_data._cache["credit_option_meta"] == option_meta
    assert stoxkart_market_data._cache["credit_option_quotes"] == {
        "NFO:1": {"last_price": 10.5}, "NFO:2": {"last_price": 10.5},
    }


def test_refresh_once_empty_chain_clears_quotes(monkeypatch):
    _reset_cache()
    stoxkart_market_data._cache["credit_option_quotes"] = {"NFO:stale": {"last_price": 1.0}}
    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(stoxkart_market_data.stoxkart_instruments, "current_nifty_future", lambda: None)
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "nearest_expiry_nifty_options",
        lambda min_days_to_expiry: {"expiry": None, "keys": [], "strikes_by_key": {}},
    )

    stoxkart_market_data._refresh_once()

    assert stoxkart_market_data._cache["credit_option_quotes"] == {}


# --- future tick feeding stoxkart_candles ---

def test_fetch_future_tick_returns_price_and_volume(monkeypatch):
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_client, "post",
        lambda path, json_body: [{"token": "99", "last_trade_price": "24500.5", "volume": "12345"}],
    )
    result = stoxkart_market_data._fetch_future_tick("99")
    assert result == (24500.5, 12345.0)


def test_fetch_future_tick_none_when_token_missing_from_response(monkeypatch):
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_client, "post",
        lambda path, json_body: [{"token": "", "last_trade_price": "0.00", "volume": "0"}],
    )
    assert stoxkart_market_data._fetch_future_tick("99") is None


def test_refresh_once_feeds_candles_with_future_tick(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "nearest_expiry_nifty_options",
        lambda min_days_to_expiry: {"expiry": None, "keys": [], "strikes_by_key": {}},
    )
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "current_nifty_future",
        lambda: {"token": "99", "lot_size": 65},
    )
    monkeypatch.setattr(stoxkart_market_data, "_fetch_future_tick", lambda token: (24500.5, 12345.0))

    calls = []
    monkeypatch.setattr(stoxkart_market_data.stoxkart_candles, "update", lambda tf, price, vol: calls.append((tf, price, vol)))

    stoxkart_market_data._refresh_once()

    assert calls == [
        (stoxkart_market_data.CREDIT_BIAS_TIMEFRAME, 24500.5, 12345.0),
        (stoxkart_market_data.CREDIT_ENTRY_TIMEFRAME, 24500.5, 12345.0),
    ]
    assert stoxkart_market_data._cache["future_last_price"] == 24500.5


def test_refresh_once_skips_candle_feed_when_no_future(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(stoxkart_market_data.stoxkart_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(
        stoxkart_market_data.stoxkart_instruments, "nearest_expiry_nifty_options",
        lambda min_days_to_expiry: {"expiry": None, "keys": [], "strikes_by_key": {}},
    )
    monkeypatch.setattr(stoxkart_market_data.stoxkart_instruments, "current_nifty_future", lambda: None)

    calls = []
    monkeypatch.setattr(stoxkart_market_data.stoxkart_candles, "update", lambda tf, price, vol: calls.append(1))

    stoxkart_market_data._refresh_once()

    assert calls == []
