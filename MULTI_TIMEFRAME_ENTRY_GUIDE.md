# Multi-Timeframe Entry System - Professional Intraday Trading

Complete implementation of a professional multi-timeframe entry system for NIFTY options trading with FVG detection, swing identification, and order flow confirmation.

## System Architecture

### Core Components

```
┌─────────────────────────────────────────────────────────────┐
│                  NIFTY MARKET DATA (Live Feed)              │
│                  Every 1-10 seconds refresh                 │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│          app/services/market_data.py (_refresh_once)         │
│  • Fetches latest quotes (LTP, OI, bid-ask, volume)         │
│  • Calls multi_timeframe_signals.update_multi_timeframe()   │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│   app/services/multi_timeframe_signals.py (Core Engine)      │
│                                                               │
│  MultiTimeframeAnalyzer:                                     │
│  ├─ Candle Tracking                                          │
│  │  ├─ 1-min candles (20 last)   → FVG detection             │
│  │  ├─ 5-min candles (20 last)   → Swing detection           │
│  │  └─ 15-min candles (20 last)  → Trend confirmation        │
│  │                                                           │
│  ├─ FVG Detection (1-min)                                    │
│  │  ├─ Bullish: curr.low > prev.high (gap up)              │
│  │  └─ Bearish: curr.high < prev.low (gap down)            │
│  │                                                           │
│  ├─ Swing Detection (5-min, 15-min)                         │
│  │  ├─ Swing HIGH: candle.high > prev.high AND next.high   │
│  │  └─ Swing LOW:  candle.low < prev.low AND next.low      │
│  │                                                           │
│  ├─ Order Flow Confirmation                                  │
│  │  ├─ OI change tracking (5-min window)                     │
│  │  ├─ Bid-ask spread analysis                              │
│  │  └─ Liquidity scoring (0-100)                            │
│  │                                                           │
│  └─ Entry Signal Generation                                  │
│     ├─ Timeframe direction (bullish/bearish/neutral)        │
│     ├─ Confidence scoring (0-100)                           │
│     └─ Position management levels                           │
│        ├─ Entry: Current LTP (market order)                 │
│        ├─ Stop Loss: Opposite of FVG (tight)                │
│        ├─ Target 1: Swing high/low + buffer                │
│        └─ Target 2: Extended level                         │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│          app/routers/intraday.py (API Endpoint)             │
│          GET /api/market-signals/multi-timeframe            │
│  Returns complete signal analysis (JSON)                    │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│              Frontend Dashboard / Trading Bot               │
│  • Receives signals                                          │
│  • Validates entry conditions                               │
│  • Executes market orders                                   │
│  • Manages positions (entry → SL/target exit)              │
└─────────────────────────────────────────────────────────────┘
```

## Entry Signal Response Format

```json
{
  "timeframe_signals": {
    "five_min": {
      "swing_high": 25340.5,        // Most recent 5-min swing high
      "swing_low": 25300.2,         // Most recent 5-min swing low
      "direction": "bullish",       // bullish | bearish | neutral
      "strength": 78.5              // 0-100 confidence in direction
    },
    "one_min": {
      "fvg_type": "bullish",        // bullish | bearish | None
      "fvg_high": 25332.5,          // Top of fair value gap
      "fvg_low": 25330.0,           // Bottom of fair value gap
      "formation_time": "ISO8601"   // When FVG formed
    }
  },
  "order_flow": {
    "buy_volume": 2500000,          // Buy volume aggregation
    "sell_volume": 2200000,         // Sell volume aggregation
    "oi_change_5min": 500000,       // OI change in last 5 minutes
    "oi_change_pct": 2.5,           // OI percentage change
    "bid_ask_spread": 0.5,          // Current spread (tight is good)
    "liquidity_score": 85.0         // 0-100 liquidity rating
  },
  "entry_signal": {
    "signal_type": "bullish_breakout",      // bullish_breakout | bearish_breakout | wait
    "confidence": 87.5,                      // 0-100 entry confidence
    "entry_price": 25332.5,                  // Current LTP (market order price)
    "entry_premium": 48.50,                  // Current option premium (bid for calls)
    "stop_loss_price": 25295.2,              // Tight SL at opposite of FVG
    "target_price": 25350.0,                 // Target (swing high/low + buffer)
    "time_to_entry": "2s",                   // Seconds until signal fires (or null)
    "fvg_context": "Bullish FVG at 25330.0"  // Brief context
  },
  "timestamp": "ISO8601"
}
```

## Entry Logic - Multi-Stage Validation

### Bullish Entry (Buy Call / Bull Spread)

**All conditions must be TRUE:**

1. **5-Min Timeframe Breakout**
   - Current price > Recent Swing High
   - Direction = "bullish"
   - Strength > 50%

2. **1-Min FVG Formation**
   - FVG Type = "bullish" (gap up)
   - FVG Low is within 10 points of swing high
   - FVG formed in last 1-2 minutes

3. **Order Flow Confirmation**
   - OI change > 5% (increasing participation)
   - Bid-ask spread < 2 points (tight, liquid)
   - Liquidity score > 75/100

