import datetime

import pytest

from app.index_constituents import NIFTY500_SYMBOLS, SECTOR_SYMBOLS
from app.services import instruments


class FakeKite:
    def __init__(self, nfo_instruments):
        self._nfo_instruments = nfo_instruments
        self.instruments_calls = 0

    def instruments(self, exchange):
        self.instruments_calls += 1
        return self._nfo_instruments


def _opt(expiry, instrument_type, strike, token):
    return {
        "name": "NIFTY",
        "instrument_type": instrument_type,
        "expiry": expiry,
        "strike": strike,
        "lot_size": 25,
        "tradingsymbol": f"NIFTY{expiry.strftime('%y%m%d')}{strike}{instrument_type}",
        "instrument_token": token,
    }


WEEKLY_1 = datetime.date(2026, 7, 9)   # Thursday, not the month's last -> weekly
WEEKLY_2 = datetime.date(2026, 7, 16)
MONTHLY = datetime.date(2026, 7, 30)   # last Thursday of July 2026 -> monthly


@pytest.fixture(autouse=True)
def clean_cache(monkeypatch):
    instruments._nfo_option_instruments_cache = None
    instruments._nfo_option_instruments_cache_date = None
    monkeypatch.setattr(instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 5, 10, 0))
    yield


def test_is_monthly_expiry():
    assert instruments._is_monthly_expiry(MONTHLY) is True
    assert instruments._is_monthly_expiry(WEEKLY_1) is False


def test_nearest_expiry_picks_earliest_upcoming_of_any_type():
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
        _opt(MONTHLY, "CE", 24700, 3), _opt(MONTHLY, "PE", 24600, 4),
        {"name": "BANKNIFTY", "instrument_type": "CE", "expiry": WEEKLY_1, "strike": 1, "lot_size": 1,
         "tradingsymbol": "IGNORED", "instrument_token": 999},
    ])
    result = instruments.nearest_expiry_nifty_options(kite)
    assert result["expiry"] == WEEKLY_1.isoformat()
    assert result["expiry_type"] == "weekly"
    assert set(result["keys"]) == {f"NFO:{k}" for k in [_opt(WEEKLY_1, 'CE', 24700, 1)['tradingsymbol'], _opt(WEEKLY_1, 'PE', 24600, 2)['tradingsymbol']]}
    assert result["all_expiries"] == [WEEKLY_1.isoformat(), MONTHLY.isoformat()]


def test_nearest_expiry_returns_empty_chain_when_no_nifty_options():
    result = instruments.nearest_expiry_nifty_options(FakeKite([]))
    assert result == {
        "expiry": None, "expiry_type": None, "all_expiries": [],
        "keys": [], "by_type": {"CE": [], "PE": []}, "strikes_by_key": {},
    }


def test_nearest_weekly_prefers_weekly_over_a_nearer_none_option():
    # Nearest expiry overall would be MONTHLY if it came first, but a
    # WEEKLY_2 also exists further out - nearest_weekly must pick WEEKLY_2,
    # not fall through to the (later) monthly.
    kite = FakeKite([
        _opt(MONTHLY, "CE", 24700, 1), _opt(MONTHLY, "PE", 24600, 2),
        _opt(WEEKLY_2, "CE", 24700, 3), _opt(WEEKLY_2, "PE", 24600, 4),
    ])
    result = instruments.nearest_weekly_expiry_nifty_options(kite)
    assert result["expiry"] == WEEKLY_2.isoformat()
    assert result["expiry_type"] == "weekly"


def test_nearest_weekly_falls_back_to_monthly_when_no_weekly_listed():
    kite = FakeKite([
        _opt(MONTHLY, "CE", 24700, 1), _opt(MONTHLY, "PE", 24600, 2),
    ])
    result = instruments.nearest_weekly_expiry_nifty_options(kite)
    assert result["expiry"] == MONTHLY.isoformat()
    assert result["expiry_type"] == "monthly"


def test_nearest_expiry_and_nearest_weekly_share_the_cached_nfo_dump():
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
    ])
    instruments.nearest_expiry_nifty_options(kite)
    instruments.nearest_weekly_expiry_nifty_options(kite)
    assert kite.instruments_calls == 1


