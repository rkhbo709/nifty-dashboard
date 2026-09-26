import json
from pathlib import Path

import pytest

from app.services import pcr_calc

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture():
    return json.loads((FIXTURES / "option_quotes.json").read_text())


def test_compute_pcr_from_fixture():
    fixture = load_fixture()
    result = pcr_calc.compute(fixture["option_quotes"], fixture["option_meta"])
    assert result["call_oi"] == 500000
    assert result["put_oi"] == 650000
    assert result["pcr"] == 1.3
    assert result["expiry"] == "2026-07-10"


def test_pcr_none_when_no_call_oi():
    meta = {"expiry": "2026-07-10", "by_type": {"CE": ["NFO:X"], "PE": ["NFO:Y"]}}
    quotes = {"NFO:X": {"oi": 0}, "NFO:Y": {"oi": 1000}}
    result = pcr_calc.compute(quotes, meta)
    assert result["call_oi"] == 0
    assert result["pcr"] is None


def test_compute_includes_change_when_reference_oi_given():
    meta = {
        "expiry": "2026-07-10",
        "by_type": {"CE": ["NFO:X"], "PE": ["NFO:Y"]},
        "strikes_by_key": {
            "NFO:X": {"instrument_token": 10},
            "NFO:Y": {"instrument_token": 11},
        },
    }
    quotes = {"NFO:X": {"oi": 500000}, "NFO:Y": {"oi": 650000}}
    reference_oi = {10: 480000, 11: 700000}  # call OI up, put OI down since then

    result = pcr_calc.compute(quotes, meta, reference_oi)

    assert result["call_oi_change"] == 20000
    assert result["put_oi_change"] == -50000
    assert result["pcr_reference"] == 700000 / 480000
    assert result["pcr_change"] == result["pcr"] - result["pcr_reference"]


def test_compute_reference_pcr_none_when_no_reference_call_oi():
    meta = {
        "expiry": "2026-07-10",
        "by_type": {"CE": ["NFO:X"], "PE": ["NFO:Y"]},
        "strikes_by_key": {
            "NFO:X": {"instrument_token": 10},
            "NFO:Y": {"instrument_token": 11},
        },
    }
    quotes = {"NFO:X": {"oi": 500000}, "NFO:Y": {"oi": 650000}}
    reference_oi = {}  # no historical data available at all

    result = pcr_calc.compute(quotes, meta, reference_oi)

    assert result["call_oi_change"] == 500000
    assert result["put_oi_change"] == 650000
    assert result["pcr_reference"] is None
    assert result["pcr_change"] is None


# --- classify_pcr_change_signal ---

def test_classify_pcr_change_signal_buy_when_pcr_rising():
    assert pcr_calc.classify_pcr_change_signal(0.05) == "BUY"


def test_classify_pcr_change_signal_sell_when_pcr_falling():
    assert pcr_calc.classify_pcr_change_signal(-0.05) == "SELL"


def test_classify_pcr_change_signal_neutral_within_threshold():
    assert pcr_calc.classify_pcr_change_signal(0.005) == "NEUTRAL"
    assert pcr_calc.classify_pcr_change_signal(-0.005) == "NEUTRAL"


def test_classify_pcr_change_signal_none_without_data():
    assert pcr_calc.classify_pcr_change_signal(None) is None


def test_classify_pcr_change_signal_respects_custom_threshold():
    assert pcr_calc.classify_pcr_change_signal(0.03, threshold=0.05) == "NEUTRAL"
    assert pcr_calc.classify_pcr_change_signal(0.06, threshold=0.05) == "BUY"


# --- generate_time_slots ---

def test_generate_time_slots_30_min_default_day():
    slots = pcr_calc.generate_time_slots(30)
    assert slots[0] == "09:15"
    assert slots[-1] == "15:15"  # 15:45 would exceed market_close (15:30)
    assert "10:15" in slots
    assert "10:00" not in slots  # not on a 30-min boundary from 09:15


def test_generate_time_slots_5_min_produces_many_more_rows():
    slots_5m = pcr_calc.generate_time_slots(5)
    slots_30m = pcr_calc.generate_time_slots(30)
    assert len(slots_5m) > len(slots_30m)
    assert "09:20" in slots_5m
    assert "09:20" not in slots_30m


