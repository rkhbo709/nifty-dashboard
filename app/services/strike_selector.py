"""Smart strike selection system for options entry.

Finds the best option strike for entry based on:
1. ATM/OTM candidate selection (strikes around the spot price)
2. Premium filtering (70-120 rupees range)
3. Greeks-based ranking (delta, theta, gamma)
4. Liquidity scoring (bid-ask spread, open interest)
5. Risk-reward optimization

Core logic:
- For bullish signals: Select from ATM Call, ATM+100 Call, ATM+200 Call
- For bearish signals: Select from ATM Put, ATM-100 Put, ATM-200 Put
- Filter by premium range 70-120
- Rank by Greeks (60% weight), Liquidity (30%), Premium optimization (10%)
- Return ranked list with entry plan, position sizing, and SL/target logic
"""

import logging
import math
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple

from app.config import RISK_FREE_RATE, NIFTY_INDEX_KEY
from app.services import options_pricing

logger = logging.getLogger(__name__)

# Premium range constraints
PREMIUM_MIN = 70
PREMIUM_MAX = 120
IDEAL_PREMIUM_MIN = 90
IDEAL_PREMIUM_MAX = 110

# Greek targets
DELTA_MIN_TARGET = 0.60
DELTA_MAX_TARGET = 0.75
THETA_MIN_TARGET = 0.05  # Positive time decay
GAMMA_MAX_TARGET = 0.002  # Lower gamma = slower exit

# Liquidity targets
BID_ASK_SPREAD_TIGHT = 2.0  # ₹2 spread is tight/liquid
MIN_OPEN_INTEREST = 100000  # 100K OI = sufficient liquidity


@dataclass
class OptionStrikeData:
    """Single option strike with all analysis data."""
    strike: float
    option_type: str  # "CE" or "PE"
    premium: float  # LTP
    delta: float
    gamma: float
    theta: float  # Per day
    vega: float
    iv: float  # Implied volatility
    bid_ask_spread: float
    open_interest: int
    bid_price: Optional[float] = None
    ask_price: Optional[float] = None
    ltp: Optional[float] = None


@dataclass
class StrikeRankingScore:
    """Ranking components for a strike."""
    strike: float
    option_type: str
    premium: float

    # Score components (0-100 each)
    greek_score: float  # 60% weight
    liquidity_score: float  # 30% weight
    premium_score: float  # 10% weight

    # Overall composite score (0-100)
    total_score: float

    # Greeks
    delta: float
    gamma: float
    theta: float
    vega: float

    # Liquidity
    bid_ask_spread: float
    open_interest: int

    # Reasoning
    reason: str


@dataclass
class SelectedStrike:
    """Final strike selection with entry plan."""
    selected_strike: float
    option_type: str  # "CE" or "PE"
    entry_premium: float

    # Greeks
    greeks: Dict[str, float]  # {"delta", "gamma", "theta", "vega", "iv"}

    # Liquidity metrics
    bid_ask_spread: float
    liquidity_score: float  # 0-100

    # Selection strength
    recommendation_strength: float  # 0-100 (composite score)

    # Alternative strikes (next 2-3 options)
    alternatives: List[Dict]

    # Entry plan
    entry_plan: Dict

    # Why this strike
    reason: str

    # Timestamp for logging
    timestamp: Optional[str] = None


