"""
DecisionGate — final pre-trade veto layer.

Takes a TradeSignal from the SignalAggregator and the current MarketThesis,
applies a deterministic ruleset, and produces an AnalystDecision with a
plain-language rationale. The decision is persisted to the `decisions` table
either way — even vetoed signals are visible in the audit trail.

Design choices:
- SELL signals are NEVER vetoed. Capital preservation comes first; if the
  signal aggregator wants out, the analyst doesn't get in the way.
- For BUY signals we require:
    * an active (non-expired) thesis
    * thesis bias for this asset >= -bias_floor
    * thesis conviction >= min_conviction
    * geopolitical heat below the panic threshold
    * regime is risk_on, or the technicals are strongly positive (override)
- Every veto is logged with a specific, human-readable reason.
"""

from __future__ import annotations

import logging
from typing import Optional

from tradingbot.analyst.models import (
    REGIME_RISK_OFF,
    REGIME_RISK_ON,
    AnalystDecision,
    MarketThesis,
)
from tradingbot.core.event_bus import DECISION_MADE, DECISION_REJECTED, EventBus
from tradingbot.storage.repositories import DecisionRepository
from tradingbot.strategy.signal_aggregator import TradeSignal
from tradingbot.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class DecisionGate:
    def __init__(
        self,
        thesis_provider,                      # Object with `.current` -> Optional[MarketThesis]
        decision_repo: DecisionRepository,
        event_bus: EventBus,
        *,
        min_conviction: float = 0.35,
        bias_floor: float = 0.20,             # Veto BUY if asset bias < -bias_floor
        geopol_panic_threshold: float = 8.0,  # Veto BUY if heat >= this
        risk_off_strong_tech_override: float = 0.85,  # Tech score that overrides risk_off
        require_thesis: bool = False,         # If True, no thesis -> veto BUY
    ):
        self._provider = thesis_provider
        self._repo = decision_repo
        self._bus = event_bus
        self._min_conviction = min_conviction
        self._bias_floor = bias_floor
        self._geopol_panic = geopol_panic_threshold
        self._risk_off_tech_override = risk_off_strong_tech_override
        self._require_thesis = require_thesis

    async def evaluate(self, signal: TradeSignal) -> AnalystDecision:
        thesis = self._current_thesis()

        if signal.action == "hold":
            # HOLDs are the common case (~99% of evaluations). Log at DEBUG
            # and skip the audit trail to avoid (a) WARNING-level log noise
            # and (b) writing thousands of non-actionable rows per day to the
            # `decisions` table. The audit trail still captures every real
            # BUY or SELL the gate ever sees.
            logger.debug(
                "[%s] HOLD (agg=%+.3f tech=%+.3f sent=%+.3f)",
                signal.symbol, signal.aggregate_score,
                signal.technical_score, signal.sentiment_score,
            )
            return AnalystDecision(
                symbol=signal.symbol,
                action="hold",
                approved=False,
                rationale=(
                    f"HOLD on {signal.symbol}. Aggregate "
                    f"{signal.aggregate_score:+.2f} sits between buy/sell thresholds."
                ),
                thesis_id=thesis.id if thesis else None,
                aggregate_score=signal.aggregate_score,
                technical_score=signal.technical_score,
                sentiment_score=signal.sentiment_score,
            )

        if signal.action == "sell":
            # Never veto an exit signal.
            return await self._record(
                signal, approved=True, thesis=thesis,
                rationale=(
                    f"SELL approved on {signal.symbol}. "
                    f"Exit signals are not gated by the thesis to preserve capital. "
                    f"Aggregate {signal.aggregate_score:+.2f} (tech {signal.technical_score:+.2f}, "
                    f"sentiment {signal.sentiment_score:+.2f})."
                ),
                veto_reason=None,
            )

        # ---- BUY path ----
        if thesis is None:
            if self._require_thesis:
                return await self._record(
                    signal, approved=False, thesis=None,
                    rationale=(
                        f"BUY on {signal.symbol} VETOED: no market thesis available yet. "
                        "Waiting for the analyst to build an initial world-view."
                    ),
                    veto_reason="no_thesis",
                )
            # Fall through with no thesis — degrade gracefully to a tech-only buy.
            rationale = (
                f"BUY approved on {signal.symbol} on technicals alone "
                f"(tech {signal.technical_score:+.2f}, agg {signal.aggregate_score:+.2f}). "
                "No active thesis — operating in tech-only fallback."
            )
            return await self._record(signal, approved=True, thesis=None, rationale=rationale)

        # Heat veto
        if thesis.geopolitical_heat >= self._geopol_panic:
            return await self._record(
                signal, approved=False, thesis=thesis,
                rationale=(
                    f"BUY on {signal.symbol} VETOED: geopolitical heat "
                    f"{thesis.geopolitical_heat:.1f}/10 is above the panic threshold "
                    f"({self._geopol_panic:.1f}). Catalysts: "
                    f"{'; '.join(thesis.key_catalysts[:3]) or 'see thesis'}."
                ),
                veto_reason="geopol_panic",
            )

        bias = thesis.bias_for(signal.symbol)
        if bias < -self._bias_floor:
            return await self._record(
                signal, approved=False, thesis=thesis,
                rationale=(
                    f"BUY on {signal.symbol} VETOED: analyst bias for "
                    f"{signal.symbol.split('/')[0]} is {bias:+.2f}, "
                    f"contradicting the buy signal. "
                    f"Thesis: {thesis.regime}, {thesis.macro_stance}, "
                    f"conviction {thesis.conviction:.2f}."
                ),
                veto_reason="bias_contradiction",
            )

        # Regime veto, with technicals-strong override
        if thesis.regime == REGIME_RISK_OFF:
            if signal.technical_score < self._risk_off_tech_override:
                return await self._record(
                    signal, approved=False, thesis=thesis,
                    rationale=(
                        f"BUY on {signal.symbol} VETOED: regime is RISK_OFF and "
                        f"technicals ({signal.technical_score:+.2f}) are not strong "
                        f"enough to override (need >= {self._risk_off_tech_override:+.2f}). "
                        f"Key risks: {'; '.join(thesis.key_risks[:2]) or 'see thesis'}."
                    ),
                    veto_reason="risk_off_regime",
                )

        # Conviction floor
        if thesis.conviction < self._min_conviction:
            return await self._record(
                signal, approved=False, thesis=thesis,
                rationale=(
                    f"BUY on {signal.symbol} VETOED: analyst conviction "
                    f"{thesis.conviction:.2f} is below the floor "
                    f"({self._min_conviction:.2f}). Picture is too unclear to bet."
                ),
                veto_reason="low_conviction",
            )

        # Approved — write the full rationale.
        rationale = (
            f"BUY approved on {signal.symbol}. "
            f"Aggregate {signal.aggregate_score:+.2f} "
            f"(tech {signal.technical_score:+.2f}, sentiment {signal.sentiment_score:+.2f}). "
            f"Thesis #{thesis.id}: {thesis.regime.upper()} / {thesis.macro_stance}, "
            f"bias {bias:+.2f}, conviction {thesis.conviction:.2f}, "
            f"geopolitical heat {thesis.geopolitical_heat:.1f}/10. "
            f"Catalysts: {'; '.join(thesis.key_catalysts[:2]) or '—'}."
        )
        return await self._record(signal, approved=True, thesis=thesis, rationale=rationale)

    # ---- Helpers ----------------------------------------------------------

    def _current_thesis(self) -> Optional[MarketThesis]:
        try:
            thesis = self._provider.current
        except Exception:
            return None
        if thesis is None:
            return None
        if utcnow() > thesis.valid_until:
            return None
        return thesis

    async def _record(
        self,
        signal: TradeSignal,
        *,
        approved: bool,
        thesis: Optional[MarketThesis],
        rationale: str,
        veto_reason: Optional[str] = None,
    ) -> AnalystDecision:
        decision = AnalystDecision(
            symbol=signal.symbol,
            action=signal.action,
            approved=approved,
            rationale=rationale,
            veto_reason=veto_reason,
            thesis_id=thesis.id if thesis else None,
            aggregate_score=signal.aggregate_score,
            technical_score=signal.technical_score,
            sentiment_score=signal.sentiment_score,
        )

        try:
            decision.decision_id = await self._repo.insert({
                "symbol": signal.symbol,
                "action": signal.action,
                "approved": 1 if approved else 0,
                "aggregate_score": signal.aggregate_score,
                "technical_score": signal.technical_score,
                "sentiment_score": signal.sentiment_score,
                "thesis_id": thesis.id if thesis else None,
                "rationale": rationale,
                "veto_reason": veto_reason,
                "signal_data": signal.signal_data,
            })
        except Exception as e:
            logger.error("Failed to persist decision: %s", e)

        # Emit events so Telegram can react.
        try:
            if approved and signal.action != "hold":
                await self._bus.publish(DECISION_MADE, decision)
            elif not approved and signal.action == "buy":
                # Only buy-vetoes get the WATCHLIST push — holds are too noisy.
                await self._bus.publish(DECISION_REJECTED, decision)
        except Exception as e:
            logger.error("Failed to publish decision event: %s", e)

        log_level = logging.INFO if approved else logging.WARNING
        logger.log(
            log_level,
            "[%s] DECISION %s: %s",
            signal.symbol, "APPROVED" if approved else "VETOED", rationale,
        )
        return decision
