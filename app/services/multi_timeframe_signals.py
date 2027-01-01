"""Professional multi-timeframe entry system for intraday trading.

Provides FVG (Fair Value Gap) detection, swing identification, and order flow
confirmation for multi-timeframe analysis. Uses 1-min, 5-min, and 15-min timeframes.

Core components:
1. Candle tracking - maintains rolling window of last 20 candles per timeframe
2. FVG detection - identifies unfilled gaps between candles
3. Swing detection - identifies swing highs/lows on 5-min & 15-min timeframes
4. Order flow confirmation - validates entry with volume/OI metrics
5. Entry validation - generates bullish/bearish signals with confidence scores
"""

import logging
from datetime import datetime, timedelta
from collections import deque
from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional, Tuple

from app import ist_time, kite_client
from app.config import NIFTY_INDEX_KEY

logger = logging.getLogger(__name__)


@dataclass
class Candle:
    """Represents a single OHLCV candle."""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    oi: int = 0  # Open Interest change in this candle


@dataclass
class FVG:
    """Fair Value Gap - unfilled gap between candles."""
    type: str  # "bullish" (gap up) or "bearish" (gap down)
    high: float
    low: float
    time: datetime
    filled: bool = False
    fill_price: Optional[float] = None


@dataclass
class SwingLevel:
    """Swing high or low point."""
    type: str  # "high" or "low"
    price: float
    time: datetime
    candle_index: int  # Index in the candles array


@dataclass
class TimeframeSignals:
    """Multi-timeframe analysis result."""
    swing_high: Optional[float] = None
    swing_low: Optional[float] = None
    last_swing_high_time: Optional[datetime] = None
    last_swing_low_time: Optional[datetime] = None
    direction: str = "neutral"  # "bullish", "bearish", or "neutral"
    strength: float = 0.0  # 0-100 confidence


@dataclass
class OrderFlowMetrics:
    """Order flow confirmation metrics."""
    buy_volume: int = 0
    sell_volume: int = 0
    oi_change_5min: int = 0  # OI change over last 5 minutes
    oi_change_pct: float = 0.0
    bid_ask_spread: float = 0.0
    liquidity_score: float = 0.0  # 0-100


@dataclass
class EntrySignal:
    """Entry signal for order placement."""
    signal_type: str  # "bullish_breakout", "bearish_breakout", "wait"
    confidence: float  # 0-100
    entry_price: Optional[float] = None
    entry_premium: Optional[float] = None
    stop_loss_price: Optional[float] = None
    target_price: Optional[float] = None
    time_to_entry: Optional[str] = None  # "Xs" or None
    fvg_context: Optional[str] = None  # Brief context about FVG/swing


class TimeframeCandles:
    """Manages candles for a specific timeframe."""

    def __init__(self, timeframe_minutes: int, max_candles: int = 20):
        self.timeframe_minutes = timeframe_minutes
        self.max_candles = max_candles
        self.candles: deque = deque(maxlen=max_candles)
        self.current_candle: Optional[Candle] = None
        self.last_update: Optional[datetime] = None

    def add_candle(self, candle: Candle) -> None:
        """Add a completed candle to history."""
        if self.current_candle and self.current_candle.timestamp != candle.timestamp:
            self.candles.append(self.current_candle)
        self.current_candle = candle
        self.last_update = datetime.now()

    def update_current(self, current_price: float, volume: int, oi: int) -> None:
        """Update current (incomplete) candle with live data."""
        if self.current_candle:
            self.current_candle.close = current_price
            self.current_candle.high = max(self.current_candle.high, current_price)
            self.current_candle.low = min(self.current_candle.low, current_price)
            self.current_candle.volume = volume
            self.current_candle.oi = oi
            self.last_update = datetime.now()

    def get_candles(self) -> List[Candle]:
        """Get all stored candles (excludes current incomplete candle)."""
        return list(self.candles)

    def get_last_n_candles(self, n: int) -> List[Candle]:
        """Get last N completed candles."""
        candles_list = list(self.candles)
        return candles_list[-n:] if len(candles_list) >= n else candles_list


