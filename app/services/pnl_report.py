"""Cross-strategy realized P&L reporting - normalizes "exit" events from the
three separate strategies (VWAP/ORB single-option premium trades, Straddle/
Iron Condor multi-leg credit trades) into one common shape, then rolls them
up by day/week/month/year and by exit reason. Pure functions throughout - fed
already-fetched event lists, no Kite/Firestore dependency - so the
aggregation itself is fully unit-testable against constructed event dicts.

"points" is defined uniformly as the net premium/credit captured per share/
unit, regardless of strategy: VWAP/ORB's exit_price minus entry_price (this
app only ever buys options to open and sells to close, so it's always a
straightforward difference), or Straddle's entry_credit minus exit_cost (the
net credit actually kept, per share, across however many legs) - both are
"premium points realized," which is what makes them comparable across a
single-option strategy and a multi-leg credit one. "pnl_inr" is points times
quantity - the actual rupee P&L, the only figure that's truly additive across
strategies that trade different lot sizes/quantities.

Only events that already carry "points"/"pnl_inr" are included - an "exit"
event logged before this reporting existed won't have them, and is excluded
rather than having a number invented for it (see normalize_trades)."""
import datetime


def _exit_time(event: dict) -> datetime.datetime | None:
    logged_at = event.get("logged_at")
    if not logged_at:
        return None
    try:
        return datetime.datetime.fromisoformat(logged_at)
    except ValueError:
        return None


def normalize_trade(event: dict, strategy: str) -> dict | None:
    """One raw "exit" event (from strategy_signals/orb_signals/smc_signals/
    straddle_events) -> {"strategy", "exit_time", "label", "reason", "points",
    "pnl_inr", "option_label", "entry_value", "exit_value", "delta"}, or None
    if this isn't a usable closed trade (not an exit event, or missing
    points/pnl_inr - see module docstring).

    VWAP/ORB/SMC hold one option bought by delta - option_label is that
    contract's own tradingsymbol, entry_value/exit_value are its own
    entry_price/exit_price, delta is the delta it was selected at entry.
    Straddle/Iron Condor holds multiple legs with no single delta recorded
    (see straddle_strategy - strikes are chosen by delta at entry but the
    value itself isn't persisted per leg) - option_label lists every leg's
    tradingsymbol, entry_value/exit_value are the net entry_credit/exit_cost
    per share across all legs, and delta is always None."""
    if event.get("event") != "exit":
        return None
    if "points" not in event or "pnl_inr" not in event:
        return None

    exit_time = _exit_time(event)
    if exit_time is None:
        return None

    position = event.get("position") or {}
    label = position.get("direction") or position.get("structure") or ""

    if "legs" in position:
        option_label = ", ".join(leg["tradingsymbol"] for leg in position["legs"])
        entry_value = position.get("entry_credit")
        exit_value = event.get("exit_cost")
        delta = None
    else:
        option_label = position.get("option_tradingsymbol")
        entry_value = position.get("entry_price")
        exit_value = event.get("exit_price")
        delta = position.get("entry_delta")

    return {
        "strategy": strategy,
        "exit_time": exit_time,
        "label": label,
        "reason": event.get("reason", ""),
        "points": event["points"],
        "pnl_inr": event["pnl_inr"],
        "option_label": option_label,
        "entry_value": entry_value,
        "exit_value": exit_value,
        "delta": delta,
    }


def normalize_trades(events: list[dict], strategy: str) -> list[dict]:
    trades = [normalize_trade(e, strategy) for e in events]
    return [t for t in trades if t is not None]


def is_paper_trade(event: dict) -> bool:
    """True if this raw event's position was entered in paper mode (see
    vwap_strategy._enter_position's paper_mode stamp - VWAP's own per-
    strategy paper toggle, distinct from the dedicated always-paper
    future_strategy/vwap_slope_strategy modules, whose trades already live
    in entirely separate Firestore collections). Used to keep VWAP's paper
    trades out of every REAL P&L/risk-control calculation - callers route
    them into the same "paper" comparison bucket those other two modules'
    trades already use instead."""
    return bool((event.get("position") or {}).get("paper_mode"))


def _period_label(exit_time: datetime.datetime, granularity: str) -> tuple[str, datetime.date]:
    """Returns (label, sort_key) - sort_key is a date that sorts correctly
    within the granularity (the period's own start date), independent of how
    the label itself is formatted."""
    day = exit_time.date()
    if granularity == "daily":
        return day.isoformat(), day
    if granularity == "weekly":
        monday = day - datetime.timedelta(days=day.weekday())
        return f"Week of {monday.isoformat()}", monday
    if granularity == "monthly":
        month_start = day.replace(day=1)
        return day.strftime("%Y-%m"), month_start
    if granularity == "yearly":
        return str(day.year), day.replace(month=1, day=1)
    raise ValueError(f"unknown granularity {granularity!r}")


