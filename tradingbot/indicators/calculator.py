"""
Technical indicator calculator.

All indicators are computed on-demand from the candle cache and returned
as a normalised TechnicalSignalBundle where every value is in [-1, +1].

-1 = strong bearish signal
 0 = neutral
+1 = strong bullish signal
"""

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pandas_ta as ta

from tradingbot.market_data.models import Candle

logger = logging.getLogger(__name__)


@dataclass
class TechnicalSignalBundle:
    rsi_signal: float      # -1 to +1
    macd_signal: float     # -1 to +1
    bb_signal: float       # -1 to +1
    ema_signal: float      # -1 or +1
    atr: float             # Absolute ATR value (not normalised)
    composite: float       # Weighted composite
    candle_count: int


def candles_to_df(candles: list[Candle]) -> pd.DataFrame:
    """Convert list of Candle objects to a pandas DataFrame."""
    return pd.DataFrame(
        {
            "open": [c.open for c in candles],
            "high": [c.high for c in candles],
            "low": [c.low for c in candles],
            "close": [c.close for c in candles],
            "volume": [c.volume for c in candles],
        }
    )


def _normalise_rsi(rsi: float) -> float:
    """Map RSI [0,100] to [-1, +1]. Oversold → bullish, overbought → bearish."""
    if pd.isna(rsi):
        return 0.0
    # RSI=30 → +1 (oversold, expect bounce), RSI=70 → -1 (overbought, expect drop)
    # RSI=50 → 0 (neutral)
    return (50.0 - rsi) / 50.0


def _normalise_macd(histogram: float, atr: float) -> float:
    """Normalise MACD histogram relative to ATR. Clamp to [-1, +1]."""
    if pd.isna(histogram) or atr == 0:
        return 0.0
    normalised = histogram / atr
    return float(np.clip(normalised, -1.0, 1.0))


def _normalise_bollinger(close: float, upper: float, lower: float) -> float:
    """
    Map price position within Bollinger Bands to [-1, +1].
    At lower band → +1 (oversold), at upper band → -1 (overbought).
    """
    if pd.isna(upper) or pd.isna(lower) or (upper == lower):
        return 0.0
    band_width = upper - lower
    position = (close - lower) / band_width  # 0 = lower band, 1 = upper band
    return float(np.clip(1.0 - 2.0 * position, -1.0, 1.0))


def calculate_signals(
    candles: list[Candle],
    rsi_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal_period: int = 9,
    bb_period: int = 20,
    bb_std: float = 2.0,
    ema_fast: int = 9,
    ema_slow: int = 21,
    atr_period: int = 14,
    rsi_weight: float = 0.25,
    macd_weight: float = 0.30,
    bb_weight: float = 0.25,
    ema_weight: float = 0.20,
) -> TechnicalSignalBundle:
    """Compute all technical signals from a list of candles."""
    if len(candles) < max(rsi_period, macd_slow + macd_signal_period, bb_period, ema_slow, atr_period) + 5:
        logger.debug("Insufficient candles (%d) for indicators", len(candles))
        return TechnicalSignalBundle(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, len(candles))

    df = candles_to_df(candles)
    close = df["close"].iloc[-1]

    # RSI
    rsi_series = df.ta.rsi(length=rsi_period)
    rsi_val = rsi_series.iloc[-1] if rsi_series is not None else float("nan")

    # MACD
    macd_df = df.ta.macd(fast=macd_fast, slow=macd_slow, signal=macd_signal_period)
    hist_col = [c for c in (macd_df.columns if macd_df is not None else []) if "h" in c.lower()]
    macd_hist = macd_df[hist_col[0]].iloc[-1] if hist_col else float("nan")

    # Bollinger Bands
    bb_df = df.ta.bbands(length=bb_period, std=bb_std)
    bb_upper = bb_df.iloc[-1, 0] if bb_df is not None else float("nan")
    bb_lower = bb_df.iloc[-1, 2] if bb_df is not None else float("nan")

    # EMA crossover
    ema_f = df.ta.ema(length=ema_fast)
    ema_s = df.ta.ema(length=ema_slow)
    ema_fast_val = ema_f.iloc[-1] if ema_f is not None else float("nan")
    ema_slow_val = ema_s.iloc[-1] if ema_s is not None else float("nan")

    # ATR (used for normalisation and volatility filter)
    atr_series = df.ta.atr(length=atr_period)
    atr_val = atr_series.iloc[-1] if atr_series is not None else 0.0
    if pd.isna(atr_val):
        atr_val = 0.0

    rsi_sig = _normalise_rsi(rsi_val)
    macd_sig = _normalise_macd(macd_hist, atr_val)
    bb_sig = _normalise_bollinger(close, bb_upper, bb_lower)
    ema_sig = 1.0 if (not pd.isna(ema_fast_val) and not pd.isna(ema_slow_val) and ema_fast_val > ema_slow_val) else -1.0

    composite = (
        rsi_sig * rsi_weight
        + macd_sig * macd_weight
        + bb_sig * bb_weight
        + ema_sig * ema_weight
    )

    logger.debug(
        "Signals rsi=%.2f macd=%.2f bb=%.2f ema=%.2f composite=%.2f",
        rsi_sig, macd_sig, bb_sig, ema_sig, composite,
    )
    return TechnicalSignalBundle(
        rsi_signal=rsi_sig,
        macd_signal=macd_sig,
        bb_signal=bb_sig,
        ema_signal=ema_sig,
        atr=atr_val,
        composite=composite,
        candle_count=len(candles),
    )
