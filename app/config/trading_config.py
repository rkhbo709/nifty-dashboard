"""Configurable trading position limits and risk management settings.

This module centralizes all position-management configuration in one place,
making it easy to adjust limits without modifying service code or API endpoints.
All limits are runtime-configurable via the /api/positions/config endpoint.
"""
import os
from dataclasses import dataclass, asdict
from typing import Dict, Any


@dataclass
class PositionLimits:
    """Position limit configuration."""

    # Maximum concurrent positions by mode
    max_swing_positions: int = 1
    max_intraday_positions: int = 1
    max_total_positions: int = 2

    # Auto-close behavior
    auto_close_on_sl: bool = True
    auto_close_on_target: bool = True

    # Time-based auto-close
    position_timeout_hours: int = 8

    # Premium range for entry
    premium_min: float = 70
    premium_max: float = 120

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON response."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PositionLimits":
        """Create from dictionary."""
        return cls(**{k: v for k, v in data.items() if k in asdict(cls())})

    def validate(self) -> tuple[bool, str]:
        """Validate configuration for sensible values.

        Returns:
            (is_valid, error_message)
        """
        if self.max_swing_positions < 0:
            return False, "max_swing_positions must be >= 0"
        if self.max_intraday_positions < 0:
            return False, "max_intraday_positions must be >= 0"
        if self.max_total_positions < 0:
            return False, "max_total_positions must be >= 0"

        # Total should be >= sum of individual limits
        individual_sum = self.max_swing_positions + self.max_intraday_positions
        if self.max_total_positions < individual_sum:
            return (
                False,
                f"max_total_positions ({self.max_total_positions}) must be >= "
                f"max_swing + max_intraday ({individual_sum})",
            )

        if self.position_timeout_hours < 1:
            return False, "position_timeout_hours must be >= 1"

        if self.premium_min < 0 or self.premium_max < 0:
            return False, "Premium values must be >= 0"

        if self.premium_min > self.premium_max:
            return False, f"premium_min ({self.premium_min}) must be <= premium_max ({self.premium_max})"

        return True, ""


# Default position limits - can be overridden at runtime
DEFAULT_POSITION_LIMITS = PositionLimits(
    max_swing_positions=int(os.environ.get("MAX_SWING_POSITIONS", "1")),
    max_intraday_positions=int(os.environ.get("MAX_INTRADAY_POSITIONS", "1")),
    max_total_positions=int(os.environ.get("MAX_TOTAL_POSITIONS", "2")),
    auto_close_on_sl=os.environ.get("AUTO_CLOSE_ON_SL", "true").lower() == "true",
    auto_close_on_target=os.environ.get("AUTO_CLOSE_ON_TARGET", "true").lower() == "true",
    position_timeout_hours=int(os.environ.get("POSITION_TIMEOUT_HOURS", "8")),
    premium_min=float(os.environ.get("PREMIUM_MIN", "70")),
    premium_max=float(os.environ.get("PREMIUM_MAX", "120")),
)
