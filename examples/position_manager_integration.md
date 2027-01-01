# Position Manager System - Integration Guide

Complete configurable position manager for tracking active/closed positions and enforcing trading limits.

## System Overview

The position manager system consists of three core components:

### 1. Trading Configuration (`app/config/trading_config.py`)
- Centralized position limit settings
- Runtime-configurable without code changes
- Validation for sensible limit values
- Support for environment variable overrides

### 2. Position Manager Service (`app/services/position_manager.py`)
- In-memory position tracking (swing & intraday)
- Position limit enforcement before firing trades
- P&L calculation and tracking
- Auto-close logic for SL/target/timeout
- Thread-safe with RLock

### 3. Position API Router (`app/routers/position.py`)
- 9 REST API endpoints for position management
- Dynamic configuration updates
- Real-time position monitoring
- Price update and auto-close triggering

## Configuration

### Default Position Limits

```python
# In app/config/trading_config.py
DEFAULT_POSITION_LIMITS = PositionLimits(
    max_swing_positions=1,          # Max concurrent swing trades
    max_intraday_positions=1,       # Max concurrent intraday trades
    max_total_positions=2,          # Max total concurrent trades
    auto_close_on_sl=True,          # Auto-close when SL hit
    auto_close_on_target=True,      # Auto-close when target hit
    position_timeout_hours=8,       # Auto-close swing after 8 hours
    premium_min=70,                 # Minimum premium for entry
    premium_max=120,                # Maximum premium for entry
)
```

### Environment Variable Overrides

```bash
# In your environment variables or .env file
MAX_SWING_POSITIONS=1
MAX_INTRADAY_POSITIONS=1
MAX_TOTAL_POSITIONS=2
AUTO_CLOSE_ON_SL=true
AUTO_CLOSE_ON_TARGET=true
POSITION_TIMEOUT_HOURS=8
PREMIUM_MIN=70
PREMIUM_MAX=120
```

### Runtime Configuration

Update limits at runtime via the API without restarting:

```bash
curl -X PUT http://localhost:8000/api/positions/config \
  -H "Content-Type: application/json" \
  -d '{
    "max_swing_positions": 2,
    "max_intraday_positions": 1,
    "max_total_positions": 3
  }'
```

## API Endpoints

### 1. Validate Entry (`POST /api/positions/validate-entry`)

Check if a trade entry is allowed before firing.

**Request:**
```json
{
  "mode": "swing",
  "strike": 25300,
  "entry_premium": 95.5
}
```

**Response:**
```json
{
  "allowed": true,
  "reason": "",
  "active_count": 0,
  "mode_count": 0,
  "max_allowed": 1,
  "premium_valid": true,
  "premium_range": [70, 120]
}
```

**Use Case:** Before firing a multi-timeframe signal, validate that position limits allow it.

---

### 2. Open Position (`POST /api/positions/open`)

Open a new position with full entry details.

**Request:**
```json
{
  "mode": "swing",
  "strike": 25300,
  "option_type": "CE",
  "entry_premium": 95.5,
  "quantity": 1,
  "max_loss": 5000,
  "target_premium": 120,
  "stop_loss_premium": 80
}
```

**Response:**
```json
{
  "success": true,
  "position_id": "a1b2c3d4-e5f6-4g7h-8i9j-0k1l2m3n4o5p",
  "position": {
    "id": "a1b2c3d4-e5f6-4g7h-8i9j-0k1l2m3n4o5p",
    "mode": "swing",
    "strike": 25300,
    "option_type": "CE",
    "entry_premium": 95.5,
    "entry_time": "2025-01-02T10:30:00+05:30",
    "quantity": 1,
    "max_loss": 5000,
    "target_premium": 120,
    "stop_loss_premium": 80,
    "status": "active",
    "current_premium": null
  },
  "reason": ""
}
```

---

### 3. Get Active Positions (`GET /api/positions/active`)

