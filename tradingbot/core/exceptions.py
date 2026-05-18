"""Custom exception hierarchy for the trading bot."""


class TradingBotError(Exception):
    """Base exception for all trading bot errors."""


# Exchange errors
class ExchangeError(TradingBotError):
    """Base class for exchange-related errors."""


class ExchangeConnectionError(ExchangeError):
    """Failed to connect to exchange."""


class ExchangeRateLimitError(ExchangeError):
    """Exchange rate limit exceeded."""


class OrderPlacementError(ExchangeError):
    """Failed to place an order."""


class InsufficientFundsError(ExchangeError):
    """Insufficient funds to place order."""


# Risk errors
class RiskError(TradingBotError):
    """Base class for risk management errors."""


class DailyLossLimitError(RiskError):
    """Daily loss limit has been reached."""


class PositionLimitError(RiskError):
    """Maximum number of concurrent positions reached."""


class PositionSizeError(RiskError):
    """Calculated position size is invalid."""


class VolatilityError(RiskError):
    """Volatility is too high to safely enter a position."""


class SpreadError(RiskError):
    """Bid-ask spread is too wide."""


# Data errors
class DataError(TradingBotError):
    """Base class for data-related errors."""


class InsufficientDataError(DataError):
    """Not enough data to compute indicators."""


class StaleDataError(DataError):
    """Market data is too old to be reliable."""


# News / Sentiment errors
class NewsError(TradingBotError):
    """Base class for news-related errors."""


class SentimentError(TradingBotError):
    """Base class for sentiment analysis errors."""


class SentimentBudgetExceededError(SentimentError):
    """Daily Claude API token budget exceeded."""


# Database errors
class DatabaseError(TradingBotError):
    """Base class for database errors."""


class DatabaseWriteError(DatabaseError):
    """Failed to write to the database — trading will be halted."""


# Configuration errors
class ConfigurationError(TradingBotError):
    """Invalid or missing configuration."""


# Shutdown signal
class GracefulShutdown(TradingBotError):
    """Raised to trigger a clean shutdown of the bot."""
