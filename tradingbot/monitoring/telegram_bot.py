"""
Telegram notification bot.

Sends trade alerts, daily P&L summaries, health warnings, breaking-news
pushes, and analyst commentary. Accepts commands from the whitelisted
chat ID only. Uses polling (no webhook) — works behind home NAT.

The bot acts as the analyst's voice: every trade carries a written
rationale, every veto becomes a WATCHLIST message, and a daily briefing
at 08:00 UTC summarises the current market thesis.
"""

import logging
from typing import Optional

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from tradingbot.analyst.models import AnalystDecision, MarketThesis
from tradingbot.core.event_bus import (
    DAILY_LIMIT_REACHED,
    DECISION_MADE,
    DECISION_REJECTED,
    EventBus,
    HEALTH_WARNING,
    NEWS_CRITICAL,
    POSITION_CLOSED,
    POSITION_OPENED,
    RISK_BREACH,
    THESIS_UPDATED,
)
from tradingbot.core.state import BotState
from tradingbot.news.base import NewsItem
from tradingbot.storage.repositories import (
    DecisionRepository,
    NewsRepository,
    ThesisRepository,
)
from tradingbot.utils.time_utils import from_iso, utcnow

logger = logging.getLogger(__name__)

# Telegram's legacy "Markdown" mode is forgiving about most characters; only
# the bracket characters _ * ` [ break it. We pass model-supplied free text
# through `_safe()` which strips just those, so analyst commentary always
# renders even when the LLM emits prose with awkward punctuation.
_MD_BREAK = ("_", "*", "`", "[")


def _safe(text: str) -> str:
    """Sanitize free-form text for legacy Telegram Markdown."""
    if text is None:
        return ""
    s = str(text)
    for ch in _MD_BREAK:
        s = s.replace(ch, " ")
    return s


