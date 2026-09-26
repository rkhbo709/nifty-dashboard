"""Resolves the instrument identifiers needed for quotes:
- NIFTY 50 equities: fixed list, just prefixed with the NSE exchange.
- NIFTY index options: fetched from the NFO instrument dump, filtered down
  to the nearest expiry, since Kite has no "give me the current option
  chain" shortcut - you have to pull the full dump and filter yourself.

The NFO dump changes only when contracts roll (new expiry listed), so it's
cached per-day rather than re-fetched on every refresh tick.
"""
import datetime

from app import ist_time
from app.config import NIFTY50_SYMBOLS
from app.index_constituents import NIFTY500_SYMBOLS, SECTOR_SYMBOLS

# kite.quote() accepts up to ~500 instruments per call - the NIFTY 500 +
# sector universe is 507 unique symbols (a handful of PSU-bank/media names
# sit in a sector index but not NIFTY 500 itself), just over that limit.
QUOTE_BATCH_SIZE = 500


def _today_ist() -> datetime.date:
    """NSE's trading calendar runs on IST, but Cloud Run containers run on
    UTC - a naive datetime.date.today() lags IST by up to 5.5 hours (IST is
    UTC+5:30), which can misjudge same-day expiry-cutoff checks right around
    midnight IST. Everything here that decides "is this contract still
    upcoming" must use the IST calendar date, not the server's."""
    return ist_time.now_ist().date()

_nfo_option_instruments_cache: list | None = None
_nfo_option_instruments_cache_date: str | None = None

_nse_dump_cache: list | None = None
_nse_dump_cache_date: str | None = None

_token_cache: dict | None = None
_token_cache_date: str | None = None

_index_token_cache: int | None = None
_index_token_cache_date: str | None = None

_vix_token_cache: int | None = None
_vix_token_cache_date: str | None = None

_future_cache: dict | None = None
_future_cache_date: str | None = None


def nifty50_instrument_keys() -> list[str]:
    return [f"NSE:{symbol}" for symbol in NIFTY50_SYMBOLS]


def wide_universe_symbols() -> list[str]:
    """NIFTY 500 + every sector index's members, deduped (order-preserving,
    NIFTY 500's order first) - the full set of stocks the wider breadth
    features need a live quote for."""
    seen = dict.fromkeys(NIFTY500_SYMBOLS)
    for symbols in SECTOR_SYMBOLS.values():
        for symbol in symbols:
            seen.setdefault(symbol, None)
    return list(seen.keys())


def wide_universe_instrument_key_batches() -> list[list[str]]:
    """The wide universe's quote keys, chunked to QUOTE_BATCH_SIZE - callers
    must issue one kite.quote() per batch and merge the results (see
    market_data.py), since the universe (507 symbols) is just over Kite's
    per-call limit."""
    keys = [f"NSE:{symbol}" for symbol in wide_universe_symbols()]
    return [keys[i:i + QUOTE_BATCH_SIZE] for i in range(0, len(keys), QUOTE_BATCH_SIZE)]


def _get_nse_dump(kite) -> list:
    """The full NSE instrument dump, cached per-day and shared by every
    function below that needs to resolve an NSE tradingsymbol to a numeric
    instrument_token - avoids each of them re-fetching the same (large)
    dump separately."""
    global _nse_dump_cache, _nse_dump_cache_date

    today = _today_ist().isoformat()
    if _nse_dump_cache_date != today:
        _nse_dump_cache = kite.instruments("NSE")
        _nse_dump_cache_date = today

    return _nse_dump_cache


def nifty50_instrument_tokens(kite) -> dict:
    """Symbol -> numeric instrument_token, needed for kite.historical_data()
    which (unlike kite.quote()) doesn't accept "NSE:SYMBOL" string keys."""
    global _token_cache, _token_cache_date

    today = _today_ist().isoformat()
    if _token_cache_date != today:
        wanted = set(NIFTY50_SYMBOLS)
        dump = _get_nse_dump(kite)
        _token_cache = {
            i["tradingsymbol"]: i["instrument_token"]
            for i in dump
            if i["tradingsymbol"] in wanted
        }
        _token_cache_date = today

    return _token_cache


