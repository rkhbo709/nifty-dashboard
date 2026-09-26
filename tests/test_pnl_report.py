from app.services import pnl_report


def test_is_paper_trade_true_when_position_stamped_paper_mode():
    event = {"position": {"paper_mode": True}}
    assert pnl_report.is_paper_trade(event) is True


def test_is_paper_trade_false_when_not_stamped():
    assert pnl_report.is_paper_trade({"position": {"paper_mode": False}}) is False
    assert pnl_report.is_paper_trade({"position": {}}) is False
    assert pnl_report.is_paper_trade({}) is False


def _exit_event(logged_at, points, pnl_inr, reason="target", direction="LONG"):
    return {
        "event": "exit",
        "reason": reason,
        "position": {
            "direction": direction, "option_tradingsymbol": "NIFTY24500CE",
            "entry_price": 100.0, "entry_delta": 0.35,
        },
        "logged_at": logged_at,
        "exit_price": 100.0 + points,
        "points": points,
        "pnl_inr": pnl_inr,
    }


def _straddle_exit_event(logged_at, points, pnl_inr, reason="eod_squareoff", structure="straddle"):
    return {
        "event": "exit",
        "reason": reason,
        "position": {
            "structure": structure, "entry_credit": 20.0,
            "legs": [
                {"tradingsymbol": "NIFTY24500CE", "transaction_type": "SELL"},
                {"tradingsymbol": "NIFTY23900PE", "transaction_type": "SELL"},
            ],
        },
        "logged_at": logged_at,
        "exit_cost": 20.0 - points,
        "points": points,
        "pnl_inr": pnl_inr,
    }


# --- normalize_trade / normalize_trades ---

def test_normalize_trade_extracts_common_shape():
    event = _exit_event("2026-07-07T11:15:32", 30.0, 750.0, reason="target", direction="LONG")
    trade = pnl_report.normalize_trade(event, "vwap")
    assert trade["strategy"] == "vwap"
    assert trade["label"] == "LONG"
    assert trade["reason"] == "target"
    assert trade["points"] == 30.0
    assert trade["pnl_inr"] == 750.0
    assert trade["exit_time"].isoformat() == "2026-07-07T11:15:32"
    assert trade["option_label"] == "NIFTY24500CE"
    assert trade["entry_value"] == 100.0
    assert trade["exit_value"] == 130.0
    assert trade["delta"] == 0.35


def test_normalize_trade_uses_structure_for_straddle():
    event = _straddle_exit_event("2026-07-07T11:15:32", 20.0, 1500.0, structure="iron_condor")
    trade = pnl_report.normalize_trade(event, "straddle")
    assert trade["label"] == "iron_condor"
    assert trade["option_label"] == "NIFTY24500CE, NIFTY23900PE"
    assert trade["entry_value"] == 20.0
    assert trade["exit_value"] == 0.0
    assert trade["delta"] is None


def test_normalize_trade_returns_none_for_non_exit_event():
    event = {"event": "entry", "logged_at": "2026-07-07T11:15:32", "points": 30.0, "pnl_inr": 750.0}
    assert pnl_report.normalize_trade(event, "vwap") is None


def test_normalize_trade_returns_none_when_points_missing():
    # An "exit" event logged before this reporting feature existed - no
    # points/pnl_inr captured, must be excluded rather than fabricated.
    event = {"event": "exit", "reason": "stop_loss", "position": {}, "logged_at": "2026-07-06T10:00:00"}
    assert pnl_report.normalize_trade(event, "vwap") is None


def test_normalize_trades_filters_out_unusable_events():
    events = [
        _exit_event("2026-07-07T10:00:00", 10.0, 250.0),
        {"event": "entry_skipped", "logged_at": "2026-07-07T10:05:00"},
        {"event": "exit", "reason": "stop_loss", "position": {}, "logged_at": "2026-07-06T09:00:00"},  # no points
    ]
    trades = pnl_report.normalize_trades(events, "vwap")
    assert len(trades) == 1
    assert trades[0]["points"] == 10.0


# --- compute_rollup ---

def test_compute_rollup_daily_groups_by_exit_date():
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T14:00:00", -5.0, -125.0, reason="stop_loss"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-07T11:00:00", 20.0, 500.0), "orb"),
    ]
    rollup = pnl_report.compute_rollup(trades, "daily")
    assert [r["period_label"] for r in rollup] == ["2026-07-07", "2026-07-06"]  # most recent first

    day1 = rollup[1]
    assert day1["trade_count"] == 2
    assert day1["wins"] == 1
    assert day1["losses"] == 1
    assert day1["win_rate"] == 50.0
    assert day1["net_points"] == 5.0  # 10 - 5
    assert day1["net_pnl_inr"] == 125.0  # 250 - 125


def test_compute_rollup_weekly_labels_by_monday():
    # 2026-07-06 is a Monday; 2026-07-08 is in the same ISO week.
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-08T10:00:00", 5.0, 125.0), "vwap"),
    ]
    rollup = pnl_report.compute_rollup(trades, "weekly")
    assert len(rollup) == 1
    assert rollup[0]["period_label"] == "Week of 2026-07-06"
    assert rollup[0]["trade_count"] == 2


