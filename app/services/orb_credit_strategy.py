"""ORB Credit Spread strategy: uses Opening Range Breakout signals on NIFTY futures
to enter credit spreads on NIFTY options.

Entry logic (from ORB):
- LONG signal: Range breakout above opening range high + volume confirmation
- SHORT signal: Range breakout below opening range low + volume confirmation

Execution (credit spread):
- LONG signal: Buy protective PUT + Sell PUT spread (lower strike)
- SHORT signal: Buy protective CALL + Sell CALL spread (higher strike)

Exit logic:
- Target: 60% of collected credit (default, configurable)
- Stop loss: When spread reaches max loss (spread width - entry credit)
- EOD square-off: 15:15 IST
"""
import asyncio
import datetime
import logging
import time

from app import ist_time, kite_client, state_store
from app.config import (
    ORB_CREDIT_MAX_LOSS_POINTS,
    ORB_CREDIT_MODE,
    ORB_CREDIT_PROFIT_TARGET_PCT,
    ORB_CREDIT_SPREAD_WIDTH,
    ORB_ENTRY_WINDOW_END,
    ORB_EOD_SQUAREOFF_TIME,
    ORB_LOOP_SECONDS,
    ORB_LOTS_PER_TRADE,
    ORB_MAX_CLOSE_ATTEMPTS,
    ORB_MAX_STOPLOSS_POINTS,
    ORB_RANGE_MINUTES,
    ORB_STOPLOSS_BUFFER_POINTS,
    ORB_TARGET_RR_RATIO,
    ORB_VOLUME_AVG_WINDOW,
    ORB_VOLUME_SURGE_MULTIPLIER,
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    SIGNAL_MAX_STALENESS_MINUTES,
)
from app.services import indicators, instruments, market_data, options_selector, order_service, risk_control
from app.services.order_fill import cancel_order_safe, order_filled, wait_for_entry_fill
from app.services.orb_strategy import (
    compute_opening_range,
    detect_orb_signals,
    chart_payload,
    _in_entry_window,
    KITE_INTERVAL_BY_TIMEFRAME,
)
from app.services.vwap_strategy import (
    compute_premium_spike_ratio,
    compute_volume_average_series,
    fetch_recent_candles,
    fetch_today_candles,
    is_signal_stale,
)

logger = logging.getLogger(__name__)


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, Exception) as e:
        logger.exception("orb_credit order failed: %s", order)
        return None, str(e)