_wide_token_cache: dict | None = None
_wide_token_cache_date: str | None = None


def wide_universe_instrument_tokens(kite) -> dict:
    """Symbol -> numeric instrument_token for the full wide universe (NIFTY
    500 + sector members) - same purpose as nifty50_instrument_tokens, just
    over the wider symbol set the value-swing scanner needs daily candles
    for."""
    global _wide_token_cache, _wide_token_cache_date

    today = _today_ist().isoformat()
    if _wide_token_cache_date != today:
        wanted = set(wide_universe_symbols())
        dump = _get_nse_dump(kite)
        _wide_token_cache = {
            i["tradingsymbol"]: i["instrument_token"]
            for i in dump
            if i["tradingsymbol"] in wanted
        }
        _wide_token_cache_date = today

    return _wide_token_cache


def nifty_index_instrument_token(kite) -> int | None:
    """The NIFTY 50 index's own instrument_token (for historical_data() -
    the quote key "NSE:NIFTY 50" used elsewhere for the live price doesn't
    work for the historical endpoint, which needs the numeric token)."""
    global _index_token_cache, _index_token_cache_date

    today = _today_ist().isoformat()
    if _index_token_cache_date != today:
        dump = _get_nse_dump(kite)
        _index_token_cache = next(
            (i["instrument_token"] for i in dump if i["tradingsymbol"] == "NIFTY 50"),
            None,
        )
        _index_token_cache_date = today

    return _index_token_cache


def vix_instrument_token(kite) -> int | None:
    """India VIX's own instrument_token - used as a volatility-regime input
    (the straddle strategy's IV Rank proxy), same "NSE tradingsymbol -> token"
    pattern as nifty_index_instrument_token()."""
    global _vix_token_cache, _vix_token_cache_date

    today = _today_ist().isoformat()
    if _vix_token_cache_date != today:
        dump = _get_nse_dump(kite)
        _vix_token_cache = next(
            (i["instrument_token"] for i in dump if i["tradingsymbol"] == "INDIA VIX"),
            None,
        )
        _vix_token_cache_date = today

    return _vix_token_cache


def current_nifty_future(kite) -> dict | None:
    """Returns {"tradingsymbol", "instrument_token", "lot_size", "expiry"} for
    the nearest-expiry NIFTY future contract (the current-month contract, or
    the next month's in the days right before/around expiry rollover).
    Lot size comes from Kite's own dump rather than being hardcoded, since
    NSE revises it periodically. Cached per-day."""
    global _future_cache, _future_cache_date

    today = _today_ist()
    if _future_cache_date != today.isoformat():
        instruments = kite.instruments("NFO")
        futures = [
            i for i in instruments
            if i["name"] == "NIFTY" and i["instrument_type"] == "FUT" and i["expiry"] >= today
        ]
        if futures:
            nearest = min(futures, key=lambda i: i["expiry"])
            _future_cache = {
                "tradingsymbol": nearest["tradingsymbol"],
                "instrument_token": nearest["instrument_token"],
                "lot_size": nearest["lot_size"],
                "expiry": nearest["expiry"].isoformat(),
            }
        else:
            _future_cache = None
        _future_cache_date = today.isoformat()

    return _future_cache


_mcx_future_cache: dict = {}
_mcx_future_cache_date: str | None = None