class TelegramNotifier:
    """Sends notifications and handles bot commands."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        state: BotState,
        event_bus: EventBus,
        *,
        news_repo: Optional[NewsRepository] = None,
        thesis_repo: Optional[ThesisRepository] = None,
        decision_repo: Optional[DecisionRepository] = None,
    ):
        self._token = token
        self._chat_id = chat_id
        self._state = state
        self._bus = event_bus
        self._news_repo = news_repo
        self._thesis_repo = thesis_repo
        self._decision_repo = decision_repo
        self._app: Application | None = None
        self._enabled = bool(token and chat_id)

    async def start(self) -> None:
        """Build the bot application and subscribe to events."""
        if not self._enabled:
            logger.info("Telegram not configured — notifications disabled")
            return

        self._app = Application.builder().token(self._token).build()

        for cmd, handler in [
            ("status", self._cmd_status),
            ("balance", self._cmd_balance),
            ("trades", self._cmd_trades),
            ("pause", self._cmd_pause),
            ("resume", self._cmd_resume),
            ("stop", self._cmd_stop),
            ("emergency_close", self._cmd_emergency_close),
            ("thesis", self._cmd_thesis),
            ("why", self._cmd_why),
            ("topnews", self._cmd_topnews),
            ("briefing", self._cmd_briefing),
            ("help", self._cmd_help),
        ]:
            self._app.add_handler(CommandHandler(cmd, handler))

        self._bus.subscribe(POSITION_OPENED, self._on_position_opened)
        self._bus.subscribe(POSITION_CLOSED, self._on_position_closed)
        self._bus.subscribe(RISK_BREACH, self._on_risk_breach)
        self._bus.subscribe(HEALTH_WARNING, self._on_health_warning)
        self._bus.subscribe(DAILY_LIMIT_REACHED, self._on_daily_limit)
        self._bus.subscribe(NEWS_CRITICAL, self._on_news_critical)
        self._bus.subscribe(THESIS_UPDATED, self._on_thesis_updated)
        self._bus.subscribe(DECISION_MADE, self._on_decision_made)
        self._bus.subscribe(DECISION_REJECTED, self._on_decision_rejected)

        await self._app.initialize()
        await self._app.start()
        logger.info("Telegram bot started")
        mode = "PAPER" if self._state.trading_active else "LIVE"
        await self.send(f"Trading bot started in *{mode}* mode.")

    async def stop(self) -> None:
        if self._app:
            await self.send("Trading bot is shutting down.")
            await self._app.stop()
            await self._app.shutdown()

    async def send(self, text: str) -> None:
        """Send a message to the configured chat."""
        if not self._enabled or not self._app:
            return
        try:
            await self._app.bot.send_message(
                chat_id=self._chat_id,
                text=text,
                parse_mode="Markdown",
            )
        except Exception as e:
            logger.error("Telegram send failed: %s", e)

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    async def _on_position_opened(self, event_type: str, data: dict) -> None:
        rationale = data.get("rationale")
        rationale_block = f"\n\n_Rationale:_\n```\n{_safe(rationale)}\n```" if rationale else ""
        msg = (
            f"*BUY* {data['symbol']}\n"
            f"Qty: `{data['quantity']:.6f}`\n"
            f"Entry: `{data['entry_price']:.4f}` USDT\n"
            f"Stop-Loss: `{data['stop_loss_price']:.4f}`\n"
            f"Take-Profit: `{data['take_profit_price']:.4f}`"
            f"{rationale_block}"
        )
        await self.send(msg)

    async def _on_position_closed(self, event_type: str, data: dict) -> None:
        pnl = data.get("pnl", 0.0)
        emoji = "+" if pnl >= 0 else "-"
        msg = (
            f"*CLOSED* {data['symbol']} — {str(data.get('reason', '')).upper()}\n"
            f"Entry: `{data['entry_price']:.4f}` -> Close: `{data['close_price']:.4f}`\n"
            f"PnL: `{emoji}{abs(pnl):.2f} USDT`"
        )
        await self.send(msg)

    async def _on_risk_breach(self, event_type: str, data: dict) -> None:
        await self.send(
            f"*Risk breach* [{data.get('symbol', 'N/A')}]: "
            f"{_safe(data.get('reason', 'unknown'))}"
        )

    async def _on_health_warning(self, event_type: str, data: dict) -> None:
        await self.send(
            f"*Health warning* [{data.get('component')}]: "
            f"{_safe(data.get('message'))}"
        )

    async def _on_daily_limit(self, event_type: str, data) -> None:
        await self.send("*Daily loss limit reached.* Trading paused for today.")

    async def _on_news_critical(self, event_type: str, item: NewsItem) -> None:
        topics = ", ".join(item.topics[:5]) if item.topics else "—"
        msg = (
            f"*BREAKING* [{(item.category or 'other').upper()}]\n"
            f"```\n{_safe(item.title)[:200]}\n```\n"
            f"_Topics:_ `{_safe(topics)}`\n"
            f"_Source:_ `{_safe(item.source)}`\n"
            f"Re-evaluating thesis and open positions..."
        )
        await self.send(msg)

    async def _on_thesis_updated(self, event_type: str, thesis: MarketThesis) -> None:
        if thesis is None:
            return
        catalysts = "\n".join(f" - {_safe(c)}" for c in thesis.key_catalysts[:4]) or " - —"
        risks = "\n".join(f" - {_safe(r)}" for r in thesis.key_risks[:4]) or " - —"
        msg = (
            f"*New market thesis* #{thesis.id} ({thesis.trigger})\n"
            f"Regime: `{thesis.regime.upper()}`  Stance: `{thesis.macro_stance}`\n"
            f"Geopolitical heat: `{thesis.geopolitical_heat:.1f}/10`\n"
            f"BTC bias: `{thesis.btc_bias:+.2f}`  ETH bias: `{thesis.eth_bias:+.2f}`\n"
            f"Conviction: `{thesis.conviction:.2f}`\n\n"
            f"```\n{_safe(thesis.narrative)}\n```\n"
            f"*Catalysts:*\n{catalysts}\n"
            f"*Risks:*\n{risks}"
        )
        await self.send(msg)

    async def _on_decision_made(self, event_type: str, decision: AnalystDecision) -> None:
        # We avoid double-spamming on BUY (the POSITION_OPENED handler will
        # carry the rationale). Surface SELL/CLOSE rationales here.
        if decision.action != "sell":
            return
        msg = (
            f"*Analyst decision* [SELL {decision.symbol}]\n"
            f"```\n{_safe(decision.rationale)}\n```"
        )
        await self.send(msg)

    async def _on_decision_rejected(self, event_type: str, decision: AnalystDecision) -> None:
        msg = (
            f"*WATCHLIST* [{decision.symbol}] — buy signal vetoed\n"
            f"Reason: `{_safe(decision.veto_reason or 'see rationale')}`\n"
            f"Aggregate: `{decision.aggregate_score:+.2f}` "
            f"(tech `{decision.technical_score:+.2f}` / "
            f"sent `{decision.sentiment_score:+.2f}`)\n"
            f"```\n{_safe(decision.rationale)}\n```"
        )
        await self.send(msg)

    # ------------------------------------------------------------------
    # Scheduled briefings
    # ------------------------------------------------------------------

    async def send_daily_briefing(self) -> None:
        """Send a morning briefing summarising the active thesis + state."""
        if not self._enabled:
            return
        thesis_block = "_(no active thesis)_"
        if self._thesis_repo is not None:
            row = await self._thesis_repo.get_active() or await self._thesis_repo.get_latest()
            if row is not None:
                thesis_block = (
                    f"Regime: `{row['regime']}`  Stance: `{row['macro_stance']}`\n"
                    f"Geo heat: `{float(row['geopolitical_heat']):.1f}/10`  "
                    f"BTC `{float(row['btc_bias']):+.2f}` / "
                    f"ETH `{float(row['eth_bias']):+.2f}`  "
                    f"Conv `{float(row['conviction']):.2f}`\n\n"
                    f"```\n{_safe(row['narrative'])}\n```"
                )

        pos_lines = "\n".join(
            f" - {sym}: {pos.get('quantity', 0):.6f} @ {pos.get('entry_price', 0):.4f}"
            for sym, pos in self._state.open_positions.items()
        ) or " - none"

        msg = (
            f"*Morning briefing*\n"
            f"Status: `{'ACTIVE' if self._state.trading_active else 'PAUSED'}`  "
            f"Daily PnL: `{self._state.daily_realized_pnl:+.2f} USDT`\n"
            f"Open positions:\n{pos_lines}\n\n"
            f"*Analyst thesis*\n{thesis_block}"
        )
        await self.send(msg)

    # ------------------------------------------------------------------
    # Commands (whitelist enforced)
    # ------------------------------------------------------------------

    def _is_authorized(self, update: Update) -> bool:
        return str(update.effective_chat.id) == self._chat_id

    async def _cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        pos_lines = "\n".join(
            f"- {sym}: {pos.get('quantity', 0):.6f} @ {pos.get('entry_price', 0):.4f}"
            for sym, pos in self._state.open_positions.items()
        ) or "None"
        msg = (
            f"*Bot Status*\n"
            f"Mode: `{'PAUSED' if not self._state.trading_active else 'ACTIVE'}`\n"
            f"Daily PnL: `{self._state.daily_realized_pnl:+.2f} USDT`\n"
            f"Trades today: `{self._state.daily_trade_count}`\n"
            f"Open positions:\n{pos_lines}"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")

    async def _cmd_balance(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        await update.message.reply_text(
            "Use /status for current P&L. Full balance requires exchange query.",
        )

    async def _cmd_trades(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        await update.message.reply_text(
            "Last 10 trades are stored in the database. Use the backtest script to export.",
        )

    async def _cmd_pause(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        self._state.trading_active = False
        await update.message.reply_text("Trading *paused*. Monitoring continues.",
                                         parse_mode="Markdown")

    async def _cmd_resume(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        self._state.trading_active = True
        await update.message.reply_text("Trading *resumed*.", parse_mode="Markdown")

    async def _cmd_stop(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        self._state.shutdown_requested = True
        await update.message.reply_text("Graceful shutdown initiated...")

    async def _cmd_emergency_close(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        if ctx.args and ctx.args[0].upper() == "CONFIRM":
            self._state.trading_active = False
            await update.message.reply_text(
                "Emergency close triggered. Check positions manually.",
            )
            return
        await update.message.reply_text(
            "EMERGENCY CLOSE: send `/emergency_close CONFIRM` to close all positions.",
            parse_mode="Markdown",
        )

    async def _cmd_thesis(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        if self._thesis_repo is None:
            await update.message.reply_text("Analyst not available.")
            return
        row = await self._thesis_repo.get_active() or await self._thesis_repo.get_latest()
        if row is None:
            await update.message.reply_text("No thesis yet — the analyst is still warming up.")
            return
        age_s = max(0.0, (utcnow() - from_iso(row["created_at"])).total_seconds())
        age_min = age_s / 60.0
        catalysts = "\n".join(f"- {_safe(c)}" for c in _json_or_empty(row['key_catalysts'])[:5]) or "- —"
        risks = "\n".join(f"- {_safe(r)}" for r in _json_or_empty(row['key_risks'])[:5]) or "- —"
        msg = (
            f"*Current thesis* #{row['id']} (age {age_min:.0f} min)\n"
            f"Regime: `{row['regime']}`  Stance: `{row['macro_stance']}`\n"
            f"Geo heat: `{float(row['geopolitical_heat']):.1f}/10`\n"
            f"BTC bias: `{float(row['btc_bias']):+.2f}`  "
            f"ETH bias: `{float(row['eth_bias']):+.2f}`\n"
            f"Conviction: `{float(row['conviction']):.2f}`  "
            f"Trigger: `{row['trigger'] or 'scheduled'}`\n\n"
            f"```\n{_safe(row['narrative'])}\n```\n"
            f"*Catalysts:*\n{catalysts}\n"
            f"*Risks:*\n{risks}"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")

    async def _cmd_why(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        if self._decision_repo is None:
            await update.message.reply_text("Decision log not available.")
            return
        if not ctx.args:
            await update.message.reply_text(
                "Usage: `/why BTC/USDT`  — shows the most recent analyst decision.",
                parse_mode="Markdown",
            )
            return
        symbol = ctx.args[0].upper()
        if "/" not in symbol:
            symbol = f"{symbol}/USDT"
        row = await self._decision_repo.get_latest_for_symbol(symbol)
        if row is None:
            await update.message.reply_text(f"No decision recorded yet for {symbol}.")
            return
        verdict = "APPROVED" if row["approved"] else "VETOED"
        msg = (
            f"*Last decision* [{symbol}] — `{verdict}`\n"
            f"Action: `{row['action'].upper()}`  "
            f"Agg: `{row['aggregate_score']:+.2f}`  "
            f"Tech: `{row['technical_score']:+.2f}`  "
            f"Sent: `{row['sentiment_score']:+.2f}`\n"
            f"```\n{_safe(row['rationale'])}\n```"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")

    async def _cmd_topnews(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        if self._news_repo is None:
            await update.message.reply_text("News not available.")
            return
        rows = await self._news_repo.get_top_recent(limit=5, hours=8.0)
        if not rows:
            await update.message.reply_text("No notable news in the last 8 hours.")
            return
        lines = [f"*Top news (last 8h)*"]
        for r in rows:
            imp = (r["importance"] or "low").upper()
            score = r["sentiment_score"]
            score_str = f"{float(score):+.2f}" if score is not None else "—"
            lines.append(
                f"- [{imp}] _{_safe(r['category'] or 'other')}_  "
                f"sent `{score_str}`\n"
                f"   `{_safe(r['title'])[:140]}`"
            )
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    async def _cmd_briefing(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        await self.send_daily_briefing()

    async def _cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        msg = (
            "*Available commands:*\n"
            "/status — Open positions + daily P&L\n"
            "/thesis — Current market thesis (analyst world-view)\n"
            "/why SYMBOL — Latest analyst decision for a pair (e.g. /why BTC/USDT)\n"
            "/topnews — Highest-importance recent articles\n"
            "/briefing — Send morning briefing now\n"
            "/pause — Pause trading\n"
            "/resume — Resume trading\n"
            "/stop — Graceful shutdown\n"
            "/emergency_close CONFIRM — Close all positions\n"
            "/help — This message"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")


def _json_or_empty(text):
    """Helper: parse a JSON-encoded list field, return [] on failure."""
    import json
    if not text:
        return []
    try:
        v = json.loads(text)
        return v if isinstance(v, list) else []
    except Exception:
        return []
