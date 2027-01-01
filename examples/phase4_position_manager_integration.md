# Phase 4 Position Manager Integration Guide

This document shows how to use the Phase 4 entry system with Position Manager integration.

## Overview

The Phase 4 multi-timeframe entry system now enforces position limits before firing trades:

1. **Position limits** prevent opening more than the configured number of concurrent positions
2. **Premium validation** ensures entries are within the allowed premium range (70-120 by default)
3. **Auto-fire** system checks limits before placing orders
4. **Position tracking** logs all entries/exits for analysis

## API Endpoints

### 1. POST `/api/phase4/auto-fire` - Fire a Trade

Fires a trade entry if position limits allow. Rejects if mode is at capacity.

**Request:**
```json
{
  "mode": "swing",                    // or "intraday"
  "strike": 25300,
  "option_type": "CE",                // or "PE"
  "entry_premium": 95.5,
  "quantity": 65,
  "max_loss": 5000,
  "target_premium": 125.0,
  "stop_loss_premium": 75.0
}
```

**Response (Success - Fired):**
```json
{
  "status": "fired",
  "reason": "",
  "order_id": "order_1234567890",
  "position_id": "550e8400-e29b-41d4-a716-446655440000",
  "active_positions": {
    "active_count": 1,
    "swing_active": 1,
    "intraday_active": 0,
    "max_swing": 1,
    "max_intraday": 1,
    "max_total": 2,
    "can_open_swing": false,
    "can_open_intraday": true,
    "capacity_status": "1 of 2 slots used",
    "total_closed_positions": 5,
    "total_pnl": 2500.00
  },
  "entry_time": "2025-01-02T10:30:45.123456"
}
```

**Response (Rejected - Position Limit Reached):**
```json
{
  "status": "rejected",
  "reason": "Max swing positions (1) reached",
  "active_positions": {
    "active_count": 2,
    "swing_active": 1,
    "intraday_active": 1,
    "max_swing": 1,
    "max_intraday": 1,
    "max_total": 2,
    "can_open_swing": false,
    "can_open_intraday": false,
    "capacity_status": "2 of 2 slots used",
    "total_closed_positions": 5,
    "total_pnl": 2500.00
  }
}
```

**Response (Rejected - Premium Outside Range):**
```json
{
  "status": "rejected",
  "reason": "Premium 150.5 outside allowed range [70, 120]",
  "active_positions": {...}
}
```

### 2. GET `/api/phase4/entry-signal` - Get Multi-Timeframe Signal

Gets the current multi-timeframe entry signal with strike selection and position limit check.

**Query Parameters:**
- `quantity` (optional): Number of contracts to evaluate (default 65)

**Response:**
```json
{
  "timeframe_signals": {
    "five_min": {
      "swing_high": 25320.5,
      "swing_low": 25280.0,
      "direction": "bullish",
      "strength": 78.5
    },
    "one_min": {
      "fvg_type": "bullish",
      "fvg_high": 25310.0,
      "fvg_low": 25300.0,
      "formation_time": "2025-01-02T10:30:00"
    }
  },
  "order_flow": {
    "buy_volume": 1250000,
    "sell_volume": 750000,
    "oi_change_5min": 15000,
    "oi_change_pct": 2.5,
    "bid_ask_spread": 1.0,
    "liquidity_score": 92.5
  },
  "entry_signal": {
    "signal_type": "bullish_breakout",
    "confidence": 82.5,
    "entry_price": 25310.5,
    "entry_premium": 95.5,
    "stop_loss_price": 25275.0,
    "target_price": 25350.0,
    "time_to_entry": null,
    "fvg_context": "Bullish FVG at 25300.0"
  },
  "strike_selection": {
    "selected_strike": 25300,
    "option_type": "CE",
    "entry_premium": 95.5,
    "greeks": {
      "delta": 0.75,
      "gamma": 0.015,
      "theta": 0.08,
      "vega": -0.35,
      "rho": 0.12
    },
    "bid_ask_spread": 1.0,
    "liquidity_score": 92,
    "recommendation_strength": 85,
    "alternatives": [
      {
        "strike": 25200,
        "option_type": "CE",
        "premium": 145.0,
        "liquidity_score": 88
      }
    ],
    "entry_plan": {
      "entry_timing": "Immediate",
      "quantity": 65,
      "expected_pnl": 2500,
      "risk_reward_ratio": 2.5
    },
    "reason": "ATM call with strong delta, good liquidity, matches bullish signal"
  },
  "position_limit": {
    "can_fire": true,
    "reason": "",
    "active_count": 1,
    "max_allowed": 2
  },
  "timestamp": "2025-01-02T10:30:45.123456"
}
```

