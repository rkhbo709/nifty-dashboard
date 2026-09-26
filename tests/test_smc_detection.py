import datetime

import pytest

from app.services import smc_detection


def c(date, o, h, l, cl):
    return {"date": date, "open": o, "high": h, "low": l, "close": cl, "volume": 1000}


def _dt(hh, mm):
    return datetime.datetime(2026, 1, 5, hh, mm)


# --- compute_swing_points ---

def test_compute_swing_points_detects_swing_high():
    candles = [
        c(_dt(9, 15), 100, 105, 95, 100),
        c(_dt(9, 30), 100, 110, 96, 105),  # swing high: 110 > 105 and 110 > 108
        c(_dt(9, 45), 100, 108, 90, 102),
    ]
    points = smc_detection.compute_swing_points(candles)
    assert points == [{"index": 1, "type": "high", "price": 110, "date": _dt(9, 30)}]


def test_compute_swing_points_detects_swing_low():
    candles = [
        c(_dt(9, 15), 100, 100, 90, 95),
        c(_dt(9, 30), 100, 95, 80, 90),  # swing low: 80 < 90 and 80 < 85
        c(_dt(9, 45), 100, 98, 85, 92),
    ]
    points = smc_detection.compute_swing_points(candles)
    assert points == [{"index": 1, "type": "low", "price": 80, "date": _dt(9, 30)}]


def test_compute_swing_points_first_and_last_candle_never_confirmed():
    candles = [
        c(_dt(9, 15), 100, 200, 10, 100),  # would be an extreme swing but has no left neighbor
        c(_dt(9, 30), 100, 105, 95, 100),
        c(_dt(9, 45), 100, 200, 10, 100),  # no right neighbor
    ]
    points = smc_detection.compute_swing_points(candles)
    assert points == []


# --- compute_liquidity_pools ---

def test_compute_liquidity_pools_includes_pdh_pdl():
    pools = smc_detection.compute_liquidity_pools([], prior_day_high=110, prior_day_low=90)
    assert {"price": 110, "pool_type": "high", "source": "pdh"} in pools
    assert {"price": 90, "pool_type": "low", "source": "pdl"} in pools


def test_compute_liquidity_pools_clusters_equal_highs_within_tolerance():
    swing_points = [
        {"index": 1, "type": "high", "price": 100.0, "date": _dt(9, 30)},
        {"index": 5, "type": "high", "price": 100.02, "date": _dt(10, 0)},  # within 0.05% of 100.0
        {"index": 9, "type": "high", "price": 105.0, "date": _dt(10, 30)},  # not close to either
    ]
    pools = smc_detection.compute_liquidity_pools(swing_points, tolerance_pct=0.05)
    assert len(pools) == 1
    assert pools[0]["source"] == "equal_highs"
    assert pools[0]["price"] == pytest.approx(100.01)


def test_compute_liquidity_pools_single_swing_is_not_a_pool():
    swing_points = [{"index": 1, "type": "high", "price": 100.0, "date": _dt(9, 30)}]
    assert smc_detection.compute_liquidity_pools(swing_points) == []


# --- detect_liquidity_sweep ---

def test_detect_liquidity_sweep_finds_wick_and_prompt_reject():
    pool = {"price": 100, "pool_type": "low"}
    candles = [
        c(_dt(9, 15), 106, 107, 105, 106),
        c(_dt(9, 30), 106, 106, 98, 97),   # wicks below 100 (low=98), closes 97 - not rejected yet
        c(_dt(9, 45), 97, 99, 96, 99),     # still closes below 100
        c(_dt(10, 0), 99, 104, 97, 103),   # closes 103 > 100 - rejected here
    ]
    sweep = smc_detection.detect_liquidity_sweep(candles, pool, lookback_candles=3)
    assert sweep == {"sweep_index": 1, "reject_index": 3, "direction": "LONG"}


def test_detect_liquidity_sweep_high_pool_sets_up_short():
    pool = {"price": 100, "pool_type": "high"}
    candles = [
        c(_dt(9, 15), 94, 95, 93, 94),
        c(_dt(9, 30), 94, 103, 93, 102),  # wicks above 100, closes 102 - not rejected
        c(_dt(9, 45), 102, 102, 95, 96),  # closes 96 < 100 - rejected
    ]
    sweep = smc_detection.detect_liquidity_sweep(candles, pool, lookback_candles=3)
    assert sweep == {"sweep_index": 1, "reject_index": 2, "direction": "SHORT"}