def current_mcx_future(kite, commodity_name: str) -> dict | None:
    """Same "nearest-expiry future" pattern as current_nifty_future, for an
    MCX commodity (e.g. "GOLD", "CRUDEOIL") - used by the market overview's
    commodity tiles. Both commodities' lookups share one per-day instruments
    dump fetch (cached across calls within the same day, keyed by
    commodity_name) rather than each re-fetching the whole MCX dump."""
    global _mcx_future_cache, _mcx_future_cache_date

    today = _today_ist()
    if _mcx_future_cache_date != today.isoformat():
        _mcx_future_cache = {}
        _mcx_future_cache_date = today.isoformat()

    if commodity_name not in _mcx_future_cache:
        dump = kite.instruments("MCX")
        futures = [
            i for i in dump
            if i["name"] == commodity_name and i["instrument_type"] == "FUT" and i["expiry"] >= today
        ]
        if futures:
            nearest = min(futures, key=lambda i: i["expiry"])
            _mcx_future_cache[commodity_name] = {
                "tradingsymbol": nearest["tradingsymbol"],
                "instrument_token": nearest["instrument_token"],
                "expiry": nearest["expiry"].isoformat(),
            }
        else:
            _mcx_future_cache[commodity_name] = None

    return _mcx_future_cache[commodity_name]


def _is_monthly_expiry(expiry: datetime.date) -> bool:
    """NSE's monthly F&O contracts expire on the last occurrence of their
    weekday in the calendar month; every other same-weekday date earlier in
    the month is a weekly. If adding 7 days rolls into the next month, this
    expiry is that last occurrence - i.e. monthly."""
    return (expiry + datetime.timedelta(days=7)).month != expiry.month


def _get_nifty_option_instruments(kite) -> list:
    """The NFO dump filtered down to NIFTY CE/PE contracts, cached per-day
    and shared by both nearest_expiry_nifty_options() and
    nearest_weekly_expiry_nifty_options() so picking a different expiry out
    of the same dump doesn't mean fetching (and re-filtering) the whole NFO
    dump twice on the same day."""
    global _nfo_option_instruments_cache, _nfo_option_instruments_cache_date

    today = _today_ist().isoformat()
    if _nfo_option_instruments_cache_date != today:
        instruments = kite.instruments("NFO")
        _nfo_option_instruments_cache = [
            i for i in instruments
            if i["name"] == "NIFTY" and i["instrument_type"] in ("CE", "PE")
        ]
        _nfo_option_instruments_cache_date = today

    return _nfo_option_instruments_cache


def _empty_option_chain(all_expiries: list[datetime.date] | None = None) -> dict:
    return {
        "expiry": None, "expiry_type": None,
        "all_expiries": [e.isoformat() for e in (all_expiries or [])],
        "keys": [], "by_type": {"CE": [], "PE": []}, "strikes_by_key": {},
    }


def _option_chain_for_expiry(nifty_options: list, expiry: datetime.date, all_expiries: list[datetime.date]) -> dict:
    at_expiry = [i for i in nifty_options if i["expiry"] == expiry]
    return {
        "expiry": expiry.isoformat(),
        "expiry_type": "monthly" if _is_monthly_expiry(expiry) else "weekly",
        "all_expiries": [e.isoformat() for e in all_expiries],
        "keys": [f"NFO:{i['tradingsymbol']}" for i in at_expiry],
        "by_type": {
            "CE": [f"NFO:{i['tradingsymbol']}" for i in at_expiry if i["instrument_type"] == "CE"],
            "PE": [f"NFO:{i['tradingsymbol']}" for i in at_expiry if i["instrument_type"] == "PE"],
        },
        "strikes_by_key": {
            f"NFO:{i['tradingsymbol']}": {
                "strike": i["strike"],
                "lot_size": i["lot_size"],
                "tradingsymbol": i["tradingsymbol"],
                "instrument_token": i["instrument_token"],
            }
            for i in at_expiry
        },
    }


