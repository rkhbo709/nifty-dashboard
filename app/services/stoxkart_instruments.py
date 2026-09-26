"""Resolves NIFTY option/future instrument identifiers on Stoxkart, mirroring
app.services.instruments' shape for Kite - but Stoxkart's real schema (see
GET /scrip-master/<exchange>, confirmed live 2026-09-01 against
/scrip-master/nfo - the documented "/scrip-master/exchange" path 404s;
the real one takes the exchange as a path segment directly) differs from
Kite's in several ways this module accounts for:

- Identifies contracts by a numeric "token" (string in the response, e.g.
  "46741"), not a tradingsymbol - Stoxkart's own order/quote APIs take
  tokens, not symbols. "symbol_description" (e.g. "NIFTY2691520700CE") is
  the closest thing to Kite's tradingsymbol, kept only for display/logging.
- strike_price is in PAISE as a string (e.g. "2070000" = Rs.20,700.00) -
  divide by 100. Futures use the sentinel "-1".
- lot_size and tick_size are also strings ("65", "5" i.e. Rs.0.05) - cast to
  int/float.
- expiry_date is "DD-MM-YYYY" (e.g. "15-09-2026"), not ISO.
- instrument_type is "OPTIDX"/"FUTIDX" for NIFTY index contracts (not
  Kite's "CE"/"PE"/"FUT") - option side comes from the separate
  option_type field ("CE"/"PE", or "XX" for futures).

Keys are built as "NFO:<token>" (matching Kite's "NFO:<tradingsymbol>"
string-key convention structurally, even though the token itself is
numeric) so app.services.options_selector's key-based logic works
unchanged against either broker's option chain.
"""
import datetime

from app import ist_time, stoxkart_client

_nfo_dump_cache: list | None = None
_nfo_dump_cache_date: str | None = None

_nifty_option_instruments_cache: list | None = None
_nifty_option_instruments_cache_date: str | None = None

_future_cache: dict | None = None
_future_cache_date: str | None = None


def _today_ist() -> datetime.date:
    return ist_time.now_ist().date()


def _parse_expiry(expiry_date: str) -> datetime.date:
    return datetime.datetime.strptime(expiry_date, "%d-%m-%Y").date()


def _get_nfo_dump() -> list:
    """The full NFO scrip-master, cached per-day - 147k+ instruments as of
    2026-09-01, shared by every function below rather than each re-fetching
    it separately."""
    global _nfo_dump_cache, _nfo_dump_cache_date

    today = _today_ist().isoformat()
    if _nfo_dump_cache_date != today:
        _nfo_dump_cache = stoxkart_client.get("/scrip-master/nfo") or []
        _nfo_dump_cache_date = today

    return _nfo_dump_cache


def _get_nifty_option_instruments() -> list:
    """NFO dump filtered to NIFTY index options (OPTIDX), cached per-day -
    same "filter once, share across callers" pattern as
    instruments._get_nifty_option_instruments."""
    global _nifty_option_instruments_cache, _nifty_option_instruments_cache_date

    today = _today_ist().isoformat()
    if _nifty_option_instruments_cache_date != today:
        dump = _get_nfo_dump()
        _nifty_option_instruments_cache = [
            i for i in dump
            if i.get("symbol") == "NIFTY" and i.get("instrument_type") == "OPTIDX"
        ]
        _nifty_option_instruments_cache_date = today

    return _nifty_option_instruments_cache


def current_nifty_future() -> dict | None:
    """Returns {"token", "symbol_description", "lot_size", "expiry"} for the
    nearest-expiry NIFTY future (instrument_type FUTIDX), or None if the
    dump has none upcoming. Cached per-day."""
    global _future_cache, _future_cache_date

    today = _today_ist()
    if _future_cache_date != today.isoformat():
        dump = _get_nfo_dump()
        futures = [
            i for i in dump
            if i.get("symbol") == "NIFTY" and i.get("instrument_type") == "FUTIDX"
            and _parse_expiry(i["expiry_date"]) >= today
        ]
        if futures:
            nearest = min(futures, key=lambda i: _parse_expiry(i["expiry_date"]))
            _future_cache = {
                "token": nearest["token"],
                "symbol_description": nearest["symbol_description"],
                "lot_size": int(nearest["lot_size"]),
                "expiry": _parse_expiry(nearest["expiry_date"]).isoformat(),
            }
        else:
            _future_cache = None
        _future_cache_date = today.isoformat()

    return _future_cache


def nifty_option_lot_size(token: str) -> int | None:
    """Real lot size for any currently-listed NIFTY option token - same
    "don't narrowly assume nearest-expiry only" reasoning as
    instruments.nifty_option_lot_size (see that function's docstring for the
    real 2026-07-31 bug this pattern exists to avoid repeating)."""
    for i in _get_nifty_option_instruments():
        if i.get("token") == token:
            return int(i["lot_size"])
    return None


def _is_monthly_expiry(expiry: datetime.date) -> bool:
    return (expiry + datetime.timedelta(days=7)).month != expiry.month


def _empty_option_chain(all_expiries: list[datetime.date] | None = None) -> dict:
    return {
        "expiry": None, "expiry_type": None,
        "all_expiries": [e.isoformat() for e in (all_expiries or [])],
        "keys": [], "by_type": {"CE": [], "PE": []}, "strikes_by_key": {},
    }


def _option_chain_for_expiry(nifty_options: list, expiry: datetime.date, all_expiries: list[datetime.date]) -> dict:
    at_expiry = [i for i in nifty_options if _parse_expiry(i["expiry_date"]) == expiry]
    return {
        "expiry": expiry.isoformat(),
        "expiry_type": "monthly" if _is_monthly_expiry(expiry) else "weekly",
        "all_expiries": [e.isoformat() for e in all_expiries],
        "keys": [f"NFO:{i['token']}" for i in at_expiry],
        "by_type": {
            "CE": [f"NFO:{i['token']}" for i in at_expiry if i.get("option_type") == "CE"],
            "PE": [f"NFO:{i['token']}" for i in at_expiry if i.get("option_type") == "PE"],
        },
        "strikes_by_key": {
            f"NFO:{i['token']}": {
                "strike": float(i["strike_price"]) / 100,
                "lot_size": int(i["lot_size"]),
                "token": i["token"],
                "symbol_description": i["symbol_description"],
            }
            for i in at_expiry
        },
    }


def nearest_expiry_nifty_options(min_days_to_expiry: int = 0) -> dict:
    """Same shape/semantics as instruments.nearest_expiry_nifty_options,
    against Stoxkart's own dump. strikes_by_key entries carry "token" (the
    real order/quote identifier) instead of Kite's "tradingsymbol"/
    "instrument_token" pair - see module docstring."""
    nifty_options = _get_nifty_option_instruments()
    if not nifty_options:
        return _empty_option_chain()

    today = _today_ist()
    upcoming_expiries = sorted({
        e for i in nifty_options if (e := _parse_expiry(i["expiry_date"])) >= today
    })
    if not upcoming_expiries:
        return _empty_option_chain()

    chosen = upcoming_expiries[0]
    if min_days_to_expiry > 0 and (chosen - today).days <= min_days_to_expiry and len(upcoming_expiries) > 1:
        chosen = upcoming_expiries[1]
    return _option_chain_for_expiry(nifty_options, chosen, upcoming_expiries)
