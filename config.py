"""
Central configuration for the trading bot.

Secrets (API keys, tokens) live in .env — never in this file.
All business logic parameters are defined here as typed defaults
and can be overridden via environment variables prefixed with BOT_.
"""

from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "tradingbot.db"


class ExchangeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EXCHANGE_", env_file=".env", extra="ignore")

    id: str = "binance"
    api_key: str = ""
    secret: str = ""
    # Binance spot, not futures
    default_type: str = "spot"


class TradingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_TRADING_", env_file=".env", extra="ignore")

    # Comma-separated list of trading pairs, e.g. "BTC/USDT,ETH/USDT"
    pairs: str = "BTC/USDT,ETH/USDT"
    timeframe: str = "1m"          # OHLCV candle timeframe
    mode: str = "paper"            # "paper" or "live" (set via TRADING_MODE in .env)

    # Position sizing
    max_position_pct: float = 0.05   # Max 5% of portfolio per position
    max_positions: int = 3           # Max concurrent open positions

    # Risk thresholds
    stop_loss_pct: float = 0.02      # 2% stop-loss below entry
    take_profit_pct: float = 0.04    # 4% take-profit above entry
    daily_loss_limit_pct: float = 0.05  # Pause trading if daily loss > 5%
    max_spread_pct: float = 0.003    # Max acceptable bid-ask spread (0.3%)
    max_atr_pct: float = 0.05        # Don't enter if ATR > 5% of price

    @property
    def trading_pairs(self) -> list[str]:
        return [p.strip() for p in self.pairs.split(",") if p.strip()]


class SignalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_SIGNAL_", env_file=".env", extra="ignore")

    # Aggregate signal threshold to trigger a trade
    buy_threshold: float = 0.60
    sell_threshold: float = -0.60

    # Weight split between technical and sentiment
    technical_weight: float = 0.65
    sentiment_weight: float = 0.35

    # Within technical signals
    rsi_weight: float = 0.25
    macd_weight: float = 0.30
    bollinger_weight: float = 0.25
    ema_weight: float = 0.20

    # Indicator periods
    rsi_period: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    bb_period: int = 20
    bb_std: float = 2.0
    ema_fast: int = 9
    ema_slow: int = 21
    atr_period: int = 14

    # Sentiment staleness: ignore sentiment older than this many hours
    sentiment_max_age_hours: float = 2.0
    min_sentiment_confidence: float = 0.5

    # Minimum number of candles required before evaluating
    min_candles: int = 50


class NewsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_NEWS_", env_file=".env", extra="ignore")

    fetch_interval_seconds: int = 600   # 10 minutes
    # RSS feeds — pipe-separated in env, list here
    # Grouped by category: Crypto | Macro/Finance | Geopolitik
    rss_feeds: str = (
        # --- Crypto News ---
        "https://www.coindesk.com/arc/outboundfeeds/rss/|"
        "https://cointelegraph.com/rss|"
        "https://decrypt.co/feed|"
        "https://www.theblock.co/rss.xml|"
        "https://cryptoslate.com/feed/|"
        "https://beincrypto.com/feed/|"
        "https://www.newsbtc.com/feed/|"
        "https://bitcoinist.com/feed/|"
        "https://feeds.bloomberg.com/crypto/news.rss|"
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114|"
        # --- Makro & Finanzen ---
        "https://feeds.bloomberg.com/markets/news.rss|"
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258|"
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664|"
        "https://finance.yahoo.com/news/rssindex|"
        "https://seekingalpha.com/feed.xml|"
        "https://www.ft.com/markets?format=rss|"
        "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml|"
        # --- Geopolitik & Weltgeschehen ---
        "https://feeds.bbci.co.uk/news/world/rss.xml|"
        "https://feeds.bbci.co.uk/news/business/rss.xml|"
        "https://www.theguardian.com/world/rss|"
        "https://www.theguardian.com/business/rss|"
        "https://www.aljazeera.com/xml/rss/all.xml|"
        "https://rss.nytimes.com/services/xml/rss/nyt/World.xml|"
        # --- Zentralbanken & Regulierung ---
        "https://www.federalreserve.gov/feeds/press_all.xml"
    )

    model_config = SettingsConfigDict(
        env_prefix="BOT_NEWS_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    @property
    def rss_feed_list(self) -> list[str]:
        return [f.strip() for f in self.rss_feeds.split("|") if f.strip()]


class SentimentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_SENTIMENT_", env_file=".env", extra="ignore")

    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    # Model used for routine scoring (cheap, fast)
    routine_model: str = "claude-haiku-4-5-20251001"
    # Model for high-importance articles flagged by CryptoPanic
    important_model: str = "claude-sonnet-4-6"
    # Maximum daily token budget before falling back to neutral (0.0)
    daily_token_budget: int = 150_000
    # Batch window: accumulate news items for this many seconds before scoring
    batch_window_seconds: int = 300   # 5 minutes

    model_config = SettingsConfigDict(
        env_prefix="BOT_SENTIMENT_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )


class AnalystSettings(BaseSettings):
    """Chief Analyst + Decision Gate configuration."""

    model_config = SettingsConfigDict(env_prefix="BOT_ANALYST_", env_file=".env", extra="ignore")

    # Master switch — set BOT_ANALYST_ENABLED=false to fall back to the
    # legacy "tech + sentiment only" pipeline (no thesis, no veto layer).
    enabled: bool = True

    # Thesis refresh cadence (a fresh thesis is also generated immediately
    # when a NEWS_CRITICAL event fires; this is the floor cadence).
    refresh_interval_minutes: int = 30

    # How long a thesis is treated as "active" before being considered stale.
    thesis_validity_minutes: int = 60

    # Lookback window of classified news fed into each synthesis call.
    lookback_hours: float = 6.0

    # Max number of articles passed to the model per synthesis (cost control).
    max_articles_in_prompt: int = 35

    # Claude model used for thesis synthesis (Sonnet is the right tier here).
    model: str = "claude-sonnet-4-6"

    # Pre-trade veto thresholds — see DecisionGate for semantics.
    min_conviction: float = 0.35
    bias_floor: float = 0.20
    geopol_panic_threshold: float = 8.0
    risk_off_strong_tech_override: float = 0.85

    # If True, no thesis -> BUY signals are vetoed (instead of fallback).
    require_thesis: bool = False

    # Morning briefing time (UTC hour 0-23).
    briefing_hour_utc: int = 8


class TelegramSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TELEGRAM_", env_file=".env", extra="ignore")

    bot_token: str = ""
    chat_id: str = ""
    enabled: bool = True


class PaperTradingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_PAPER_", env_file=".env", extra="ignore")

    initial_balance_usdt: float = 10_000.0  # Simulated starting capital
    slippage_pct: float = 0.001             # 0.1% simulated slippage


class LoggingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_LOG_", env_file=".env", extra="ignore")

    level: str = "INFO"


# ---------------------------------------------------------------------------
# Top-level accessor — import this in other modules
# ---------------------------------------------------------------------------

class Settings:
    """Aggregated settings object. Instantiated once at startup."""

    def __init__(self):
        self.exchange = ExchangeSettings()
        self.trading = TradingSettings()
        self.signal = SignalSettings()
        self.news = NewsSettings()
        self.sentiment = SentimentSettings()
        self.analyst = AnalystSettings()
        self.telegram = TelegramSettings()
        self.paper = PaperTradingSettings()
        self.logging = LoggingSettings()

        # Override trading mode from top-level TRADING_MODE env var
        import os
        mode = os.getenv("TRADING_MODE", "").lower()
        if mode in ("paper", "live"):
            self.trading.mode = mode

    @property
    def is_paper(self) -> bool:
        return self.trading.mode == "paper"


settings = Settings()
