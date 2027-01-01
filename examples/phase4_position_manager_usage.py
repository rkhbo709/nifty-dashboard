"""Phase 4 Position Manager Integration - Python Usage Examples

This module shows how to use the Position Manager API from Python code
or from automated trading systems.
"""

import requests
import json
from typing import Optional, Dict, Any


class Phase4EntryClient:
    """Client for Phase 4 entry system with position manager integration."""

    def __init__(self, base_url: str = "http://localhost:8000"):
        """Initialize the client.

        Args:
            base_url: Base URL of the API server
        """
        self.base_url = base_url
        self.session = requests.Session()

    def auto_fire_trade(
        self,
        mode: str,
        strike: int,
        option_type: str,
        entry_premium: float,
        quantity: int,
        max_loss: float,
        target_premium: float,
        stop_loss_premium: float,
    ) -> Dict[str, Any]:
        """Fire a trade if position limits allow.

        Args:
            mode: "swing" or "intraday"
            strike: Strike price
            option_type: "CE" or "PE"
            entry_premium: Entry premium
            quantity: Number of contracts
            max_loss: Maximum loss in rupees
            target_premium: Target exit price
            stop_loss_premium: Stop-loss exit price

        Returns:
            Response dict with status, position_id, and position_limit info
        """
        url = f"{self.base_url}/api/phase4/auto-fire"

        payload = {
            "mode": mode,
            "strike": strike,
            "option_type": option_type,
            "entry_premium": entry_premium,
            "quantity": quantity,
            "max_loss": max_loss,
            "target_premium": target_premium,
            "stop_loss_premium": stop_loss_premium,
        }

        response = self.session.post(url, json=payload)
        response.raise_for_status()
        return response.json()

    def get_entry_signal(self, quantity: int = 65) -> Dict[str, Any]:
        """Get multi-timeframe entry signal with strike selection.

        Args:
            quantity: Number of contracts to evaluate

        Returns:
            Response dict with signals, order flow, and strike selection
        """
        url = f"{self.base_url}/api/phase4/entry-signal"
        params = {"quantity": quantity}

        response = self.session.get(url, params=params)
        response.raise_for_status()
        return response.json()

    def get_position_status(self) -> Dict[str, Any]:
        """Get current position capacity status.

        Returns:
            Response dict with active counts and limits
        """
        url = f"{self.base_url}/api/phase4/position-status"

        response = self.session.get(url)
        response.raise_for_status()
        return response.json()

    def get_swing_strategy(self) -> Dict[str, Any]:
        """Get swing strategy recommendation.

        Returns:
            Response dict with strategy availability and recommendations
        """
        url = f"{self.base_url}/api/phase4/strategies-swing"

        response = self.session.get(url)
        response.raise_for_status()
        return response.json()

    def get_intraday_strategies(self) -> Dict[str, Any]:
        """Get intraday strategy recommendations.

        Returns:
            Response dict with list of available intraday strategies
        """
        url = f"{self.base_url}/api/phase4/strategies-intraday"

        response = self.session.get(url)
        response.raise_for_status()
        return response.json()

    def check_can_fire(self, mode: str) -> bool:
        """Check if position limit allows firing in given mode.

        Args:
            mode: "swing" or "intraday"

        Returns:
            True if can fire, False if at limit
        """
        status = self.get_position_status()

        if mode == "swing":
            return status.get("can_open_swing", False)
        else:  # intraday
            return status.get("can_open_intraday", False)

    def get_active_position_count(self, mode: Optional[str] = None) -> int:
        """Get count of active positions.

        Args:
            mode: Optional "swing" or "intraday" filter. If None, returns total.

        Returns:
            Count of active positions
        """
        status = self.get_position_status()

        if mode is None:
            return status.get("active_count", 0)
        elif mode == "swing":
            return status.get("swing_active", 0)
        else:  # intraday
            return status.get("intraday_active", 0)

    def get_position_limits(self) -> Dict[str, Any]:
        """Get current position limit configuration.

        Returns:
            Configuration dict with all limits
        """
        status = self.get_position_status()
        return status.get("limits", {})


