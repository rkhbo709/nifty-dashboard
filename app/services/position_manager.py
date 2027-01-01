"""Position manager: tracks active/closed positions and enforces position limits.

Maintains:
- Active positions (swing/intraday) with real-time P&L tracking
- Closed positions history with entry/exit details and P&L
- Position limit enforcement before firing trades
- Auto-close logic for SL/target/timeout
- Thread-safe position state management

Positions are persisted to Firestore for durability across app restarts, with
fallback to in-memory storage if Firestore is unavailable.
"""
import logging
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Literal
from threading import RLock
import uuid

from app.config.trading_config import PositionLimits, DEFAULT_POSITION_LIMITS
from app import ist_time

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """Represents a single options position (swing or intraday).

    Attributes:
        id: Unique position identifier
        mode: "swing" or "intraday"
        strike: Strike price (e.g., 25300)
        option_type: "CE" or "PE"
        entry_premium: Premium paid at entry
        entry_time: When position was opened
        quantity: Number of contracts
        max_loss: Maximum allowed loss in rupees
        target_premium: Target exit price
        stop_loss_premium: Stop-loss exit price
        status: "active", "closed", "rejected"
        exit_premium: Exit price (only if status="closed")
        exit_time: When position was closed (only if status="closed")
        pnl: Profit/loss in rupees (only if status="closed")
        reason_closed: Why position was closed (SL, Target, Timeout, Manual, Rejected)
        current_premium: Current market premium (for P&L tracking)
    """

    id: str
    mode: Literal["swing", "intraday"]
    strike: int
    option_type: Literal["CE", "PE"]
    entry_premium: float
    entry_time: datetime
    quantity: int
    max_loss: float
    target_premium: float
    stop_loss_premium: float
    status: Literal["active", "closed", "rejected"] = "active"
    exit_premium: Optional[float] = None
    exit_time: Optional[datetime] = None
    pnl: Optional[float] = None
    reason_closed: Optional[str] = None
    current_premium: Optional[float] = None

    def to_dict(self) -> Dict:
        """Convert to dictionary for JSON response."""
        d = asdict(self)
        # Convert datetime to ISO format
        if self.entry_time:
            d["entry_time"] = self.entry_time.isoformat()
        if self.exit_time:
            d["exit_time"] = self.exit_time.isoformat()
        return d

    def calculate_pnl(self, exit_premium: float) -> float:
        """Calculate P&L for a given exit premium.

        Returns:
            Profit/loss in rupees (negative = loss)
        """
        return (exit_premium - self.entry_premium) * self.quantity * 100

    def is_expired(self, timeout_hours: int) -> bool:
        """Check if position has exceeded timeout."""
        if self.status != "active" or self.mode != "swing":
            return False
        elapsed = datetime.now(ist_time.IST) - self.entry_time
        return elapsed > timedelta(hours=timeout_hours)

    def get_current_pnl(self) -> Optional[float]:
        """Get current unrealized P&L based on current_premium."""
        if self.status != "active" or not self.current_premium:
            return None
        return self.calculate_pnl(self.current_premium)

    def get_risk_reward_ratio(self) -> Optional[float]:
        """Calculate entry's risk/reward ratio."""
        if self.status != "active":
            return None
        risk = self.entry_premium - self.stop_loss_premium
        reward = self.target_premium - self.entry_premium
        if risk <= 0:
            return None
        return reward / risk

    def time_held_minutes(self) -> int:
        """Time position has been held, in minutes."""
        end_time = self.exit_time if self.status == "closed" else datetime.now(ist_time.IST)
        elapsed = end_time - self.entry_time
        return int(elapsed.total_seconds() / 60)


