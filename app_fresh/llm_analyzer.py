"""LLM-powered strategy analysis using Claude"""
from anthropic import Anthropic
from datetime import datetime
from typing import Dict, List, Optional
import json


class StrategyScorer:
    """Score trading strategies based on market conditions"""

    def __init__(self):
        self.strategies = {
            "BUY_CALL": {"bullish": 1.8, "bearish": 0.3, "neutral_high_vol": 0.6, "neutral_low_vol": 0.2},
            "BUY_PUT": {"bullish": 0.3, "bearish": 1.8, "neutral_high_vol": 0.6, "neutral_low_vol": 0.2},
            "SELL_PUT_SPREAD": {"bullish": 1.5, "bearish": 0.5, "neutral_high_vol": 0.8, "neutral_low_vol": 0.4},
            "SELL_CALL_SPREAD": {"bullish": 0.5, "bearish": 1.5, "neutral_high_vol": 0.8, "neutral_low_vol": 0.4},
            "BULL_CALL_SPREAD": {"bullish": 2.0, "bearish": 0.2, "neutral_high_vol": 0.5, "neutral_low_vol": 0.3},
            "BEAR_CALL_SPREAD": {"bullish": 0.2, "bearish": 2.0, "neutral_high_vol": 0.5, "neutral_low_vol": 0.3},
            "BULL_PUT_SPREAD": {"bullish": 1.6, "bearish": 0.4, "neutral_high_vol": 0.7, "neutral_low_vol": 0.5},
            "BEAR_PUT_SPREAD": {"bullish": 0.4, "bearish": 1.6, "neutral_high_vol": 0.7, "neutral_low_vol": 0.5},
            "IRON_CONDOR": {"bullish": 0.5, "bearish": 0.5, "neutral_high_vol": 1.8, "neutral_low_vol": 0.6},
            "IRON_BUTTERFLY": {"bullish": 0.3, "bearish": 0.3, "neutral_high_vol": 1.0, "neutral_low_vol": 2.0},
            "LONG_STRADDLE": {"bullish": 1.2, "bearish": 1.2, "neutral_high_vol": 2.2, "neutral_low_vol": 0.1},
            "SHORT_STRANGLE": {"bullish": 0.4, "bearish": 0.4, "neutral_high_vol": 0.5, "neutral_low_vol": 2.0},
        }

    def detect_market_condition(self, market_data: Dict) -> str:
        """Detect market condition from data"""
        buy_pressure = market_data.get("buy_pressure", 50)
        pcr = market_data.get("pcr", 1.0)

        # Detect volatility
        is_high_vol = pcr > 1.3  # High PCR indicates high volatility

        # Detect direction
        if buy_pressure > 58:
            return "bullish"
        elif buy_pressure < 42:
            return "bearish"
        elif is_high_vol:
            return "neutral_high_vol"
        else:
            return "neutral_low_vol"

    def score_strategies(self, market_data: Dict) -> List[Dict]:
        """Score all strategies and return ranked list"""
        condition = self.detect_market_condition(market_data)

        scores = []
        for strategy_name, condition_scores in self.strategies.items():
            score = condition_scores.get(condition, 0.5) * 100  # 0-200 scale
            scores.append({
                "strategy": strategy_name,
                "score": round(score, 1),
                "condition": condition,
                "reason": f"Score for {condition} market"
            })

        # Sort by score descending
        scores.sort(key=lambda x: x["score"], reverse=True)
        return scores