class MultiTimeframeAnalyzer:
    """Analyzes market data across multiple timeframes."""

    def __init__(self):
        # Maintain candles for 1-min, 5-min, 15-min timeframes
        self.candles_1min = TimeframeCandles(1, max_candles=20)
        self.candles_5min = TimeframeCandles(5, max_candles=20)
        self.candles_15min = TimeframeCandles(15, max_candles=20)

        # FVG tracking
        self.fvgs_1min: deque = deque(maxlen=10)
        self.last_fvg_1min: Optional[FVG] = None

        # Swing tracking
        self.swings_5min: List[SwingLevel] = []
        self.swings_15min: List[SwingLevel] = []

        # Order flow state
        self.prev_oi_5min: int = 0
        self.oi_change_5min_history: deque = deque(maxlen=5)

        # Date tracking for reset
        self.last_date: Optional[str] = None

    def _reset_if_needed(self) -> None:
        """Reset state when date changes."""
        today_str = ist_time.now_ist().date().isoformat()
        if self.last_date != today_str:
            self.last_date = today_str
            self.candles_1min = TimeframeCandles(1, max_candles=20)
            self.candles_5min = TimeframeCandles(5, max_candles=20)
            self.candles_15min = TimeframeCandles(15, max_candles=20)
            self.fvgs_1min.clear()
            self.last_fvg_1min = None
            self.swings_5min.clear()
            self.swings_15min.clear()
            self.prev_oi_5min = 0
            self.oi_change_5min_history.clear()

    def _detect_fvg(self, prev_candle: Candle, curr_candle: Candle) -> Optional[FVG]:
        """
        Detect Fair Value Gap (FVG) between two consecutive candles.

        Bullish FVG: curr_candle.low > prev_candle.high (gap up)
        Bearish FVG: curr_candle.high < prev_candle.low (gap down)
        """
        if prev_candle.high < curr_candle.low:
            # Bullish FVG (gap up)
            return FVG(
                type="bullish",
                high=curr_candle.low,
                low=prev_candle.high,
                time=curr_candle.timestamp
            )
        elif prev_candle.low > curr_candle.high:
            # Bearish FVG (gap down)
            return FVG(
                type="bearish",
                high=prev_candle.low,
                low=curr_candle.high,
                time=curr_candle.timestamp
            )
        return None

    def _check_fvg_filled(self, fvg: FVG, current_price: float) -> bool:
        """Check if FVG has been filled by price returning to close the gap."""
        if fvg.type == "bullish":
            # Bullish FVG filled if price closes below the gap
            return current_price <= fvg.low
        else:  # bearish
            # Bearish FVG filled if price closes above the gap
            return current_price >= fvg.high

    def _detect_swings(self, candles: List[Candle]) -> List[SwingLevel]:
        """
        Detect swing highs and lows in candle series.

        Swing HIGH: candle with high > prev high AND high > next high
        Swing LOW: candle with low < prev low AND low < next low
        """
        if len(candles) < 3:
            return []

        swings = []
        for i in range(1, len(candles) - 1):
            prev_candle = candles[i - 1]
            curr_candle = candles[i]
            next_candle = candles[i + 1]

            # Swing high
            if (curr_candle.high > prev_candle.high and
                curr_candle.high > next_candle.high):
                swings.append(SwingLevel(
                    type="high",
                    price=curr_candle.high,
                    time=curr_candle.timestamp,
                    candle_index=i
                ))

            # Swing low
            if (curr_candle.low < prev_candle.low and
                curr_candle.low < next_candle.low):
                swings.append(SwingLevel(
                    type="low",
                    price=curr_candle.low,
                    time=curr_candle.timestamp,
                    candle_index=i
                ))

        return swings

    def _get_nifty_quote(self) -> Optional[dict]:
        """Get current NIFTY quote including OI."""
        try:
            from app.services import market_data
            cache = market_data.get_cache()
            equity_quotes = cache.get("equity_quotes", {})
            return equity_quotes.get(NIFTY_INDEX_KEY)
        except Exception as e:
            logger.error(f"Failed to get NIFTY quote: {e}")
            return None

    def update_signals(self, current_price: float, volume: int = 0, oi: int = 0) -> None:
        """
        Update multi-timeframe analysis with latest price and OI data.
        Call this every minute (or more frequently).
        """
        self._reset_if_needed()

        # Create new 1-min candle from current price
        now = ist_time.now_ist()
        current_timestamp = now.replace(second=0, microsecond=0)

        if not self.candles_1min.current_candle:
            self.candles_1min.add_candle(Candle(
                timestamp=current_timestamp,
                open=current_price,
                high=current_price,
                low=current_price,
                close=current_price,
                volume=volume,
                oi=oi
            ))
        else:
            # Check if we need to roll to a new candle (every minute)
            if self.candles_1min.current_candle.timestamp != current_timestamp:
                self.candles_1min.add_candle(Candle(
                    timestamp=current_timestamp,
                    open=current_price,
                    high=current_price,
                    low=current_price,
                    close=current_price,
                    volume=volume,
                    oi=oi
                ))
            else:
                # Update current 1-min candle
                self.candles_1min.update_current(current_price, volume, oi)

        # Check for FVG formation on 1-min timeframe
        candles_1min = self.candles_1min.get_candles()
        if len(candles_1min) >= 2:
            prev_candle = candles_1min[-1]
            curr_candle = self.candles_1min.current_candle
            if curr_candle:
                fvg = self._detect_fvg(prev_candle, curr_candle)
                if fvg:
                    self.last_fvg_1min = fvg
                    self.fvgs_1min.append(fvg)

        # Update 5-min and 15-min candles (aggregate from 1-min)
        # This is simplified - in production you'd want proper candle aggregation
        if len(candles_1min) >= 5:
            # Aggregate last 5 candles into 5-min
            last_5_candles = candles_1min[-5:]
            candle_5min = Candle(
                timestamp=last_5_candles[0].timestamp,
                open=last_5_candles[0].open,
                high=max(c.high for c in last_5_candles),
                low=min(c.low for c in last_5_candles),
                close=last_5_candles[-1].close,
                volume=sum(c.volume for c in last_5_candles),
                oi=last_5_candles[-1].oi
            )

            if not self.candles_5min.current_candle:
                self.candles_5min.add_candle(candle_5min)
            elif (self.candles_5min.current_candle.timestamp !=
                  candle_5min.timestamp):
                self.candles_5min.add_candle(candle_5min)
            else:
                self.candles_5min.update_current(
                    candle_5min.close,
                    candle_5min.volume,
                    candle_5min.oi
                )

            # Track OI change on 5-min
            if candle_5min.oi > 0:
                if self.prev_oi_5min > 0:
                    oi_change = candle_5min.oi - self.prev_oi_5min
                    self.oi_change_5min_history.append(oi_change)
                self.prev_oi_5min = candle_5min.oi

        if len(candles_1min) >= 15:
            # Aggregate last 15 candles into 15-min
            last_15_candles = candles_1min[-15:]
            candle_15min = Candle(
                timestamp=last_15_candles[0].timestamp,
                open=last_15_candles[0].open,
                high=max(c.high for c in last_15_candles),
                low=min(c.low for c in last_15_candles),
                close=last_15_candles[-1].close,
                volume=sum(c.volume for c in last_15_candles),
                oi=last_15_candles[-1].oi
            )

            if not self.candles_15min.current_candle:
                self.candles_15min.add_candle(candle_15min)
            elif (self.candles_15min.current_candle.timestamp !=
                  candle_15min.timestamp):
                self.candles_15min.add_candle(candle_15min)
            else:
                self.candles_15min.update_current(
                    candle_15min.close,
                    candle_15min.volume,
                    candle_15min.oi
                )

        # Detect swings on 5-min and 15-min
        candles_5min = self.candles_5min.get_candles()
        if len(candles_5min) >= 3:
            self.swings_5min = self._detect_swings(candles_5min)

        candles_15min = self.candles_15min.get_candles()
        if len(candles_15min) >= 3:
            self.swings_15min = self._detect_swings(candles_15min)

    def get_timeframe_signals(self) -> TimeframeSignals:
        """Analyze 5-min timeframe for swing levels and direction."""
        signals = TimeframeSignals()

        # Get latest swings from 5-min timeframe
        if self.swings_5min:
            swing_highs = [s for s in self.swings_5min if s.type == "high"]
            swing_lows = [s for s in self.swings_5min if s.type == "low"]

            if swing_highs:
                latest_high = swing_highs[-1]
                signals.swing_high = latest_high.price
                signals.last_swing_high_time = latest_high.time

            if swing_lows:
                latest_low = swing_lows[-1]
                signals.swing_low = latest_low.price
                signals.last_swing_low_time = latest_low.time

        # Determine direction based on swings and price position
        quote = self._get_nifty_quote()
        if quote and "last_price" in quote:
            current_price = quote["last_price"]

            if signals.swing_high and signals.swing_low:
                if current_price > signals.swing_high:
                    signals.direction = "bullish"
                    signals.strength = min(100, 60 + (current_price - signals.swing_high) / 5)
                elif current_price < signals.swing_low:
                    signals.direction = "bearish"
                    signals.strength = min(100, 60 + (signals.swing_low - current_price) / 5)
                else:
                    # Price between swings
                    mid_point = (signals.swing_high + signals.swing_low) / 2
                    distance_from_mid = abs(current_price - mid_point)
                    signals.strength = max(30, 50 - distance_from_mid / 2)

        return signals

    def get_order_flow_metrics(self) -> OrderFlowMetrics:
        """Calculate order flow confirmation metrics."""
        metrics = OrderFlowMetrics()

        quote = self._get_nifty_quote()
        if not quote:
            return metrics

        # Get bid-ask spread from quote
        bid = quote.get("bid", 0)
        ask = quote.get("ask", 0)
        ltp = quote.get("last_price", 0)

        if bid > 0 and ask > 0:
            metrics.bid_ask_spread = ask - bid

        # Calculate OI change and percentage
        if self.oi_change_5min_history:
            metrics.oi_change_5min = int(sum(self.oi_change_5min_history))
            # Estimate total OI (would come from quote in production)
            current_oi = quote.get("oi", 1000000)  # Default estimate
            if current_oi > 0:
                metrics.oi_change_pct = (metrics.oi_change_5min / current_oi) * 100

        # Estimate liquidity score based on spread and volume
        last_volume = 0
        candles = self.candles_5min.get_last_n_candles(5)
        if candles:
            last_volume = sum(c.volume for c in candles) / len(candles)

        # Score: narrow spread (good) + high volume (good) + OI increase (good)
        spread_score = max(0, 100 - metrics.bid_ask_spread * 10)  # Penalize wide spread
        volume_score = min(100, (last_volume / 100000) * 50)  # Scale to 0-100
        oi_score = min(100, abs(metrics.oi_change_pct) / 5 * 100)  # 5% = 100

        metrics.liquidity_score = (spread_score + volume_score + oi_score) / 3

        return metrics

    def get_entry_signal(self) -> EntrySignal:
        """Generate entry signal based on multi-timeframe analysis."""
        signal = EntrySignal(signal_type="wait", confidence=0)

        quote = self._get_nifty_quote()
        if not quote or "last_price" not in quote:
            return signal

        current_price = quote["last_price"]
        current_ltp = quote.get("last_price", 0)

        # Get timeframe signals and order flow
        tf_signals = self.get_timeframe_signals()
        order_flow = self.get_order_flow_metrics()

        # Check for valid entry conditions
        if not tf_signals.swing_high or not tf_signals.swing_low:
            return signal

        # BULLISH ENTRY CONDITIONS
        if tf_signals.direction == "bullish" and current_price > tf_signals.swing_high:
            # Check 1-min FVG
            fvg_valid = False
            fvg_context = "No FVG"
            if self.last_fvg_1min and self.last_fvg_1min.type == "bullish":
                # FVG should be near the swing high
                if abs(self.last_fvg_1min.low - tf_signals.swing_high) < 10:
                    fvg_valid = True
                    fvg_context = f"Bullish FVG at {self.last_fvg_1min.low:.1f}"

            # Check order flow
            oi_valid = order_flow.oi_change_pct > 5
            spread_valid = order_flow.bid_ask_spread < 2

            if fvg_valid and oi_valid and spread_valid:
                signal.signal_type = "bullish_breakout"
                signal.entry_price = current_ltp
                signal.entry_premium = quote.get("bid", current_ltp)
                signal.stop_loss_price = tf_signals.swing_low - 5
                signal.target_price = tf_signals.swing_high + 20

                # Calculate confidence
                confidence = (
                    tf_signals.strength * 0.4 +  # Timeframe strength
                    min(100, order_flow.oi_change_pct * 2) * 0.3 +  # OI increase
                    (100 - order_flow.bid_ask_spread * 5) * 0.3  # Liquidity
                )
                signal.confidence = min(100, confidence)
                signal.fvg_context = fvg_context

        # BEARISH ENTRY CONDITIONS
        elif tf_signals.direction == "bearish" and current_price < tf_signals.swing_low:
            # Check 1-min FVG
            fvg_valid = False
            fvg_context = "No FVG"
            if self.last_fvg_1min and self.last_fvg_1min.type == "bearish":
                # FVG should be near the swing low
                if abs(self.last_fvg_1min.high - tf_signals.swing_low) < 10:
                    fvg_valid = True
                    fvg_context = f"Bearish FVG at {self.last_fvg_1min.high:.1f}"

            # Check order flow
            oi_valid = order_flow.oi_change_pct > 5
            spread_valid = order_flow.bid_ask_spread < 2

            if fvg_valid and oi_valid and spread_valid:
                signal.signal_type = "bearish_breakout"
                signal.entry_price = current_ltp
                signal.entry_premium = quote.get("ask", current_ltp)
                signal.stop_loss_price = tf_signals.swing_high + 5
                signal.target_price = tf_signals.swing_low - 20

                # Calculate confidence
                confidence = (
                    tf_signals.strength * 0.4 +
                    min(100, order_flow.oi_change_pct * 2) * 0.3 +
                    (100 - order_flow.bid_ask_spread * 5) * 0.3
                )
                signal.confidence = min(100, confidence)
                signal.fvg_context = fvg_context

        return signal


