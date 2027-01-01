"""Position Manager Usage Examples

This file demonstrates how to use the position manager system in real trading scenarios.
Run with: python examples/position_manager_usage_example.py
"""

from datetime import datetime, timedelta
from app.services.position_manager import get_position_manager, PositionManager
from app.config.trading_config import PositionLimits


def example_1_basic_workflow():
    """Example 1: Complete position lifecycle (open → update → close)"""
    print("\n" + "="*60)
    print("EXAMPLE 1: Basic Position Workflow")
    print("="*60)

    pm = get_position_manager()

    # Step 1: Check if entry is allowed
    print("\n1. Check if entry is allowed:")
    allowed, reason = pm.can_fire_trade("swing")
    print(f"   Can open swing position: {allowed}")
    if not allowed:
        print(f"   Reason: {reason}")

    # Step 2: Open a position
    print("\n2. Open new swing position:")
    success, position, error = pm.add_position(
        mode="swing",
        strike=25300,
        option_type="CE",
        entry_premium=95.5,
        quantity=1,
        max_loss=5000,
        target_premium=120,
        stop_loss_premium=80
    )

    if success:
        print(f"   Position ID: {position.id}")
        print(f"   Entry Premium: {position.entry_premium}")
        print(f"   Target: {position.target_premium}")
        print(f"   Stop Loss: {position.stop_loss_premium}")
        print(f"   Max Loss: {position.max_loss}")
    else:
        print(f"   Failed: {error}")
        return

    # Step 3: Check capacity
    print("\n3. Check current capacity:")
    status = pm.get_position_status()
    print(f"   Active positions: {status['active_count']}/{status['max_total']}")
    print(f"   Swing: {status['swing_active']}/{status['max_swing']}")
    print(f"   Intraday: {status['intraday_active']}/{status['max_intraday']}")
    print(f"   Can open swing: {status['can_open_swing']}")
    print(f"   Can open intraday: {status['can_open_intraday']}")

    # Step 4: Update premium as market moves
    print("\n4. Update market prices:")
    print("   Price moves from 95.5 -> 102.5 (up 7)")
    pm.update_position_premium(position.id, 102.5)

    active = pm.get_active_positions()[0]
    pnl = (102.5 - 95.5) * 1 * 100
    print(f"   Current P&L: {pnl}")

    # Step 5: Close position at target
    print("\n5. Close position at target (120):")
    success, closed_pos, _ = pm.close_position(
        position_id=position.id,
        exit_premium=120,
        reason="Target"
    )

    if success:
        pnl = closed_pos.pnl
        roi = (pnl / (95.5 * 1 * 100)) * 100
        print(f"   Exit Price: {closed_pos.exit_premium}")
        print(f"   P&L: Rs. {pnl}")
        print(f"   ROI: {roi:.1f}%")
        print(f"   Time Held: {closed_pos.time_held_minutes()} minutes")

    # Step 6: Check history
    print("\n6. Position History:")
    history = pm.get_closed_positions()
    for pos in history:
        print(f"   {pos['strike']}{pos['option_type']} @ {pos['entry_premium']}")
        print(f"   Exit: {pos['exit_premium']} | P&L: Rs. {pos['pnl']} ({pos.get('reason_closed')})")


def example_2_position_limits():
    """Example 2: Working with position limits"""
    print("\n" + "="*60)
    print("EXAMPLE 2: Position Limits Management")
    print("="*60)

    # Create new manager with custom limits
    custom_limits = PositionLimits(
        max_swing_positions=2,
        max_intraday_positions=1,
        max_total_positions=3,
        auto_close_on_sl=True,
        auto_close_on_target=True,
        position_timeout_hours=8,
        premium_min=70,
        premium_max=120
    )

    pm = PositionManager(limits=custom_limits)

    print("\n1. Initial limits:")
    print(f"   {pm.get_limits()}")

    # Open multiple positions
    print("\n2. Opening positions:")
    positions = []

    for i in range(3):
        mode = "swing" if i < 2 else "intraday"
        strike = 25300 + (i * 50)

        success, pos, error = pm.add_position(
            mode=mode,
            strike=strike,
            option_type="CE",
            entry_premium=95 + (i * 2),
            quantity=1,
            max_loss=5000,
            target_premium=120 + (i * 2),
            stop_loss_premium=80 + (i * 2)
        )

        if success:
            positions.append(pos)
            print(f"   Position {i+1}: {mode} {strike}CE @ {pos.entry_premium}")
        else:
            print(f"   Position {i+1}: Failed - {error}")

    # Check capacity
    print("\n3. Capacity after opening 3 positions:")
    status = pm.get_position_status()
    print(f"   Total: {status['active_count']}/{status['max_total']}")
    print(f"   Swing: {status['swing_active']}/{status['max_swing']}")
    print(f"   Intraday: {status['intraday_active']}/{status['max_intraday']}")
    print(f"   Can open swing: {status['can_open_swing']}")
    print(f"   Can open intraday: {status['can_open_intraday']}")

    # Update limits at runtime
    print("\n4. Update limits at runtime:")
    new_limits = PositionLimits(
        max_swing_positions=3,
        max_intraday_positions=2,
        max_total_positions=5
    )

    valid, error = new_limits.validate()
    if valid:
        pm.set_limits(new_limits)
        print(f"   Limits updated successfully")
        print(f"   New config: {pm.get_limits()}")
    else:
        print(f"   Validation failed: {error}")


