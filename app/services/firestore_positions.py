"""Firestore-backed position storage for durable position history.

Persists positions across app restarts with full audit trail:
- Active positions (swing/intraday)
- Closed positions with entry/exit/P&L details
- Daily trading statistics

Firestore structure:
positions/ (collection)
├── active/ (subcollection)
│   └── {position_id}
├── closed/ (subcollection)
│   └── {position_id}
└── stats/ (subcollection)
    └── daily_{YYYY_MM_DD}
"""
import logging
from datetime import datetime
from typing import List, Optional, Dict

from google.cloud import firestore

from app.config import GCP_PROJECT_ID
from app.services.position_manager import Position
from app import ist_time

logger = logging.getLogger(__name__)


class FirestorePositionStore:
    """Firestore-backed position storage."""

    def __init__(self, project_id: Optional[str] = None):
        """Initialize Firestore client.

        Args:
            project_id: GCP project ID. Uses GCP_PROJECT_ID if not provided.
        """
        self.db = firestore.Client(project=project_id or GCP_PROJECT_ID)
        self.positions_collection = self.db.collection("positions")
        self.logger = logging.getLogger(__name__)

    def save_position(self, position: Position) -> bool:
        """Save new active position to Firestore.

        Args:
            position: Position to save

        Returns:
            True if successful, False otherwise
        """
        try:
            doc_data = {
                "mode": position.mode,
                "strike": position.strike,
                "option_type": position.option_type,
                "entry_premium": position.entry_premium,
                "current_premium": position.current_premium or position.entry_premium,
                "quantity": position.quantity,
                "entry_time": position.entry_time,
                "max_loss": position.max_loss,
                "target_premium": position.target_premium,
                "stop_loss_premium": position.stop_loss_premium,
                "status": "active",
                "created_at": datetime.utcnow(),
                "updated_at": datetime.utcnow(),
            }
            self.positions_collection.document("active").collection("positions").document(position.id).set(doc_data)
            self.logger.info(f"Position {position.id} saved to Firestore")
            return True
        except Exception as e:
            self.logger.error(f"Error saving position: {e}")
            return False

    def load_active_positions(self) -> List[Position]:
        """Load all active positions from Firestore.

        Returns:
            List of active Position objects
        """
        try:
            docs = self.positions_collection.document("active").collection("positions").stream()
            positions = []
            for doc in docs:
                data = doc.to_dict()
                position = Position(
                    id=doc.id,
                    mode=data["mode"],
                    strike=data["strike"],
                    option_type=data["option_type"],
                    entry_premium=data["entry_premium"],
                    current_premium=data.get("current_premium", data["entry_premium"]),
                    quantity=data["quantity"],
                    entry_time=data["entry_time"],
                    max_loss=data["max_loss"],
                    target_premium=data["target_premium"],
                    stop_loss_premium=data["stop_loss_premium"],
                    status="active",
                )
                positions.append(position)
            self.logger.info(f"Loaded {len(positions)} active positions from Firestore")
            return positions
        except Exception as e:
            self.logger.error(f"Error loading positions: {e}")
            return []

    def close_position(self, position_id: str, exit_premium: float, pnl: float, reason: str) -> bool:
        """Move position from active to closed.

        Args:
            position_id: Position ID
            exit_premium: Exit premium price
            pnl: Profit/loss in rupees
            reason: Why position was closed (SL, Target, Timeout, Manual, etc)

        Returns:
            True if successful, False otherwise
        """
        try:
            # Get active position
            active_ref = self.positions_collection.document("active").collection("positions").document(position_id)
            active_doc = active_ref.get()

            if not active_doc.exists:
                self.logger.warning(f"Position {position_id} not found in active")
                return False

            data = active_doc.to_dict()

            # Add to closed collection
            closed_data = {
                **data,
                "exit_premium": exit_premium,
                "pnl": pnl,
                "reason_closed": reason,
                "closed_at": datetime.utcnow(),
                "status": "closed",
            }
            roi_pct = (pnl / (data["entry_premium"] * data["quantity"] * 100)) * 100 if data["entry_premium"] > 0 else 0
            closed_data["roi_percent"] = roi_pct

            self.positions_collection.document("closed").collection("positions").document(position_id).set(closed_data)

            # Remove from active
            active_ref.delete()

            # Update daily stats
            self._update_daily_stats(pnl, reason)

            self.logger.info(f"Position {position_id} closed with P&L: {pnl}")
            return True
        except Exception as e:
            self.logger.error(f"Error closing position: {e}")
            return False

    def update_position_premium(self, position_id: str, current_premium: float) -> bool:
        """Update current premium for a position.

        Args:
            position_id: Position ID
            current_premium: Current market premium

        Returns:
            True if updated, False if not found
        """
        try:
            self.positions_collection.document("active").collection("positions").document(position_id).update({
                "current_premium": current_premium,
                "updated_at": datetime.utcnow(),
            })
            return True
        except Exception as e:
            self.logger.error(f"Error updating position premium: {e}")
            return False

    def get_closed_positions(self, limit: int = 50) -> List[Dict]:
        """Get recent closed positions.

        Args:
            limit: Maximum number of positions to return

        Returns:
            List of closed position dictionaries (most recent first)
        """
        try:
            docs = (
                self.positions_collection.document("closed")
                .collection("positions")
                .order_by("closed_at", direction=firestore.Query.DESCENDING)
                .limit(limit)
                .stream()
            )
            result = []
            for doc in docs:
                d = doc.to_dict()
                d["id"] = doc.id
                result.append(d)
            return result
        except Exception as e:
            self.logger.error(f"Error getting closed positions: {e}")
            return []

    def get_daily_stats(self, date: Optional[str] = None) -> Dict:
        """Get trading stats for a specific day.

        Args:
            date: Date string in YYYY-MM-DD format. Uses today if not provided.

        Returns:
            Dictionary with trading statistics
        """
        if not date:
            date = datetime.now(ist_time.IST).strftime("%Y_%m_%d")
        try:
            doc = self.positions_collection.document("stats").collection("daily").document(date).get()
            if doc.exists:
                return doc.to_dict()
            return {"total_trades": 0, "total_pnl": 0, "win_rate": 0}
        except Exception as e:
            self.logger.error(f"Error getting daily stats: {e}")
            return {}

    def _update_daily_stats(self, pnl: float, reason: str) -> None:
        """Update daily statistics after a position close.

        Args:
            pnl: Profit/loss amount
            reason: Close reason
        """
        date = datetime.now(ist_time.IST).strftime("%Y_%m_%d")
        stats_ref = self.positions_collection.document("stats").collection("daily").document(date)

        try:
            stats_doc = stats_ref.get()
            if stats_doc.exists:
                stats = stats_doc.to_dict()
                stats["total_trades"] = stats.get("total_trades", 0) + 1
                stats["total_pnl"] = stats.get("total_pnl", 0) + pnl
                if pnl > 0:
                    stats["winning_trades"] = stats.get("winning_trades", 0) + 1
                    stats["largest_win"] = max(stats.get("largest_win", 0), pnl)
                else:
                    stats["losing_trades"] = stats.get("losing_trades", 0) + 1
                    stats["largest_loss"] = min(stats.get("largest_loss", 0), pnl)
                stats["win_rate"] = (
                    (stats["winning_trades"] / stats["total_trades"]) * 100 if stats["total_trades"] > 0 else 0
                )
            else:
                stats = {
                    "total_trades": 1,
                    "total_pnl": pnl,
                    "winning_trades": 1 if pnl > 0 else 0,
                    "losing_trades": 0 if pnl > 0 else 1,
                    "win_rate": 100 if pnl > 0 else 0,
                    "largest_win": pnl if pnl > 0 else 0,
                    "largest_loss": pnl if pnl < 0 else 0,
                    "date": date,
                }
            stats["updated_at"] = datetime.utcnow()
            stats_ref.set(stats)
        except Exception as e:
            self.logger.error(f"Error updating daily stats: {e}")
