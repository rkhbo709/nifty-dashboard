from fastapi import APIRouter

from app import ist_time, state_store
from app.services import (
    claude_strategy,
    future_strategy,
    orb_strategy,
    pnl_report,
    smc_strategy,
    straddle_strategy,
    vwap_credit_strategy,
    vwap_slope_strategy,
    vwap_strategy,
)

router = APIRouter()

# A generously large slice of all event logs rather than adding new
# date-range query plumbing - trade volume here (a handful of closed
# positions a day, across 5 strategies) stays cheap even at this size.
EVENT_FETCH_LIMIT = 2000


def _unrealized_summary() -> dict:
    """Mark-to-market P&L on whatever's open RIGHT NOW, across all five
    strategies - so "today's net points" is a live running total rather
    than something that only updates once a trade actually closes. Every
    price read here comes straight off the already-warm market_data quote
    cache (the same _current_option_price/current_straddle_cost/
    current_credit_spread_cost helpers each strategy's own tick loop uses) -
    no extra Kite calls."""
    points = 0.0
    pnl_inr = 0.0
    count = 0

    # VWAP's own paper-mode positions are excluded here - their mark-to-
    # market isn't real money and must not inflate "today's net ₹" on the
    # real dashboard (see pnl_report.is_paper_trade for the closed-trade
    # side of this same exclusion).
    real_vwap_positions = [p for p in state_store.get_strategy_positions() if not p.get("paper_mode")]
    single_option_sources = (
        (real_vwap_positions, vwap_strategy),
        (state_store.get_orb_positions(), orb_strategy),
        (state_store.get_smc_positions(), smc_strategy),
    )
    for positions, strategy_module in single_option_sources:
        for position in positions:
            price = strategy_module._current_option_price(position)
            if price is None:
                continue
            p = price - position["entry_price"]
            points += p
            pnl_inr += p * position["quantity"]
            count += 1

    straddle_position = state_store.get_straddle_position()
    if straddle_position:
        cost = straddle_strategy.current_straddle_cost(straddle_position)
        if cost is not None:
            p = straddle_position["entry_credit"] - cost
            points += p
            pnl_inr += p * straddle_position["legs"][0]["quantity"]
            count += 1

    credit_position = state_store.get_credit_position()
    if credit_position:
        cost = vwap_credit_strategy.current_credit_spread_cost(credit_position)
        if cost is not None:
            p = credit_position["entry_credit"] - cost
            points += p
            pnl_inr += p * credit_position["quantity"]
            count += 1

    return {"trade_count": count, "net_points": points, "net_pnl_inr": pnl_inr}


def _paper_unrealized_summary() -> dict:
    """Mark-to-market on whatever's open RIGHT NOW across the paper-only
    strategies - same idea as _unrealized_summary above, kept as a fully
    separate function (rather than folded in) so a bug here can never touch
    the real total. Claude Strategy's multi-leg structures (different
    strikes per leg, sometimes different expiries) don't have a single
    well-defined "points" unit the way a single-option or single-future
    position does, so it only contributes to net_pnl_inr, not net_points."""
    points = 0.0
    pnl_inr = 0.0
    count = 0

    for position in state_store.get_future_positions():
        price = future_strategy._current_future_price({"tradingsymbol": position["future_tradingsymbol"]})
        if price is None:
            continue
        p = (
            price - position["entry_price"] if position["direction"] == "LONG"
            else position["entry_price"] - price
        )
        points += p
        pnl_inr += p * position["quantity"]
        count += 1

    for position in state_store.get_vwap_slope_positions():
        price = vwap_slope_strategy._current_option_price(position)
        if price is None:
            continue
        p = price - position["entry_price"]
        points += p
        pnl_inr += p * position["quantity"]
        count += 1

    claude_position = state_store.get_claude_strategy_position()
    if claude_position:
        p_inr = claude_strategy.current_position_pnl_inr(claude_position)
        if p_inr is not None:
            pnl_inr += p_inr
            count += 1

    return {"trade_count": count, "net_points": points, "net_pnl_inr": pnl_inr}


@router.get("/api/pnl/summary")
def get_pnl_summary():
    try:
        return _get_pnl_summary_impl()
    except Exception as e:
        return {"error": str(e), "today": {"trade_count": 0, "net_points": 0, "net_pnl_inr": 0}, "daily": [], "paper": {"daily": []}}