def test_generate_time_slots_respects_custom_open_close():
    slots = pcr_calc.generate_time_slots(60, market_open="10:00", market_close="12:00")
    assert slots == ["10:00", "11:00", "12:00"]


# --- pcr_at_times ---

def _sample(time, pcr, call_oi, put_oi):
    return {"time": time, "pcr": pcr, "total_call_oi": call_oi, "total_put_oi": put_oi}


def test_pcr_at_times_uses_nearest_preceding_sample():
    samples = [
        _sample("09:31", 0.90, 100000, 90000),
        _sample("09:45", 0.95, 105000, 99000),
        _sample("10:05", 1.00, 110000, 110000),
    ]
    rows = pcr_calc.pcr_at_times(samples, ["10:00"], current_pcr=1.10, current_call_oi=120000, current_put_oi=132000)
    assert len(rows) == 1
    assert rows[0]["time"] == "10:00"
    assert rows[0]["pcr"] == 0.95  # nearest sample AT OR BEFORE 10:00 is 09:45
    assert rows[0]["call_oi"] == 105000
    assert rows[0]["put_oi"] == 99000


def test_pcr_at_times_computes_change_and_signal():
    samples = [_sample("09:45", 0.90, 100000, 90000)]
    rows = pcr_calc.pcr_at_times(samples, ["09:45"], current_pcr=1.00, current_call_oi=100000, current_put_oi=110000)
    assert rows[0]["pcr_now"] == 1.00
    assert rows[0]["pcr_change"] == pytest.approx(0.10)
    assert rows[0]["call_oi_change"] == 0
    assert rows[0]["put_oi_change"] == 20000
    assert rows[0]["signal"] == "BUY"


def test_pcr_at_times_skips_times_with_no_sample_yet():
    samples = [_sample("09:31", 0.90, 100000, 90000)]
    rows = pcr_calc.pcr_at_times(samples, ["09:15", "09:31", "15:15"], current_pcr=1.00, current_call_oi=None, current_put_oi=None)
    # "09:15" has no sample at or before it (skipped); "15:15" is later than
    # the most recent sample - it hasn't actually happened yet today, so it's
    # skipped too rather than showing 09:31's stale reading under its name.
    # Only "09:31" itself has a genuine matching sample.
    assert [r["time"] for r in rows] == ["09:31"]


def test_pcr_at_times_sorts_out_of_order_samples():
    samples = [_sample("10:05", 1.00, 0, 0), _sample("09:31", 0.90, 0, 0)]
    rows = pcr_calc.pcr_at_times(samples, ["09:45"], current_pcr=None, current_call_oi=None, current_put_oi=None)
    assert rows[0]["pcr"] == 0.90  # correctly picks 09:31, not 10:05, despite input order


def test_pcr_at_times_empty_without_any_samples():
    assert pcr_calc.pcr_at_times([], ["09:30", "10:00"], current_pcr=1.0, current_call_oi=None, current_put_oi=None) == []


# --- compute_most_active ---

def _most_active_meta():
    return {
        "by_type": {"CE": ["NFO:24700CE", "NFO:24800CE", "NFO:24900CE"], "PE": ["NFO:24600PE", "NFO:24500PE"]},
        "strikes_by_key": {
            "NFO:24700CE": {"strike": 24700, "tradingsymbol": "NIFTY24700CE"},
            "NFO:24800CE": {"strike": 24800, "tradingsymbol": "NIFTY24800CE"},
            "NFO:24900CE": {"strike": 24900, "tradingsymbol": "NIFTY24900CE"},
            "NFO:24600PE": {"strike": 24600, "tradingsymbol": "NIFTY24600PE"},
            "NFO:24500PE": {"strike": 24500, "tradingsymbol": "NIFTY24500PE"},
        },
    }