class StrategyAnalyzer:
    """Analyze trading opportunities using Claude AI"""

    def __init__(self, api_key: str):
        self.client = Anthropic(api_key=api_key)
        self.model = "claude-opus-5-5"
        self.conversation_history = []
        self.scorer = StrategyScorer()

    def analyze_market(self, market_data: Dict, positions: List[Dict], portfolio: Dict) -> Dict:
        """Get Claude's analysis of current market + positions"""

        # Score strategies for current market
        strategy_scores = self.scorer.score_strategies(market_data)
        top_strategies = strategy_scores[:5]  # Top 5 strategies

        # Format market context
        market_context = f"""
Current Market Data:
- NIFTY Price: ₹{market_data.get('spot', 25300)}
- PCR Ratio: {market_data.get('pcr', 1.0)}
- Buy Pressure: {market_data.get('buy_pressure', 50)}%
- Sell Pressure: {market_data.get('sell_pressure', 50)}%
- Market Footprint: {market_data.get('footprint', 'neutral')}
- Support Level: ₹{market_data.get('support', 25000)}
- Resistance Level: ₹{market_data.get('resistance', 25600)}
- 52 Week High: ₹{market_data.get('high52w', 25800)}
- 52 Week Low: ₹{market_data.get('low52w', 22500)}
"""

        # Format positions
        positions_context = "Active Positions:\n"
        if positions:
            for i, pos in enumerate(positions, 1):
                positions_context += f"{i}. {pos.get('strike')}{pos.get('option_type')} - Entry: ₹{pos.get('entry_premium')} | Current: ₹{pos.get('current_premium')} | P&L: ₹{pos.get('pnl', 0)}\n"
        else:
            positions_context += "No active positions\n"

        # Format portfolio
        portfolio_context = f"""
Portfolio Summary:
- Total Capital: ₹{portfolio.get('capital', 100000)}
- Current Balance: ₹{portfolio.get('balance', 100000)}
- Total P&L: ₹{portfolio.get('total_pnl', 0)}
- Win Rate: {portfolio.get('win_rate', 0)}%
- Risk Limit: ₹{portfolio.get('risk_limit', 5000)} per trade
- Max Position Size: {portfolio.get('max_positions', 3)} contracts
"""

        # Format strategy scores
        strategies_context = "Top Recommended Strategies for Current Market:\n"
        for i, strat in enumerate(top_strategies, 1):
            strategies_context += f"{i}. {strat['strategy']}: Score {strat['score']}/200 ({strat['condition']})\n"

        # Create analysis prompt
        system_prompt = """You are an expert options trader analyzing NIFTY options strategies.
Given the market conditions, pick the BEST strategy from the recommendations and provide specific trade setup.
Consider: market direction, volatility (PCR ratio), support/resistance levels, position management, Greeks, and time decay.
Always prioritize capital preservation and risk management.

Format your response as JSON with keys:
- strategy (selected strategy name)
- signal (BUY/SELL/HOLD)
- contracts (list with strike, type, quantity, entry_price, exit_price, stop_loss)
- reasoning (why this strategy)
- risk_assessment (risk level: LOW/MEDIUM/HIGH)"""

        user_message = f"""{market_context}

{positions_context}

{portfolio_context}

{strategies_context}

Pick the BEST strategy from the above list and provide a specific trading setup with entry/exit prices and risk management levels.
Format as JSON with structured trade details."""

        # Call Claude with timeout
        self.conversation_history.append({
            "role": "user",
            "content": user_message
        })

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=1000,
                system=system_prompt,
                messages=self.conversation_history,
                timeout=10  # 10 second timeout
            )
            assistant_message = response.content[0].text
        except Exception as e:
            print(f"Claude API error: {e}")
            # Fallback to top strategy without Claude
            top_strategy = top_strategies[0] if top_strategies else {}
            assistant_message = json.dumps({
                "strategy": top_strategy.get("strategy", "BUY_CALL"),
                "signal": "BUY" if "BUY" in top_strategy.get("strategy", "") else "SELL" if "SELL" in top_strategy.get("strategy", "") else "HOLD",
                "reasoning": f"Auto-selected: {top_strategy.get('strategy')} (Score: {top_strategy.get('score')}/200)",
                "risk_assessment": "MEDIUM",
                "contracts": []
            })
        self.conversation_history.append({
            "role": "assistant",
            "content": assistant_message
        })

        # Parse response
        try:
            analysis = json.loads(assistant_message)
        except json.JSONDecodeError:
            # Fallback if Claude returns non-JSON
            analysis = {
                "signal": "HOLD",
                "reasoning": assistant_message,
                "risk_assessment": "MEDIUM",
                "contracts": []
            }

        return {
            "timestamp": datetime.now().isoformat(),
            "market_data": market_data,
            "analysis": analysis,
            "top_strategies": top_strategies,  # All scored strategies
            "selected_strategy": analysis.get("strategy", "HOLD"),
            "conversation_id": hash(str(market_data)) % 10**9
        }

    def get_followup_analysis(self, question: str) -> str:
        """Ask Claude a followup question about the strategy"""
        self.conversation_history.append({
            "role": "user",
            "content": question
        })

        response = self.client.messages.create(
            model=self.model,
            max_tokens=500,
            messages=self.conversation_history
        )

        answer = response.content[0].text
        self.conversation_history.append({
            "role": "assistant",
            "content": answer
        })

        return answer

    def reset_conversation(self):
        """Reset conversation history for new analysis session"""
        self.conversation_history = []


class DecisionLogger:
    """Log trading decisions and AI analysis"""

    def __init__(self, firestore_client=None):
        self.db = firestore_client

    def log_decision(self, decision: Dict) -> str:
        """Save decision to Firestore"""
        if not self.db:
            return None

        try:
            doc_ref = self.db.collection("trading_decisions").document()
            decision["timestamp"] = datetime.now()
            decision["decision_id"] = doc_ref.id
            doc_ref.set(decision)
            return doc_ref.id
        except Exception as e:
            print(f"Error logging decision: {e}")
            return None

    def get_decision_history(self, limit: int = 50) -> List[Dict]:
        """Fetch recent decisions from Firestore"""
        if not self.db:
            return []

        try:
            docs = self.db.collection("trading_decisions")\
                .order_by("timestamp", direction="DESCENDING")\
                .limit(limit)\
                .stream()

            return [doc.to_dict() for doc in docs]
        except Exception as e:
            print(f"Error fetching decisions: {e}")
            return []

    def get_decision_stats(self) -> Dict:
        """Calculate decision performance stats"""
        if not self.db:
            return {}

        try:
            decisions = self.get_decision_history(limit=1000)

            if not decisions:
                return {"total": 0, "avg_profit": 0, "win_rate": 0}

            executed = [d for d in decisions if d.get("status") == "executed"]
            closed = [d for d in executed if d.get("outcome") in ["won", "lost"]]

            wins = [d for d in closed if d.get("outcome") == "won"]
            losses = [d for d in closed if d.get("outcome") == "lost"]

            return {
                "total_decisions": len(decisions),
                "executed_trades": len(executed),
                "closed_trades": len(closed),
                "winning_trades": len(wins),
                "losing_trades": len(losses),
                "win_rate": (len(wins) / len(closed) * 100) if closed else 0,
                "avg_profit": sum(d.get("pnl", 0) for d in closed) / len(closed) if closed else 0
            }
        except Exception as e:
            print(f"Error calculating stats: {e}")
            return {}