def nifty_option_lot_size(kite, tradingsymbol: str) -> int | None:
    """Real lot size for ANY currently-listed NIFTY option contract, at ANY
    expiry - not just the nearest one or one narrowly rolled forward.

    Used by order_service._validate_nfo_order, which previously only
    recognized the current week's contract via nearest_expiry_nifty_options()
    (min_days_to_expiry=0), or a next-week contract rolled forward within
    OPTIONS_MIN_DAYS_TO_EXPIRY (=1) days of the current week's expiry - too
    narrow for a strategy that deliberately trades a further-out contract,
    like Credit Spread (CREDIT_MIN_DAYS_TO_EXPIRY=6, for real theta runway on
    its multi-day hold). On any day the current week had more than 1 but
    fewer than 6 days left, Credit's own genuinely-selected next-week
    contract fell in the gap between those two thresholds and got rejected
    outright by validation with "not a current-week/rolled-forward contract"
    - a real, live bug (found 2026-07-31) that likely blocked most of
    Credit's real orders, not just an occasional edge case.

    Returns None if no currently-listed NIFTY option matches this
    tradingsymbol at all - a genuinely wrong/expired/nonexistent symbol,
    not just one outside some narrow rolling window."""
    for i in _get_nifty_option_instruments(kite):
        if i["tradingsymbol"] == tradingsymbol:
            return i["lot_size"]
    return None


def nearest_expiry_nifty_options(kite, min_days_to_expiry: int = 0) -> dict:
    """Returns {"expiry", "expiry_type", "all_expiries", "keys", "by_type":
    {"CE": [...], "PE": [...]}, "strikes_by_key": {key: {"strike",
    "lot_size", "tradingsymbol", "instrument_token"}}} for NIFTY option
    contracts at the nearest expiry >= today (whatever type that is - weekly
    most weeks, monthly in expiry week itself since the two coincide), using
    exchange:tradingsymbol keys. strikes_by_key exists so callers doing
    per-strike math (the options delta selector) don't need to re-parse
    tradingsymbols - strike and lot size come straight from the same
    instrument dump. all_expiries lists every distinct expiry Kite's dump
    actually has for NIFTY options (not just the one selected) - a
    diagnostic for "why did it pick a monthly/weekly contract", since it
    shows whether a nearer one was genuinely available.

    min_days_to_expiry, if given, rolls forward past the nearest expiry when
    it's within that many days of expiring (e.g. 1 skips both expiry day
    itself and the day before) - for a caller about to open a NEW short-
    premium position (straddle/iron condor), where a contract with almost no
    time value left isn't a real trade and its most-OTM strikes are often
    too thin to be quoted yet. Default 0 (never rolls) preserves the plain
    nearest-expiry behavior every other caller (VWAP, PCR, max-OI,
    OI-by-strike) relies on."""
    nifty_options = _get_nifty_option_instruments(kite)
    if not nifty_options:
        return _empty_option_chain()

    today = _today_ist()
    upcoming_expiries = sorted({i["expiry"] for i in nifty_options if i["expiry"] >= today})
    if not upcoming_expiries:
        return _empty_option_chain()

    chosen = upcoming_expiries[0]
    if min_days_to_expiry > 0 and (chosen - today).days <= min_days_to_expiry and len(upcoming_expiries) > 1:
        chosen = upcoming_expiries[1]
    return _option_chain_for_expiry(nifty_options, chosen, upcoming_expiries)


def nearest_weekly_expiry_nifty_options(kite) -> dict:
    """Same shape as nearest_expiry_nifty_options(), but explicitly the
    nearest expiry that is NOT a monthly one - for callers (the max Call/Put
    OI chart) that specifically want the weekly contract rather than
    whatever "nearest overall" happens to resolve to. Falls back to the
    nearest expiry of any type if Kite's dump has no dedicated weekly listed
    right now (e.g. only the monthly contract remains for the near term) -
    that's the closest approximation available, not a bug to hide."""
    nifty_options = _get_nifty_option_instruments(kite)
    if not nifty_options:
        return _empty_option_chain()

    today = _today_ist()
    upcoming_expiries = sorted({i["expiry"] for i in nifty_options if i["expiry"] >= today})
    weekly_expiries = [e for e in upcoming_expiries if not _is_monthly_expiry(e)]
    chosen = weekly_expiries[0] if weekly_expiries else upcoming_expiries[0]
    return _option_chain_for_expiry(nifty_options, chosen, upcoming_expiries)