### 3. GET `/api/phase4/position-status` - Get Position Status

Gets current position capacity and limits configuration.

**Response:**
```json
{
  "active_count": 2,
  "swing_active": 1,
  "intraday_active": 1,
  "max_swing": 1,
  "max_intraday": 1,
  "max_total": 2,
  "can_open_swing": false,
  "can_open_intraday": false,
  "swing_reason": "Max swing positions (1) reached",
  "intraday_reason": "Max intraday positions (1) reached",
  "capacity_status": "2 of 2 slots used",
  "total_closed_positions": 5,
  "total_pnl": 2500.00,
  "limits": {
    "max_swing_positions": 1,
    "max_intraday_positions": 1,
    "max_total_positions": 2,
    "auto_close_on_sl": true,
    "auto_close_on_target": true,
    "position_timeout_hours": 8,
    "premium_min": 70,
    "premium_max": 120
  }
}
```

### 4. GET `/api/phase4/strategies-swing` - Get Swing Strategy

Gets swing strategy recommendation with position limit check.

**Response (Available):**
```json
{
  "available": true,
  "reason": "",
  "strategy": {
    "type": "multi_timeframe_swing",
    "timeframe_signals": {...},
    "order_flow": {...},
    "entry_signal": {...},
    "recommendation": {
      "direction": "bullish",
      "confidence": 82.5,
      "entry_premium": 95.5,
      "target": 25350.0,
      "stop_loss": 25275.0
    }
  },
  "position_limit": {
    "can_fire": true,
    "active": 0,
    "max": 1,
    "reason": ""
  },
  "timestamp": "2025-01-02T10:30:45.123456"
}
```

**Response (Not Available - Position Limit Reached):**
```json
{
  "available": false,
  "reason": "Max swing positions (1) reached",
  "strategy": null,
  "position_limit": {
    "can_fire": false,
    "active": 1,
    "max": 1,
    "reason": "Max swing positions (1) reached"
  },
  "timestamp": "2025-01-02T10:30:45.123456"
}
```

### 5. GET `/api/phase4/strategies-intraday` - Get Intraday Strategies

Gets intraday strategy recommendations with position limit check.

**Response:**
```json
{
  "available": true,
  "reason": "",
  "strategies": [
    {
      "id": "intraday_1234567890",
      "type": "multi_timeframe_breakout",
      "signal_type": "bullish_breakout",
      "confidence": 82.5,
      "timeframe_signals": {...},
      "order_flow": {...},
      "entry_signal": {...},
      "strike_selection": {...}
    }
  ],
  "position_limit": {
    "can_fire": true,
    "active": 0,
    "max": 1,
    "reason": ""
  },
  "timestamp": "2025-01-02T10:30:45.123456"
}
```

## Frontend Integration Example

### JavaScript - Auto-Fire Implementation