def test_detect_liquidity_sweep_returns_none_when_never_rejected():
    pool = {"price": 100, "pool_type": "low"}
    candles = [
        c(_dt(9, 15), 106, 107, 105, 106),
        c(_dt(9, 30), 106, 106, 98, 97),  # wicks below, never closes back above within lookback
        c(_dt(9, 45), 97, 98, 96, 97),
    ]
    assert smc_detection.detect_liquidity_sweep(candles, pool, lookback_candles=2) is None


# --- detect_choch ---

def test_detect_choch_long_breaks_prior_swing_high():
    candles = [
        c(_dt(9, 15), 112, 114, 110, 113),
        c(_dt(9, 30), 113, 115, 112, 114),  # swing high @ 115
        c(_dt(9, 45), 114, 113, 108, 109),
        c(_dt(10, 0), 109, 110, 103, 104),
        c(_dt(10, 15), 104, 106, 99, 101),  # sweep reject candle (after_index=4)
        c(_dt(10, 30), 101, 104, 100, 98),
        c(_dt(10, 45), 98, 112, 97, 110),
        c(_dt(11, 0), 110, 118, 109, 116),  # closes 116 > 115 -> CHoCH here
    ]
    swing_points = smc_detection.compute_swing_points(candles)
    choch = smc_detection.detect_choch(candles, swing_points, after_index=4, direction="LONG")
    assert choch == {"choch_index": 7, "direction": "LONG", "broken_level": 115}


def test_detect_choch_returns_none_without_a_prior_swing_of_the_needed_type():
    candles = [c(_dt(9, 15), 100, 101, 99, 100), c(_dt(9, 30), 100, 105, 99, 104)]
    assert smc_detection.detect_choch(candles, [], after_index=0, direction="LONG") is None


def test_detect_choch_returns_none_when_level_never_breaks():
    candles = [
        c(_dt(9, 15), 112, 114, 110, 113),
        c(_dt(9, 30), 113, 115, 112, 114),
        c(_dt(9, 45), 114, 113, 108, 109),
        c(_dt(10, 0), 109, 110, 103, 104),
    ]
    swing_points = smc_detection.compute_swing_points(candles)
    assert smc_detection.detect_choch(candles, swing_points, after_index=2, direction="LONG") is None


# --- find_order_block ---

def test_find_order_block_finds_last_opposite_candle_for_long():
    candles = [
        c(_dt(9, 15), 0, 0, 0, 0),        # index 0
        c(_dt(9, 30), 0, 0, 0, 0),        # index 1 (from_index)
        c(_dt(9, 45), 0, 0, 0, 0),        # index 2
        c(_dt(10, 0), 0, 0, 0, 0),        # index 3
        c(_dt(10, 15), 104, 106, 99, 101),   # index 4
        c(_dt(10, 30), 101, 104, 100, 98),   # index 5 - red (98<101) - the order block
        c(_dt(10, 45), 98, 112, 97, 110),    # index 6 - green
        c(_dt(11, 0), 110, 118, 109, 116),   # index 7 (choch_index)
    ]
    ob = smc_detection.find_order_block(candles, from_index=4, choch_index=7, direction="LONG")
    assert ob == {"index": 5, "high": 104, "low": 100}


def test_find_order_block_returns_none_when_no_opposite_candle():
    candles = [
        c(_dt(9, 15), 100, 105, 99, 104),  # green
        c(_dt(9, 30), 104, 110, 103, 108),  # green
    ]
    assert smc_detection.find_order_block(candles, from_index=0, choch_index=2, direction="LONG") is None


# --- find_fair_value_gaps ---

def test_find_fair_value_gaps_bullish():
    candles = [
        c(_dt(9, 15), 98, 100, 96, 99),   # index 0, high=100
        c(_dt(9, 30), 99, 103, 98, 102),  # index 1
        c(_dt(9, 45), 102, 108, 105, 107),  # index 2, low=105 > 100 -> gap
    ]
    gaps = smc_detection.find_fair_value_gaps(candles, from_index=0, to_index=2, direction="LONG")
    assert gaps == [{"index": 1, "gap_low": 100, "gap_high": 105}]