List all active positions, optionally filtered by mode.

**Query Parameters:**
- `mode` (optional): "swing" or "intraday"

**Request:**
```bash
GET /api/positions/active?mode=swing
```

**Response:**
```json
{
  "active_positions": [
    {
      "id": "pos-123",
      "mode": "swing",
      "strike": 25300,
      "option_type": "CE",
      "entry_premium": 95.5,
      "entry_time": "2025-01-02T10:30:00+05:30",
      "quantity": 1,
      "status": "active",
      "current_premium": 102.5,
      "pnl": null
    }
  ],
  "count": 1,
  "mode_filter": "swing"
}
```

---

### 4. Get Position Status (`GET /api/positions/status`)

Get current position counts and capacity status.

**Response:**
```json
{
  "active_count": 1,
  "swing_active": 1,
  "intraday_active": 0,
  "max_swing": 1,
  "max_intraday": 1,
  "max_total": 2,
  "can_open_swing": false,
  "can_open_intraday": true,
  "swing_reason": "Max swing positions (1) reached",
  "intraday_reason": "",
  "capacity_status": "1 of 2 slots used",
  "total_closed_positions": 5,
  "total_pnl": 1250.50
}
```

**Use Cases:**
- Display capacity status in dashboard
- Check if next entry is allowed
- Show position utilization

---

### 5. Close Position (`POST /api/positions/close`)

Close an active position and calculate P&L.

**Request:**
```json
{
  "position_id": "a1b2c3d4-e5f6-4g7h-8i9j-0k1l2m3n4o5p",
  "exit_premium": 115.0,
  "reason": "Target"
}
```

**Response:**
```json
{
  "success": true,
  "position": {
    "id": "a1b2c3d4-e5f6-4g7h-8i9j-0k1l2m3n4o5p",
    "mode": "swing",
    "strike": 25300,
    "option_type": "CE",
    "entry_premium": 95.5,
    "entry_time": "2025-01-02T10:30:00+05:30",
    "exit_premium": 115.0,
    "exit_time": "2025-01-02T14:45:00+05:30",
    "quantity": 1,
    "pnl": 1950.0,
    "reason_closed": "Target",
    "status": "closed"
  },
  "pnl": 1950.0,
  "roi_pct": 20.5,
  "reason": ""
}
```

**Reasons for Closing:**
- `"Target"` - Exit target hit
- `"SL"` - Stop-loss hit
- `"Timeout"` - Position timeout exceeded
- `"Manual"` - Manual close by user
- Any custom reason string

---

### 6. Get Position History (`GET /api/positions/history`)

Get closed positions with P&L history.

**Query Parameters:**
- `limit` (optional, default 100): Maximum positions to return

**Request:**
```bash
GET /api/positions/history?limit=50
```

**Response:**
```json
{
  "closed_positions": [
    {
      "id": "pos-456",
      "mode": "swing",
      "strike": 25300,
      "option_type": "CE",
      "entry_premium": 92.0,
      "exit_premium": 115.0,
      "pnl": 2300.0,
      "reason_closed": "Target",
      "status": "closed",
      "entry_time": "2025-01-02T10:15:00+05:30",
      "exit_time": "2025-01-02T14:30:00+05:30"
    }
  ],
  "count": 1,
  "total_pnl": 2300.0,
  "limit": 50
}
```

---

### 7. Update Configuration (`PUT /api/positions/config`)

Update position limits at runtime.

**Request:**
```json
{
  "max_swing_positions": 2,
  "max_intraday_positions": 1,
  "max_total_positions": 3,
  "auto_close_on_sl": true,
  "auto_close_on_target": true,
  "position_timeout_hours": 6,
  "premium_min": 60,
  "premium_max": 130
}
```

**Response:**
```json
{
  "success": true,
  "config": {
    "max_swing_positions": 2,
    "max_intraday_positions": 1,
    "max_total_positions": 3,
    "auto_close_on_sl": true,
    "auto_close_on_target": true,
    "position_timeout_hours": 6,
    "premium_min": 60.0,
    "premium_max": 130.0
  },
  "reason": ""
}
```