```javascript
async function autoFireTrade(tradeData) {
  try {
    const response = await fetch('/api/phase4/auto-fire', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'intraday',  // or 'swing'
        strike: tradeData.strike,
        option_type: tradeData.optionType,  // 'CE' or 'PE'
        entry_premium: tradeData.entryPremium,
        quantity: tradeData.quantity || 65,
        max_loss: tradeData.maxLoss,
        target_premium: tradeData.targetPremium,
        stop_loss_premium: tradeData.stopLossPremium
      })
    });

    const result = await response.json();

    if (result.status === 'fired') {
      // Trade successfully fired
      console.log('Position ID:', result.position_id);
      console.log('Active Positions:', result.active_positions);
      
      // Show success message
      showAlert(`Trade fired! Position ID: ${result.position_id}`, 'success');
      
      // Update UI with position status
      updatePositionUI(result.active_positions);
      
    } else if (result.status === 'rejected') {
      // Trade rejected - show reason
      console.warn('Trade rejected:', result.reason);
      showAlert(`Cannot fire trade: ${result.reason}`, 'warning');
      
      // Show current position status
      updatePositionUI(result.active_positions);
      
    } else if (result.status === 'error') {
      // Error occurred
      console.error('Error:', result.reason);
      showAlert(`Error: ${result.reason}`, 'error');
    }

  } catch (error) {
    console.error('Failed to fire trade:', error);
    showAlert('Failed to fire trade', 'error');
  }
}

async function checkPositionLimit(mode) {
  try {
    const response = await fetch(`/api/phase4/position-status`);
    const status = await response.json();

    const canFire = mode === 'swing' 
      ? status.can_open_swing 
      : status.can_open_intraday;

    const activeCount = mode === 'swing' 
      ? status.swing_active 
      : status.intraday_active;

    const maxCount = mode === 'swing' 
      ? status.max_swing 
      : status.max_intraday;

    console.log(`${mode} mode: ${activeCount}/${maxCount} slots used`);
    
    return {
      canFire: canFire,
      activeCount: activeCount,
      maxCount: maxCount,
      status: status
    };

  } catch (error) {
    console.error('Failed to check position limit:', error);
    return { canFire: false };
  }
}

async function getEntrySignal() {
  try {
    const response = await fetch('/api/phase4/entry-signal');
    const signal = await response.json();

    console.log('Entry Signal:', signal.entry_signal);
    console.log('Strike Selection:', signal.strike_selection);
    console.log('Position Limit:', signal.position_limit);

    // Check if we can fire
    if (!signal.position_limit.can_fire) {
      showAlert(
        `Cannot fire: ${signal.position_limit.reason}`,
        'warning'
      );
      return null;
    }

    // Check if signal is valid
    if (signal.entry_signal.signal_type === 'wait') {
      console.log('No valid signal yet, waiting...');
      return null;
    }

    return signal;

  } catch (error) {
    console.error('Failed to get entry signal:', error);
    return null;
  }
}

// Auto-fire on strong signal
async function autoFireOnSignal() {
  const signal = await getEntrySignal();
  
  if (!signal) {
    return;
  }

  // Fire if confidence > 70%
  if (signal.entry_signal.confidence >= 70 && signal.strike_selection) {
    const tradeData = {
      strike: signal.strike_selection.selected_strike,
      optionType: signal.strike_selection.option_type,
      entryPremium: signal.strike_selection.entry_premium,
      quantity: 65,
      maxLoss: signal.entry_plan.max_loss || 5000,
      targetPremium: signal.entry_signal.target_price,
      stopLossPremium: signal.entry_signal.stop_loss_price
    };

    console.log('Auto-firing trade:', tradeData);
    await autoFireTrade(tradeData);
  }
}
```

### HTML - UI Component Example

