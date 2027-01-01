"""Backtesting engine for NIFTY options strategies"""
import time
from datetime import datetime, timedelta
from typing import List, Dict

class BacktestEngine:
    """Simulate trading strategies on historical data"""

    def __init__(self, kite_client=None):
        self.kite = kite_client
        self.trades = []
        self.results = []

    def fetch_historical_data(self, symbol: str, from_date: str, to_date: str, interval: str = "day"):
        """Fetch historical candles from Zerodha Kite API"""
        if not self.kite:
            return None

        try:
            from_dt = datetime.strptime(from_date, "%Y-%m-%d")
            to_dt = datetime.strptime(to_date, "%Y-%m-%d")

            candles = self.kite.historical_data(
                instrument_token=symbol,  # NIFTY token
                from_date=from_dt,
                to_date=to_dt,
                interval=interval
            )
            return candles
        except Exception as e:
            print(f"Error fetching historical data: {e}")
            return None

    def get_market_bias(self, price: float, sma_20: float, sma_50: float) -> str:
        """Determine market bias: BULLISH, BEARISH, or NEUTRAL"""
        if price > sma_50 and sma_20 > sma_50:
            return "BULLISH"
        elif price < sma_50 and sma_20 < sma_50:
            return "BEARISH"
        else:
            return "NEUTRAL"

    def simulate_sell_put_spread(self, spot: float, entry_premium: float, exit_premium: float) -> Dict:
        """Simulate SELL_PUT_SPREAD: Sell ATM put, Buy OTM put"""
        strike_diff = 100
        lot_size = 65
        max_loss = strike_diff * lot_size  # 6,500

        # Entry at sell premium, exit at buy premium
        pnl = (entry_premium - exit_premium) * lot_size

        return {
            "strategy": "SELL_PUT_SPREAD",
            "entry_price": entry_premium,
            "exit_price": exit_premium,
            "pnl": pnl,
            "win": pnl > 0,
            "max_loss": max_loss,
            "roi": (pnl / max_loss) * 100 if max_loss > 0 else 0
        }

    def simulate_sell_call_spread(self, spot: float, entry_premium: float, exit_premium: float) -> Dict:
        """Simulate SELL_CALL_SPREAD: Sell ATM call, Buy OTM call"""
        strike_diff = 100
        lot_size = 65
        max_loss = strike_diff * lot_size  # 6,500

        pnl = (entry_premium - exit_premium) * lot_size

        return {
            "strategy": "SELL_CALL_SPREAD",
            "entry_price": entry_premium,
            "exit_price": exit_premium,
            "pnl": pnl,
            "win": pnl > 0,
            "max_loss": max_loss,
            "roi": (pnl / max_loss) * 100 if max_loss > 0 else 0
        }

    def simulate_buy_call(self, spot: float, entry_premium: float, exit_premium: float) -> Dict:
        """Simulate BUY_CALL: Long call"""
        lot_size = 65
        max_loss = entry_premium * lot_size

        pnl = (exit_premium - entry_premium) * lot_size

        return {
            "strategy": "BUY_CALL",
            "entry_price": entry_premium,
            "exit_price": exit_premium,
            "pnl": pnl,
            "win": pnl > 0,
            "max_loss": max_loss,
            "roi": (pnl / max_loss) * 100 if max_loss > 0 else 0
        }

    def simulate_buy_put(self, spot: float, entry_premium: float, exit_premium: float) -> Dict:
        """Simulate BUY_PUT: Long put"""
        lot_size = 65
        max_loss = entry_premium * lot_size

        pnl = (exit_premium - entry_premium) * lot_size

        return {
            "strategy": "BUY_PUT",
            "entry_price": entry_premium,
            "exit_price": exit_premium,
            "pnl": pnl,
            "win": pnl > 0,
            "max_loss": max_loss,
            "roi": (pnl / max_loss) * 100 if max_loss > 0 else 0
        }

    def backtest_day(self, date: str, entry_premium: float, exit_premium: float,
                    market_bias: str, volatility: float) -> List[Dict]:
        """Simulate all strategies for one trading day"""
        day_trades = []

        # Only trade if volatility and premiums reasonable
        if entry_premium <= 0 or exit_premium <= 0:
            return day_trades

        # SELL_PUT_SPREAD: Best in bullish
        if market_bias == "BULLISH":
            trade = self.simulate_sell_put_spread(25300, entry_premium, exit_premium)
            trade["date"] = date
            trade["strike"] = 25300
            trade["type"] = "PE"
            day_trades.append(trade)

        # SELL_CALL_SPREAD: Best in bearish
        if market_bias == "BEARISH":
            trade = self.simulate_sell_call_spread(25300, entry_premium, exit_premium)
            trade["date"] = date
            trade["strike"] = 25400
            trade["type"] = "CE"
            day_trades.append(trade)

        # BUY_CALL: High volatility, bullish
        if market_bias == "BULLISH" and volatility > 20:
            trade = self.simulate_buy_call(25300, entry_premium * 0.8, exit_premium * 1.2)
            trade["date"] = date
            trade["strike"] = 25400
            trade["type"] = "CE"
            day_trades.append(trade)

        # BUY_PUT: High volatility, bearish
        if market_bias == "BEARISH" and volatility > 20:
            trade = self.simulate_buy_put(25300, entry_premium * 0.8, exit_premium * 1.2)
            trade["date"] = date
            trade["strike"] = 25200
            trade["type"] = "PE"
            day_trades.append(trade)

        # WAIT: Neutral or low confidence
        if market_bias == "NEUTRAL" or volatility < 15:
            trade = {
                "strategy": "WAIT",
                "date": date,
                "pnl": 0,
                "win": True,
                "entry_price": 0,
                "exit_price": 0,
                "strike": 0,
                "type": "-"
            }
            day_trades.append(trade)

        return day_trades

    def run_backtest(self, start_date: str, end_date: str, initial_capital: int = 100000) -> Dict:
        """Run backtest using real Zerodha historical data"""
        trades = []
        equity = initial_capital

        try:
            # Fetch real NIFTY historical data
            from_dt = datetime.strptime(start_date, "%Y-%m-%d")
            to_dt = datetime.strptime(end_date, "%Y-%m-%d")

            if not self.kite:
                # Fallback to demo if no API
                return {"status": "error", "message": "Zerodha not connected"}

            # NIFTY 50 futures token
            nifty_token = 256265

            print(f"Fetching real NIFTY data: {start_date} to {end_date}...")
            candles = self.kite.historical_data(
                instrument_token=nifty_token,
                from_date=from_dt,
                to_date=to_dt,
                interval="day"
            )

            if not candles or len(candles) == 0:
                return {"status": "error", "message": "No data available"}

            # Process real candles
            sma_20, sma_50 = [], []

            for candle in candles:
                date = candle["date"].strftime("%Y-%m-%d")
                close = candle["close"]
                high = candle["high"]
                low = candle["low"]
                open_ = candle["open"]

                # Calculate SMAs
                sma_20.append(close)
                sma_50.append(close)
                sma_20 = sma_20[-20:]
                sma_50 = sma_50[-50:]

                sma_20_val = sum(sma_20) / len(sma_20) if sma_20 else close
                sma_50_val = sum(sma_50) / len(sma_50) if sma_50 else close

                # Market bias
                market_bias = self.get_market_bias(close, sma_20_val, sma_50_val)

                # Volatility from real data
                day_range = (high - low) / open_ * 100 if open_ > 0 else 0
                volatility = min(day_range * 15, 35)

                # Option premiums ~ 2% of spot price
                entry_premium = close * 0.02
                exit_premium = entry_premium * (1 + (close - open_) / open_ * 0.5)

                day_trades = self.backtest_day(date, entry_premium, exit_premium, market_bias, volatility)
                trades.extend(day_trades)

                # Update equity
                for trade in day_trades:
                    equity += trade.get("pnl", 0)

            # Calculate metrics
            total_trades = len(trades)
            winning_trades = len([t for t in trades if t.get("win", False)])
            losing_trades = total_trades - winning_trades
            win_rate = (winning_trades / total_trades * 100) if total_trades > 0 else 0
            total_pnl = sum(t.get("pnl", 0) for t in trades)
            avg_pnl = total_pnl / total_trades if total_trades > 0 else 0

            return {
                "status": "success",
                "summary": {
                    "total_trades": total_trades,
                    "winning_trades": winning_trades,
                    "losing_trades": losing_trades,
                    "win_rate": round(win_rate, 2),
                    "total_pnl": total_pnl,
                    "avg_pnl": round(avg_pnl, 2),
                    "final_equity": equity,
                    "return_pct": round((equity - initial_capital) / initial_capital * 100, 2)
                },
                "trades": trades[:100]
            }
        except Exception as e:
            print(f"Backtest error: {e}")
            return {"status": "error", "message": str(e)}