def _get_pnl_summary_impl():
    # VWAP's own log mixes real trades with its own paper-mode trades (see
    # vwap_strategy._enter_position's paper_mode stamp) - split here so a
    # paper trade never counts toward the REAL numbers below, and routes
    # into the same "paper" comparison bucket as future/vwap-slope instead.
    vwap_events_all = state_store.get_strategy_signals(limit=EVENT_FETCH_LIMIT)
    vwap_real_events = [e for e in vwap_events_all if not pnl_report.is_paper_trade(e)]
    vwap_paper_events = [e for e in vwap_events_all if pnl_report.is_paper_trade(e)]
    orb_events = state_store.get_orb_signals(limit=EVENT_FETCH_LIMIT)
    smc_events = state_store.get_smc_signals(limit=EVENT_FETCH_LIMIT)
    straddle_events = state_store.get_straddle_events(limit=EVENT_FETCH_LIMIT)
    credit_events = state_store.get_credit_events(limit=EVENT_FETCH_LIMIT)
    # Real trading done directly through the Zerodha app/terminal, outside
    # any of this app's own strategies - real money, so it belongs in the
    # REAL total below, but under its own "manual" label so it's never
    # misattributed to a strategy that didn't make the decision (see
    # state_store.log_manual_trade_event).
    manual_events = state_store.get_manual_trade_events(limit=EVENT_FETCH_LIMIT)

    trades = (
        pnl_report.normalize_trades(vwap_real_events, "vwap")
        + pnl_report.normalize_trades(orb_events, "orb")
        + pnl_report.normalize_trades(smc_events, "smc")
        + pnl_report.normalize_trades(straddle_events, "straddle")
        + pnl_report.normalize_trades(credit_events, "credit")
        + pnl_report.normalize_trades(manual_events, "manual")
    )
    trades.sort(key=lambda t: t["exit_time"], reverse=True)

    daily = pnl_report.compute_rollup(trades, "daily")
    today_str = ist_time.now_ist().date().isoformat()
    today_row = next((r for r in daily if r["period_label"] == today_str), None)
    unrealized = _unrealized_summary()
    today_summary = {
        # Trades actually closed today, plus whatever's still open right
        # now - so this reads as "any activity today" even before the
        # first trade of the day has closed.
        "trade_count": (today_row["trade_count"] if today_row else 0) + unrealized["trade_count"],
        "net_points": (today_row["net_points"] if today_row else 0.0) + unrealized["net_points"],
        "net_pnl_inr": (today_row["net_pnl_inr"] if today_row else 0.0) + unrealized["net_pnl_inr"],
        "closed_trade_count": today_row["trade_count"] if today_row else 0,
        "open_position_count": unrealized["trade_count"],
    }

    # Paper (never-real-money) strategies - kept in a completely separate
    # section from the real trades/rollups above, never merged into them, so
    # a genuinely live strategy's real P&L is never diluted or inflated by a
    # paper A/B sibling's simulated results. Exists so the "run it dry for a
    # while and compare against the live one" comparison future_strategy/
    # vwap_slope_strategy were built for doesn't require a one-off script
    # every time - see app.services.future_strategy/vwap_slope_strategy.
    future_events = state_store.get_future_signals(limit=EVENT_FETCH_LIMIT)
    vwap_slope_events = state_store.get_vwap_slope_signals(limit=EVENT_FETCH_LIMIT)
    paper_trades = (
        pnl_report.normalize_trades(vwap_paper_events, "vwap")
        + pnl_report.normalize_trades(future_events, "future")
        + pnl_report.normalize_trades(vwap_slope_events, "vwap-slope")
    )
    paper_trades.sort(key=lambda t: t["exit_time"], reverse=True)

    paper_daily = pnl_report.compute_rollup(paper_trades, "daily")
    paper_today_row = next((r for r in paper_daily if r["period_label"] == today_str), None)
    paper_unrealized = _paper_unrealized_summary()
    paper_today_summary = {
        "trade_count": (paper_today_row["trade_count"] if paper_today_row else 0) + paper_unrealized["trade_count"],
        "net_points": (paper_today_row["net_points"] if paper_today_row else 0.0) + paper_unrealized["net_points"],
        "net_pnl_inr": (paper_today_row["net_pnl_inr"] if paper_today_row else 0.0) + paper_unrealized["net_pnl_inr"],
        "closed_trade_count": paper_today_row["trade_count"] if paper_today_row else 0,
        "open_position_count": paper_unrealized["trade_count"],
    }

    return {
        "trades": [{**t, "exit_time": t["exit_time"].isoformat()} for t in trades],
        "today": today_summary,
        "daily": daily,
        "weekly": pnl_report.compute_rollup(trades, "weekly"),
        "monthly": pnl_report.compute_rollup(trades, "monthly"),
        "yearly": pnl_report.compute_rollup(trades, "yearly"),
        "by_reason": pnl_report.compute_reason_breakdown(trades),
        "by_strategy": pnl_report.compute_strategy_breakdown(trades),
        "by_strategy_reason": pnl_report.compute_strategy_reason_breakdown(trades),
        "paper": {
            "trades": [{**t, "exit_time": t["exit_time"].isoformat()} for t in paper_trades],
            "today": paper_today_summary,
            "daily": paper_daily,
            "weekly": pnl_report.compute_rollup(paper_trades, "weekly"),
            "monthly": pnl_report.compute_rollup(paper_trades, "monthly"),
            "yearly": pnl_report.compute_rollup(paper_trades, "yearly"),
            "by_reason": pnl_report.compute_reason_breakdown(paper_trades),
            "by_strategy": pnl_report.compute_strategy_breakdown(paper_trades),
            "by_strategy_reason": pnl_report.compute_strategy_reason_breakdown(paper_trades),
        },
    }