def test_nearest_expiry_default_never_rolls_forward(monkeypatch):
    # On expiry day itself, with min_days_to_expiry left at its default (0),
    # the plain nearest-expiry behavior every other caller relies on (VWAP,
    # PCR, max-OI) must be unaffected.
    monkeypatch.setattr(instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
        _opt(WEEKLY_2, "CE", 24700, 3), _opt(WEEKLY_2, "PE", 24600, 4),
    ])
    result = instruments.nearest_expiry_nifty_options(kite)
    assert result["expiry"] == WEEKLY_1.isoformat()


def test_nearest_expiry_rolls_forward_when_within_min_days_to_expiry(monkeypatch):
    # Called on WEEKLY_1's own expiry day (0 DTE) with min_days_to_expiry=1 -
    # rolls forward to the next upcoming expiry instead, since a contract
    # expiring today has no time value left and thin OTM-strike liquidity.
    monkeypatch.setattr(instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
        _opt(WEEKLY_2, "CE", 24700, 3), _opt(WEEKLY_2, "PE", 24600, 4),
    ])
    result = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=1)
    assert result["expiry"] == WEEKLY_2.isoformat()


def test_nearest_expiry_stays_put_when_outside_min_days_to_expiry(monkeypatch):
    # 4 days out from WEEKLY_1 - well outside the 1-day threshold, so the
    # plain nearest expiry is used as normal.
    monkeypatch.setattr(instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 5, 10, 0))
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
        _opt(WEEKLY_2, "CE", 24700, 3), _opt(WEEKLY_2, "PE", 24600, 4),
    ])
    result = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=1)
    assert result["expiry"] == WEEKLY_1.isoformat()


def test_nearest_expiry_falls_back_to_nearest_when_nothing_later_to_roll_to(monkeypatch):
    # Within the threshold, but no later expiry is listed at all - rolling
    # forward isn't possible, so the (soon-to-expire) nearest one is used
    # anyway rather than returning an empty chain.
    monkeypatch.setattr(instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = FakeKite([
        _opt(WEEKLY_1, "CE", 24700, 1), _opt(WEEKLY_1, "PE", 24600, 2),
    ])
    result = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=1)
    assert result["expiry"] == WEEKLY_1.isoformat()


# --- nifty_option_lot_size ---

def test_nifty_option_lot_size_finds_a_contract_at_any_expiry():
    # Deliberately a FAR expiry (not the nearest one) - this is the whole
    # point of the fix: unlike nearest_expiry_nifty_options, this must find
    # a real contract regardless of which expiry a strategy actually chose
    # (see order_service._validate_nfo_order's real 2026-07-31 bug, where
    # Credit Spread's deliberately-further-out contract got rejected by a
    # check that only recognized the nearest/narrowly-rolled expiry).
    far_option = _opt(MONTHLY, "CE", 24700, 3)
    kite = FakeKite([_opt(WEEKLY_1, "CE", 24700, 1), far_option])
    assert instruments.nifty_option_lot_size(kite, far_option["tradingsymbol"]) == 25


def test_nifty_option_lot_size_none_for_unknown_symbol():
    kite = FakeKite([_opt(WEEKLY_1, "CE", 24700, 1)])
    assert instruments.nifty_option_lot_size(kite, "NOT-A-REAL-SYMBOL") is None


def test_wide_universe_symbols_is_deduped_superset_of_nifty500_and_sectors():
    wide = instruments.wide_universe_symbols()
    assert len(wide) == len(set(wide))  # no duplicates
    assert set(NIFTY500_SYMBOLS).issubset(set(wide))
    for symbols in SECTOR_SYMBOLS.values():
        assert set(symbols).issubset(set(wide))
    # NIFTY 500's own order comes first (sector-only extras appended after).
    assert wide[: len(NIFTY500_SYMBOLS)] == NIFTY500_SYMBOLS


def test_wide_universe_instrument_key_batches_respects_quote_batch_size():
    batches = instruments.wide_universe_instrument_key_batches()
    total_keys = sum(len(b) for b in batches)
    assert total_keys == len(instruments.wide_universe_symbols())
    for batch in batches:
        assert len(batch) <= instruments.QUOTE_BATCH_SIZE
    assert len(batches) == 2  # 507 symbols, batch size 500 -> two batches
    assert batches[0][0] == "NSE:360ONE"  # NIFTY500_SYMBOLS[0], "NSE:"-prefixed