```html
<div id="phase4-panel">
  <!-- Position Limit Status -->
  <div id="position-status" class="status-box">
    <h3>Position Capacity</h3>
    <p>Swing: <span id="swing-count">0</span>/<span id="swing-max">1</span></p>
    <p>Intraday: <span id="intraday-count">0</span>/<span id="intraday-max">1</span></p>
    <p>Total: <span id="total-count">0</span>/<span id="total-max">2</span></p>
  </div>

  <!-- Entry Signal -->
  <div id="entry-signal" class="signal-box">
    <h3>Entry Signal</h3>
    <p>Type: <span id="signal-type">-</span></p>
    <p>Confidence: <span id="signal-confidence">0</span>%</p>
    <p>Entry Premium: <span id="entry-premium">-</span></p>
    <p>Target: <span id="target-price">-</span></p>
    <p>Stop Loss: <span id="stop-loss-price">-</span></p>
  </div>

  <!-- Strike Selection -->
  <div id="strike-selection" class="strike-box">
    <h3>Strike Selection</h3>
    <p>Strike: <span id="selected-strike">-</span></p>
    <p>Type: <span id="option-type">-</span></p>
    <p>Premium: <span id="selected-premium">-</span></p>
    <p>Liquidity Score: <span id="liquidity-score">-</span></p>
  </div>

  <!-- Action Buttons -->
  <button onclick="autoFireOnSignal()" class="btn-fire">Auto-Fire</button>
  <button onclick="refreshSignal()" class="btn-refresh">Refresh Signal</button>
</div>
```

## Success Criteria

The integration is successful when:

- Position Manager validates limits before firing trades
- Rejects trade if swing slot is full
- Rejects trade if intraday slot is full
- Rejects trade if over total position limit
- Rejects trade if premium is outside allowed range
- Adds position to tracking on successful fire
- Returns position_id for monitoring
- Prevents multiple concurrent trades in same mode (enforced by limit)
- Frontend shows rejection reason when trade is rejected
- Backend logs all rejections and acceptances

## Testing the Integration

### 1. Test Position Limit Enforcement

```bash
# Check current position status
curl -X GET http://localhost:8000/api/phase4/position-status

# Try to fire when limit is reached (should be rejected)
curl -X POST http://localhost:8000/api/phase4/auto-fire \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "swing",
    "strike": 25300,
    "option_type": "CE",
    "entry_premium": 95.5,
    "quantity": 65,
    "max_loss": 5000,
    "target_premium": 125.0,
    "stop_loss_premium": 75.0
  }'
```

### 2. Test Premium Validation

```bash
# Try with premium outside range (should be rejected)
curl -X POST http://localhost:8000/api/phase4/auto-fire \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "intraday",
    "strike": 25300,
    "option_type": "CE",
    "entry_premium": 150,  # Outside 70-120 range
    "quantity": 65,
    "max_loss": 5000,
    "target_premium": 200.0,
    "stop_loss_premium": 100.0
  }'
```

### 3. Test Entry Signal with Limit Check

```bash
# Get entry signal - includes position limit check
curl -X GET "http://localhost:8000/api/phase4/entry-signal"
```

## Configuration

Position limits can be configured via environment variables:

```bash
# Max concurrent positions per mode
MAX_SWING_POSITIONS=1
MAX_INTRADAY_POSITIONS=1
MAX_TOTAL_POSITIONS=2

# Premium range for entry
PREMIUM_MIN=70
PREMIUM_MAX=120

# Auto-close settings
AUTO_CLOSE_ON_SL=true
AUTO_CLOSE_ON_TARGET=true
POSITION_TIMEOUT_HOURS=8
```

Or at runtime via `/api/positions/config` endpoint:

```bash
curl -X PUT http://localhost:8000/api/positions/config \
  -H "Content-Type: application/json" \
  -d '{
    "max_swing_positions": 2,
    "max_intraday_positions": 2,
    "max_total_positions": 3
  }'
```

## Next Steps

1. Integrate entry signal refresh with market data updates (every minute)
2. Add auto-fire trigger when confidence > threshold (e.g., 70%)
3. Monitor active positions and auto-close on SL/target/timeout
4. Build decision log table showing all trades and reasoning
5. Add backtesting engine to validate strategy performance