class StrikeSelector:
    """Smart strike selection system for options trading."""

    def __init__(self):
        pass

    def select_best_strike(
        self,
        spot_price: float,
        direction: str,  # "bullish" or "bearish"
        option_chain_data: Dict,
        option_quotes: Dict,
        quantity: int = 65,  # Default lot size for NIFTY
        current_time: Optional[str] = None,
    ) -> Optional[SelectedStrike]:
        """
        Select the best strike for entry based on Greeks, liquidity, and premium.

        Args:
            spot_price: Current NIFTY price (e.g., 25330)
            direction: "bullish" (buy calls) or "bearish" (buy puts)
            option_chain_data: Dict with "strikes_by_key", "keys", etc from instruments
            option_quotes: Dict of {key: {"last_price", "bid", "ask", "oi"}} from kite.quote()
            quantity: Quantity per lot (default 65 for NIFTY weekly)
            current_time: ISO timestamp (for logging/analysis)

        Returns:
            SelectedStrike with full entry plan, or None if no valid strikes found
        """
        try:
            # 1. Generate strike candidates
            candidates = self._generate_candidates(spot_price, direction, option_chain_data)
            if not candidates:
                logger.warning(f"No candidates generated for {direction} signal at spot {spot_price}")
                return None

            # 2. Build OptionStrikeData for each candidate with quotes
            strike_data_list = self._enrich_with_quotes(candidates, option_quotes, option_chain_data)

            # 3. Filter by premium range (70-120)
            filtered_strikes = [s for s in strike_data_list if PREMIUM_MIN <= s.premium <= PREMIUM_MAX]
            if not filtered_strikes:
                logger.warning(f"No strikes in premium range 70-120 for {direction}")
                return None

            # 4. Compute Greeks for each strike
            filtered_strikes = self._compute_greeks(filtered_strikes, spot_price, option_chain_data)

            # 5. Rank strikes
            rankings = self._rank_strikes(filtered_strikes)
            if not rankings:
                logger.warning(f"Failed to rank strikes for {direction}")
                return None

            # 6. Build final selection
            best_strike = rankings[0]
            alternatives = self._format_alternatives(rankings[1:4])  # Top 3 alternatives

            # 7. Compute entry plan
            entry_plan = self._compute_entry_plan(
                best_strike, direction, quantity, spot_price
            )

            # 8. Build response
            return SelectedStrike(
                selected_strike=best_strike.strike,
                option_type=best_strike.option_type,
                entry_premium=best_strike.premium,
                greeks={
                    "delta": best_strike.delta,
                    "gamma": best_strike.gamma,
                    "theta": best_strike.theta,
                    "vega": best_strike.vega,
                    "iv": getattr(best_strike, 'iv', None),
                },
                bid_ask_spread=best_strike.bid_ask_spread,
                liquidity_score=best_strike.liquidity_score,
                recommendation_strength=best_strike.total_score,
                alternatives=alternatives,
                entry_plan=entry_plan,
                reason=best_strike.reason,
                timestamp=current_time,
            )

        except Exception as e:
            logger.error(f"Strike selection error for {direction}: {e}", exc_info=True)
            return None

    def _generate_candidates(
        self,
        spot_price: float,
        direction: str,
        option_chain_data: Dict,
    ) -> List[Tuple[str, float]]:
        """
        Generate strike candidates based on direction.

        Returns: List of (tradingsymbol, strike_price) tuples
        """
        # Round spot to nearest 100
        atm_strike = round(spot_price / 100) * 100

        candidates = []
        option_type = "CE" if direction == "bullish" else "PE"

        if direction == "bullish":
            # For bullish: ATM, ATM+100, ATM+200
            strike_prices = [atm_strike, atm_strike + 100, atm_strike + 200]
        else:
            # For bearish: ATM, ATM-100, ATM-200
            strike_prices = [atm_strike, atm_strike - 100, atm_strike - 200]

        # Map strikes to tradingsymbols from chain
        strikes_by_key = option_chain_data.get("strikes_by_key", {})
        for key, meta in strikes_by_key.items():
            if meta.get("strike") in strike_prices and option_type in key:
                candidates.append((key, meta["strike"]))

        return candidates

    def _enrich_with_quotes(
        self,
        candidates: List[Tuple[str, float]],
        option_quotes: Dict,
        option_chain_data: Dict,
    ) -> List[OptionStrikeData]:
        """Enrich candidates with quote data."""
        strikes_by_key = option_chain_data.get("strikes_by_key", {})
        strike_data_list = []

        for key, strike_price in candidates:
            quote = option_quotes.get(key, {})
            if not quote:
                logger.warning(f"No quote for {key}")
                continue

            meta = strikes_by_key.get(key, {})
            option_type = "CE" if "CE" in key else "PE"

            # Extract bid/ask/LTP
            bid = quote.get("bid", quote.get("last_price", 0))
            ask = quote.get("ask", quote.get("last_price", 0))
            ltp = quote.get("last_price", quote.get("bid", 0))

            bid_ask_spread = abs(ask - bid) if ask and bid else 0
            oi = quote.get("oi", 0)

            strike_data_list.append(OptionStrikeData(
                strike=strike_price,
                option_type=option_type,
                premium=ltp,
                delta=0.0,  # Will be computed
                gamma=0.0,
                theta=0.0,
                vega=0.0,
                iv=0.0,
                bid_ask_spread=bid_ask_spread,
                open_interest=oi,
                bid_price=bid,
                ask_price=ask,
                ltp=ltp,
            ))

        return strike_data_list

    def _compute_greeks(
        self,
        strike_data_list: List[OptionStrikeData],
        spot_price: float,
        option_chain_data: Dict,
    ) -> List[OptionStrikeData]:
        """Compute Greeks for each strike."""
        # Get expiry info from chain
        expiry_str = option_chain_data.get("expiry")
        if not expiry_str:
            logger.error("No expiry in option_chain_data")
            return strike_data_list

        # Calculate time to expiry
        from datetime import datetime, date
        try:
            expiry_date = datetime.fromisoformat(expiry_str).date()
            today = date.today()
            days_to_expiry = max((expiry_date - today).days, 1)
            T = days_to_expiry / 365.0  # Time in years
        except Exception as e:
            logger.error(f"Failed to parse expiry {expiry_str}: {e}")
            T = 1 / 365.0  # Default to 1 day

        for strike_data in strike_data_list:
            try:
                greeks_dict = options_pricing.compute_greeks(
                    market_price=strike_data.premium,
                    S=spot_price,
                    K=strike_data.strike,
                    T=T,
                    r=RISK_FREE_RATE,
                    option_type=strike_data.option_type,
                )

                if greeks_dict:
                    strike_data.delta = greeks_dict.get("delta", 0.0)
                    strike_data.gamma = greeks_dict.get("gamma", 0.0)
                    strike_data.theta = greeks_dict.get("theta", 0.0)
                    strike_data.vega = greeks_dict.get("vega", 0.0)
                    strike_data.iv = greeks_dict.get("iv", 0.0)

            except Exception as e:
                logger.warning(f"Failed to compute Greeks for {strike_data.strike} {strike_data.option_type}: {e}")

        return strike_data_list

    def _rank_strikes(self, strike_data_list: List[OptionStrikeData]) -> List[StrikeRankingScore]:
        """
        Rank strikes by composite score.

        Weights:
        - 60% Greek Match Score (theta, delta, gamma)
        - 30% Liquidity Score (spread, OI)
        - 10% Premium Optimization (90-110 is ideal)
        """
        rankings = []

        for strike in strike_data_list:
            # 1. Greek Match Score (60% weight)
            greek_score = self._compute_greek_score(strike)

            # 2. Liquidity Score (30% weight)
            liquidity_score = self._compute_liquidity_score(strike)

            # 3. Premium Score (10% weight)
            premium_score = self._compute_premium_score(strike.premium)

            # Composite score
            total_score = (
                greek_score * 0.60 +
                liquidity_score * 0.30 +
                premium_score * 0.10
            )

            reason = self._generate_reason(strike, greek_score, liquidity_score, premium_score)

            ranking = StrikeRankingScore(
                strike=strike.strike,
                option_type=strike.option_type,
                premium=strike.premium,
                greek_score=greek_score,
                liquidity_score=liquidity_score,
                premium_score=premium_score,
                total_score=total_score,
                delta=strike.delta,
                gamma=strike.gamma,
                theta=strike.theta,
                vega=strike.vega,
                bid_ask_spread=strike.bid_ask_spread,
                open_interest=strike.open_interest,
                reason=reason,
            )
            rankings.append(ranking)

        # Sort by total_score descending
        rankings.sort(key=lambda x: x.total_score, reverse=True)
        return rankings

    def _compute_greek_score(self, strike: OptionStrikeData) -> float:
        """
        Score based on Greeks: Theta > 0.05, Delta 0.60-0.75, Gamma < 0.002

        Returns: 0-100 score
        """
        score = 100.0  # Start with perfect

        # Theta: Positive time decay is good
        if strike.theta < THETA_MIN_TARGET:
            # Penalize if theta is too low
            penalty = (THETA_MIN_TARGET - strike.theta) * 100
            score -= min(penalty, 30)  # Max 30 point penalty

        # Delta: Target 0.60-0.75 (directional confidence)
        delta_abs = abs(strike.delta)
        if delta_abs < DELTA_MIN_TARGET or delta_abs > DELTA_MAX_TARGET:
            # Outside ideal band
            if delta_abs < DELTA_MIN_TARGET:
                penalty = (DELTA_MIN_TARGET - delta_abs) * 100
                score -= min(penalty, 25)
            else:
                penalty = (delta_abs - DELTA_MAX_TARGET) * 100
                score -= min(penalty, 25)

        # Gamma: Lower is better (< 0.002)
        if strike.gamma > GAMMA_MAX_TARGET:
            penalty = (strike.gamma - GAMMA_MAX_TARGET) * 1000
            score -= min(penalty, 20)

        return max(0, min(100, score))

    def _compute_liquidity_score(self, strike: OptionStrikeData) -> float:
        """
        Score based on liquidity: tight bid-ask spread and sufficient OI

        Returns: 0-100 score
        """
        score = 100.0

        # Bid-ask spread: < ₹2 is tight/liquid
        if strike.bid_ask_spread > 0:
            spread_score = max(0, 100 - (strike.bid_ask_spread / BID_ASK_SPREAD_TIGHT * 50))
            score = score * 0.5 + spread_score * 0.5

        # Open Interest: > 100K is good
        if strike.open_interest < MIN_OPEN_INTEREST:
            oi_score = max(0, (strike.open_interest / MIN_OPEN_INTEREST) * 100)
            score = score * 0.5 + oi_score * 0.5

        return max(0, min(100, score))

    def _compute_premium_score(self, premium: float) -> float:
        """
        Score for premium optimization: 90-110 is ideal within 70-120 range

        Returns: 0-100 score
        """
        if IDEAL_PREMIUM_MIN <= premium <= IDEAL_PREMIUM_MAX:
            # Perfect range
            return 100.0
        elif PREMIUM_MIN <= premium <= PREMIUM_MAX:
            # In acceptable range, but not ideal
            # Closer to ideal = higher score
            if premium < IDEAL_PREMIUM_MIN:
                distance = IDEAL_PREMIUM_MIN - premium
                penalty = (distance / (IDEAL_PREMIUM_MIN - PREMIUM_MIN)) * 30
            else:
                distance = premium - IDEAL_PREMIUM_MAX
                penalty = (distance / (PREMIUM_MAX - IDEAL_PREMIUM_MAX)) * 30

            return max(0, 100 - penalty)
        else:
            # Outside range (should not happen after filtering)
            return 0.0

    def _generate_reason(
        self,
        strike: OptionStrikeData,
        greek_score: float,
        liquidity_score: float,
        premium_score: float,
    ) -> str:
        """Generate a human-readable reason for the strike."""
        reasons = []

        # Greek strengths
        if strike.theta > THETA_MIN_TARGET:
            reasons.append(f"strong theta {strike.theta:.3f}")

        if DELTA_MIN_TARGET <= abs(strike.delta) <= DELTA_MAX_TARGET:
            reasons.append(f"ideal delta {strike.delta:.2f}")

        if strike.gamma < GAMMA_MAX_TARGET:
            reasons.append(f"low gamma {strike.gamma:.4f}")

        # Liquidity strengths
        if strike.bid_ask_spread < BID_ASK_SPREAD_TIGHT:
            reasons.append(f"tight spread ₹{strike.bid_ask_spread:.1f}")

        if strike.open_interest > MIN_OPEN_INTEREST:
            reasons.append(f"good OI {strike.open_interest/1000:.0f}K")

        # Premium optimization
        if IDEAL_PREMIUM_MIN <= strike.premium <= IDEAL_PREMIUM_MAX:
            reasons.append(f"ideal premium ₹{strike.premium:.1f}")

        return " + ".join(reasons) if reasons else "Balanced profile"

    def _format_alternatives(self, alternatives: List[StrikeRankingScore]) -> List[Dict]:
        """Format alternative strikes for response."""
        return [
            {
                "strike": alt.strike,
                "option_type": alt.option_type,
                "premium": alt.premium,
                "delta": alt.delta,
                "recommendation_strength": alt.total_score,
                "reason": alt.reason,
            }
            for alt in alternatives
        ]

    def _compute_entry_plan(
        self,
        strike: StrikeRankingScore,
        direction: str,
        quantity: int,
        spot_price: float,
    ) -> Dict:
        """
        Compute entry plan with SL/target and position sizing.

        Position Management:
        - Entry: Market order at selected premium
        - Stop Loss: When delta opposite level (opposite side)
        - Target: When theta reaches 30% of entry premium
        """
        # Calculate position sizing
        estimated_cost = strike.premium * quantity
        max_loss_per_lot = quantity * 100  # For NIFTY, max loss = 100 * quantity

        # For calls: if delta drops below 0.50, exit (stop loss)
        # For puts: if delta rises above -0.50, exit (stop loss)
        if direction == "bullish":
            sl_delta = 0.50
            market_order = f"BUY {quantity} × {strike.strike} CE @ ₹{strike.premium:.2f}"
        else:
            sl_delta = -0.50
            market_order = f"BUY {quantity} × {strike.strike} PE @ ₹{strike.premium:.2f}"

        # Target: 30% of entry premium captured
        target_profit = strike.premium * 0.30 * quantity
        potential_profit = int(target_profit)

        # Risk/Reward ratio
        risk_value = max_loss_per_lot
        reward_value = potential_profit
        risk_reward_ratio = f"1:{reward_value/risk_value:.2f}" if risk_value > 0 else "N/A"

        return {
            "market_order": market_order,
            "quantity": quantity,
            "estimated_cost": int(estimated_cost),
            "entry_premium": strike.premium,
            "max_loss_per_lot": max_loss_per_lot,
            "potential_profit": potential_profit,
            "risk_reward": risk_reward_ratio,
            "stop_loss_delta": sl_delta,
            "target_theta_fraction": 0.30,
        }


# Singleton instance
_selector = StrikeSelector()


def select_best_strike(
    spot_price: float,
    direction: str,
    option_chain_data: Dict,
    option_quotes: Dict,
    quantity: int = 65,
    current_time: Optional[str] = None,
) -> Optional[SelectedStrike]:
    """
    Convenience function to select best strike.

    Args:
        spot_price: Current NIFTY price
        direction: "bullish" or "bearish"
        option_chain_data: From instruments.nearest_expiry_nifty_options()
        option_quotes: From kite.quote()
        quantity: Quantity per lot
        current_time: ISO timestamp

    Returns:
        SelectedStrike with entry plan, or None if failed
    """
    return _selector.select_best_strike(
        spot_price=spot_price,
        direction=direction,
        option_chain_data=option_chain_data,
        option_quotes=option_quotes,
        quantity=quantity,
        current_time=current_time,
    )