def test_find_fair_value_gaps_none_when_no_imbalance():
    candles = [
        c(_dt(9, 15), 98, 100, 96, 99),
        c(_dt(9, 30), 99, 103, 98, 102),
        c(_dt(9, 45), 102, 104, 99, 101),  # low=99, does not clear index0's high=100
    ]
    assert smc_detection.find_fair_value_gaps(candles, 0, 2, "LONG") == []


# --- compute_premium_discount_zone ---

def test_compute_premium_discount_zone_midpoint():
    swing_points = [
        {"index": 1, "type": "low", "price": 90, "date": _dt(9, 30)},
        {"index": 3, "type": "high", "price": 110, "date": _dt(10, 0)},
    ]
    zone = smc_detection.compute_premium_discount_zone(swing_points, as_of_index=5)
    assert zone == {"low": 90, "high": 110, "equilibrium": 100}


def test_compute_premium_discount_zone_none_when_one_side_missing():
    swing_points = [{"index": 1, "type": "low", "price": 90, "date": _dt(9, 30)}]
    assert smc_detection.compute_premium_discount_zone(swing_points, as_of_index=5) is None


# --- detect_smc_signals (full pipeline) ---

def _long_setup_bias_candles():
    return [
        c(_dt(9, 15), 112, 114, 110, 113),   # 0
        c(_dt(9, 30), 113, 115, 112, 114),   # 1 - swing high @ 115
        c(_dt(9, 45), 114, 113, 108, 109),   # 2
        c(_dt(10, 0), 109, 110, 103, 104),   # 3
        c(_dt(10, 15), 104, 106, 99, 101),   # 4 - sweeps prior_day_low(100), rejects same candle; swing low @ 99
        c(_dt(10, 30), 101, 104, 100, 98),   # 5 - red candle -> order block (high=104, low=100)
        c(_dt(10, 45), 98, 112, 97, 110),    # 6 - green impulsive candle
        c(_dt(11, 0), 110, 118, 109, 116),   # 7 - closes 116 > 115 -> CHoCH
    ]


def test_detect_smc_signals_finds_a_full_long_setup():
    bias_candles = _long_setup_bias_candles()
    entry_candles = [
        c(_dt(11, 5), 116, 117, 114, 115),   # doesn't touch the OB zone [100,104] yet
        c(_dt(11, 10), 115, 116, 103, 105),  # touches zone (low=103), but closes red-ish (not > open) - no confirm
        c(_dt(11, 15), 103, 108, 102, 107),  # still in zone, closes 107 > 104 (zone high) and green -> confirms
    ]

    signals = smc_detection.detect_smc_signals(
        bias_candles, entry_candles, prior_day_high=None, prior_day_low=100,
    )

    assert len(signals) == 1
    signal = signals[0]
    assert signal["direction"] == "LONG"
    assert signal["date"] == _dt(11, 15)
    assert signal["entry_price"] == 107
    assert signal["stop_loss"] == 100  # the order block's low
    assert signal["target"] == 107 + 1.5 * (107 - 100)
    assert signal["criteria"]["liquidity_sweep"] is True
    assert signal["criteria"]["choch"] is True
    assert signal["criteria"]["premium_discount"] is True


def test_detect_smc_signals_empty_when_no_sweep_occurs():
    # A flat, uneventful series - never wicks through the prior day's low.
    bias_candles = [
        c(_dt(9, 15), 105, 106, 104, 105),
        c(_dt(9, 30), 105, 107, 104, 106),
        c(_dt(9, 45), 106, 108, 105, 107),
    ]
    signals = smc_detection.detect_smc_signals(bias_candles, [], prior_day_low=100)
    assert signals == []


def test_detect_smc_signals_no_signal_without_a_retest_confirmation():
    bias_candles = _long_setup_bias_candles()
    # Entry candles never actually retest the order-block zone [100, 104].
    entry_candles = [
        c(_dt(11, 5), 116, 120, 115, 119),
        c(_dt(11, 10), 119, 122, 117, 121),
    ]
    signals = smc_detection.detect_smc_signals(bias_candles, entry_candles, prior_day_low=100)
    assert signals == []