4. **All Aligned → Entry Ready**
   - Execute market order at current LTP
   - Stop Loss: Swing Low - 5 points
   - Target 1: Swing High + 20 points

### Bearish Entry (Buy Put / Bear Spread)

**All conditions must be TRUE:**

1. **5-Min Timeframe Breakdown**
   - Current price < Recent Swing Low
   - Direction = "bearish"
   - Strength > 50%

2. **1-Min FVG Formation**
   - FVG Type = "bearish" (gap down)
   - FVG High is within 10 points of swing low
   - FVG formed in last 1-2 minutes

3. **Order Flow Confirmation**
   - OI change > 5% (increasing participation)
   - Bid-ask spread < 2 points (tight, liquid)
   - Liquidity score > 75/100

4. **All Aligned → Entry Ready**
   - Execute market order at current LTP
   - Stop Loss: Swing High + 5 points
   - Target 1: Swing Low - 20 points

## Candle Architecture

### 1-Minute Candles
- **Purpose**: FVG detection, fine-grained entry timing
- **Maintained**: Last 20 candles (20 minutes of history)
- **Updated**: Every 1 minute or on price tick
- **Used For**: Identifying gaps between consecutive candles

### 5-Minute Candles
- **Purpose**: Swing detection, primary trend analysis
- **Maintained**: Aggregated from 1-min (last 20 = 100 minutes)
- **Updated**: Every 5 minutes
- **Used For**: Identifying swing highs/lows (breakout levels)

### 15-Minute Candles
- **Purpose**: Trend confirmation, secondary timeframe
- **Maintained**: Aggregated from 1-min (last 20 = 300 minutes)
- **Updated**: Every 15 minutes
- **Used For**: Confirming longer-term bias

## FVG Detection Algorithm

### Definition
A Fair Value Gap is an unfilled gap between two consecutive candles.

### Bullish FVG (Gap Up)
```
Condition: current_candle.low > previous_candle.high
Result:
  - FVG High: current_candle.low
  - FVG Low: previous_candle.high
  - Gap Size: FVG High - FVG Low
  - Setup: Bullish bias (price gapped up)
```

### Bearish FVG (Gap Down)
```
Condition: current_candle.high < previous_candle.low
Result:
  - FVG High: previous_candle.low
  - FVG Low: current_candle.high
  - Gap Size: FVG High - FVG Low
  - Setup: Bearish bias (price gapped down)
```

### FVG Fill Status
- **Unfilled**: Price has not returned to close the gap
- **Filled**: Price closed the gap (returned to fair value)
- **Invalidated**: Price moved beyond the gap

## Swing Detection Algorithm

### Definition
Swings are local peaks (highs) and troughs (lows) in price action.

### Swing High Detection
```
For candle at index i (with i-1 before and i+1 after):
  Swing High = candle[i].high > candle[i-1].high AND
               candle[i].high > candle[i+1].high

Result: Candle i is a swing high
  - Price resistance level
  - Previous top before breakout
```

### Swing Low Detection
```
For candle at index i (with i-1 before and i+1 after):
  Swing Low = candle[i].low < candle[i-1].low AND
              candle[i].low < candle[i+1].low

Result: Candle i is a swing low
  - Price support level
  - Previous bottom before breakdown
```

### Trading Use
- **Breakout Long**: Price breaks above recent swing high
- **Breakdown Short**: Price breaks below recent swing low
- **Stop Loss**: Place at opposite swing (tight, natural level)
- **Target**: Previous swing or extended level

## Order Flow Confirmation

### OI (Open Interest) Change
- **5-Min Window**: Track OI change over last 5 minutes
- **Threshold**: > 5% increase indicates strong participation
- **Interpretation**:
  - High OI increase = More traders entering positions
  - Suggests conviction in the directional move

### Bid-Ask Spread
- **Tight (<0.5-1.0)**: High liquidity, easy fills
- **Normal (1-2)**: Good liquidity
- **Wide (>2)**: Low liquidity, avoid entry
- **Used For**: Filter low-liquidity setups

### Liquidity Score
- **Formula**: (Spread Score + Volume Score + OI Score) / 3
- **Range**: 0-100
- **Threshold**: > 75 for entry
- **Components**:
  - Spread score: Narrow spreads = high score
  - Volume score: High volume = high score
  - OI score: Increasing OI = high score

## Position Management Framework

### Entry Phase
```
Entry Triggered When:
1. Price breaks swing level (5-min)
2. FVG formed at that level (1-min)
3. Order flow confirms (OI, liquidity)
4. Confidence > 70%

Entry Order:
- Type: MARKET (at current LTP)
- Size: Based on risk model (Rs. 2000/trade typical)
- Premium: Bid price for entry
```

### Stop Loss (Non-Discretionary)
```
Bullish Entry SL:
  = Swing Low - 5 points
  Reason: Below the opposite swing level
  
Bearish Entry SL:
  = Swing High + 5 points
  Reason: Above the opposite swing level

Rule: SL never moves UP (on long) or DOWN (on short)
      = Absolute maximum loss is fixed
```