def test_compute_most_active_ranks_by_volume_descending():
    quotes = {
        "NFO:24700CE": {"volume": 5000, "oi": 100, "last_price": 80},
        "NFO:24800CE": {"volume": 9000, "oi": 200, "last_price": 60},
        "NFO:24900CE": {"volume": 1000, "oi": 50, "last_price": 40},
        "NFO:24600PE": {"volume": 7000, "oi": 300, "last_price": 70},
        "NFO:24500PE": {"volume": 2000, "oi": 150, "last_price": 50},
    }
    result = pcr_calc.compute_most_active(quotes, _most_active_meta(), top_n=2)
    assert [c["tradingsymbol"] for c in result["calls"]] == ["NIFTY24800CE", "NIFTY24700CE"]
    assert [p["tradingsymbol"] for p in result["puts"]] == ["NIFTY24600PE", "NIFTY24500PE"]
    assert result["calls"][0]["volume"] == 9000
    assert result["calls"][0]["oi"] == 200
    assert result["calls"][0]["ltp"] == 60


def test_compute_most_active_drops_zero_volume_contracts():
    quotes = {
        "NFO:24700CE": {"volume": 0, "oi": 100, "last_price": 80},
        "NFO:24800CE": {"volume": 500, "oi": 200, "last_price": 60},
        "NFO:24600PE": {"volume": 0, "oi": 300, "last_price": 70},
        "NFO:24500PE": {"volume": 0, "oi": 150, "last_price": 50},
    }
    meta = {
        "by_type": {"CE": ["NFO:24700CE", "NFO:24800CE"], "PE": ["NFO:24600PE", "NFO:24500PE"]},
        "strikes_by_key": _most_active_meta()["strikes_by_key"],
    }
    result = pcr_calc.compute_most_active(quotes, meta)
    assert len(result["calls"]) == 1
    assert result["puts"] == []


def test_compute_most_active_respects_top_n():
    quotes = {
        "NFO:24700CE": {"volume": 100, "oi": 1, "last_price": 1},
        "NFO:24800CE": {"volume": 200, "oi": 1, "last_price": 1},
        "NFO:24900CE": {"volume": 300, "oi": 1, "last_price": 1},
    }
    meta = {
        "by_type": {"CE": ["NFO:24700CE", "NFO:24800CE", "NFO:24900CE"], "PE": []},
        "strikes_by_key": _most_active_meta()["strikes_by_key"],
    }
    result = pcr_calc.compute_most_active(quotes, meta, top_n=1)
    assert len(result["calls"]) == 1
    assert result["calls"][0]["tradingsymbol"] == "NIFTY24900CE"


def _strike_meta():
    return {
        "by_type": {"CE": ["NFO:24700CE", "NFO:24800CE"], "PE": ["NFO:24600PE", "NFO:24500PE"]},
        "strikes_by_key": {
            "NFO:24700CE": {"strike": 24700},
            "NFO:24800CE": {"strike": 24800},
            "NFO:24600PE": {"strike": 24600},
            "NFO:24500PE": {"strike": 24500},
        },
    }


def test_compute_oi_by_strike_builds_call_and_put_rows_per_strike():
    quotes = {
        "NFO:24700CE": {"oi": 1000}, "NFO:24800CE": {"oi": 2000},
        "NFO:24600PE": {"oi": 3000}, "NFO:24500PE": {"oi": 4000},
    }
    rows = pcr_calc.compute_oi_by_strike(quotes, _strike_meta())
    assert rows == [
        {"strike": 24500, "call_oi": 0, "put_oi": 4000},
        {"strike": 24600, "call_oi": 0, "put_oi": 3000},
        {"strike": 24700, "call_oi": 1000, "put_oi": 0},
        {"strike": 24800, "call_oi": 2000, "put_oi": 0},
    ]


def test_compute_oi_by_strike_narrows_around_spot_when_chain_is_large():
    meta = {
        "by_type": {"CE": [f"NFO:S{i}CE" for i in range(30)], "PE": []},
        "strikes_by_key": {f"NFO:S{i}CE": {"strike": 24000 + i * 100} for i in range(30)},
    }
    quotes = {f"NFO:S{i}CE": {"oi": i} for i in range(30)}

    rows = pcr_calc.compute_oi_by_strike(quotes, meta, spot=24000, num_strikes=2)

    # num_strikes=2 -> at most 4 rows kept (2 * num_strikes), nearest to spot.
    # Strikes only run 24000-26900 here, so the 4 nearest to 24000 are its
    # own strike plus the next three above it.
    assert len(rows) == 4
    assert [r["strike"] for r in rows] == [24000, 24100, 24200, 24300]