def example_3_auto_close_sl_target():
    """Example 3: Auto-close on SL and Target"""
    print("\n" + "="*60)
    print("EXAMPLE 3: Auto-Close on SL/Target")
    print("="*60)

    pm = get_position_manager()

    # Open 3 positions
    print("\n1. Opening 3 positions:")
    positions = []

    for i in range(3):
        strike = 25300 + (i * 50)
        success, pos, _ = pm.add_position(
            mode="intraday",
            strike=strike,
            option_type="CE",
            entry_premium=100 + (i * 5),
            quantity=1,
            max_loss=5000,
            target_premium=120 + (i * 5),
            stop_loss_premium=85 + (i * 5)
        )

        if success:
            positions.append(pos)
            print(f"   {strike}CE @ {pos.entry_premium} (SL: {pos.stop_loss_premium}, Target: {pos.target_premium})")

    # Simulate market movements
    print("\n2. Simulate market movements:")
    price_updates = {
        positions[0].id: 125,  # Hits target (120)
        positions[1].id: 80,   # Hits SL (85)
        positions[2].id: 115,  # No trigger
    }
    print(f"   Position 0: price -> 125 (should hit target)")
    print(f"   Position 1: price -> 80 (should hit SL)")
    print(f"   Position 2: price -> 115 (should stay active)")

    # Auto-close
    print("\n3. Auto-close positions:")
    auto_closed = pm.check_sl_targets(price_updates)

    for pos_dict in auto_closed:
        pnl = pos_dict['pnl']
        reason = pos_dict['reason_closed']
        print(f"   {pos_dict['strike']}{pos_dict['option_type']}: {reason} | P&L: Rs. {pnl}")

    # Check remaining active positions
    print("\n4. Active positions after auto-close:")
    active = pm.get_active_positions()
    for pos in active:
        print(f"   {pos['strike']}{pos['option_type']} @ {pos['entry_premium']} (Status: {pos['status']})")


def example_4_premium_validation():
    """Example 4: Premium range validation"""
    print("\n" + "="*60)
    print("EXAMPLE 4: Premium Range Validation")
    print("="*60)

    pm = get_position_manager()
    limits = pm.get_limits()

    print(f"\nCurrent premium range: [{limits['premium_min']}, {limits['premium_max']}]")

    test_premiums = [50, 70, 95, 120, 150]

    for premium in test_premiums:
        print(f"\nTesting premium {premium}:")

        success, pos, error = pm.add_position(
            mode="swing",
            strike=25300,
            option_type="CE",
            entry_premium=premium,
            quantity=1,
            max_loss=5000,
            target_premium=premium + 20,
            stop_loss_premium=premium - 15
        )

        if success:
            print(f"   Status: ACCEPTED")
            pm.close_position(pos.id, premium + 5, "Test Close")
        else:
            print(f"   Status: REJECTED - {error}")


def example_5_position_summary():
    """Example 5: Get comprehensive position summary"""
    print("\n" + "="*60)
    print("EXAMPLE 5: Position Summary")
    print("="*60)

    pm = get_position_manager()

    # Open a few positions
    for i in range(2):
        pm.add_position(
            mode="swing" if i == 0 else "intraday",
            strike=25300 + (i * 50),
            option_type="CE",
            entry_premium=95 + (i * 5),
            quantity=1,
            max_loss=5000,
            target_premium=120 + (i * 5),
            stop_loss_premium=80 + (i * 5)
        )

    # Get summary
    summary = pm.get_summary()

    print("\nPosition Status:")
    status = summary['status']
    print(f"  Total Active: {status['active_count']}")
    print(f"  Swing: {status['swing_active']}/{status['max_swing']}")
    print(f"  Intraday: {status['intraday_active']}/{status['max_intraday']}")
    print(f"  Capacity: {status['capacity_status']}")

    print("\nActive Positions:")
    for pos in summary['active_positions']:
        print(f"  {pos['strike']}{pos['option_type']} ({pos['mode']}) @ {pos['entry_premium']}")

    print("\nRecent Closed:")
    if summary['recent_closed']:
        for pos in summary['recent_closed']:
            print(f"  {pos['strike']}{pos['option_type']} | P&L: Rs. {pos['pnl']}")
    else:
        print("  (No closed positions)")


def example_6_dynamic_config_update():
    """Example 6: Dynamic configuration updates"""
    print("\n" + "="*60)
    print("EXAMPLE 6: Dynamic Configuration Updates")
    print("="*60)

    pm = get_position_manager()

    print("\n1. Original config:")
    config = pm.get_limits()
    print(f"   Max total: {config['max_total_positions']}")
    print(f"   Auto-close SL: {config['auto_close_on_sl']}")
    print(f"   Premium range: [{config['premium_min']}, {config['premium_max']}]")

    print("\n2. Update config to be more conservative:")
    new_limits = PositionLimits(
        max_swing_positions=1,
        max_intraday_positions=1,
        max_total_positions=2,
        auto_close_on_sl=True,
        auto_close_on_target=True,
        position_timeout_hours=4,
        premium_min=80,
        premium_max=110
    )

    valid, error = new_limits.validate()
    if valid:
        pm.set_limits(new_limits)
        print("   Config updated!")

        print("\n3. New config:")
        config = pm.get_limits()
        print(f"   Max total: {config['max_total_positions']}")
        print(f"   Auto-close SL: {config['auto_close_on_sl']}")
        print(f"   Timeout: {config['position_timeout_hours']} hours")
        print(f"   Premium range: [{config['premium_min']}, {config['premium_max']}]")
    else:
        print(f"   Validation failed: {error}")


if __name__ == "__main__":
    print("\n" + "#"*60)
    print("# Position Manager Usage Examples")
    print("#"*60)

    # Run examples
    example_1_basic_workflow()
    example_2_position_limits()
    example_3_auto_close_sl_target()
    example_4_premium_validation()
    example_5_position_summary()
    example_6_dynamic_config_update()

    print("\n" + "#"*60)
    print("# Examples Complete!")
    print("#"*60)
    print("\nFor API endpoint examples, see position_manager_integration.md")
