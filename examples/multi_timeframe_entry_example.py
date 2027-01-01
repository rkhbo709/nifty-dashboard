"""
Example: Using the Multi-Timeframe Entry System

This example demonstrates how to use the new /api/market-signals/multi-timeframe
endpoint to generate professional intraday trading signals with FVG detection,
swing identification, and order flow confirmation.
"""

import json
import time
from datetime import datetime
from typing import Optional, Dict, Any


# Example 1: Understanding the Entry Signal Response
# ====================================================

example_response = {
    "timeframe_signals": {
        "five_min": {
            "swing_high": 25340.5,      # Most recent swing high on 5-min
            "swing_low": 25300.2,       # Most recent swing low on 5-min
            "direction": "bullish",     # Current trend: bullish/bearish/neutral
            "strength": 78.5            # 0-100 confidence in direction
        },
        "one_min": {
            "fvg_type": "bullish",      # Type of FVG: bullish/bearish/None
            "fvg_high": 25332.5,        # Top of the gap
            "fvg_low": 25330.0,         # Bottom of the gap
            "formation_time": "2027-01-02T10:35:00+05:30"
        }
    },
    "order_flow": {
        "buy_volume": 2500000,          # Aggregated buy volume
        "sell_volume": 2200000,         # Aggregated sell volume
        "oi_change_5min": 500000,       # OI increase in last 5 min
        "oi_change_pct": 2.5,           # Percentage change in OI
        "bid_ask_spread": 0.5,          # Bid-ask spread (tight is good)
        "liquidity_score": 85.0         # 0-100 liquidity rating
    },
    "entry_signal": {
        "signal_type": "bullish_breakout",      # Entry type
        "confidence": 87.5,                      # 0-100 confidence
        "entry_price": 25332.5,                  # Current LTP (market price)
        "entry_premium": 48.50,                  # Current option premium (bid)
        "stop_loss_price": 25295.2,              # Tight SL at opposite of FVG
        "target_price": 25350.0,                 # Target (swing high + buffer)
        "time_to_entry": "2s",                   # How long until signal fires
        "fvg_context": "Bullish FVG at 25330.0-25332.5"
    },
    "timestamp": "2027-01-02T10:35:15+05:30"
}


# Example 2: Trading Decision Logic
# ==================================