def test_compute_oi_by_strike_returns_everything_without_spot():
    meta = {
        "by_type": {"CE": [f"NFO:S{i}CE" for i in range(30)], "PE": []},
        "strikes_by_key": {f"NFO:S{i}CE": {"strike": 24000 + i * 100} for i in range(30)},
    }
    quotes = {f"NFO:S{i}CE": {"oi": i} for i in range(30)}

    rows = pcr_calc.compute_oi_by_strike(quotes, meta, spot=None)
    assert len(rows) == 30


def _strike_meta_with_tokens():
    return {
        "by_type": {"CE": ["NFO:24700CE"], "PE": ["NFO:24600PE"]},
        "strikes_by_key": {
            "NFO:24700CE": {"strike": 24700, "instrument_token": 701},
            "NFO:24600PE": {"strike": 24600, "instrument_token": 601},
        },
    }


def test_compute_oi_by_strike_includes_oi_change_when_reference_given():
    meta = _strike_meta_with_tokens()
    quotes = {"NFO:24700CE": {"oi": 1200}, "NFO:24600PE": {"oi": 8900}}
    reference_oi = {701: 1000, 601: 9000}  # call OI up, put OI down since then

    rows = pcr_calc.compute_oi_by_strike(quotes, meta, reference_oi_by_token=reference_oi)

    by_strike = {r["strike"]: r for r in rows}
    assert by_strike[24700]["call_oi_change"] == 200
    assert by_strike[24600]["put_oi_change"] == -100


def test_compute_oi_by_strike_omits_greeks_without_spot_and_expiry():
    meta = _strike_meta_with_tokens()
    quotes = {"NFO:24700CE": {"oi": 1200, "last_price": 55.0}, "NFO:24600PE": {"oi": 8900, "last_price": 40.0}}

    rows = pcr_calc.compute_oi_by_strike(quotes, meta)
    for row in rows:
        assert "call_delta" not in row
        assert "put_delta" not in row


def test_compute_oi_by_strike_includes_greeks_when_spot_and_expiry_given():
    meta = _strike_meta_with_tokens()
    known_sigma = 0.20
    spot, T, r = 24650.0, 0.25, 0.065
    from app.services import options_pricing
    call_price = options_pricing.bs_price(spot, 24700, T, r, known_sigma, "CE")
    put_price = options_pricing.bs_price(spot, 24600, T, r, known_sigma, "PE")
    quotes = {
        "NFO:24700CE": {"oi": 1200, "last_price": call_price},
        "NFO:24600PE": {"oi": 8900, "last_price": put_price},
    }

    rows = pcr_calc.compute_oi_by_strike(quotes, meta, spot=spot, T=T, r=r)

    by_strike = {row["strike"]: row for row in rows}
    assert by_strike[24700]["call_iv"] == pytest.approx(known_sigma, abs=1e-3)
    assert by_strike[24700]["call_delta"] == pytest.approx(
        options_pricing.bs_delta(spot, 24700, T, r, known_sigma, "CE"), abs=1e-6
    )
    assert by_strike[24600]["put_iv"] == pytest.approx(known_sigma, abs=1e-3)
    assert "put_gamma" in by_strike[24600] and "put_theta" in by_strike[24600] and "put_vega" in by_strike[24600]


# --- summarize_oi_by_strike ---

def test_summarize_oi_by_strike_finds_resistance_and_support():
    strikes = [
        {"strike": 23900, "call_oi": 1000, "put_oi": 500000},
        {"strike": 24000, "call_oi": 200000, "put_oi": 300000},
        {"strike": 24100, "call_oi": 900000, "put_oi": 50000},  # heaviest call OI -> resistance
        {"strike": 24200, "call_oi": 150000, "put_oi": 20000},
    ]
    result = pcr_calc.summarize_oi_by_strike(strikes, pcr=0.95)
    assert result["resistance_strike"] == 24100
    assert result["resistance_call_oi"] == 900000
    assert result["support_strike"] == 23900  # heaviest put OI
    assert result["support_put_oi"] == 500000
    assert result["pcr"] == 0.95
    assert result["max_pain"] is not None


def test_summarize_oi_by_strike_none_when_no_strikes():
    assert pcr_calc.summarize_oi_by_strike([]) is None


