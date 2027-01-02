"""Options backtesting engine - simulates option premiums using Black-Scholes"""
import math
from datetime import datetime, timedelta
from typing import Dict, List, Optional
import numpy as np

class BlackScholesCalculator:
    """Calculate option premiums using Black-Scholes model"""

    @staticmethod
    def d1(S, K, T, r, sigma):
        """Calculate d1 component"""
        if T <= 0:
            return 0
        return (math.log(S/K) + (r + 0.5*sigma**2)*T) / (sigma * math.sqrt(T))

    @staticmethod
    def d2(S, K, T, r, sigma):
        """Calculate d2 component"""
        if T <= 0:
            return 0
        d1 = BlackScholesCalculator.d1(S, K, T, r, sigma)
        return d1 - sigma * math.sqrt(T)

    @staticmethod
    def call_price(S, K, T, r, sigma):
        """Calculate call option premium"""
        if T <= 0:
            return max(S - K, 0)
        d1 = BlackScholesCalculator.d1(S, K, T, r, sigma)
        d2 = BlackScholesCalculator.d2(S, K, T, r, sigma)
        Nd1 = 0.5 * (1 + math.erf(d1/math.sqrt(2)))
        Nd2 = 0.5 * (1 + math.erf(d2/math.sqrt(2)))
        return S*Nd1 - K*math.exp(-r*T)*Nd2

    @staticmethod
    def put_price(S, K, T, r, sigma):
        """Calculate put option premium"""
        if T <= 0:
            return max(K - S, 0)
        d1 = BlackScholesCalculator.d1(S, K, T, r, sigma)
        d2 = BlackScholesCalculator.d2(S, K, T, r, sigma)
        Nd1 = 0.5 * (1 + math.erf(-d1/math.sqrt(2)))
        Nd2 = 0.5 * (1 + math.erf(-d2/math.sqrt(2)))
        return K*math.exp(-r*T)*Nd2 - S*Nd1


