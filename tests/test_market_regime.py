import datetime

from app.services import market_regime


def daily_candle(days_ago, close, high=None, low=None):
    date = datetime.datetime.now() - datetime.timedelta(days=days_ago)
    return {"date": date, "high": high if high is not None else close + 1, "low": low if low is not None else close - 1, "close": close}


class FakeKite:
    def __init__(self, candles_by_token):
        self.candles_by_token = candles_by_token

    def historical_data(self, token, from_dt, to_dt, interval):
        return self.candles_by_token.get(token, [])


def _trending_daily_candles(n=30):
    candles = []
    price = 100
    for i in range(n, 0, -1):
        candles.append(daily_candle(i, price, high=price + 2, low=price - 1))
        price += 5
    return candles


def _flat_daily_candles(n=30):
    candles = []
    price = 100
    for i in range(n, 0, -1):
        price += 2 if i % 2 == 0 else -2
        candles.append(daily_candle(i, price, high=price + 0.5, low=price - 0.5))
    return candles


def test_compute_adx_level_returns_none_without_future(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "current_nifty_future", lambda k: None)
    assert market_regime.compute_adx_level(FakeKite({})) is None


def test_compute_adx_level_returns_none_with_too_few_candles(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    kite = FakeKite({1: [daily_candle(1, 100)] * 5})
    assert market_regime.compute_adx_level(kite) is None


def test_compute_adx_level_high_on_trend(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    kite = FakeKite({1: _trending_daily_candles()})
    adx = market_regime.compute_adx_level(kite)
    assert adx is not None
    assert adx > 40


def test_compute_intraday_adx_level_returns_none_with_too_few_candles():
    assert market_regime.compute_intraday_adx_level([daily_candle(0, 100)] * 5) is None


def test_compute_intraday_adx_level_high_on_trend():
    adx = market_regime.compute_intraday_adx_level(_trending_daily_candles())
    assert adx is not None
    assert adx > 40


def test_compute_intraday_adx_level_low_when_flat():
    adx = market_regime.compute_intraday_adx_level(_flat_daily_candles())
    assert adx is not None
    assert adx < 20


def test_compute_intraday_adx_level_takes_no_kite_call():
    # Unlike compute_adx_level/get_cached_adx_level, this is a pure function
    # over candles the caller already has - no kite arg, no instrument
    # lookup, no historical_data call.
    assert market_regime.compute_intraday_adx_level(_trending_daily_candles(15)) is not None


def test_compute_iv_rank_returns_none_without_vix_token(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "vix_instrument_token", lambda k: None)
    assert market_regime.compute_iv_rank(FakeKite({})) is None


def test_compute_iv_rank_computes_percentile(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "vix_instrument_token", lambda k: 99)
    candles = [daily_candle(i, close) for i, close in enumerate([10, 12, 20, 15, 18])]
    kite = FakeKite({99: candles})

    result = market_regime.compute_iv_rank(kite)
    assert result is not None
    vix, iv_rank = result
    assert vix == 18  # the last candle's close
    # (18 - 10) / (20 - 10) * 100 = 80
    assert iv_rank == 80.0


def test_compute_iv_rank_neutral_when_no_range(monkeypatch):
    monkeypatch.setattr(market_regime.instruments, "vix_instrument_token", lambda k: 99)
    candles = [daily_candle(i, 15) for i in range(5)]
    kite = FakeKite({99: candles})

    vix, iv_rank = market_regime.compute_iv_rank(kite)
    assert vix == 15
    assert iv_rank == 50.0


def test_classify_regime_none_when_adx_unavailable(monkeypatch):
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: None)
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] is None
    assert result["reason"] == "no_adx_data"


def test_classify_regime_skip_when_trending(monkeypatch):
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: 30.0)
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] == "skip"
    assert result["adx"] == 30.0


def test_classify_regime_none_when_vix_unavailable(monkeypatch):
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: 15.0)
    monkeypatch.setattr(market_regime, "compute_iv_rank", lambda k: None)
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] is None
    assert result["reason"] == "no_vix_data"
    assert result["adx"] == 15.0


def test_classify_regime_straddle_when_range_bound_and_iv_rank_high(monkeypatch):
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: 15.0)
    monkeypatch.setattr(market_regime, "compute_iv_rank", lambda k: (14.0, 55.0))
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] == "straddle"
    assert result["vix"] == 14.0
    assert result["iv_rank"] == 55.0


def test_classify_regime_iron_condor_when_range_bound_and_iv_rank_low(monkeypatch):
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: 15.0)
    monkeypatch.setattr(market_regime, "compute_iv_rank", lambda k: (11.0, 20.0))
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] == "iron_condor"
    assert result["iv_rank"] == 20.0


def test_classify_regime_boundary_uses_threshold_as_high(monkeypatch):
    # ADX exactly at the threshold counts as "high" (>=), not "low".
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: market_regime.MARKET_REGIME_ADX_HIGH_THRESHOLD)
    result = market_regime.classify_regime(FakeKite({}))
    assert result["decision"] == "skip"


def test_get_cached_regime_preview_caches_within_ttl(monkeypatch):
    market_regime._regime_preview_cache.clear()
    calls = []
    monkeypatch.setattr(market_regime, "classify_regime", lambda k: calls.append(1) or {"decision": "straddle"})

    market_regime.get_cached_regime_preview(FakeKite({}))
    market_regime.get_cached_regime_preview(FakeKite({}))
    assert len(calls) == 1


def test_get_cached_regime_preview_refetches_after_ttl(monkeypatch):
    market_regime._regime_preview_cache.clear()
    calls = []
    monkeypatch.setattr(market_regime, "classify_regime", lambda k: calls.append(1) or {"decision": "straddle"})

    real_time = market_regime.time.time
    fake_now = [real_time()]
    monkeypatch.setattr(market_regime.time, "time", lambda: fake_now[0])

    market_regime.get_cached_regime_preview(FakeKite({}))
    fake_now[0] += market_regime.REGIME_PREVIEW_TTL_SECONDS + 1
    market_regime.get_cached_regime_preview(FakeKite({}))
    assert len(calls) == 2


def test_get_cached_adx_level_caches_within_ttl(monkeypatch):
    market_regime._adx_cache.clear()
    calls = []
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: calls.append(1) or 17.5)

    assert market_regime.get_cached_adx_level(FakeKite({})) == 17.5
    assert market_regime.get_cached_adx_level(FakeKite({})) == 17.5
    assert len(calls) == 1


def test_get_cached_adx_level_refetches_after_ttl(monkeypatch):
    market_regime._adx_cache.clear()
    calls = []
    monkeypatch.setattr(market_regime, "compute_adx_level", lambda k: calls.append(1) or 17.5)

    real_time = market_regime.time.time
    fake_now = [real_time()]
    monkeypatch.setattr(market_regime.time, "time", lambda: fake_now[0])

    market_regime.get_cached_adx_level(FakeKite({}))
    fake_now[0] += market_regime.REGIME_PREVIEW_TTL_SECONDS + 1
    market_regime.get_cached_adx_level(FakeKite({}))
    assert len(calls) == 2