def test_compute_rollup_monthly_and_yearly_labels():
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-08-01T10:00:00", 5.0, 125.0), "vwap"),
    ]
    monthly = pnl_report.compute_rollup(trades, "monthly")
    assert [r["period_label"] for r in monthly] == ["2026-08", "2026-07"]

    yearly = pnl_report.compute_rollup(trades, "yearly")
    assert len(yearly) == 1
    assert yearly[0]["period_label"] == "2026"
    assert yearly[0]["trade_count"] == 2


def test_compute_rollup_empty_trades_returns_empty_list():
    assert pnl_report.compute_rollup([], "daily") == []


# --- compute_reason_breakdown ---

def test_compute_reason_breakdown_groups_across_strategies():
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0, reason="target"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T11:00:00", 8.0, 200.0, reason="target"), "orb"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T12:00:00", -6.0, -150.0, reason="stop_loss"), "vwap"),
        pnl_report.normalize_trade(_straddle_exit_event("2026-07-06T13:00:00", 15.0, 1125.0, reason="eod_squareoff"), "straddle"),
    ]
    breakdown = pnl_report.compute_reason_breakdown(trades)

    by_reason = {b["reason"]: b for b in breakdown}
    assert by_reason["target"]["trade_count"] == 2
    assert by_reason["target"]["net_pnl_inr"] == 450.0
    assert by_reason["stop_loss"]["losses"] == 1
    assert by_reason["stop_loss"]["net_pnl_inr"] == -150.0
    assert by_reason["eod_squareoff"]["net_pnl_inr"] == 1125.0

    # Sorted by absolute net_pnl_inr descending - eod_squareoff (1125) is the
    # single biggest driver here, ahead of target's combined 450 and
    # stop_loss's -150.
    assert breakdown[0]["reason"] == "eod_squareoff"


def test_compute_reason_breakdown_empty_trades_returns_empty_list():
    assert pnl_report.compute_reason_breakdown([]) == []


# --- compute_strategy_breakdown ---

def test_compute_strategy_breakdown_groups_by_strategy():
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0, reason="target"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T11:00:00", 8.0, 200.0, reason="target"), "orb"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T12:00:00", -6.0, -150.0, reason="stop_loss"), "vwap"),
        pnl_report.normalize_trade(_straddle_exit_event("2026-07-06T13:00:00", 15.0, 1125.0, reason="eod_squareoff"), "straddle"),
    ]
    breakdown = pnl_report.compute_strategy_breakdown(trades)

    by_strategy = {b["strategy"]: b for b in breakdown}
    assert by_strategy["vwap"]["trade_count"] == 2
    assert by_strategy["vwap"]["wins"] == 1
    assert by_strategy["vwap"]["losses"] == 1
    assert by_strategy["vwap"]["net_pnl_inr"] == 100.0
    assert by_strategy["orb"]["net_pnl_inr"] == 200.0
    assert by_strategy["straddle"]["net_pnl_inr"] == 1125.0

    # Sorted by absolute net_pnl_inr descending - straddle (1125) is the
    # single biggest driver here.
    assert breakdown[0]["strategy"] == "straddle"


def test_compute_strategy_breakdown_empty_trades_returns_empty_list():
    assert pnl_report.compute_strategy_breakdown([]) == []


# --- compute_strategy_reason_breakdown ---

def test_compute_strategy_reason_breakdown_groups_by_both_dimensions():
    trades = [
        pnl_report.normalize_trade(_exit_event("2026-07-06T10:00:00", 10.0, 250.0, reason="target"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T11:00:00", -6.0, -150.0, reason="stop_loss"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T12:00:00", 5.0, 125.0, reason="target"), "vwap"),
        pnl_report.normalize_trade(_exit_event("2026-07-06T13:00:00", 8.0, 200.0, reason="target"), "orb"),
    ]
    breakdown = pnl_report.compute_strategy_reason_breakdown(trades)

    by_key = {(b["strategy"], b["reason"]): b for b in breakdown}
    assert by_key[("vwap", "target")]["trade_count"] == 2
    assert by_key[("vwap", "target")]["net_pnl_inr"] == 375.0
    assert by_key[("vwap", "stop_loss")]["trade_count"] == 1
    assert by_key[("vwap", "stop_loss")]["net_pnl_inr"] == -150.0
    assert by_key[("orb", "target")]["net_pnl_inr"] == 200.0

    # Sorted by strategy alphabetically first - orb before vwap.
    strategies_in_order = [b["strategy"] for b in breakdown]
    assert strategies_in_order.index("orb") < strategies_in_order.index("vwap")

    # Within vwap, target (375) outranks stop_loss (-150) by absolute value.
    vwap_rows = [b for b in breakdown if b["strategy"] == "vwap"]
    assert vwap_rows[0]["reason"] == "target"


def test_compute_strategy_reason_breakdown_empty_trades_returns_empty_list():
    assert pnl_report.compute_strategy_reason_breakdown([]) == []