class BacktestEngine:
    """Run options trading strategies on historical data"""

    def __init__(self, spot_prices: List[Dict], strategy_rules: Dict):
        """
        Args:
            spot_prices: List of {"date": str, "open": float, "high": float, "low": float, "close": float}
            strategy_rules: {"strike_offset": int, "option_type": "CE"|"PE", "entry_rule": str, "exit_rule": str}
        """
        self.spot_prices = spot_prices
        self.strategy = strategy_rules
        self.risk_free_rate = 0.06  # 6% annual
        self.volatility = 0.20  # 20% annual (typical for NIFTY options)
        self.trades = []
        self.equity_curve = []
        self.balance = 100000  # Starting capital in rupees

    def get_strike_price(self, spot: float, offset: int) -> float:
        """Calculate strike price from spot and offset"""
        base_strike = round(spot / 100) * 100
        return base_strike + offset

    def calculate_premium(self, spot: float, strike: float, days_to_expiry: int, option_type: str) -> float:
        """Calculate option premium using Black-Scholes"""
        T = days_to_expiry / 365.0  # Time in years

        if option_type == "CE":
            return BlackScholesCalculator.call_price(spot, strike, T, self.risk_free_rate, self.volatility)
        else:  # PE
            return BlackScholesCalculator.put_price(spot, strike, T, self.risk_free_rate, self.volatility)

    def check_buy_signal(self, current: Dict, previous: Dict) -> bool:
        """Check if buy signal is triggered"""
        rule = self.strategy.get("entry_rule", "close_above_sma")

        if rule == "close_above_sma":
            # Buy if close > open (bullish candle)
            return current["close"] > current["open"]
        elif rule == "gap_up":
            # Buy if gap up
            return current["open"] > previous["close"]
        elif rule == "above_resistance":
            # Buy if price near recent high
            return current["close"] > previous["high"]

        return False

    def check_sell_signal(self, current: Dict, entry_premium: float, current_premium: float) -> bool:
        """Check if sell signal is triggered"""
        rule = self.strategy.get("exit_rule", "target_20pct")
        pnl_pct = ((current_premium - entry_premium) / entry_premium) * 100 if entry_premium > 0 else 0

        if rule == "target_20pct":
            # Exit at 20% profit
            return pnl_pct >= 20
        elif rule == "stoploss_10pct":
            # Exit at 10% loss
            return pnl_pct <= -10
        elif rule == "2x_target":
            # Exit at 2x profit
            return pnl_pct >= 100

        return False

    def run(self, days_to_expiry: int = 7) -> Dict:
        """Run backtest and return results"""
        active_position = None

        for i, candle in enumerate(self.spot_prices):
            if i == 0:
                continue

            spot = candle["close"]
            strike = self.get_strike_price(spot, self.strategy.get("strike_offset", 0))
            premium = self.calculate_premium(spot, strike, days_to_expiry, self.strategy.get("option_type", "CE"))

            # Check entry signal
            if not active_position and self.check_buy_signal(candle, self.spot_prices[i-1]):
                active_position = {
                    "entry_date": candle["date"],
                    "entry_spot": spot,
                    "entry_premium": premium,
                    "strike": strike,
                    "option_type": self.strategy.get("option_type", "CE"),
                    "quantity": 1  # 1 lot = 100 shares
                }

            # Check exit signal
            elif active_position and self.check_sell_signal(candle, active_position["entry_premium"], premium):
                pnl = (premium - active_position["entry_premium"]) * active_position["quantity"] * 100
                roi = ((premium - active_position["entry_premium"]) / active_position["entry_premium"]) * 100

                self.trades.append({
                    "entry_date": active_position["entry_date"],
                    "entry_premium": round(active_position["entry_premium"], 2),
                    "exit_date": candle["date"],
                    "exit_premium": round(premium, 2),
                    "strike": int(active_position["strike"]),
                    "option_type": active_position["option_type"],
                    "pnl": round(pnl, 2),
                    "roi": round(roi, 2),
                    "status": "closed"
                })

                self.balance += pnl
                active_position = None

            self.equity_curve.append({
                "date": candle["date"],
                "balance": self.balance,
                "unrealized_pnl": (premium - active_position["entry_premium"]) * 100 if active_position else 0
            })

        # Close open position at end
        if active_position:
            final_spot = self.spot_prices[-1]["close"]
            final_strike = self.get_strike_price(final_spot, self.strategy.get("strike_offset", 0))
            final_premium = self.calculate_premium(final_spot, final_strike, 0, active_position["option_type"])

            pnl = (final_premium - active_position["entry_premium"]) * 100
            self.balance += pnl

            self.trades.append({
                "entry_date": active_position["entry_date"],
                "entry_premium": round(active_position["entry_premium"], 2),
                "exit_date": self.spot_prices[-1]["date"],
                "exit_premium": round(final_premium, 2),
                "strike": int(active_position["strike"]),
                "option_type": active_position["option_type"],
                "pnl": round(pnl, 2),
                "roi": round((pnl / (active_position["entry_premium"] * 100)) * 100, 2) if active_position["entry_premium"] > 0 else 0,
                "status": "closed"
            })

        return self.get_results()

    def get_results(self) -> Dict:
        """Calculate and return backtest results"""
        if not self.trades:
            return {
                "status": "no_trades",
                "message": "No trades executed during backtest period"
            }

        pnls = [t["pnl"] for t in self.trades]
        winning_trades = [t for t in self.trades if t["pnl"] > 0]
        losing_trades = [t for t in self.trades if t["pnl"] <= 0]

        total_pnl = sum(pnls)
        win_rate = (len(winning_trades) / len(self.trades)) * 100 if self.trades else 0
        avg_win = sum(t["pnl"] for t in winning_trades) / len(winning_trades) if winning_trades else 0
        avg_loss = sum(t["pnl"] for t in losing_trades) / len(losing_trades) if losing_trades else 0

        # Calculate drawdown
        running_max = 100000
        max_drawdown = 0
        for trade in self.trades:
            running_max = max(running_max, 100000 + sum(t["pnl"] for t in self.trades[:self.trades.index(trade)+1]))
            drawdown = (running_max - (100000 + sum(t["pnl"] for t in self.trades[:self.trades.index(trade)+1]))) / running_max
            max_drawdown = max(max_drawdown, drawdown)

        return {
            "status": "success",
            "total_trades": len(self.trades),
            "winning_trades": len(winning_trades),
            "losing_trades": len(losing_trades),
            "win_rate": round(win_rate, 2),
            "total_pnl": round(total_pnl, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "max_drawdown": round(max_drawdown * 100, 2),
            "final_balance": round(self.balance, 2),
            "roi": round(((self.balance - 100000) / 100000) * 100, 2),
            "trades": self.trades,
            "equity_curve": self.equity_curve
        }