def test_summarize_oi_by_strike_pcr_defaults_to_none():
    strikes = [{"strike": 24000, "call_oi": 100, "put_oi": 100}]
    result = pcr_calc.summarize_oi_by_strike(strikes)
    assert result["pcr"] is None


def test_summarize_oi_by_strike_without_spot_ignores_distance():
    # Same fixture as test_summarize_oi_by_strike_finds_resistance_and_support -
    # confirms the default (no spot/max_distance_points given) behaves EXACTLY
    # as before: plain single-highest-OI, no distance awareness at all.
    strikes = [
        {"strike": 23900, "call_oi": 1000, "put_oi": 500000},
        {"strike": 24000, "call_oi": 200000, "put_oi": 300000},
        {"strike": 24100, "call_oi": 900000, "put_oi": 50000},
        {"strike": 24200, "call_oi": 150000, "put_oi": 20000},
    ]
    result = pcr_calc.summarize_oi_by_strike(strikes, spot=24000)  # max_distance_points not given
    assert result["resistance_strike"] == 24100
    assert result["support_strike"] == 23900


def test_summarize_oi_by_strike_walks_down_ranking_when_top_strike_too_far():
    # Real 2026-07-27 case this fixes: the single highest-OI strike (23700)
    # sits 235 points from spot - too far to realistically confirm within a
    # bounded wait. With a 150-point cap, it should walk down to the next
    # strike (23850, still real OI, and within range) instead.
    strikes = [
        {"strike": 23700, "call_oi": 5000, "put_oi": 2000000},  # heaviest put OI, but too far
        {"strike": 23850, "call_oi": 8000, "put_oi": 800000},  # within range
        {"strike": 24000, "call_oi": 3000000, "put_oi": 100000},  # heaviest call OI, at spot
    ]
    result = pcr_calc.summarize_oi_by_strike(strikes, spot=23935.2, max_distance_points=150)
    assert result["support_strike"] == 23850  # walked past the too-far 23700
    assert result["resistance_strike"] == 24000  # already within range, no change needed


def test_summarize_oi_by_strike_falls_back_to_top_strike_when_none_in_range():
    # Nothing qualifies within the distance cap - falls back to the single
    # highest-OI strike overall rather than returning no level at all.
    strikes = [
        {"strike": 23000, "call_oi": 5000, "put_oi": 900000},
        {"strike": 25000, "call_oi": 900000, "put_oi": 5000},
    ]
    result = pcr_calc.summarize_oi_by_strike(strikes, spot=24000, max_distance_points=50)
    assert result["support_strike"] == 23000
    assert result["resistance_strike"] == 25000


def _wide_chain_meta():
    return {
        "by_type": {"CE": [f"NFO:S{i}CE" for i in range(30)], "PE": [f"NFO:S{i}PE" for i in range(30)]},
        "strikes_by_key": {
            **{f"NFO:S{i}CE": {"strike": 24000 + i * 100, "instrument_token": 1000 + i} for i in range(30)},
            **{f"NFO:S{i}PE": {"strike": 24000 + i * 100, "instrument_token": 2000 + i} for i in range(30)},
        },
    }


def test_nearby_strike_tokens_narrows_around_spot_both_sides():
    meta = _wide_chain_meta()
    tokens = pcr_calc.nearby_strike_tokens(meta, spot=24000, num_strikes=2)
    # 2 strikes each side kept (4 total: 24000/24100/24200/24300 - only
    # upside exists in this fixture) - both CE and PE tokens for each.
    assert len(tokens) == 8
    assert set(tokens) == {1000, 1001, 1002, 1003, 2000, 2001, 2002, 2003}


def test_nearby_strike_tokens_returns_everything_without_spot():
    meta = _wide_chain_meta()
    tokens = pcr_calc.nearby_strike_tokens(meta, spot=None)
    assert len(tokens) == 60


def test_nearby_strike_tokens_returns_everything_when_chain_already_small():
    meta = _strike_meta_with_tokens()
    tokens = pcr_calc.nearby_strike_tokens(meta, spot=24650, num_strikes=10)
    assert set(tokens) == {701, 601}


def test_nearby_strike_tokens_empty_chain():
    assert pcr_calc.nearby_strike_tokens({"strikes_by_key": {}}, spot=24000) == []
