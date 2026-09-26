"""AI-synthesized end-of-day recap: what actually happened today across
every strategy (real trades, real P&L), why orders did or didn't fire
(grounded in each strategy's own real skip-reason counts, not speculation),
and concrete suggestions for better results - built entirely from real data
already logged this session (state_store's per-strategy event logs,
pnl_report's trade normalization/is_paper_trade), never fabricated
commentary.

Auto-generates once per day at EOD_SUMMARY_GENERATE_TIME (after market close
AND after option_history_capture has captured today's option candles, so
this reflects a fully-settled day), cached for the rest of the day - a
manual /api/eod-summary/regenerate call forces a fresh one at any time.
Purely informational: never gates or changes any real strategy's behavior.
"""
import asyncio
import datetime
import json
import logging
import time

from app import ist_time, state_store
from app.config import (
    ANTHROPIC_API_KEY,
    EOD_SUMMARY_GENERATE_TIME,
    EOD_SUMMARY_LOOP_SECONDS,
    EOD_SUMMARY_MODEL,
)
from app.services import pnl_report

logger = logging.getLogger(__name__)

_cache: dict = {
    "date": None, "summary": None, "why_orders_fired_or_not": None,
    "improvements": None, "inputs": None, "generated_at": None,
}

_EOD_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "MAX 4 short pointers on what happened today overall (real trades, real P&L) - "
                "each a short phrase under 15 words, not a sentence."
            ),
        },
        "why_orders_fired_or_not": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "MAX 4 short pointers explaining why orders did or didn't fire today, grounded ONLY "
                "in the real skip-reason counts given, not speculation."
            ),
        },
        "improvements": {
            "type": "array",
            "items": {"type": "string"},
            "description": "MAX 4 short, concrete pointers on what could be done better for improved results.",
        },
    },
    "required": ["summary", "why_orders_fired_or_not", "improvements"],
    "additionalProperties": False,
}

# The five real-money strategies (pnl_report/risk_control already treat
# these as "real") plus the two dedicated paper A/B strategies - VWAP's OWN
# paper-mode trades are pulled separately out of its shared event log (see
# pnl_report.is_paper_trade), same split app.routers.pnl already does.
# Looked up by NAME at call time below (getattr(state_store, ...)), not
# bound to the function object here at module-import time, so
# monkeypatching state_store.get_orb_signals etc. in tests actually takes
# effect.
_REAL_STRATEGY_EVENT_SOURCES = [
    ("orb", "get_orb_signals"),
    ("smc", "get_smc_signals"),
    ("straddle", "get_straddle_events"),
    ("credit", "get_credit_events"),
]
_PAPER_EVENT_SOURCES = [
    ("future", "get_future_signals"),
    ("vwap-slope", "get_vwap_slope_signals"),
]

EVENT_FETCH_LIMIT = 500


def get_cached_summary() -> dict:
    return _cache


def _todays_events(events: list[dict], today: datetime.date) -> list[dict]:
    result = []
    for e in events:
        logged_at = e.get("logged_at")
        if not logged_at:
            continue
        try:
            if datetime.datetime.fromisoformat(logged_at).date() == today:
                result.append(e)
        except ValueError:
            continue
    return result


def _activity_breakdown(events: list[dict]) -> dict:
    """Real counts of entry/exit/entry_failed/entry_not_filled/entry_skipped
    (by reason) among today's events for one strategy - the direct, real
    answer to "why did/didn't this fire", not something the LLM has to infer
    from raw event dumps."""
    counts = {"entries": 0, "exits": 0, "entry_failed": 0, "entry_not_filled": 0, "skipped_by_reason": {}}
    for e in events:
        event = e.get("event")
        if event == "entry":
            counts["entries"] += 1
        elif event == "exit":
            counts["exits"] += 1
        elif event == "entry_failed":
            counts["entry_failed"] += 1
        elif event == "entry_not_filled":
            counts["entry_not_filled"] += 1
        elif event == "entry_skipped":
            reason = e.get("reason", "unknown")
            counts["skipped_by_reason"][reason] = counts["skipped_by_reason"].get(reason, 0) + 1
    return counts


def _serialize_trades(trades: list[dict]) -> list[dict]:
    return [{**t, "exit_time": t["exit_time"].isoformat()} for t in trades]