# Example 1: Check position status before firing
def example_check_status():
    """Example: Check position capacity before firing trade."""

    client = Phase4EntryClient()

    # Get current status
    status = client.get_position_status()

    print("Position Status:")
    print(f"  Active: {status['active_count']}/{status['max_total']} slots")
    print(f"  Swing: {status['swing_active']}/{status['max_swing']}")
    print(f"  Intraday: {status['intraday_active']}/{status['max_intraday']}")
    print(f"  Can open swing: {status['can_open_swing']}")
    print(f"  Can open intraday: {status['can_open_intraday']}")

    # Check specific mode
    can_fire_swing = client.check_can_fire("swing")
    can_fire_intraday = client.check_can_fire("intraday")

    print(f"\nCan fire swing: {can_fire_swing}")
    print(f"Can fire intraday: {can_fire_intraday}")


# Example 2: Get entry signal and fire if valid
def example_fire_on_signal():
    """Example: Get entry signal and auto-fire if conditions met."""

    client = Phase4EntryClient()

    # Get entry signal
    signal = client.get_entry_signal()

    entry_signal = signal.get("entry_signal", {})
    strike_selection = signal.get("strike_selection")
    position_limit = signal.get("position_limit", {})

    print(f"Entry Signal Type: {entry_signal.get('signal_type')}")
    print(f"Confidence: {entry_signal.get('confidence')}%")
    print(f"Position Limit - Can Fire: {position_limit.get('can_fire')}")

    # Fire if all conditions met
    if (
        entry_signal.get("signal_type") != "wait"
        and entry_signal.get("confidence", 0) >= 70
        and strike_selection is not None
        and position_limit.get("can_fire", False)
    ):
        print("\nFiring trade based on signal...")

        result = client.auto_fire_trade(
            mode="intraday",
            strike=strike_selection.get("selected_strike"),
            option_type=strike_selection.get("option_type"),
            entry_premium=strike_selection.get("entry_premium"),
            quantity=65,
            max_loss=5000,
            target_premium=entry_signal.get("target_price"),
            stop_loss_premium=entry_signal.get("stop_loss_price"),
        )

        if result.get("status") == "fired":
            print(f"✓ Trade fired! Position ID: {result.get('position_id')}")
            print(f"  Order ID: {result.get('order_id')}")
        elif result.get("status") == "rejected":
            print(f"✗ Trade rejected: {result.get('reason')}")
        else:
            print(f"✗ Error: {result.get('reason')}")
    else:
        print("Signal conditions not met, skipping fire")


# Example 3: Get strategy recommendations
def example_get_strategies():
    """Example: Get strategy recommendations for both modes."""

    client = Phase4EntryClient()

    # Get swing strategy
    swing_result = client.get_swing_strategy()
    print("Swing Strategy:")
    print(f"  Available: {swing_result.get('available')}")
    if not swing_result.get("available"):
        print(f"  Reason: {swing_result.get('reason')}")
    print(f"  Can Fire: {swing_result.get('position_limit', {}).get('can_fire')}")

    print()

    # Get intraday strategies
    intraday_result = client.get_intraday_strategies()
    print("Intraday Strategies:")
    print(f"  Available: {intraday_result.get('available')}")
    print(f"  Count: {len(intraday_result.get('strategies', []))}")

    for i, strategy in enumerate(intraday_result.get("strategies", []), 1):
        print(f"\n  Strategy {i}:")
        print(f"    Type: {strategy.get('type')}")
        print(f"    Signal: {strategy.get('signal_type')}")
        print(f"    Confidence: {strategy.get('confidence')}%")