class PositionManager:
    """Manages all positions: active and closed tracking, limit enforcement.

    Thread-safe via lock. Enforces:
    - Position count limits per mode (swing/intraday) and total
    - Premium range validation (70-120 by default)
    - Auto-close on SL/target/timeout
    - P&L tracking and position history

    Positions are persisted to Firestore (if available) for durability across
    app restarts. Falls back to in-memory storage if Firestore is unavailable.
    """

    def __init__(self, limits: Optional[PositionLimits] = None):
        """Initialize position manager.

        Args:
            limits: Position limit configuration. Uses default if not provided.
        """
        self._limits = limits or DEFAULT_POSITION_LIMITS
        self.active_positions: Dict[str, Position] = {}
        self.closed_positions: List[Position] = []
        self._lock = RLock()

        # Initialize Firestore store
        self.firestore_store = None
        try:
            from app.services.firestore_positions import FirestorePositionStore

            self.firestore_store = FirestorePositionStore()
            self._load_positions_from_firestore()
            logger.info("Firestore integration initialized for position storage")
        except Exception as e:
            logger.warning(f"Firestore not available: {e}. Using in-memory storage only.")

    def _load_positions_from_firestore(self) -> None:
        """Load active positions from Firestore on startup.

        Restores position state after app restart. Only called during __init__.
        """
        if not self.firestore_store:
            return

        try:
            positions = self.firestore_store.load_active_positions()
            for pos in positions:
                self.active_positions[pos.id] = pos
            logger.info(f"Loaded {len(positions)} positions from Firestore on startup")
        except Exception as e:
            logger.error(f"Error loading positions from Firestore: {e}")

    def set_limits(self, limits: PositionLimits) -> None:
        """Update position limits at runtime.

        Args:
            limits: New position limits configuration.
        """
        with self._lock:
            self._limits = limits
            logger.info(f"Position limits updated: {limits}")

    def get_limits(self) -> Dict:
        """Get current position limits."""
        with self._lock:
            return self._limits.to_dict()

    def can_fire_trade(self, mode: Literal["swing", "intraday"]) -> tuple[bool, str]:
        """Check if position limit allows firing a new trade.

        Args:
            mode: "swing" or "intraday"

        Returns:
            (allowed, reason) - reason is empty string if allowed
        """
        with self._lock:
            swing_count = len([p for p in self.active_positions.values() if p.mode == "swing"])
            intraday_count = len([p for p in self.active_positions.values() if p.mode == "intraday"])
            total_count = swing_count + intraday_count

            # Check mode-specific limit
            if mode == "swing" and swing_count >= self._limits.max_swing_positions:
                return False, f"Max swing positions ({self._limits.max_swing_positions}) reached"

            if mode == "intraday" and intraday_count >= self._limits.max_intraday_positions:
                return False, f"Max intraday positions ({self._limits.max_intraday_positions}) reached"

            # Check total limit
            if total_count >= self._limits.max_total_positions:
                return False, f"Max total positions ({self._limits.max_total_positions}) reached"

            return True, ""

    def add_position(
        self,
        mode: Literal["swing", "intraday"],
        strike: int,
        option_type: Literal["CE", "PE"],
        entry_premium: float,
        quantity: int,
        max_loss: float,
        target_premium: float,
        stop_loss_premium: float,
    ) -> tuple[bool, Optional[Position], str]:
        """Add new position if limits allow.

        Args:
            mode: "swing" or "intraday"
            strike: Strike price
            option_type: "CE" or "PE"
            entry_premium: Premium paid at entry
            quantity: Number of contracts (1 contract = 100 shares)
            max_loss: Maximum allowed loss in rupees
            target_premium: Target exit price
            stop_loss_premium: Stop-loss exit price

        Returns:
            (success, position, error_message)
        """
        with self._lock:
            # Check limits
            allowed, reason = self.can_fire_trade(mode)
            if not allowed:
                return False, None, reason

            # Validate premium range
            if not (self._limits.premium_min <= entry_premium <= self._limits.premium_max):
                return (
                    False,
                    None,
                    f"Premium {entry_premium} outside range [{self._limits.premium_min}, {self._limits.premium_max}]",
                )

            # Validate stop/target logic
            if mode == "swing" and stop_loss_premium >= entry_premium:
                return False, None, "Stop-loss must be below entry premium"
            if mode == "swing" and target_premium <= entry_premium:
                return False, None, "Target must be above entry premium"

            # Create position
            position = Position(
                id=str(uuid.uuid4()),
                mode=mode,
                strike=strike,
                option_type=option_type,
                entry_premium=entry_premium,
                entry_time=datetime.now(ist_time.IST),
                quantity=quantity,
                max_loss=max_loss,
                target_premium=target_premium,
                stop_loss_premium=stop_loss_premium,
                status="active",
            )

            self.active_positions[position.id] = position

            # Persist to Firestore
            if self.firestore_store:
                try:
                    self.firestore_store.save_position(position)
                except Exception as e:
                    logger.error(f"Failed to persist position to Firestore: {e}")

            logger.info(f"Position added: {position.id} - {mode} {strike}{option_type} @ {entry_premium}")
            return True, position, ""

    def close_position(
        self, position_id: str, exit_premium: float, reason: str = "Manual"
    ) -> tuple[bool, Optional[Position], str]:
        """Close an active position.

        Args:
            position_id: Position ID to close
            exit_premium: Exit price
            reason: Why position is closing (SL, Target, Timeout, Manual, etc)

        Returns:
            (success, closed_position, error_message)
        """
        with self._lock:
            if position_id not in self.active_positions:
                return False, None, f"Position {position_id} not found"

            position = self.active_positions[position_id]

            # Calculate P&L
            pnl = position.calculate_pnl(exit_premium)

            # Update position
            position.exit_premium = exit_premium
            position.exit_time = datetime.now(ist_time.IST)
            position.pnl = pnl
            position.reason_closed = reason
            position.status = "closed"

            # Move to closed history
            del self.active_positions[position_id]
            self.closed_positions.append(position)

            # Persist to Firestore
            if self.firestore_store:
                try:
                    self.firestore_store.close_position(position_id, exit_premium, pnl, reason)
                except Exception as e:
                    logger.error(f"Failed to persist position close to Firestore: {e}")

            roi_pct = (pnl / (position.entry_premium * position.quantity * 100)) * 100 if position.entry_premium > 0 else 0

            logger.info(
                f"Position closed: {position_id} - P&L ₹{pnl:.2f} ({roi_pct:.1f}%) "
                f"@ {exit_premium} ({reason})"
            )
            return True, position, ""

    def update_position_premium(self, position_id: str, current_premium: float) -> bool:
        """Update current market premium for P&L tracking.

        Args:
            position_id: Position ID
            current_premium: Current market premium

        Returns:
            True if updated, False if position not found
        """
        with self._lock:
            if position_id in self.active_positions:
                self.active_positions[position_id].current_premium = current_premium

                # Persist to Firestore
                if self.firestore_store:
                    try:
                        self.firestore_store.update_position_premium(position_id, current_premium)
                    except Exception as e:
                        logger.error(f"Failed to update position premium in Firestore: {e}")

                return True
            return False

    def get_active_positions(self, mode: Optional[str] = None) -> List[Dict]:
        """Get active positions (optionally filtered by mode).

        Args:
            mode: Optional "swing" or "intraday" filter

        Returns:
            List of active position dictionaries
        """
        with self._lock:
            positions = list(self.active_positions.values())
            if mode:
                positions = [p for p in positions if p.mode == mode]
            return [p.to_dict() for p in positions]

    def get_closed_positions(self, limit: int = 100) -> List[Dict]:
        """Get closed positions history.

        Args:
            limit: Maximum number of closed positions to return

        Returns:
            List of closed position dictionaries (most recent first)
        """
        with self._lock:
            return [p.to_dict() for p in reversed(self.closed_positions[-limit:])]

    def get_position_status(self) -> Dict:
        """Get current position counts and capacity status.

        Returns:
            Dictionary with position counts and capacity information
        """
        with self._lock:
            swing_count = len([p for p in self.active_positions.values() if p.mode == "swing"])
            intraday_count = len([p for p in self.active_positions.values() if p.mode == "intraday"])
            total_count = swing_count + intraday_count

            can_open_swing, swing_reason = self.can_fire_trade("swing")
            can_open_intraday, intraday_reason = self.can_fire_trade("intraday")

            # Calculate total P&L
            total_pnl = sum(p.pnl for p in self.closed_positions if p.pnl)

            return {
                "active_count": total_count,
                "swing_active": swing_count,
                "intraday_active": intraday_count,
                "max_swing": self._limits.max_swing_positions,
                "max_intraday": self._limits.max_intraday_positions,
                "max_total": self._limits.max_total_positions,
                "can_open_swing": can_open_swing,
                "can_open_intraday": can_open_intraday,
                "swing_reason": swing_reason,
                "intraday_reason": intraday_reason,
                "capacity_status": f"{total_count} of {self._limits.max_total_positions} slots used",
                "total_closed_positions": len(self.closed_positions),
                "total_pnl": total_pnl,
            }

    def check_sl_targets(self, price_updates: Dict[str, float]) -> List[Dict]:
        """Auto-close positions that hit SL or target.

        Args:
            price_updates: Dict of {position_id: current_premium}

        Returns:
            List of closed positions
        """
        with self._lock:
            closed = []

            for position_id, current_premium in price_updates.items():
                if position_id not in self.active_positions:
                    continue

                position = self.active_positions[position_id]

                # Check SL hit
                if (
                    self._limits.auto_close_on_sl
                    and current_premium <= position.stop_loss_premium
                ):
                    success, closed_pos, _ = self.close_position(position_id, current_premium, "SL")
                    if success:
                        closed.append(closed_pos.to_dict())
                    continue

                # Check target hit
                if (
                    self._limits.auto_close_on_target
                    and current_premium >= position.target_premium
                ):
                    success, closed_pos, _ = self.close_position(position_id, current_premium, "Target")
                    if success:
                        closed.append(closed_pos.to_dict())
                    continue

                # Check timeout (swing only)
                if position.is_expired(self._limits.position_timeout_hours):
                    success, closed_pos, _ = self.close_position(position_id, current_premium, "Timeout")
                    if success:
                        closed.append(closed_pos.to_dict())

            return closed

    def get_summary(self) -> Dict:
        """Get comprehensive position summary.

        Returns:
            Dictionary with status, active positions, and recent closed positions
        """
        with self._lock:
            status = self.get_position_status()
            active = self.get_active_positions()
            closed = self.get_closed_positions(limit=10)

            return {
                "status": status,
                "active_positions": active,
                "recent_closed": closed,
            }

    def get_daily_stats(self, date: Optional[str] = None) -> Dict:
        """Get trading stats for a specific day from Firestore.

        Args:
            date: Date string in YYYY-MM-DD format. Uses today if not provided.

        Returns:
            Dictionary with trading statistics
        """
        if not self.firestore_store:
            return {"total_trades": 0, "total_pnl": 0, "win_rate": 0}

        try:
            return self.firestore_store.get_daily_stats(date)
        except Exception as e:
            logger.error(f"Error getting daily stats: {e}")
            return {}

    def get_closed_positions_from_firestore(self, limit: int = 50) -> List[Dict]:
        """Get closed positions from Firestore (durable history).

        Args:
            limit: Maximum number of positions to return

        Returns:
            List of closed position dictionaries
        """
        if not self.firestore_store:
            return []

        try:
            return self.firestore_store.get_closed_positions(limit)
        except Exception as e:
            logger.error(f"Error getting closed positions from Firestore: {e}")
            return []


# Global position manager instance
_position_manager: Optional[PositionManager] = None


def get_position_manager() -> PositionManager:
    """Get or create the global position manager instance."""
    global _position_manager
    if _position_manager is None:
        _position_manager = PositionManager()
    return _position_manager