def _finalize_close(position: dict, pending: dict) -> None:
    """Log close event and remove position from tracking."""
    exit_credit = pending["exit_credit"]
    entry_credit = position.get("entry_credit", 0)
    points = entry_credit - exit_credit
    state_store.log_orb_credit_event({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_credit": exit_credit,
        "points": points,
        "pnl_inr": points * position.get("quantity", 0),
    })
    state_store.close_orb_credit_position(position["id"])
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(kite, position: dict, reason: str, exit_credit: float) -> None:
    """Attempt to close the credit spread."""
    prior = position.get("pending_close")
    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= ORB_MAX_CLOSE_ATTEMPTS * 15

    if prior is not None and not grace_elapsed:
        if prior.get("order_id") and order_filled(kite, prior["order_id"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > ORB_MAX_CLOSE_ATTEMPTS:
        state_store.log_orb_credit_event({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": f"Close did not fill after {ORB_MAX_CLOSE_ATTEMPTS} attempts.",
        })
        state_store.update_orb_credit_position(position["id"], {"needs_manual_intervention": True})
        return

    if prior is not None and prior.get("order_id"):
        cancel_order_safe(kite, prior["order_id"])

    # Close both legs together as a spread
    sell_leg = position.get("sell_leg", {})
    buy_leg = position.get("buy_leg", {})

    # Close by selling back the protective leg and buying back the short leg
    result, error = _submit_order({
        "tradingsymbol": sell_leg.get("tradingsymbol"),
        "exchange": "NFO",
        "transaction_type": "BUY",  # Buy to close the short leg
        "quantity": position.get("quantity", 0),
        "order_type": "MARKET",
        "product": "MIS",
        "source": f"strategy:orb_credit:exit:{reason}",
    })

    pending_now = {
        "reason": reason, "exit_credit": exit_credit,
        "order_id": result.get("order_id") if result else None,
        "error": error, "attempted_at": str(now),
    }
    state_store.log_orb_credit_event({
        "event": "exit_attempted", "reason": reason, "position": position,
        "order_result": result, "detail": error, "attempt_number": attempt_number,
    })
    state_store.update_orb_credit_position(position["id"], {
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _manage_open_positions(kite, timeframe: str) -> None:
    """Manage exits: target profit, stop loss, EOD square-off."""
    positions = state_store.get_orb_credit_positions()
    now = ist_time.now_ist()
    eod_time = datetime.datetime.strptime(ORB_EOD_SQUAREOFF_TIME, "%H:%M").time()

    for position in positions:
        if position.get("needs_manual_intervention"):
            continue

        # Get current spread price (collect current credit)
        sell_leg = position.get("sell_leg", {})
        buy_leg = position.get("buy_leg", {})

        sell_price = market_data.get_cache().get("option_quotes", {}).get(
            f"NFO:{sell_leg.get('tradingsymbol')}", {}
        ).get("last_price")
        buy_price = market_data.get_cache().get("option_quotes", {}).get(
            f"NFO:{buy_leg.get('tradingsymbol')}", {}
        ).get("last_price")

        if sell_price is None or buy_price is None:
            continue

        current_cost = sell_price + buy_price  # Cost to close (buy back short, sell back long)
        entry_credit = position.get("entry_credit", 0)
        current_pnl = entry_credit - current_cost
        target_profit = entry_credit * ORB_CREDIT_PROFIT_TARGET_PCT
        max_loss = ORB_CREDIT_SPREAD_WIDTH - entry_credit

        # Target profit hit
        if current_pnl >= target_profit:
            _attempt_close(kite, position, "target_hit", current_cost)
            continue

        # Stop loss hit
        if current_pnl <= -max_loss:
            _attempt_close(kite, position, "stop_loss_hit", current_cost)
            continue

        # EOD square-off
        if now.time() >= eod_time and position.get("entry_time"):
            entry_date = position["entry_time"][:10]
            if entry_date == str(datetime.date.today()):
                _attempt_close(kite, position, "eod_squareoff", current_cost)


def _enter_position(signal: dict, kite, timeframe: str) -> None:
    """Enter credit spread: buy hedge first, then sell income leg."""
    direction = signal["direction"]

    # Select strikes for the spread
    # LONG: Buy PUT (protective) + Sell PUT (income, lower strike)
    # SHORT: Buy CALL (protective) + Sell CALL (income, higher strike)

    hedge_option = options_selector.select_strike_by_delta(kite, direction)
    if hedge_option is None:
        state_store.log_orb_credit_event({
            "event": "entry_skipped",
            "reason": "no_hedge_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    quantity = ORB_LOTS_PER_TRADE * hedge_option["lot_size"]

    # Buy protective hedge first
    hedge_result, hedge_error = _submit_order({
        "tradingsymbol": hedge_option["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "BUY",
        "quantity": quantity,
        "order_type": "MARKET",
        "product": "MIS",
        "source": "strategy:orb_credit:hedge",
    })

    if hedge_result is None:
        state_store.log_orb_credit_event({
            "event": "entry_failed", "reason": "hedge_order_rejected",
            "signal": {**signal, "date": str(signal["date"])},
            "detail": hedge_error,
        })
        return

    hedge_order_id = hedge_result.get("order_id")
    if not hedge_order_id or not wait_for_entry_fill(kite, hedge_order_id):
        if hedge_order_id:
            cancel_order_safe(kite, hedge_order_id)
        state_store.log_orb_credit_event({
            "event": "entry_not_filled", "reason": "hedge_not_filled",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    hedge_premium = hedge_option["ltp"]

    # Now select and sell the income leg (further OTM than the hedge)
    # For PUT spread (LONG): sell a lower strike PUT
    # For CALL spread (SHORT): sell a higher strike CALL
    income_option = options_selector.select_strike_by_delta(kite, direction, spread_mode=True)
    if income_option is None:
        cancel_order_safe(kite, hedge_order_id)
        state_store.log_orb_credit_event({
            "event": "entry_failed", "reason": "no_income_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    # Sell the income leg
    income_result, income_error = _submit_order({
        "tradingsymbol": income_option["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "SELL",
        "quantity": quantity,
        "order_type": "MARKET",
        "product": "MIS",
        "source": "strategy:orb_credit:income",
    })

    if income_result is None:
        cancel_order_safe(kite, hedge_order_id)
        state_store.log_orb_credit_event({
            "event": "entry_failed", "reason": "income_order_rejected",
            "signal": {**signal, "date": str(signal["date"])},
            "detail": income_error,
        })
        return

    income_order_id = income_result.get("order_id")
    if not income_order_id or not wait_for_entry_fill(kite, income_order_id):
        if income_order_id:
            cancel_order_safe(kite, income_order_id)
        cancel_order_safe(kite, hedge_order_id)
        state_store.log_orb_credit_event({
            "event": "entry_not_filled", "reason": "income_not_filled",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    income_premium = income_option["ltp"]
    entry_credit = income_premium - hedge_premium

    if entry_credit <= 0:
        # Invalid spread - cancel both orders
        cancel_order_safe(kite, hedge_order_id)
        cancel_order_safe(kite, income_order_id)
        state_store.log_orb_credit_event({
            "event": "entry_failed", "reason": "negative_credit",
            "signal": {**signal, "date": str(signal["date"])},
            "detail": f"Entry credit is {entry_credit} (hedge: {hedge_premium}, income: {income_premium})",
        })
        return

    # Store position with both legs
    state_store.add_orb_credit_position({
        "direction": signal["direction"],
        "entry_underlying_price": signal["entry_price"],
        "entry_credit": entry_credit,
        "spread_width": ORB_CREDIT_SPREAD_WIDTH,
        "max_loss": ORB_CREDIT_SPREAD_WIDTH - entry_credit,
        "quantity": quantity,
        "entry_time": str(signal["date"]),
        "buy_leg": {
            "tradingsymbol": hedge_option["tradingsymbol"],
            "instrument_token": hedge_option["instrument_token"],
            "strike": hedge_option["strike"],
            "expiry": hedge_option["expiry"],
            "expiry_type": hedge_option["expiry_type"],
            "delta": hedge_option["delta"],
            "premium": hedge_premium,
            "order_id": hedge_order_id,
        },
        "sell_leg": {
            "tradingsymbol": income_option["tradingsymbol"],
            "instrument_token": income_option["instrument_token"],
            "strike": income_option["strike"],
            "expiry": income_option["expiry"],
            "expiry_type": income_option["expiry_type"],
            "delta": income_option["delta"],
            "premium": income_premium,
            "order_id": income_order_id,
        },
    })
    state_store.increment_orb_credit_trades_today()
    state_store.log_orb_credit_event({
        "event": "entry", "signal": {**signal, "date": str(signal["date"])},
        "buy_leg": hedge_option, "sell_leg": income_option,
        "entry_credit": entry_credit,
    })


def _check_for_entry_signal(kite, candles: list[dict], timeframe: str) -> None:
    """Check for ORB signals and attempt entry if conditions met."""
    if not candles:
        return

    settings = state_store.get_orb_credit_settings()
    if not settings.get("enabled"):
        return

    max_trades = settings.get("max_trades_per_day", 3)
    if state_store.get_orb_credit_trades_today() >= max_trades:
        return

    # Can only have one position open at a time for ORB Credit
    if state_store.get_orb_credit_position():
        return

    signals = detect_orb_signals(candles)
    if not signals:
        return

    latest = signals[-1]
    if is_signal_stale(latest["date"], SIGNAL_MAX_STALENESS_MINUTES):
        return

    last_processed = state_store.get_orb_credit_last_processed_signal_at()
    if last_processed and last_processed >= str(latest["date"]):
        return

    state_store.set_orb_credit_last_processed_signal_at(str(latest["date"]))
    _enter_position(latest, kite, timeframe)


async def strategy_loop() -> None:
    """Main strategy loop: detect signals and manage positions."""
    if not ORB_CREDIT_MODE:
        await asyncio.sleep(3600)  # Sleep indefinitely if disabled
        return

    while True:
        try:
            await asyncio.sleep(ORB_LOOP_SECONDS)

            if not kite_client.is_authenticated():
                continue

            kite = kite_client.get()
            today_candles = fetch_today_candles(kite, instruments.NIFTY_SPOT, "5minute")

            _check_for_entry_signal(kite, today_candles, "5m")
            _manage_open_positions(kite, "5m")

        except Exception as e:
            logger.exception("orb_credit strategy loop error: %s", e)
            await asyncio.sleep(10)