def _build_inputs() -> dict:
    today = ist_time.now_ist().date()

    vwap_events_all = _todays_events(state_store.get_strategy_signals(limit=EVENT_FETCH_LIMIT), today)
    vwap_real_events = [e for e in vwap_events_all if not pnl_report.is_paper_trade(e)]
    vwap_paper_events = [e for e in vwap_events_all if pnl_report.is_paper_trade(e)]

    activity: dict = {"vwap": _activity_breakdown(vwap_real_events)}
    real_trades = pnl_report.normalize_trades(vwap_real_events, "vwap")

    for name, getter_name in _REAL_STRATEGY_EVENT_SOURCES:
        events = _todays_events(getattr(state_store, getter_name)(limit=EVENT_FETCH_LIMIT), today)
        activity[name] = _activity_breakdown(events)
        real_trades += pnl_report.normalize_trades(events, name)

    manual_events = _todays_events(state_store.get_manual_trade_events(limit=EVENT_FETCH_LIMIT), today)
    real_trades += pnl_report.normalize_trades(manual_events, "manual")

    paper_trades = pnl_report.normalize_trades(vwap_paper_events, "vwap")
    for name, getter_name in _PAPER_EVENT_SOURCES:
        events = _todays_events(getattr(state_store, getter_name)(limit=EVENT_FETCH_LIMIT), today)
        activity[name] = _activity_breakdown(events)
        paper_trades += pnl_report.normalize_trades(events, name)

    kill_switch_until = state_store.get_kill_switch_until()
    entries_paused_until = state_store.get_entries_paused_until()
    now_epoch = time.time()

    return {
        "date": today.isoformat(),
        "real_net_pnl_inr": sum(t["pnl_inr"] for t in real_trades),
        "real_trade_count": len(real_trades),
        "real_trades": _serialize_trades(real_trades),
        "paper_net_pnl_inr": sum(t["pnl_inr"] for t in paper_trades),
        "paper_trade_count": len(paper_trades),
        "paper_trades": _serialize_trades(paper_trades),
        "activity_by_strategy": activity,
        "kill_switch_currently_active": bool(kill_switch_until and now_epoch < kill_switch_until),
        "entries_currently_paused": bool(entries_paused_until and now_epoch < entries_paused_until),
    }


def _build_prompt(inputs: dict) -> str:
    return (
        "You are summarizing today's real trading activity for a NIFTY 50 options/futures intraday "
        "trading bot with several strategies: VWAP, ORB, SMC, Straddle/Iron Condor, and Credit Spread "
        "(all real money), plus Future and VWAP+Slope (paper-only A/B tests, never real money). "
        "Here is today's real data:\n\n"
        f"Date: {inputs['date']}\n"
        f"Real trades closed today ({inputs['real_trade_count']}, net Rs.{inputs['real_net_pnl_inr']:.2f}): "
        f"{json.dumps(inputs['real_trades'], default=str)}\n"
        f"Paper trades closed today ({inputs['paper_trade_count']}, net Rs.{inputs['paper_net_pnl_inr']:.2f}): "
        f"{json.dumps(inputs['paper_trades'], default=str)}\n"
        f"Per-strategy activity today (entries/exits/entry_failed/entry_not_filled/skip reasons): "
        f"{json.dumps(inputs['activity_by_strategy'])}\n"
        f"Kill switch currently active: {inputs['kill_switch_currently_active']}\n"
        f"New-entries auto-pause currently active: {inputs['entries_currently_paused']}\n\n"
        "Write an end-of-day recap in three short sections. 'summary': what happened today overall "
        "(max 4 pointers, using the real numbers given). 'why_orders_fired_or_not': explain why orders "
        "did or didn't fire, PER STRATEGY, grounded ONLY in the real activity/skip-reason counts above "
        "(max 4 pointers) - if a strategy shows zero entries and zero skips, say so plainly rather than "
        "guessing why. 'improvements': concrete, specific suggestions for better results going forward, "
        "based on what the real data actually shows (max 4 pointers). Every pointer must be a short "
        "phrase under 15 words, not a sentence - no filler, no restating the raw data verbatim."
    )


def _classify(inputs: dict) -> dict | None:
    import anthropic

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=EOD_SUMMARY_MODEL,
            max_tokens=2000,
            output_config={"format": {"type": "json_schema", "schema": _EOD_SCHEMA}},
            messages=[{"role": "user", "content": _build_prompt(inputs)}],
        )
        if response.stop_reason == "refusal":
            logger.warning("eod_summary: summary request refused")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception:
        logger.exception("eod_summary: summary generation failed")
        return None


def _generate(today: str) -> dict:
    inputs = _build_inputs()
    result = _classify(inputs)
    if result is None:
        return _cache  # leave the cache as-is (yesterday's summary, or None) - next tick retries

    _cache.update({
        "date": today,
        "summary": result["summary"],
        "why_orders_fired_or_not": result["why_orders_fired_or_not"],
        "improvements": result["improvements"],
        "inputs": inputs,
        "generated_at": ist_time.now_ist().isoformat(),
    })
    state_store.log_eod_summary(dict(_cache))
    return _cache


def force_regenerate() -> dict:
    """Called from POST /api/eod-summary/regenerate - always produces a
    fresh summary regardless of EOD_SUMMARY_GENERATE_TIME or whether one was
    already generated today."""
    return _generate(ist_time.now_ist().date().isoformat())


def _tick() -> None:
    if not ANTHROPIC_API_KEY:
        return
    today = ist_time.now_ist().date().isoformat()
    if _cache["date"] == today:
        return  # already generated today
    if not ist_time.is_past_ist_time(EOD_SUMMARY_GENERATE_TIME):
        return
    _generate(today)


async def refresh_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("eod_summary tick failed")
        await asyncio.sleep(EOD_SUMMARY_LOOP_SECONDS)