**Validation Rules:**
- All limits must be >= 0
- `max_total_positions` must be >= sum of swing and intraday limits
- `position_timeout_hours` must be >= 1
- `premium_min` must be <= `premium_max`
- Returns validation error if constraints violated

---

### 8. Get Current Configuration (`GET /api/positions/config`)

Fetch current position limits.

**Response:**
```json
{
  "max_swing_positions": 1,
  "max_intraday_positions": 1,
  "max_total_positions": 2,
  "auto_close_on_sl": true,
  "auto_close_on_target": true,
  "position_timeout_hours": 8,
  "premium_min": 70.0,
  "premium_max": 120.0
}
```

---

### 9. Update Position Prices (`POST /api/positions/update-prices`)

Update current market prices for all positions (triggers auto-close logic).

**Request:**
```json
{
  "pos-123": 105.5,
  "pos-456": 98.0,
  "pos-789": 87.5
}
```

**Response:**
```json
{
  "updated_count": 3,
  "auto_closed": [
    {
      "id": "pos-789",
      "strike": 25250,
      "mode": "swing",
      "exit_premium": 87.5,
      "pnl": -750.0,
      "reason_closed": "SL"
    }
  ],
  "auto_closed_count": 1
}
```

---

### 10. Get Comprehensive Summary (`GET /api/positions/summary`)

Get full position overview with active and recent closed positions.

**Response:**
```json
{
  "status": {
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
    "total_pnl": 1250.50
  },
  "active_positions": [
    {
      "id": "pos-123",
      "mode": "swing",
      "strike": 25300,
      "option_type": "CE",
      "entry_premium": 95.5,
      "current_premium": 102.5,
      "status": "active"
    }
  ],
  "recent_closed": [
    {
      "id": "pos-456",
      "mode": "swing",
      "entry_premium": 92.0,
      "exit_premium": 115.0,
      "pnl": 2300.0,
      "reason_closed": "Target"
    }
  ]
}
```

## Integration with Entry Systems

### Integration with Multi-Timeframe Signals

When a multi-timeframe signal fires (VWAP, ORB, SMC), validate position limits before proceeding:

```python
# In your strategy's signal detection logic
from app.services.position_manager import get_position_manager
from app.services.strike_selector import select_strike

def check_signal_and_fire(signal, mode="swing"):
    pm = get_position_manager()
    
    # 1. Validate position limit
    allowed, reason = pm.can_fire_trade(mode)
    if not allowed:
        logger.info(f"Entry rejected: {reason}")
        return None
    
    # 2. Select strike (existing logic)
    strike_selection = select_strike(signal, ...)
    if not strike_selection:
        return None
    
    # 3. Add position
    success, position, error = pm.add_position(
        mode=mode,
        strike=strike_selection.strike,
        option_type=strike_selection.option_type,
        entry_premium=strike_selection.premium,
        quantity=1,
        max_loss=strike_selection.max_loss,
        target_premium=strike_selection.target,
        stop_loss_premium=strike_selection.stop_loss
    )
    
    if success:
        # Fire the actual order
        place_order(...)
        return position
    else:
        logger.warning(f"Position rejected: {error}")
        return None
```

### Auto-Close Loop

Run this loop periodically (e.g., every minute) to auto-close positions:

```python
import asyncio
from app.services.position_manager import get_position_manager
from app.services.market_data import get_live_prices

async def position_monitoring_loop():
    pm = get_position_manager()
    
    while True:
        try:
            # Get current market prices
            active_positions = pm.get_active_positions()
            position_ids = [p["id"] for p in active_positions]
            
            if position_ids:
                # Fetch live prices for these positions
                prices = get_live_prices(position_ids)
                
                # Update and check for auto-close
                auto_closed = pm.check_sl_targets(prices)
                
                if auto_closed:
                    for position in auto_closed:
                        logger.info(f"Position auto-closed: {position['id']} - {position['reason_closed']}")
                        # Cancel any related orders
                        cancel_related_orders(position['id'])
            
            await asyncio.sleep(60)  # Check every minute
        
        except Exception as e:
            logger.error(f"Position monitoring error: {e}")
            await asyncio.sleep(60)
```

