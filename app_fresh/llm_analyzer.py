"""LLM-powered strategy analysis using Claude"""
from anthropic import Anthropic
from datetime import datetime
from typing import Dict, List, Optional
import json

class StrategyAnalyzer:
    """Analyze trading opportunities using Claude AI"""

    def __init__(self, api_key: str):
        self.client = Anthropic(api_key=api_key)
        self.model = "claude-opus-5-5"
        self.conversation_history = []

    def analyze_market(self, market_data: Dict, positions: List[Dict], portfolio: Dict) -> Dict:
        """Get Claude's analysis of current market + positions"""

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

        # Create analysis prompt
        system_prompt = """You are an expert options trader analyzing NIFTY options strategies.
Provide clear, actionable trading advice based on market conditions and risk management rules.
Consider: market direction, volatility (PCR ratio), support/resistance levels, and position management.
Always prioritize capital preservation and risk management.

Format your response as JSON with keys: signal (BUY/SELL/HOLD), contracts (list of recommended trades),
reasoning (explanation), risk_assessment (risk level: LOW/MEDIUM/HIGH), entry_price, exit_price, stop_loss."""

        user_message = f"""{market_context}

{positions_context}

{portfolio_context}

Based on the above market data and positions, provide your trading recommendation for the next move.
Consider Greeks, time decay, and current market structure."""

        # Call Claude
        self.conversation_history.append({
            "role": "user",
            "content": user_message
        })

        response = self.client.messages.create(
            model=self.model,
            max_tokens=1000,
            system=system_prompt,
            messages=self.conversation_history
        )

        assistant_message = response.content[0].text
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