def compute_rollup(trades: list[dict], granularity: str) -> list[dict]:
    """Groups trades by exit date into the given granularity
    ("daily"|"weekly"|"monthly"|"yearly"), returning a list of
    {period_label, trade_count, wins, losses, win_rate, net_points,
    net_pnl_inr} ordered most-recent-first. net_points/net_pnl_inr are plain
    sums of each trade's own value within the period - not an average, so a
    single big winner/loser isn't diluted by trade count."""
    groups: dict[str, dict] = {}
    sort_keys: dict[str, datetime.date] = {}

    for trade in trades:
        label, sort_key = _period_label(trade["exit_time"], granularity)
        if label not in groups:
            groups[label] = {"period_label": label, "trades": []}
            sort_keys[label] = sort_key
        groups[label]["trades"].append(trade)

    result = []
    for label, group in groups.items():
        group_trades = group["trades"]
        wins = [t for t in group_trades if t["pnl_inr"] > 0]
        losses = [t for t in group_trades if t["pnl_inr"] <= 0]
        result.append({
            "period_label": label,
            "trade_count": len(group_trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / len(group_trades) * 100) if group_trades else None,
            "net_points": sum(t["points"] for t in group_trades),
            "net_pnl_inr": sum(t["pnl_inr"] for t in group_trades),
        })

    result.sort(key=lambda r: sort_keys[r["period_label"]], reverse=True)
    return result


def compute_reason_breakdown(trades: list[dict]) -> list[dict]:
    """Groups every trade (across all strategies) by its exit reason
    (stop_loss/trail_stop/target/eod_squareoff/roll/...) - the direct answer
    to "why did we profit or lose": which exit mechanism is actually driving
    the outcome. Returns a list of {reason, trade_count, wins, losses,
    win_rate, net_points, net_pnl_inr}, sorted so the biggest win/loss driver
    (by absolute net_pnl_inr) surfaces first."""
    groups: dict[str, list[dict]] = {}
    for trade in trades:
        groups.setdefault(trade["reason"], []).append(trade)

    result = []
    for reason, group_trades in groups.items():
        wins = [t for t in group_trades if t["pnl_inr"] > 0]
        losses = [t for t in group_trades if t["pnl_inr"] <= 0]
        result.append({
            "reason": reason,
            "trade_count": len(group_trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / len(group_trades) * 100) if group_trades else None,
            "net_points": sum(t["points"] for t in group_trades),
            "net_pnl_inr": sum(t["pnl_inr"] for t in group_trades),
        })

    result.sort(key=lambda r: abs(r["net_pnl_inr"]), reverse=True)
    return result


def compute_strategy_breakdown(trades: list[dict]) -> list[dict]:
    """Groups every trade by which strategy made it (vwap/orb/smc/straddle/
    credit/manual, or future/vwap-slope in the paper section) - the direct
    answer to "which strategy is actually driving the combined P&L number".
    Returns a list of {strategy, trade_count, wins, losses, win_rate,
    net_points, net_pnl_inr}, sorted so the biggest win/loss driver (by
    absolute net_pnl_inr) surfaces first - same shape/ordering convention as
    compute_reason_breakdown."""
    groups: dict[str, list[dict]] = {}
    for trade in trades:
        groups.setdefault(trade["strategy"], []).append(trade)

    result = []
    for strategy, group_trades in groups.items():
        wins = [t for t in group_trades if t["pnl_inr"] > 0]
        losses = [t for t in group_trades if t["pnl_inr"] <= 0]
        result.append({
            "strategy": strategy,
            "trade_count": len(group_trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / len(group_trades) * 100) if group_trades else None,
            "net_points": sum(t["points"] for t in group_trades),
            "net_pnl_inr": sum(t["pnl_inr"] for t in group_trades),
        })

    result.sort(key=lambda r: abs(r["net_pnl_inr"]), reverse=True)
    return result


def compute_strategy_reason_breakdown(trades: list[dict]) -> list[dict]:
    """Combines compute_strategy_breakdown and compute_reason_breakdown into
    one grouping - which exit reason is actually driving each strategy's own
    P&L (e.g. "vwap stop_loss" vs "vwap trail_stop" separately), rather than
    either dimension alone. Returns a list of {strategy, reason, trade_count,
    wins, losses, win_rate, net_points, net_pnl_inr}, sorted by strategy
    (alphabetical) then by absolute net_pnl_inr descending within each
    strategy - same shape/ordering convention as the other two breakdowns."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for trade in trades:
        groups.setdefault((trade["strategy"], trade["reason"]), []).append(trade)

    result = []
    for (strategy, reason), group_trades in groups.items():
        wins = [t for t in group_trades if t["pnl_inr"] > 0]
        losses = [t for t in group_trades if t["pnl_inr"] <= 0]
        result.append({
            "strategy": strategy,
            "reason": reason,
            "trade_count": len(group_trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / len(group_trades) * 100) if group_trades else None,
            "net_points": sum(t["points"] for t in group_trades),
            "net_pnl_inr": sum(t["pnl_inr"] for t in group_trades),
        })

    result.sort(key=lambda r: (r["strategy"], -abs(r["net_pnl_inr"])))
    return result