class EntryDecisionEngine:
    """
    Professional entry decision logic based on multi-timeframe signals.
    """

    CONFIDENCE_THRESHOLD = 70.0  # Only trade signals > 70% confidence
    MIN_LIQUIDITY_SCORE = 75.0   # Require tight spreads and good volume
    MAX_OI_CHANGE_PCT = 15.0     # Guard against extreme OI swings
    MIN_FVG_PROXIMITY = 15.0     # FVG must be close to swing level

    @staticmethod
    def should_fire_entry(signal: Dict[str, Any]) -> tuple[bool, str]:
        """
        Determine if entry signal is valid to fire.

        Returns:
            (should_fire: bool, reason: str)
        """
        entry = signal.get("entry_signal", {})
        order_flow = signal.get("order_flow", {})
        tf_signals = signal.get("timeframe_signals", {})

        # Check 1: Signal type and confidence threshold
        if entry.get("signal_type") == "wait":
            return False, "No valid directional signal yet"

        confidence = entry.get("confidence", 0)
        if confidence < EntryDecisionEngine.CONFIDENCE_THRESHOLD:
            return False, f"Confidence {confidence:.1f}% below threshold {EntryDecisionEngine.CONFIDENCE_THRESHOLD}%"

        # Check 2: Liquidity is adequate
        liquidity = order_flow.get("liquidity_score", 0)
        if liquidity < EntryDecisionEngine.MIN_LIQUIDITY_SCORE:
            return False, f"Liquidity score {liquidity:.1f} below {EntryDecisionEngine.MIN_LIQUIDITY_SCORE}"

        # Check 3: Bid-ask spread is reasonable (tight)
        spread = order_flow.get("bid_ask_spread", 999)
        if spread > 2.0:
            return False, f"Spread {spread:.2f} too wide for entry"

        # Check 4: OI change is not extreme
        oi_pct = abs(order_flow.get("oi_change_pct", 0))
        if oi_pct > EntryDecisionEngine.MAX_OI_CHANGE_PCT:
            return False, f"OI change {oi_pct:.1f}% is extreme, skip this signal"

        # Check 5: FVG context exists
        if not entry.get("fvg_context"):
            return False, "No valid FVG formation for entry"

        return True, "All conditions satisfied - ENTRY READY"

    @staticmethod
    def calculate_position_sizing(
        entry_price: float,
        stop_loss: float,
        max_risk_per_trade_inr: float = 2000
    ) -> Dict[str, Any]:
        """
        Calculate position size based on fixed risk model.

        Args:
            entry_price: Market entry price
            stop_loss: Stop loss price
            max_risk_per_trade_inr: Max INR to risk on this trade

        Returns:
            Position sizing details
        """
        points_risk = abs(entry_price - stop_loss)
        if points_risk == 0:
            return {"error": "Invalid SL - zero points risk"}

        # For NIFTY options: 1 point = ~100 rupees of premium movement
        rupees_per_point = 100

        # Calculate lots
        risk_per_lot = points_risk * rupees_per_point
        lots = max(1, int(max_risk_per_trade_inr / risk_per_lot))

        return {
            "points_risk": points_risk,
            "rupees_per_point": rupees_per_point,
            "risk_per_lot": risk_per_lot,
            "max_lots": lots,
            "actual_risk": risk_per_lot * lots
        }


# Example 3: Complete Workflow
# =============================

def trading_workflow_example():
    """
    Complete example of using multi-timeframe signals for intraday trading.
    """

    print("=" * 70)
    print("MULTI-TIMEFRAME ENTRY SYSTEM - TRADING WORKFLOW")
    print("=" * 70)

    # Step 1: Get signals from API
    print("\n1. FETCH MULTI-TIMEFRAME SIGNALS")
    print("-" * 70)
    print("Endpoint: GET /api/market-signals/multi-timeframe")
    print("Response:", json.dumps(example_response, indent=2))

    # Step 2: Analyze signals
    print("\n2. ANALYZE SIGNALS")
    print("-" * 70)

    entry = example_response["entry_signal"]
    tf_signals = example_response["timeframe_signals"]["five_min"]
    order_flow = example_response["order_flow"]

    print(f"✓ 5-min Swing High: {tf_signals['swing_high']}")
    print(f"✓ 5-min Swing Low:  {tf_signals['swing_low']}")
    print(f"✓ Direction:        {tf_signals['direction'].upper()}")
    print(f"✓ Confidence:       {tf_signals['strength']:.1f}%")
    print(f"✓ 1-min FVG:        {example_response['timeframe_signals']['one_min']['fvg_type']}")
    print(f"✓ OI Change:        {order_flow['oi_change_pct']:+.2f}%")
    print(f"✓ Liquidity Score:  {order_flow['liquidity_score']:.1f}/100")

    # Step 3: Make entry decision
    print("\n3. ENTRY DECISION")
    print("-" * 70)
    should_fire, reason = EntryDecisionEngine.should_fire_entry(example_response)
    print(f"Decision: {'FIRE ENTRY' if should_fire else 'WAIT'}")
    print(f"Reason:   {reason}")

    if not should_fire:
        print("\nEntry blocked - waiting for better conditions")
        return

    # Step 4: Calculate position sizing
    print("\n4. POSITION SIZING")
    print("-" * 70)
    sizing = EntryDecisionEngine.calculate_position_sizing(
        entry_price=entry["entry_price"],
        stop_loss=entry["stop_loss_price"],
        max_risk_per_trade_inr=2000
    )

    if "error" not in sizing:
        print(f"Entry Price:     {entry['entry_price']:.2f}")
        print(f"Stop Loss:       {entry['stop_loss_price']:.2f}")
        print(f"Points Risk:     {sizing['points_risk']:.2f}")
        print(f"Max Risk:        Rs. 2000")
        print(f"Lots to Trade:   {sizing['actual_lots'] if 'actual_lots' in sizing else sizing['max_lots']}")

    # Step 5: Generate order
    print("\n5. ORDER PLACEMENT")
    print("-" * 70)
    print(f"Order Type:      {entry['signal_type'].replace('_', ' ').upper()}")
    print(f"Entry Price:     {entry['entry_price']:.2f} (MARKET)")
    print(f"Entry Premium:   {entry['entry_premium']:.2f} (BID)")
    print(f"Stop Loss:       {entry['stop_loss_price']:.2f} (NON-DISCRETIONARY)")
    print(f"Target 1:        {entry['target_price']:.2f} (Quick Profit)")
    print(f"Target 2:        {entry['target_price'] + 20:.2f} (Extended)")
    print(f"Entry Context:   {entry['fvg_context']}")

    # Step 6: Position management
    print("\n6. POSITION MANAGEMENT")
    print("-" * 70)
    entry_price = entry["entry_price"]
    target = entry["target_price"]
    sl = entry["stop_loss_price"]

    print(f"Entry:           {entry_price:.2f}")
    print(f"Target Profit:   {(target - entry_price):.2f} points")
    print(f"Max Loss:        {(entry_price - sl):.2f} points")
    print(f"Risk:Reward:     1:{((target - entry_price) / (entry_price - sl)):.2f}")

    # Exit conditions
    print("\nExit Conditions:")
    print("• If price hits SL ({:.2f}): Exit full position (LOSS)".format(sl))
    print("• If price hits Target ({:.2f}): Exit 50% position (Quick Profit)".format(target))
    print("• If price then hits Target2 ({:.2f}): Exit remaining (Extended Profit)".format(target + 20))
    print("• If 3:30 PM (EOD): Square off all open positions")

    print("\n" + "=" * 70)


