"""Durable state that must survive a Cloud Run restart: the daily Kite access
token, the dry-run flag, and the order log. Backed by Firestore.

Everything else (quote caches, confirmation tokens) lives in process memory
in the services/routers that use them - it doesn't need to survive a restart
and doesn't need a Firestore round trip.
"""
import datetime

from google.cloud import firestore

from app import ist_time
from app.config import (
    CLAUDE_STRATEGY_MAX_TRADES_PER_DAY,
    CREDIT_MAX_TRADES_PER_DAY,
    FUTURE_STRATEGY_MAX_TRADES_PER_DAY,
    GCP_PROJECT_ID,
    ORB_MAX_TRADES_PER_DAY,
    SMC_BIAS_TIMEFRAME,
    SMC_ENTRY_TIMEFRAME,
    SMC_MAX_TRADES_PER_DAY,
    STRATEGY_BIAS_TIMEFRAME,
    STRATEGY_ENTRY_TIMEFRAME,
    STRATEGY_MAX_TRADES_PER_DAY,
    VWAP_SLOPE_STRATEGY_MAX_TRADES_PER_DAY,
)

_client: firestore.Client | None = None


def _db() -> firestore.Client:
    global _client
    if _client is None:
        _client = firestore.Client(project=GCP_PROJECT_ID)
    return _client


def get_kite_token() -> dict | None:
    doc = _db().collection("state").document("kite_token").get()
    return doc.to_dict() if doc.exists else None


def save_kite_token(access_token: str, for_date: str) -> None:
    _db().collection("state").document("kite_token").set(
        {"access_token": access_token, "date": for_date}
    )


def get_stoxkart_token() -> dict | None:
    doc = _db().collection("state").document("stoxkart_token").get()
    return doc.to_dict() if doc.exists else None


def save_stoxkart_token(access_token: str, request_token: str, client_id: str, for_date: str) -> None:
    """Persists all three - Stoxkart's reference SDK sends the original
    request_token (not just the final access_token) as its own header on
    every authenticated call after login, not only during the /auth/token
    exchange itself; client_id is undocumented anywhere but confirmed
    2026-09-01 as required too - every authenticated GET 401'd with "Session
    is not present" until X-Client-Id was added (see
    stoxkart_client._auth_headers/complete_login)."""
    _db().collection("state").document("stoxkart_token").set(
        {"access_token": access_token, "request_token": request_token, "client_id": client_id, "date": for_date}
    )


def get_dhan_token() -> dict | None:
    doc = _db().collection("state").document("dhan_token").get()
    return doc.to_dict() if doc.exists else None


def save_dhan_token(access_token: str, client_id: str) -> None:
    _db().collection("state").document("dhan_token").set(
        {"access_token": access_token, "client_id": client_id}
    )


def get_dry_run() -> bool:
    doc = _db().collection("state").document("settings").get()
    if not doc.exists:
        return True
    return doc.to_dict().get("dry_run", True)


def set_dry_run(value: bool) -> None:
    _db().collection("state").document("settings").set(
        {"dry_run": value}, merge=True
    )


def get_stoxkart_dry_run() -> bool:
    """Own dry_run flag, deliberately separate from get_dry_run()'s Kite one
    (state/settings) - a second real broker account should never have its
    real-money posture change as a side effect of toggling the other
    broker's flag. Same safe-default-True behavior."""
    doc = _db().collection("state").document("stoxkart_settings").get()
    if not doc.exists:
        return True
    return doc.to_dict().get("dry_run", True)


def set_stoxkart_dry_run(value: bool) -> None:
    _db().collection("state").document("stoxkart_settings").set(
        {"dry_run": value}, merge=True
    )


def get_kill_switch_until() -> float | None:
    """Unix epoch seconds the order kill switch is active until, or None if
    inactive. Read fresh from Firestore on every check (same principle as
    dry_run) - a stale cached "inactive" read is the dangerous direction."""
    doc = _db().collection("state").document("kill_switch").get()
    if not doc.exists:
        return None
    return doc.to_dict().get("until_epoch")


def set_kill_switch_until(until_epoch: float | None) -> None:
    _db().collection("state").document("kill_switch").set(
        {"until_epoch": until_epoch}, merge=True
    )