# Global analyzer instance
_analyzer = MultiTimeframeAnalyzer()


def update_multi_timeframe_signals(
    current_price: Optional[float] = None,
    volume: int = 0,
    oi: int = 0
) -> None:
    """
    Update multi-timeframe analysis with latest market data.
    Call this on every market data refresh.
    """
    global _analyzer

    if current_price is None:
        # Fetch from market data cache if not provided
        try:
            from app.services import market_data
            cache = market_data.get_cache()
            quote = cache.get("equity_quotes", {}).get(NIFTY_INDEX_KEY)
            if quote:
                current_price = quote.get("last_price")
                volume = quote.get("volume", 0)
                oi = quote.get("oi", 0)
        except Exception as e:
            logger.error(f"Failed to get price from cache: {e}")
            return

    if current_price:
        try:
            _analyzer.update_signals(current_price, volume, oi)
        except Exception as e:
            logger.error(f"Failed to update multi-timeframe signals: {e}")


def get_multi_timeframe_signals() -> dict:
    """
    Get complete multi-timeframe analysis result.

    Returns:
    {
        "timeframe_signals": {
            "five_min": {
                "swing_high": float or None,
                "swing_low": float or None,
                "direction": "bullish" | "bearish" | "neutral",
                "strength": 0-100
            },
            "one_min": {
                "fvg_type": "bullish" | "bearish" | None,
                "fvg_high": float or None,
                "fvg_low": float or None,
                "formation_time": "ISO8601"
            }
        },
        "order_flow": {
            "buy_volume": int,
            "sell_volume": int,
            "oi_change_5min": int,
            "oi_change_pct": float,
            "bid_ask_spread": float,
            "liquidity_score": 0-100
        },
        "entry_signal": {
            "signal_type": "bullish_breakout" | "bearish_breakout" | "wait",
            "confidence": 0-100,
            "entry_price": float or None,
            "entry_premium": float or None,
            "stop_loss_price": float or None,
            "target_price": float or None,
            "time_to_entry": "Xs" or None,
            "fvg_context": str or None
        },
        "timestamp": "ISO8601"
    }
    """
    global _analyzer

    tf_signals = _analyzer.get_timeframe_signals()
    order_flow = _analyzer.get_order_flow_metrics()
    entry_signal = _analyzer.get_entry_signal()

    fvg = _analyzer.last_fvg_1min
    fvg_data = {
        "fvg_type": fvg.type if fvg else None,
        "fvg_high": fvg.high if fvg else None,
        "fvg_low": fvg.low if fvg else None,
        "formation_time": fvg.time.isoformat() if fvg else None
    }

    return {
        "timeframe_signals": {
            "five_min": {
                "swing_high": tf_signals.swing_high,
                "swing_low": tf_signals.swing_low,
                "direction": tf_signals.direction,
                "strength": round(tf_signals.strength, 2)
            },
            "one_min": fvg_data
        },
        "order_flow": {
            "buy_volume": order_flow.buy_volume,
            "sell_volume": order_flow.sell_volume,
            "oi_change_5min": order_flow.oi_change_5min,
            "oi_change_pct": round(order_flow.oi_change_pct, 2),
            "bid_ask_spread": round(order_flow.bid_ask_spread, 2),
            "liquidity_score": round(order_flow.liquidity_score, 2)
        },
        "entry_signal": {
            "signal_type": entry_signal.signal_type,
            "confidence": round(entry_signal.confidence, 2),
            "entry_price": entry_signal.entry_price,
            "entry_premium": entry_signal.entry_premium,
            "stop_loss_price": entry_signal.stop_loss_price,
            "target_price": entry_signal.target_price,
            "time_to_entry": entry_signal.time_to_entry,
            "fvg_context": entry_signal.fvg_context
        },
        "timestamp": ist_time.now_ist().isoformat()
    }