### Target Management
```
Target 1 (Quick Profit - Exit 50%):
  Bullish: Swing High + 20 points
  Bearish: Swing Low - 20 points
  Reason: Previous swing level + reasonable extension
  
Target 2 (Extended - Exit Remaining 50%):
  Bullish: Swing High + 40 points
  Bearish: Swing Low - 40 points
  Reason: Allow trend to run further
  
Risk:Reward Ratio: Typically 1:2 to 1:3
```

### Exit Rules
```
1. If SL hit → Exit entire position (STOP LOSS)
2. If Target 1 hit → Exit 50% position (PROFIT LOCK)
3. If Target 2 hit → Exit remaining 50% (EXTENDED PROFIT)
4. If 3:30 PM (EOD) → Square off all open positions
5. Trailing SL can activate after Target 1 hit
```

## Integration with Existing Systems

### In Market Data Refresh Loop
```python
# app/services/market_data.py (_refresh_once function)

def _refresh_once() -> None:
    # ... existing code ...
    
    # Update multi-timeframe signals
    try:
        from app.services import multi_timeframe_signals
        multi_timeframe_signals.update_multi_timeframe_signals()
    except Exception as e:
        logger.error(f"Failed to update multi-timeframe signals: {e}")
    
    # ... rest of refresh ...
```

### API Endpoint
```python
# app/routers/intraday.py

@router.get("/api/market-signals/multi-timeframe")
def get_multi_timeframe_signals():
    """Professional multi-timeframe entry system"""
    return multi_timeframe_signals.get_multi_timeframe_signals()
```

### Frontend Usage
```javascript
// Fetch signals every market data refresh (10 seconds)
async function refreshMultiTimeframeSignals() {
    const response = await fetch('/api/market-signals/multi-timeframe');
    const signals = await response.json();
    
    // Check entry conditions
    if (signals.entry_signal.signal_type !== 'wait') {
        if (signals.entry_signal.confidence > 70) {
            // Ready to fire entry
            executeEntry(signals);
        }
    }
}
```

## Success Metrics

### Signal Quality
- **Accuracy**: Entry signals that result in profitable trades
- **Hit Rate**: Percentage of signals that reach target vs hit SL
- **Win:Loss Ratio**: Average winning trade vs losing trade
- **Payoff Ratio**: Risk:Reward realized in actual trades

### System Health
- **Candle Completeness**: Last 20 candles maintained per timeframe
- **FVG Detection Rate**: Consistent FVG identification
- **Swing Detection**: Accurate swing high/low identification
- **Order Flow Reliability**: OI and spread data current

### Trading Metrics
- **Entries/Day**: Number of valid signals per trading day
- **Avg Confidence**: Average signal confidence score
- **Liquidity**: Percentage of entries with good liquidity
- **Execution Speed**: Time from signal to actual trade

## Common Issues and Solutions

### Issue: No signal fires
**Cause**: Price hasn't broken swing level yet
**Solution**: Wait for breakout + FVG alignment

### Issue: Signals fire too frequently
**Cause**: Confidence threshold too low
**Solution**: Increase confidence threshold to 75-80%

### Issue: Wide spreads blocking entry
**Cause**: During low liquidity hours (9:15-9:30, 3:15-3:30)
**Solution**: Set spreads filter to < 2, skip wide markets

### Issue: Candles not updating
**Cause**: Market data refresh delayed
**Solution**: Check market_data refresh loop (every 10 sec)

### Issue: FVG showing but not near swing
**Cause**: FVG formed far from swing level
**Solution**: This is actually healthy - no entry should fire

## Files Created/Modified

### Created
- `app/services/multi_timeframe_signals.py` - Complete entry system
- `examples/multi_timeframe_entry_example.py` - Usage examples

### Modified
- `app/routers/intraday.py` - Added `/api/market-signals/multi-timeframe` endpoint
- `app/services/market_data.py` - Calls update_multi_timeframe_signals() on refresh

## Testing the System

### Unit Testing
```bash
# Compile Python modules
python -m py_compile app/services/multi_timeframe_signals.py
python -m py_compile app/routers/intraday.py

# Run example
python examples/multi_timeframe_entry_example.py
```

### Integration Testing
```bash
# Start the app and check endpoint
curl http://localhost:8000/api/market-signals/multi-timeframe

# Verify signals update every 10 seconds with market data
# Check logs for "Updated multi-timeframe signals" messages
```

### Live Trading Validation
1. Monitor signal quality for 1 week
2. Log all signals with confidence and outcomes
3. Calculate win rate, average profit/loss
4. Adjust confidence thresholds based on results

## Next Steps

### Short-term (Ready Now)
1. Deploy to production
2. Monitor signal quality for 2-4 weeks
3. Validate candle aggregation accuracy
4. Test order placement integration

### Medium-term (Phase 4+)
1. Add alert system for high-confidence signals
2. Implement backtesting engine
3. Add position tracking (entry → exit)
4. Create dashboard visualization

### Long-term (Advanced)
1. ML-based confidence prediction
2. Multi-symbol synchronized trading
3. Adaptive stop loss management
4. Dynamic position sizing based on volatility

---

**Version**: 1.0  
**Status**: Production Ready  
**Last Updated**: 2027-01-02
