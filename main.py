"""
Trading Bot — Entry Point

Wires up all components and runs the async event loop.
Start in paper mode (default) or set TRADING_MODE=live in .env.
"""

import asyncio
import gc
import logging
import signal
import sys
from datetime import date

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import settings, LOG_DIR, DB_PATH
from tradingbot.analyst.chief_analyst import ChiefAnalyst
from tradingbot.analyst.decision_gate import DecisionGate
from tradingbot.core.event_bus import (
    CANDLE_UPDATED,
    EventBus,
    NEWS_CRITICAL,
    NEWS_FETCHED,
)
from tradingbot.core.exceptions import GracefulShutdown
from tradingbot.core.state import BotState
from tradingbot.exchange.ccxt_client import BinanceClient
from tradingbot.exchange.paper_client import PaperExchangeClient
from tradingbot.execution.executor import TradeExecutor
from tradingbot.indicators.calculator import calculate_signals
from tradingbot.market_data.cache import MarketDataCache
from tradingbot.market_data.fetcher import MarketDataFetcher
from tradingbot.monitoring.health import HealthMonitor
from tradingbot.monitoring.telegram_bot import TelegramNotifier
from tradingbot.news.aggregator import NewsAggregator
from tradingbot.news.classifier import NewsClassifier
from tradingbot.news.rss_reader import RSSSource
from tradingbot.risk.manager import RiskManager
from tradingbot.risk.stop_manager import StopManager
from tradingbot.sentiment.claude_analyzer import ClaudeAnalyzer
from tradingbot.storage.database import init_db, close_db
from tradingbot.storage.repositories import (
    DecisionRepository,
    NewsRepository,
    OHLCVRepository,
    PerformanceRepository,
    PositionRepository,
    ThesisRepository,
    TradeRepository,
)
from tradingbot.strategy.signal_aggregator import SignalAggregator
from tradingbot.utils.logging_setup import setup_logging
from tradingbot.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)