def get_entry_signal_with_strike_selection(
    spot_price: Optional[float] = None,
    quantity: int = 65,
) -> dict:
    """
    Get multi-timeframe entry signal integrated with smart strike selection.

    When a bullish or bearish signal is generated, automatically selects
    the best option strike to trade using strike_selector.

    Args:
        spot_price: Current NIFTY price (fetched from cache if None)
        quantity: Quantity per lot (default 65 for NIFTY weekly)

    Returns:
    {
        "timeframe_signals": {...},
        "order_flow": {...},
        "entry_signal": {
            "signal_type": "bullish_breakout" | "bearish_breakout" | "wait",
            "confidence": 0-100,
            ...
        },
        "strike_selection": {  # Added when signal_type != "wait"
            "selected_strike": 25200,
            "option_type": "CE",
            "entry_premium": 95.5,
            "greeks": {...},
            "liquidity_score": 92,
            "recommendation_strength": 85,
            "entry_plan": {...},
            "reason": "..."
        },
        "timestamp": "ISO8601"
    }
    """
    global _analyzer

    # Get base signals
    tf_signals = _analyzer.get_timeframe_signals()
    order_flow = _analyzer.get_order_flow_metrics()
    entry_signal = _analyzer.get_entry_signal()

    # If no actionable signal, return early
    if entry_signal.signal_type == "wait":
        fvg = _analyzer.last_fvg_1min
        fvg_data = {
            "fvg_type": fvg.type if fvg else None,
            "fvg_high": fvg.high if fvg else None,
            "fvg_low": fvg.low if fvg else None,
            "formation_time": fvg.time.isoformat() if fvg else None
        }

        return {
            "timeframe_signals": {
                "five_min": {
                    "swing_high": tf_signals.swing_high,
                    "swing_low": tf_signals.swing_low,
                    "direction": tf_signals.direction,
                    "strength": round(tf_signals.strength, 2)
                },
                "one_min": fvg_data
            },
            "order_flow": {
                "buy_volume": order_flow.buy_volume,
                "sell_volume": order_flow.sell_volume,
                "oi_change_5min": order_flow.oi_change_5min,
                "oi_change_pct": round(order_flow.oi_change_pct, 2),
                "bid_ask_spread": round(order_flow.bid_ask_spread, 2),
                "liquidity_score": round(order_flow.liquidity_score, 2)
            },
            "entry_signal": {
                "signal_type": "wait",
                "confidence": 0,
                "entry_price": None,
                "entry_premium": None,
                "stop_loss_price": None,
                "target_price": None,
                "time_to_entry": None,
                "fvg_context": None
            },
            "strike_selection": None,
            "timestamp": ist_time.now_ist().isoformat()
        }

    # Determine signal direction
    direction = "bullish" if entry_signal.signal_type == "bullish_breakout" else "bearish"

    # Get strike selection
    strike_selection_data = None
    try:
        from app import kite_client
        from app.services import strike_selector, instruments

        if not kite_client.is_authenticated():
            logger.warning("Kite not authenticated, skipping strike selection")
        else:
            # Get current spot price if not provided
            current_spot = spot_price
            if current_spot is None:
                try:
                    cache = get_cache() if 'get_cache' in globals() else {}
                    quote = cache.get("equity_quotes", {}).get(NIFTY_INDEX_KEY)
                    if quote:
                        current_spot = quote.get("last_price")
                except Exception as e:
                    logger.warning(f"Failed to get spot price from cache: {e}")

            if current_spot:
                # Get option chain
                kite = kite_client.get_kite()
                option_meta = instruments.nearest_expiry_nifty_options(kite)

                if option_meta.get("keys"):
                    # Get quotes
                    option_quotes = kite.quote(option_meta["keys"])

                    # Select best strike
                    current_time = ist_time.now_ist().isoformat()
                    selected = strike_selector.select_best_strike(
                        spot_price=current_spot,
                        direction=direction,
                        option_chain_data=option_meta,
                        option_quotes=option_quotes,
                        quantity=quantity,
                        current_time=current_time,
                    )

                    if selected:
                        strike_selection_data = {
                            "selected_strike": selected.selected_strike,
                            "option_type": selected.option_type,
                            "entry_premium": selected.entry_premium,
                            "greeks": selected.greeks,
                            "bid_ask_spread": selected.bid_ask_spread,
                            "liquidity_score": selected.liquidity_score,
                            "recommendation_strength": selected.recommendation_strength,
                            "alternatives": selected.alternatives,
                            "entry_plan": selected.entry_plan,
                            "reason": selected.reason,
                        }

    except Exception as e:
        logger.error(f"Failed to select strike: {e}", exc_info=True)

    # Build response
    fvg = _analyzer.last_fvg_1min
    fvg_data = {
        "fvg_type": fvg.type if fvg else None,
        "fvg_high": fvg.high if fvg else None,
        "fvg_low": fvg.low if fvg else None,
        "formation_time": fvg.time.isoformat() if fvg else None
    }

    return {
        "timeframe_signals": {
            "five_min": {
                "swing_high": tf_signals.swing_high,
                "swing_low": tf_signals.swing_low,
                "direction": tf_signals.direction,
                "strength": round(tf_signals.strength, 2)
            },
            "one_min": fvg_data
        },
        "order_flow": {
            "buy_volume": order_flow.buy_volume,
            "sell_volume": order_flow.sell_volume,
            "oi_change_5min": order_flow.oi_change_5min,
            "oi_change_pct": round(order_flow.oi_change_pct, 2),
            "bid_ask_spread": round(order_flow.bid_ask_spread, 2),
            "liquidity_score": round(order_flow.liquidity_score, 2)
        },
        "entry_signal": {
            "signal_type": entry_signal.signal_type,
            "confidence": round(entry_signal.confidence, 2),
            "entry_price": entry_signal.entry_price,
            "entry_premium": entry_signal.entry_premium,
            "stop_loss_price": entry_signal.stop_loss_price,
            "target_price": entry_signal.target_price,
            "time_to_entry": entry_signal.time_to_entry,
            "fvg_context": entry_signal.fvg_context
        },
        "strike_selection": strike_selection_data,
        "timestamp": ist_time.now_ist().isoformat()
    }
