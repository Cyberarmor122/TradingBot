"""Data models for the Chief Analyst and Decision Gate."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


# Regime taxonomy
REGIME_RISK_ON = "risk_on"
REGIME_RISK_OFF = "risk_off"
REGIME_MIXED = "mixed"

# Macro stance taxonomy
STANCE_HAWKISH = "hawkish"
STANCE_NEUTRAL = "neutral"
STANCE_DOVISH = "dovish"


@dataclass
class MarketThesis:
    """The Chief Analyst's current world-view, used as a pre-trade veto layer.

    All numeric fields are bounded; conviction multiplies into the decision gate.
    """

    created_at: datetime
    valid_until: datetime

    regime: str             # REGIME_*
    macro_stance: str       # STANCE_*
    geopolitical_heat: float  # 0.0 (calm) .. 10.0 (boiling)
    btc_bias: float         # -1.0 (very bearish) .. +1.0 (very bullish)
    eth_bias: float         # -1.0 .. +1.0
    conviction: float       # 0.0 .. 1.0

    narrative: str          # 3-5 sentence written commentary, shown via /thesis
    key_catalysts: list[str] = field(default_factory=list)
    key_risks: list[str] = field(default_factory=list)

    model: str = ""
    input_news_count: int = 0
    trigger: str = "scheduled"  # "scheduled" | "critical_news" | "manual"
    id: Optional[int] = None    # Populated after DB insert

    def bias_for(self, symbol: str) -> float:
        """Return the analyst's directional bias for a given base asset."""
        base = symbol.split("/")[0].upper()
        if base == "BTC":
            return self.btc_bias
        if base == "ETH":
            return self.eth_bias
        # Fallback: average BTC/ETH bias, dampened (we have no asset-specific view).
        return 0.5 * (self.btc_bias + self.eth_bias) * 0.7

    def to_db_dict(self) -> dict:
        return {
            "created_at": self.created_at.isoformat(),
            "valid_until": self.valid_until.isoformat(),
            "regime": self.regime,
            "macro_stance": self.macro_stance,
            "geopolitical_heat": float(self.geopolitical_heat),
            "btc_bias": float(self.btc_bias),
            "eth_bias": float(self.eth_bias),
            "conviction": float(self.conviction),
            "narrative": self.narrative,
            "key_catalysts": list(self.key_catalysts),
            "key_risks": list(self.key_risks),
            "model": self.model,
            "input_news_count": int(self.input_news_count),
            "trigger": self.trigger,
        }


@dataclass
class AnalystDecision:
    """The Decision Gate's verdict on a TradeSignal.

    Approved decisions flow to the executor; rejected decisions are pushed
    to Telegram as WATCHLIST messages and stored in the audit log.
    """

    symbol: str
    action: str         # "buy" | "sell" | "hold"
    approved: bool
    rationale: str      # Plain-language paragraph (always set)
    veto_reason: Optional[str] = None  # Set only when approved=False
    thesis_id: Optional[int] = None
    aggregate_score: float = 0.0
    technical_score: float = 0.0
    sentiment_score: float = 0.0
    decision_id: Optional[int] = None  # Populated after DB insert