## Position Data Model

```python
@dataclass
class Position:
    id: str                              # UUID
    mode: Literal["swing", "intraday"]   # Position type
    strike: int                          # Strike price (e.g., 25300)
    option_type: Literal["CE", "PE"]     # Call or Put
    entry_premium: float                 # Price paid at entry
    entry_time: datetime                 # When position opened
    quantity: int                        # Contracts (1 = 100 shares)
    max_loss: float                      # Maximum allowed loss (rupees)
    target_premium: float                # Target exit price
    stop_loss_premium: float             # Stop-loss exit price
    status: Literal["active", "closed"]  # Current state
    exit_premium: Optional[float]        # Price at exit (if closed)
    exit_time: Optional[datetime]        # When position closed
    pnl: Optional[float]                 # Profit/loss in rupees (if closed)
    reason_closed: Optional[str]         # Why it closed
    current_premium: Optional[float]     # Current market price
```

## Thread Safety

The position manager uses `RLock` for thread-safe operations:

```python
with self._lock:
    # All internal state modifications are protected
    # Safe for concurrent requests from FastAPI
    self.active_positions[position_id] = position
```

## Position Lifecycle

### Active Phase
1. Position created with entry_time, entry_premium, SL, target
2. current_premium updated as market moves
3. Status = "active"

### Closed Phase
1. Position closed when SL/target/timeout hit or user closes manually
2. exit_time and exit_premium recorded
3. P&L calculated: `(exit_premium - entry_premium) * quantity * 100`
4. reason_closed recorded
5. Status = "closed"
6. Moved to closed_positions history

## Best Practices

1. **Always validate before entry**: Call `can_fire_trade()` before opening position
2. **Update prices regularly**: Call `update_position_prices()` every minute with live data
3. **Monitor auto-close**: Check response from `check_sl_targets()` for closed positions
4. **Review history**: Use `get_position_history()` for post-trade analysis
5. **Adjust limits as needed**: Use `PUT /api/positions/config` without restarting
6. **Handle edge cases**: Validate that stop < entry < target for long positions

## Testing Example

```python
from app.services.position_manager import get_position_manager

def test_position_limits():
    pm = get_position_manager()
    
    # Test 1: Check initial capacity
    assert pm.get_position_status()["can_open_swing"] == True
    
    # Test 2: Open position
    success, pos, _ = pm.add_position(
        mode="swing",
        strike=25300,
        option_type="CE",
        entry_premium=95.5,
        quantity=1,
        max_loss=5000,
        target_premium=120,
        stop_loss_premium=80
    )
    assert success == True
    
    # Test 3: Verify capacity
    status = pm.get_position_status()
    assert status["swing_active"] == 1
    assert status["can_open_swing"] == False
    
    # Test 4: Update prices and auto-close
    auto_closed = pm.check_sl_targets({pos.id: 78})  # Hit SL
    assert len(auto_closed) == 1
    
    # Test 5: Verify history
    history = pm.get_closed_positions()
    assert len(history) == 1
    assert history[0]["reason_closed"] == "SL"
    assert history[0]["pnl"] == -1650  # (78-95.5)*1*100
```

## Files Created

- `app/config/trading_config.py` - Position limit configuration
- `app/config/__init__.py` - Package initialization
- `app/services/position_manager.py` - Position tracking and management
- `app/routers/position.py` - REST API endpoints
- Modified `app/main.py` - Registered position router

All files follow existing codebase patterns and integrate seamlessly with current trading strategies.