# Example 4: Signal Quality Metrics
# ==================================

def analyze_signal_quality(signal: Dict[str, Any]) -> Dict[str, Any]:
    """
    Analyze quality of a multi-timeframe signal.
    """
    entry = signal.get("entry_signal", {})
    order_flow = signal.get("order_flow", {})
    tf_signals = signal.get("timeframe_signals", {})

    quality_scores = {
        "trend_strength": tf_signals.get("five_min", {}).get("strength", 0),
        "entry_confidence": entry.get("confidence", 0),
        "liquidity": order_flow.get("liquidity_score", 0),
        "oi_participation": min(100, abs(order_flow.get("oi_change_pct", 0)) * 2),
    }

    overall_score = sum(quality_scores.values()) / len(quality_scores)

    return {
        "scores": quality_scores,
        "overall": overall_score,
        "grade": (
            "A+ (Excellent)" if overall_score >= 90 else
            "A (Good)" if overall_score >= 80 else
            "B (Fair)" if overall_score >= 70 else
            "C (Poor)" if overall_score >= 60 else
            "F (Skip)"
        )
    }


if __name__ == "__main__":
    # Run the workflow example
    trading_workflow_example()

    print("\n\nSIGNAL QUALITY ANALYSIS")
    print("=" * 70)
    quality = analyze_signal_quality(example_response)
    print(f"Trend Strength:    {quality['scores']['trend_strength']:.1f}/100")
    print(f"Entry Confidence:  {quality['scores']['entry_confidence']:.1f}/100")
    print(f"Liquidity Score:   {quality['scores']['liquidity']:.1f}/100")
    print(f"OI Participation:  {quality['scores']['oi_participation']:.1f}/100")
    print(f"\nOverall Grade: {quality['grade']}")
    print("=" * 70)