async def run() -> None:
    """Main coroutine — initialises all components and starts the scheduler."""
    setup_logging(LOG_DIR, settings.logging.level)
    logger.info("=" * 60)
    logger.info("Trading Bot starting | mode=%s", settings.trading.mode.upper())
    logger.info("Pairs: %s", settings.trading.trading_pairs)
    logger.info("=" * 60)

    # --- Database ---
    db = await init_db(DB_PATH)
    trade_repo = TradeRepository(db)
    pos_repo = PositionRepository(db)
    news_repo = NewsRepository(db)
    ohlcv_repo = OHLCVRepository(db)
    perf_repo = PerformanceRepository(db)
    thesis_repo = ThesisRepository(db)
    decision_repo = DecisionRepository(db)

    # --- Shared state ---
    state = BotState()
    event_bus = EventBus()

    # --- Exchange client ---
    if settings.is_paper:
        exchange = PaperExchangeClient(
            initial_balance_usdt=settings.paper.initial_balance_usdt,
            slippage_pct=settings.paper.slippage_pct,
        )
        # Market data still comes from Binance (read-only, no API key needed for public data)
        market_exchange = BinanceClient()
    else:
        exchange = BinanceClient(
            api_key=settings.exchange.api_key,
            secret=settings.exchange.secret,
        )
        market_exchange = exchange

    # --- Market data ---
    cache = MarketDataCache()
    fetcher = MarketDataFetcher(
        exchange=market_exchange,
        cache=cache,
        event_bus=event_bus,
        ohlcv_repo=ohlcv_repo,
        symbols=settings.trading.trading_pairs,
        timeframe=settings.trading.timeframe,
    )
    await fetcher.seed_from_db()

    # Update paper client prices from initial cache
    if settings.is_paper:
        for symbol in settings.trading.trading_pairs:
            candles = cache.get(symbol, settings.trading.timeframe)
            if candles:
                exchange.update_price(symbol, candles[-1].close)  # type: ignore[union-attr]

    # --- News sources + classifier ---
    news_sources = []
    if settings.news.rss_feed_list:
        news_sources.append(RSSSource(settings.news.rss_feed_list))

    classifier = NewsClassifier()
    news_aggregator = NewsAggregator(news_sources, news_repo, event_bus, classifier)

    # --- Sentiment ---
    claude_analyzer = ClaudeAnalyzer(
        api_key=settings.sentiment.anthropic_api_key,
        news_repo=news_repo,
        state=state,
        routine_model=settings.sentiment.routine_model,
        important_model=settings.sentiment.important_model,
        daily_token_budget=settings.sentiment.daily_token_budget,
    )

    # --- Chief Analyst + Decision Gate ---
    chief_analyst = None
    decision_gate = None
    if settings.analyst.enabled:
        chief_analyst = ChiefAnalyst(
            api_key=settings.sentiment.anthropic_api_key,
            news_repo=news_repo,
            thesis_repo=thesis_repo,
            event_bus=event_bus,
            model=settings.analyst.model,
            thesis_validity_minutes=settings.analyst.thesis_validity_minutes,
            lookback_hours=settings.analyst.lookback_hours,
            max_articles_in_prompt=settings.analyst.max_articles_in_prompt,
        )
        await chief_analyst.hydrate_from_db()
        decision_gate = DecisionGate(
            thesis_provider=chief_analyst,
            decision_repo=decision_repo,
            event_bus=event_bus,
            min_conviction=settings.analyst.min_conviction,
            bias_floor=settings.analyst.bias_floor,
            geopol_panic_threshold=settings.analyst.geopol_panic_threshold,
            risk_off_strong_tech_override=settings.analyst.risk_off_strong_tech_override,
            require_thesis=settings.analyst.require_thesis,
        )

    # --- Strategy ---
    signal_aggregator = SignalAggregator(
        news_repo=news_repo,
        technical_weight=settings.signal.technical_weight,
        sentiment_weight=settings.signal.sentiment_weight,
        buy_threshold=settings.signal.buy_threshold,
        sell_threshold=settings.signal.sell_threshold,
        sentiment_max_age_hours=settings.signal.sentiment_max_age_hours,
        min_sentiment_confidence=settings.signal.min_sentiment_confidence,
    )

    # --- Risk + Execution ---
    risk_manager = RiskManager(
        state=state,
        exchange=exchange,
        daily_loss_limit_pct=settings.trading.daily_loss_limit_pct,
        max_positions=settings.trading.max_positions,
        max_position_pct=settings.trading.max_position_pct,
        max_spread_pct=settings.trading.max_spread_pct,
        max_atr_pct=settings.trading.max_atr_pct,
        stop_loss_pct=settings.trading.stop_loss_pct,
        take_profit_pct=settings.trading.take_profit_pct,
    )
    executor = TradeExecutor(
        exchange=exchange,
        risk_manager=risk_manager,
        state=state,
        trade_repo=trade_repo,
        position_repo=pos_repo,
        event_bus=event_bus,
        decision_repo=decision_repo,
        exchange_id=settings.exchange.id,
        is_paper=settings.is_paper,
    )
    stop_manager = StopManager(
        exchange=exchange,
        state=state,
        position_repo=pos_repo,
        trade_repo=trade_repo,
        event_bus=event_bus,
    )

    # --- Monitoring ---
    health_monitor = HealthMonitor(event_bus)
    telegram = TelegramNotifier(
        token=settings.telegram.bot_token,
        chat_id=settings.telegram.chat_id,
        state=state,
        event_bus=event_bus,
        news_repo=news_repo,
        thesis_repo=thesis_repo,
        decision_repo=decision_repo,
    )
    await telegram.start()

    # --- Event subscriptions ---
    async def _evaluate_symbol(symbol: str) -> None:
        """Run the full signal -> analyst -> executor pipeline for one symbol."""
        candles = cache.get(symbol, settings.trading.timeframe)
        if len(candles) < settings.signal.min_candles:
            return

        if settings.is_paper and candles:
            exchange.update_price(symbol, candles[-1].close)  # type: ignore[union-attr]

        technical = calculate_signals(
            candles,
            rsi_period=settings.signal.rsi_period,
            macd_fast=settings.signal.macd_fast,
            macd_slow=settings.signal.macd_slow,
            macd_signal_period=settings.signal.macd_signal,
            bb_period=settings.signal.bb_period,
            bb_std=settings.signal.bb_std,
            ema_fast=settings.signal.ema_fast,
            ema_slow=settings.signal.ema_slow,
            atr_period=settings.signal.atr_period,
            rsi_weight=settings.signal.rsi_weight,
            macd_weight=settings.signal.macd_weight,
            bb_weight=settings.signal.bollinger_weight,
            ema_weight=settings.signal.ema_weight,
        )
        signal = await signal_aggregator.evaluate(symbol, technical)

        decision = None
        if decision_gate is not None:
            decision = await decision_gate.evaluate(signal)

        await executor.process_signal(signal, technical, decision)

    async def on_candle_updated(event_type: str, data: dict) -> None:
        await _evaluate_symbol(data["symbol"])

    async def on_news_critical(event_type: str, item) -> None:
        """Fast-path triggered by a breaking-news classification.

        Order matters: (1) score the news immediately, (2) refresh the thesis,
        (3) re-evaluate every traded symbol against the new world-view. A
        single critical event should not be allowed to wait for the next
        5-minute sentiment batch tick.
        """
        logger.warning("CRITICAL news fast path triggered: %s", getattr(item, "title", ""))
        try:
            await claude_analyzer.score_pending()
        except Exception as e:
            logger.error("Critical-path sentiment scoring failed: %s", e)
        if chief_analyst is not None:
            try:
                await chief_analyst.refresh(trigger="critical_news")
            except Exception as e:
                logger.error("Critical-path thesis refresh failed: %s", e)
        for sym in settings.trading.trading_pairs:
            try:
                await _evaluate_symbol(sym)
            except Exception as e:
                logger.error("Critical-path re-evaluation failed for %s: %s", sym, e)

    event_bus.subscribe(CANDLE_UPDATED, on_candle_updated)
    event_bus.subscribe(NEWS_CRITICAL, on_news_critical)

    # --- Scheduler ---
    scheduler = AsyncIOScheduler(timezone="UTC")

    # Market data: every 60 seconds
    scheduler.add_job(fetcher.fetch_latest, "interval", seconds=60, id="market_data")

    # News: every 10 minutes
    scheduler.add_job(news_aggregator.fetch_and_publish, "interval",
                      seconds=settings.news.fetch_interval_seconds, id="news")

    # Sentiment scoring: every 5 minutes
    scheduler.add_job(claude_analyzer.score_pending, "interval",
                      seconds=settings.sentiment.batch_window_seconds, id="sentiment")

    # Chief Analyst thesis refresh on a regular cadence
    if chief_analyst is not None:
        scheduler.add_job(
            chief_analyst.refresh, "interval",
            minutes=settings.analyst.refresh_interval_minutes,
            id="analyst_refresh",
            kwargs={"trigger": "scheduled"},
            # Run the first refresh shortly after boot rather than waiting
            # a full interval — gives the operator early visibility.
            next_run_time=None,
        )
        # Morning briefing — sent once per day at the configured UTC hour
        scheduler.add_job(
            telegram.send_daily_briefing, "cron",
            hour=settings.analyst.briefing_hour_utc, minute=0,
            id="morning_briefing",
        )

    # Stop-loss check: every 15 seconds
    scheduler.add_job(stop_manager.check_all, "interval", seconds=15, id="stop_loss")

    # Health check: every 5 minutes
    scheduler.add_job(health_monitor.check, "interval", minutes=5, id="health")

    # Daily reset at 00:01 UTC
    scheduler.add_job(_daily_reset, "cron", hour=0, minute=1, id="daily_reset",
                      args=[state, perf_repo, telegram])

    # Weekly DB maintenance
    scheduler.add_job(lambda: ohlcv_repo.prune_old(days=30), "cron",
                      day_of_week="sun", hour=3, id="db_prune")

    # Periodic GC (once per hour)
    scheduler.add_job(gc.collect, "interval", hours=1, id="gc")

    scheduler.start()
    logger.info("Scheduler started with %d jobs", len(scheduler.get_jobs()))

    # Kick off an initial thesis synthesis in the background. We deliberately
    # don't await it — the bot should start trading on tech-only if the LLM
    # call is slow at boot. By the next CANDLE_UPDATED tick, the thesis is
    # usually ready and the Decision Gate will consult it.
    if chief_analyst is not None:
        asyncio.create_task(chief_analyst.refresh(trigger="bootstrap"))

    # --- Signal handlers ---
    loop = asyncio.get_running_loop()

    def _handle_shutdown():
        logger.info("Shutdown signal received")
        state.shutdown_requested = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _handle_shutdown)

    # --- Main loop ---
    logger.info("Bot is running. Press Ctrl+C to stop.")
    try:
        while not state.shutdown_requested:
            await asyncio.sleep(1)
    finally:
        logger.info("Shutting down...")
        scheduler.shutdown(wait=False)
        await telegram.stop()
        await exchange.close()
        if settings.is_paper:
            await market_exchange.close()
        await close_db(db)
        logger.info("Shutdown complete.")


async def _daily_reset(state: BotState, perf_repo: PerformanceRepository, telegram: TelegramNotifier) -> None:
    """Save daily performance and reset counters."""
    today = date.today().isoformat()
    record = {
        "date": today,
        "realized_pnl": state.daily_realized_pnl,
        "num_trades": state.daily_trade_count,
        "num_wins": state.daily_wins,
        "num_losses": state.daily_losses,
        "trading_mode": "paper" if True else "live",  # simplified
    }
    await perf_repo.upsert_daily(record)

    msg = (
        f"*Daily Summary* — {today}\n"
        f"PnL: `{state.daily_realized_pnl:+.2f} USDT`\n"
        f"Trades: `{state.daily_trade_count}` "
        f"(W: `{state.daily_wins}` / L: `{state.daily_losses}`)"
    )
    await telegram.send(msg)
    state.reset_daily_stats()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
        sys.exit(0)