# Example 4: Continuous monitoring with auto-fire
def example_continuous_monitoring():
    """Example: Monitor entry signals and auto-fire when conditions met."""

    client = Phase4EntryClient()

    import time

    print("Starting continuous monitoring (Ctrl+C to stop)...")

    try:
        while True:
            # Get current status
            status = client.get_position_status()
            active = status.get("active_count", 0)
            total = status.get("max_total", 2)

            print(f"\n[{time.strftime('%H:%M:%S')}] Positions: {active}/{total}")

            # Skip if at capacity
            if active >= total:
                print("  At position capacity, waiting...")
                time.sleep(60)
                continue

            # Get entry signal
            signal = client.get_entry_signal()
            entry_signal = signal.get("entry_signal", {})
            strike_selection = signal.get("strike_selection")
            position_limit = signal.get("position_limit", {})

            signal_type = entry_signal.get("signal_type")
            confidence = entry_signal.get("confidence", 0)

            print(f"  Signal: {signal_type} ({confidence}%)")

            # Fire if conditions met
            if (
                signal_type != "wait"
                and confidence >= 70
                and strike_selection
                and position_limit.get("can_fire", False)
            ):
                print(f"  -> AUTO-FIRING {signal_type.upper()}")

                result = client.auto_fire_trade(
                    mode="intraday",
                    strike=strike_selection.get("selected_strike"),
                    option_type=strike_selection.get("option_type"),
                    entry_premium=strike_selection.get("entry_premium"),
                    quantity=65,
                    max_loss=5000,
                    target_premium=entry_signal.get("target_price"),
                    stop_loss_premium=entry_signal.get("stop_loss_price"),
                )

                if result.get("status") == "fired":
                    print(
                        f"  ✓ Fired! Position: {result.get('position_id')[:8]}..."
                    )
                else:
                    print(f"  ✗ Rejected: {result.get('reason')}")

            # Wait before next check
            time.sleep(60)

    except KeyboardInterrupt:
        print("\nMonitoring stopped")


# Example 5: Check limits before strategy execution
def example_check_limits_before_strategy():
    """Example: Check position limits before executing strategy."""

    client = Phase4EntryClient()

    limits = client.get_position_limits()

    print("Current Position Limits:")
    print(f"  Max swing positions: {limits.get('max_swing_positions')}")
    print(f"  Max intraday positions: {limits.get('max_intraday_positions')}")
    print(f"  Max total positions: {limits.get('max_total_positions')}")
    print(f"  Premium range: {limits.get('premium_min')} - {limits.get('premium_max')}")
    print(f"  Auto-close on SL: {limits.get('auto_close_on_sl')}")
    print(f"  Auto-close on target: {limits.get('auto_close_on_target')}")
    print(f"  Position timeout: {limits.get('position_timeout_hours')} hours")

    # Example strategy execution
    print("\nExample: Trying to execute swing strategy...")

    swing_result = client.get_swing_strategy()

    if swing_result.get("available"):
        print("✓ Swing strategy available")

        # Check specific conditions
        can_fire = swing_result.get("position_limit", {}).get("can_fire", False)
        active = swing_result.get("position_limit", {}).get("active", 0)
        max_allowed = swing_result.get("position_limit", {}).get("max", 1)

        print(f"  Position limit: {active}/{max_allowed} slots")

        if can_fire:
            print("  ✓ Can fire new swing position")
        else:
            print(f"  ✗ Cannot fire: {swing_result.get('reason')}")

    else:
        print(f"✗ Swing strategy unavailable: {swing_result.get('reason')}")


if __name__ == "__main__":
    import sys

    print("Phase 4 Position Manager Integration Examples\n")
    print("Available examples:")
    print("  1. Check position status")
    print("  2. Fire trade on signal")
    print("  3. Get strategy recommendations")
    print("  4. Continuous monitoring (experimental)")
    print("  5. Check limits before strategy\n")

    example_num = input("Run example (1-5): ").strip()

    try:
        if example_num == "1":
            example_check_status()
        elif example_num == "2":
            example_fire_on_signal()
        elif example_num == "3":
            example_get_strategies()
        elif example_num == "4":
            example_continuous_monitoring()
        elif example_num == "5":
            example_check_limits_before_strategy()
        else:
            print("Invalid example number")
    except Exception as e:
        print(f"Error: {e}")
        import traceback

        traceback.print_exc()