def get_entries_paused_until() -> float | None:
    """Unix epoch seconds the auto risk-control pause (see
    app.services.risk_control) blocks NEW entries until, or None if
    inactive - separate from the kill switch (get_kill_switch_until), which
    is a full stop that also blocks closing an already-open position."""
    doc = _db().collection("state").document("entries_paused").get()
    if not doc.exists:
        return None
    return doc.to_dict().get("until_epoch")


def set_entries_paused_until(until_epoch: float | None) -> None:
    _db().collection("state").document("entries_paused").set(
        {"until_epoch": until_epoch}, merge=True
    )


def log_order(order: dict) -> str:
    order = {**order, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("orders").add(order)
    return doc_ref.id


def log_stoxkart_order(order: dict) -> str:
    """Own collection, separate from log_order()'s "orders" (Kite) - keeps
    the two brokers' order history queryable independently rather than
    needing a broker field filter on every read."""
    order = {**order, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("stoxkart_orders").add(order)
    return doc_ref.id


def get_order_log(limit: int = 100) -> list[dict]:
    docs = (
        _db()
        .collection("orders")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- VWAP strategy state ---

def get_strategy_settings() -> dict:
    doc = _db().collection("state").document("strategy_settings").get()
    defaults = {
        "enabled": False, "bias_timeframe": STRATEGY_BIAS_TIMEFRAME, "entry_timeframe": STRATEGY_ENTRY_TIMEFRAME,
        "max_trades_per_day": STRATEGY_MAX_TRADES_PER_DAY, "paper_mode": False,
    }
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_strategy_enabled(enabled: bool) -> None:
    _db().collection("state").document("strategy_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_strategy_paper_mode(paper_mode: bool) -> None:
    """Per-strategy paper-trading toggle for VWAP - independent of the
    shared app-wide dry_run flag (state_store.get_dry_run()), which every
    OTHER real strategy (ORB/SMC/Straddle/Credit) still shares. Flipping
    this does NOT retroactively touch any already-open position - each
    position stamps its own "paper_mode" at ENTRY time (see
    vwap_strategy._enter_position) and that stamped value, not this live
    setting, governs how its OWN close is handled - deliberately, to avoid
    repeating the exact bug class behind the real 2026-07-28 Iron Condor
    incident (a position's dry-run status was read fresh at CLOSE time from
    a shared flag instead of tied to what it actually was at entry)."""
    _db().collection("state").document("strategy_settings").set(
        {"paper_mode": paper_mode}, merge=True
    )


def set_strategy_bias_timeframe(timeframe: str) -> None:
    _db().collection("state").document("strategy_settings").set(
        {"bias_timeframe": timeframe}, merge=True
    )


def set_strategy_entry_timeframe(timeframe: str) -> None:
    _db().collection("state").document("strategy_settings").set(
        {"entry_timeframe": timeframe}, merge=True
    )


def set_strategy_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("strategy_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_strategy_positions() -> list[dict]:
    """Every currently-open position - the strategy no longer caps this at
    one; each fired signal opens its own independently-tracked position
    (still bounded by the daily trade cap), so more than one can be open at
    the same time. Each dict carries its own Firestore doc id under "id" so
    the caller can close that specific one without touching the others."""
    docs = _db().collection("strategy_positions").stream()
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def add_strategy_position(position: dict) -> str:
    _, doc_ref = _db().collection("strategy_positions").add(position)
    return doc_ref.id


def close_strategy_position(position_id: str) -> None:
    _db().collection("strategy_positions").document(position_id).delete()


def update_strategy_position(position_id: str, updates: dict) -> None:
    """Patches fields on an already-open position without touching the rest
    - used to persist the trailing stop's "has this position already reached
    1R profit" flag and its ratcheted swing-low stop level, since both have
    to survive across ticks (each tick's _manage_open_positions call is
    otherwise stateless)."""
    _db().collection("strategy_positions").document(position_id).set(updates, merge=True)


def _today_str() -> str:
    return datetime.date.today().isoformat()


def get_trades_today() -> int:
    doc = _db().collection("state").document("strategy_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_trades_today() -> int:
    """Reads-then-writes the daily counter, resetting it if the date has
    rolled over. Fine under this app's single-instance concurrency model -
    strategy signals are processed one at a time by the same loop."""
    ref = _db().collection("state").document("strategy_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_last_processed_signal_at() -> str | None:
    """The timestamp (as a string, matching a candle's date) of the last
    detected VWAP signal we've already acted on (or explicitly skipped) -
    stored durably so a restart mid-day doesn't cause the same historical
    signal to be replayed and potentially double-entered."""
    doc = _db().collection("state").document("strategy_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("strategy_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_strategy_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("strategy_signals").add(event)
    return doc_ref.id


def get_strategy_signals(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("strategy_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def set_strategy_signal_explanation(event_id: str, explanation: str) -> None:
    """Patches a plain-English explanation onto an already-logged event -
    see app.services.signal_explainer. Never touches any other field."""
    _db().collection("strategy_signals").document(event_id).set(
        {"ai_explanation": explanation}, merge=True
    )


# --- ORB (Opening Range Breakout) strategy state (fully separate from the
# VWAP strategy above - its own settings/position/day-state/event log,
# mirroring its exact shape) ---

def get_orb_settings() -> dict:
    doc = _db().collection("state").document("orb_settings").get()
    defaults = {"enabled": False, "timeframe": "5m", "max_trades_per_day": ORB_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_orb_enabled(enabled: bool) -> None:
    _db().collection("state").document("orb_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_orb_timeframe(timeframe: str) -> None:
    _db().collection("state").document("orb_settings").set(
        {"timeframe": timeframe}, merge=True
    )


def set_orb_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("orb_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_orb_positions() -> list[dict]:
    docs = _db().collection("orb_positions").stream()
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def add_orb_position(position: dict) -> str:
    _, doc_ref = _db().collection("orb_positions").add(position)
    return doc_ref.id


def close_orb_position(position_id: str) -> None:
    _db().collection("orb_positions").document(position_id).delete()


def update_orb_position(position_id: str, updates: dict) -> None:
    _db().collection("orb_positions").document(position_id).set(updates, merge=True)


def get_orb_trades_today() -> int:
    doc = _db().collection("state").document("orb_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_orb_trades_today() -> int:
    ref = _db().collection("state").document("orb_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_orb_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("orb_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_orb_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("orb_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_orb_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("orb_signals").add(event)
    return doc_ref.id


def get_orb_signals(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("orb_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- ORB Credit Spread strategy state (own settings/positions/day-counter/event log) ---

def get_orb_credit_settings() -> dict:
    doc = _db().collection("state").document("orb_credit_settings").get()
    defaults = {"enabled": False, "max_trades_per_day": 3}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_orb_credit_enabled(enabled: bool) -> None:
    _db().collection("state").document("orb_credit_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_orb_credit_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("orb_credit_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_orb_credit_position() -> dict | None:
    doc = _db().collection("state").document("orb_credit_position").get()
    return doc.to_dict() if doc.exists else None


def add_orb_credit_position(position: dict) -> str:
    position = {**position, "logged_at": ist_time.now_ist().isoformat()}
    ref = _db().collection("state").document("orb_credit_position")
    ref.set(position)
    return "orb_credit_position"


def close_orb_credit_position(position_id: str) -> None:
    _db().collection("state").document("orb_credit_position").delete()


def update_orb_credit_position(position_id: str, updates: dict) -> None:
    ref = _db().collection("state").document("orb_credit_position")
    resolved = {k: (firestore.DELETE_FIELD if v is None else v) for k, v in updates.items()}
    ref.set(resolved, merge=True)


def get_orb_credit_positions() -> list[dict]:
    doc = _db().collection("state").document("orb_credit_position").get()
    if doc.exists:
        d = doc.to_dict()
        d["id"] = "orb_credit_position"
        return [d]
    return []


def get_orb_credit_trades_today() -> int:
    doc = _db().collection("state").document("orb_credit_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_orb_credit_trades_today() -> int:
    ref = _db().collection("state").document("orb_credit_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_orb_credit_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("orb_credit_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_orb_credit_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("orb_credit_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_orb_credit_event(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("orb_credit_events").add(event)
    return doc_ref.id


def get_orb_credit_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("orb_credit_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- Future strategy state (mirrors ORB's exact shape - own settings/
# position/day-state/event log, fully separate from every option-buying
# strategy above). Positions here are PAPER only - see
# app.services.future_strategy's own docstring for why this strategy never
# touches order_service/the real broker regardless of the app-wide dry_run
# flag - these Firestore records are the only ledger of what it "did". ---

def get_future_settings() -> dict:
    doc = _db().collection("state").document("future_settings").get()
    defaults = {"enabled": False, "timeframe": "5m", "max_trades_per_day": FUTURE_STRATEGY_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_future_enabled(enabled: bool) -> None:
    _db().collection("state").document("future_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_future_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("future_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_future_positions() -> list[dict]:
    docs = _db().collection("future_positions").stream()
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def add_future_position(position: dict) -> str:
    _, doc_ref = _db().collection("future_positions").add(position)
    return doc_ref.id


def close_future_position(position_id: str) -> None:
    _db().collection("future_positions").document(position_id).delete()


def update_future_position(position_id: str, updates: dict) -> None:
    _db().collection("future_positions").document(position_id).set(updates, merge=True)


def get_future_trades_today() -> int:
    doc = _db().collection("state").document("future_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_future_trades_today() -> int:
    ref = _db().collection("state").document("future_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_future_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("future_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_future_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("future_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_future_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("future_signals").add(event)
    return doc_ref.id


def get_future_signals(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("future_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- VWAP-slope strategy state (mirrors the real VWAP strategy's own shape
# exactly - concurrent positions allowed, same premium-based position shape
# - fully separate settings/positions/day-state/event log. PAPER only - see
# app.services.vwap_slope_strategy's own docstring for why. ---

def get_vwap_slope_settings() -> dict:
    doc = _db().collection("state").document("vwap_slope_settings").get()
    defaults = {"enabled": False, "max_trades_per_day": VWAP_SLOPE_STRATEGY_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_vwap_slope_enabled(enabled: bool) -> None:
    _db().collection("state").document("vwap_slope_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_vwap_slope_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("vwap_slope_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_vwap_slope_positions() -> list[dict]:
    docs = _db().collection("vwap_slope_positions").stream()
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def add_vwap_slope_position(position: dict) -> str:
    _, doc_ref = _db().collection("vwap_slope_positions").add(position)
    return doc_ref.id


def close_vwap_slope_position(position_id: str) -> None:
    _db().collection("vwap_slope_positions").document(position_id).delete()


def update_vwap_slope_position(position_id: str, updates: dict) -> None:
    _db().collection("vwap_slope_positions").document(position_id).set(updates, merge=True)


def get_vwap_slope_trades_today() -> int:
    doc = _db().collection("state").document("vwap_slope_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_vwap_slope_trades_today() -> int:
    ref = _db().collection("state").document("vwap_slope_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_vwap_slope_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("vwap_slope_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_vwap_slope_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("vwap_slope_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_vwap_slope_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("vwap_slope_signals").add(event)
    return doc_ref.id


def get_vwap_slope_signals(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("vwap_slope_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- SMC (Smart Money Concepts / ICT) strategy state (fully separate from
# VWAP/ORB above - its own settings/position/day-state/event log, mirroring
# their exact shape - two timeframe settings instead of one, since this
# strategy runs a bias-TF/entry-TF split) ---

def get_smc_settings() -> dict:
    doc = _db().collection("state").document("smc_settings").get()
    defaults = {
        "enabled": False, "bias_timeframe": SMC_BIAS_TIMEFRAME, "entry_timeframe": SMC_ENTRY_TIMEFRAME,
        "max_trades_per_day": SMC_MAX_TRADES_PER_DAY,
    }
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_smc_enabled(enabled: bool) -> None:
    _db().collection("state").document("smc_settings").set(
        {"enabled": enabled}, merge=True
    )


def set_smc_bias_timeframe(timeframe: str) -> None:
    _db().collection("state").document("smc_settings").set(
        {"bias_timeframe": timeframe}, merge=True
    )


def set_smc_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("smc_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def set_smc_entry_timeframe(timeframe: str) -> None:
    _db().collection("state").document("smc_settings").set(
        {"entry_timeframe": timeframe}, merge=True
    )


def get_smc_positions() -> list[dict]:
    docs = _db().collection("smc_positions").stream()
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def add_smc_position(position: dict) -> str:
    _, doc_ref = _db().collection("smc_positions").add(position)
    return doc_ref.id


def close_smc_position(position_id: str) -> None:
    _db().collection("smc_positions").document(position_id).delete()


def update_smc_position(position_id: str, updates: dict) -> None:
    _db().collection("smc_positions").document(position_id).set(updates, merge=True)


def get_smc_trades_today() -> int:
    doc = _db().collection("state").document("smc_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_smc_trades_today() -> int:
    ref = _db().collection("state").document("smc_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_smc_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("smc_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_smc_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("smc_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_smc_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("smc_signals").add(event)
    return doc_ref.id


def get_smc_signals(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("smc_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


# --- Short straddle strategy state (fully separate from the VWAP strategy
# above - its own settings/position/day-state/event log) ---

def get_straddle_settings() -> dict:
    doc = _db().collection("state").document("straddle_settings").get()
    defaults = {"enabled": False}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_straddle_enabled(enabled: bool) -> None:
    _db().collection("state").document("straddle_settings").set({"enabled": enabled}, merge=True)


def get_straddle_position() -> dict | None:
    """Only ever one straddle open at a time (by design) - unlike the VWAP
    strategy's positions, this isn't a collection, since a roll replaces the
    single open position in place rather than adding a concurrent one."""
    doc = _db().collection("state").document("straddle_position").get()
    return doc.to_dict() if doc.exists else None


def set_straddle_position(position: dict | None) -> None:
    ref = _db().collection("state").document("straddle_position")
    if position is None:
        ref.delete()
    else:
        ref.set(position)


def update_straddle_position(updates: dict) -> None:
    """Patches fields on the already-open position without replacing the
    rest - used to record/clear an in-flight close attempt (pending_close)
    without touching entry_credit/legs/etc. A field set to None is removed
    entirely (Firestore's DELETE_FIELD sentinel) rather than written as a
    literal null, so a cleared pending_close doesn't linger as a falsy-but-
    present field."""
    ref = _db().collection("state").document("straddle_position")
    resolved = {k: (firestore.DELETE_FIELD if v is None else v) for k, v in updates.items()}
    ref.set(resolved, merge=True)


def get_straddle_day_state() -> dict:
    """Tracks whether today's one-straddle-per-day entry has already
    happened (and how many times it's been rolled) - resets automatically
    when the date rolls over, the same pattern get_trades_today() uses."""
    doc = _db().collection("state").document("straddle_day_state").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return {"date": _today_str(), "entered_today": False, "rolls_today": 0}
    return data


def set_straddle_day_state(state: dict) -> None:
    _db().collection("state").document("straddle_day_state").set(state)


def log_straddle_event(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("straddle_events").add(event)
    return doc_ref.id


def get_straddle_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("straddle_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def log_intraday_sample(ist_date: str, sample: dict) -> None:
    """Stored under a per-day subcollection (intraday_metrics/{date}/samples)
    rather than one flat collection with a date field, so reading "today's"
    series is a plain order_by().stream() on that subcollection - no
    composite index needed, the same reason strategy_signals/straddle_events
    avoid a where()+order_by() combination."""
    sample = {**sample, "logged_at": ist_time.now_ist().isoformat()}
    _db().collection("intraday_metrics").document(ist_date).collection("samples").add(sample)


def get_intraday_samples(ist_date: str, limit: int = 500) -> list[dict]:
    docs = (
        _db()
        .collection("intraday_metrics")
        .document(ist_date)
        .collection("samples")
        .order_by("time")
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


def get_stock_watchlist_last_scan_date() -> str | None:
    doc = _db().collection("state").document("stock_watchlist").get()
    return doc.to_dict().get("last_scan_date") if doc.exists else None


def set_stock_watchlist_last_scan_date(date_str: str) -> None:
    _db().collection("state").document("stock_watchlist").set(
        {"last_scan_date": date_str}, merge=True
    )


def get_stock_watchlist_marker(key: str) -> str | None:
    """key is "{symbol}:{strategy}" - the last signal date/time already
    logged for that (symbol, strategy) pair, so _tick() doesn't re-log the
    same still-current signal on every poll (mirrors get_last_processed_
    signal_at for the live NIFTY strategies, just keyed per stock+strategy
    instead of a single value)."""
    doc = _db().collection("state").document("stock_watchlist_markers").get()
    return doc.to_dict().get(key) if doc.exists else None


def set_stock_watchlist_marker(key: str, value: str) -> None:
    _db().collection("state").document("stock_watchlist_markers").set(
        {key: value}, merge=True
    )


def log_stock_signal(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("stock_signals").add(event)
    return doc_ref.id


def get_stock_signals(limit: int = 100) -> list[dict]:
    docs = (
        _db()
        .collection("stock_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        d["id"] = doc.id
        result.append(d)
    return result


def get_stock_signal_stats(strategies: tuple[str, ...]) -> dict:
    """Real totals across the FULL stock_signals history for the given
    strategies - unlike get_stock_signals' own limit()-capped fetch (meant
    for rendering a recent-signals table, not "how many total ever"), this
    is what the Watchlist tab's "Signals detected"/"Win rate"/"Net points"
    tiles actually need, so they stop silently pinning at whatever page size
    the table happens to fetch (the "it always shows 100" bug). One where()
    per strategy (no order_by, no second where()) stays within Firestore's
    auto-indexed single-field query support - see get_pending_stock_signals'
    own comment on why this codebase avoids composite-index-requiring
    queries."""
    total = 0
    resolved = 0
    target_hits = 0
    net_points = 0.0
    for strategy in strategies:
        docs = _db().collection("stock_signals").where(filter=firestore.FieldFilter("strategy", "==", strategy)).stream()
        for doc in docs:
            d = doc.to_dict()
            total += 1
            outcome = d.get("outcome")
            if outcome:
                resolved += 1
                net_points += d.get("points") or 0.0
                if outcome == "target_hit":
                    target_hits += 1
    return {"total": total, "resolved": resolved, "target_hits": target_hits, "net_points": net_points}


def get_pending_stock_signals(limit: int = 200) -> list[dict]:
    """Every recent stock_signals doc that doesn't have an outcome recorded
    yet (see set_stock_signal_outcome) - fetched as a plain order_by(),
    no where() filter, to avoid needing a composite Firestore index (same
    reason strategy_signals/straddle_events avoid a where()+order_by()
    combination - see log_intraday_sample); watchlist signal volume is low
    enough that filtering "no outcome yet" in Python stays cheap."""
    docs = (
        _db()
        .collection("stock_signals")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    result = []
    for doc in docs:
        d = doc.to_dict()
        if "outcome" in d:
            continue
        d["id"] = doc.id
        result.append(d)
    return result


def set_stock_signal_outcome(doc_id: str, outcome: dict) -> None:
    _db().collection("stock_signals").document(doc_id).set(outcome, merge=True)


def get_value_swing_last_scan_date() -> str | None:
    doc = _db().collection("state").document("value_swing").get()
    return doc.to_dict().get("last_scan_date") if doc.exists else None


def set_value_swing_last_scan_date(date_str: str) -> None:
    _db().collection("state").document("value_swing").set(
        {"last_scan_date": date_str}, merge=True
    )


def get_option_history_last_capture_date() -> str | None:
    doc = _db().collection("state").document("option_history_capture").get()
    return doc.to_dict().get("last_capture_date") if doc.exists else None


def set_option_history_last_capture_date(date_str: str) -> None:
    _db().collection("state").document("option_history_capture").set(
        {"last_capture_date": date_str}, merge=True
    )


def save_option_day_candles(tradingsymbol: str, date_str: str, candles: list[dict]) -> None:
    """Permanent local copy of one option's full trading-day candles - keyed
    by tradingsymbol+date so it survives long after Kite itself drops
    history for an expired weekly contract (see
    app.services.option_history_capture)."""
    doc_id = f"{tradingsymbol}_{date_str}"
    serializable = [{**c, "date": str(c["date"])} for c in candles]
    _db().collection("option_candle_history").document(doc_id).set({
        "tradingsymbol": tradingsymbol, "date": date_str, "candles": serializable,
    })


def get_option_day_candles(tradingsymbol: str, date_str: str) -> list[dict] | None:
    doc_id = f"{tradingsymbol}_{date_str}"
    doc = _db().collection("option_candle_history").document(doc_id).get()
    return doc.to_dict().get("candles") if doc.exists else None


# --- VWAP Credit Spread strategy state (paper-trading only - see
# app.services.vwap_credit_strategy). Reuses the VWAP strategy's signal but
# is otherwise fully separate: own settings/position/day-state/event log,
# mirroring the Straddle section above (single position, not a collection). ---

def get_credit_settings() -> dict:
    doc = _db().collection("state").document("credit_settings").get()
    defaults = {"enabled": False, "max_trades_per_day": CREDIT_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_credit_enabled(enabled: bool) -> None:
    _db().collection("state").document("credit_settings").set({"enabled": enabled}, merge=True)


def set_credit_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("credit_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_credit_position() -> dict | None:
    doc = _db().collection("state").document("credit_position").get()
    return doc.to_dict() if doc.exists else None


def set_credit_position(position: dict | None) -> None:
    ref = _db().collection("state").document("credit_position")
    if position is None:
        ref.delete()
    else:
        ref.set(position)


def update_credit_position(updates: dict) -> None:
    """Patches fields on the already-open position without replacing the
    rest - used to record/clear an in-flight close attempt (pending_close)
    without touching entry_credit/legs/etc, same pattern as
    update_straddle_position. A field set to None is removed entirely
    (Firestore's DELETE_FIELD sentinel) rather than written as a literal
    null, so a cleared pending_close doesn't linger as a falsy-but-present
    field."""
    ref = _db().collection("state").document("credit_position")
    resolved = {k: (firestore.DELETE_FIELD if v is None else v) for k, v in updates.items()}
    ref.set(resolved, merge=True)


def get_credit_trades_today() -> int:
    doc = _db().collection("state").document("credit_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_credit_trades_today() -> int:
    ref = _db().collection("state").document("credit_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_credit_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("credit_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_credit_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("credit_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_credit_event(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("credit_events").add(event)
    return doc_ref.id


def get_credit_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("credit_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


# --- Stoxkart Credit Spread strategy state - an INDEPENDENT instance of the
# Credit Spread idea on the Stoxkart account (see
# app.services.stoxkart_credit_strategy): own account, own instrument/quote
# resolution (app.services.stoxkart_instruments/stoxkart_market_data), own
# order placement (app.services.stoxkart_order_service), own position
# sizing off Stoxkart's own margin - but the SAME NIFTY signal source
# (vwap_strategy.detect_signals fed by Kite's own candles, since it's the
# same underlying market regardless of broker). Entirely separate Firestore
# doc/collection set from the Kite-side Credit Spread section above, same
# "single position, not a collection" convention. ---

def get_stoxkart_credit_settings() -> dict:
    doc = _db().collection("state").document("stoxkart_credit_settings").get()
    defaults = {"enabled": False, "max_trades_per_day": CREDIT_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_stoxkart_credit_enabled(enabled: bool) -> None:
    _db().collection("state").document("stoxkart_credit_settings").set({"enabled": enabled}, merge=True)


def set_stoxkart_credit_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("stoxkart_credit_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_stoxkart_credit_position() -> dict | None:
    doc = _db().collection("state").document("stoxkart_credit_position").get()
    return doc.to_dict() if doc.exists else None


def set_stoxkart_credit_position(position: dict | None) -> None:
    ref = _db().collection("state").document("stoxkart_credit_position")
    if position is None:
        ref.delete()
    else:
        ref.set(position)


def update_stoxkart_credit_position(updates: dict) -> None:
    ref = _db().collection("state").document("stoxkart_credit_position")
    resolved = {k: (firestore.DELETE_FIELD if v is None else v) for k, v in updates.items()}
    ref.set(resolved, merge=True)


def get_stoxkart_credit_trades_today() -> int:
    doc = _db().collection("state").document("stoxkart_credit_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_stoxkart_credit_trades_today() -> int:
    ref = _db().collection("state").document("stoxkart_credit_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def get_stoxkart_credit_last_processed_signal_at() -> str | None:
    doc = _db().collection("state").document("stoxkart_credit_runtime").get()
    return doc.to_dict().get("last_processed_signal_at") if doc.exists else None


def set_stoxkart_credit_last_processed_signal_at(value: str) -> None:
    _db().collection("state").document("stoxkart_credit_runtime").set(
        {"last_processed_signal_at": value}, merge=True
    )


def log_stoxkart_credit_event(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("stoxkart_credit_events").add(event)
    return doc_ref.id


def get_stoxkart_credit_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("stoxkart_credit_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


def log_manual_trade_event(event: dict) -> str:
    """Real P&L from trading the user does directly through the Zerodha app
    (or terminal), completely outside any of this app's own strategies -
    kept in its own collection, never folded into vwap/orb/smc/straddle/
    credit's own event logs, so a real manual trade's P&L is never
    misattributed to a strategy that didn't make the decision. Included in
    /api/pnl/summary's REAL trades/rollup (it's real money) as its own
    "manual" label, distinct from the paper-mode section."""
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("manual_trade_events").add(event)
    return doc_ref.id


def get_manual_trade_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("manual_trade_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


def log_market_regime_ai_event(event: dict) -> str:
    """One real record per successful AI forecast tick (app.services.
    market_regime_ai) - the in-memory cache only ever holds the latest
    result, so without this there was no way to review what the AI actually
    said earlier today (or on any past day) without replaying raw candles/
    PCR samples through a one-off script, as every review this session had
    to do before this existed."""
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("market_regime_ai_events").add(event)
    return doc_ref.id


def get_market_regime_ai_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("market_regime_ai_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


def log_premarket_note(note: dict) -> str:
    """One record per day's generated premarket note (app.services.
    premarket_note) - the in-memory cache only holds today's, so this is what
    lets a past day's plan actually be looked back at."""
    note = {**note, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("premarket_notes").add(note)
    return doc_ref.id


def get_premarket_notes(limit: int = 30) -> list[dict]:
    docs = (
        _db()
        .collection("premarket_notes")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


def log_eod_summary(summary: dict) -> str:
    """One record per day's generated EOD summary (app.services.
    eod_summary) - the in-memory cache only holds today's, so this is what
    lets a past day's recap actually be looked back at."""
    summary = {**summary, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("eod_summaries").add(summary)
    return doc_ref.id


def get_eod_summaries(limit: int = 30) -> list[dict]:
    docs = (
        _db()
        .collection("eod_summaries")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]


# --- Claude-decides paper strategy (app.services.claude_strategy) ---

def get_claude_strategy_settings() -> dict:
    doc = _db().collection("state").document("claude_strategy_settings").get()
    defaults = {"enabled": False, "max_trades_per_day": CLAUDE_STRATEGY_MAX_TRADES_PER_DAY}
    return {**defaults, **doc.to_dict()} if doc.exists else defaults


def set_claude_strategy_enabled(enabled: bool) -> None:
    _db().collection("state").document("claude_strategy_settings").set({"enabled": enabled}, merge=True)


def set_claude_strategy_max_trades_per_day(value: int) -> None:
    _db().collection("state").document("claude_strategy_settings").set(
        {"max_trades_per_day": value}, merge=True
    )


def get_claude_strategy_position() -> dict | None:
    """Only one position open at a time - same convention as Straddle/
    Credit (get_credit_position), not a list like VWAP/ORB/SMC/Future."""
    doc = _db().collection("state").document("claude_strategy_position").get()
    return doc.to_dict() if doc.exists else None


def set_claude_strategy_position(position: dict | None) -> None:
    ref = _db().collection("state").document("claude_strategy_position")
    if position is None:
        ref.delete()
    else:
        ref.set(position)


def update_claude_strategy_position(updates: dict) -> None:
    _db().collection("state").document("claude_strategy_position").set(updates, merge=True)


def get_claude_strategy_last_scanned_at() -> str | None:
    doc = _db().collection("state").document("claude_strategy_runtime").get()
    return doc.to_dict().get("last_scanned_at") if doc.exists else None


def set_claude_strategy_last_scanned_at(value: str) -> None:
    _db().collection("state").document("claude_strategy_runtime").set(
        {"last_scanned_at": value}, merge=True
    )


def get_claude_strategy_trades_today() -> int:
    doc = _db().collection("state").document("claude_strategy_day_counter").get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        return 0
    return data.get("trades_count", 0)


def increment_claude_strategy_trades_today() -> int:
    ref = _db().collection("state").document("claude_strategy_day_counter")
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("date") != _today_str():
        new_count = 1
    else:
        new_count = data.get("trades_count", 0) + 1
    ref.set({"date": _today_str(), "trades_count": new_count})
    return new_count


def log_claude_strategy_event(event: dict) -> str:
    event = {**event, "logged_at": ist_time.now_ist().isoformat()}
    _, doc_ref = _db().collection("claude_strategy_events").add(event)
    return doc_ref.id


def get_claude_strategy_events(limit: int = 50) -> list[dict]:
    docs = (
        _db()
        .collection("claude_strategy_events")
        .order_by("logged_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]
