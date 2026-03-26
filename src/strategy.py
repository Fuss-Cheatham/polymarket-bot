"""Composite signal strategy for BTC 5-min prediction markets.

Combines 8 weighted indicators into a single directional signal.
Positive score = Up, negative = Down. Confidence = normalized |score|.
"""

from src import config
from src.binance_feed import get_btc_price, get_klines


class Signal:
    """Result of strategy analysis."""

    def __init__(self, direction: str, score: float, confidence: float, breakdown: dict):
        self.direction = direction      # "up" or "down"
        self.score = score              # raw composite score
        self.confidence = confidence    # 0.0 - 1.0
        self.breakdown = breakdown      # per-indicator scores

    def __repr__(self):
        return f"Signal({self.direction}, conf={self.confidence:.1%}, score={self.score:+.2f})"


def _ema(values: list[float], period: int) -> list[float]:
    """Compute EMA over a list of floats."""
    if not values:
        return []
    multiplier = 2.0 / (period + 1)
    ema_vals = [values[0]]
    for v in values[1:]:
        ema_vals.append(v * multiplier + ema_vals[-1] * (1 - multiplier))
    return ema_vals


def _rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute RSI from a list of close prices."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [d if d > 0 else 0 for d in deltas]
    losses = [-d if d < 0 else 0 for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _bollinger_position(closes: list[float], period: int = 20, std_dev: float = 2.0) -> float | None:
    """Return where current price sits in Bollinger Bands: -1 (lower) to +1 (upper)."""
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    variance = sum((x - mean) ** 2 for x in window) / period
    std = variance ** 0.5
    if std == 0:
        return 0.0
    upper = mean + std_dev * std
    lower = mean - std_dev * std
    band_width = upper - lower
    if band_width == 0:
        return 0.0
    return (closes[-1] - lower) / band_width * 2 - 1  # -1 to +1


def analyze(window_open_price: float, tick_prices: list[float] | None = None) -> Signal:
    """Run full composite analysis and return a Signal.

    Args:
        window_open_price: BTC price at the start of the current 5-min window.
        tick_prices: Optional list of 2-second polled prices during the snipe window.
    """
    candles = get_klines(interval="1m", limit=30)
    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]
    current_price = get_btc_price()

    score = 0.0
    breakdown = {}

    # === 1. WINDOW DELTA (weight 5-7) — THE dominant signal ===
    window_pct = (current_price - window_open_price) / window_open_price * 100
    abs_pct = abs(window_pct)

    if abs_pct >= 0.10:
        w = config.WEIGHT_WINDOW_DELTA  # 7
    elif abs_pct >= 0.02:
        w = 5.0
    elif abs_pct >= 0.005:
        w = 3.0
    elif abs_pct >= 0.001:
        w = 1.0
    else:
        w = 0.0

    delta_signal = w if window_pct > 0 else -w if window_pct < 0 else 0
    score += delta_signal
    breakdown["window_delta"] = {"pct": window_pct, "weight": delta_signal}

    # === 2. MICRO MOMENTUM (weight 2) — Last 2 candles direction ===
    if len(closes) >= 3:
        recent_dir = closes[-1] - closes[-3]
        micro = config.WEIGHT_MICRO_MOMENTUM if recent_dir > 0 else -config.WEIGHT_MICRO_MOMENTUM
        score += micro
        breakdown["micro_momentum"] = micro
    else:
        breakdown["micro_momentum"] = 0

    # === 3. ACCELERATION (weight 1.5) — Is momentum building or fading? ===
    if len(closes) >= 4:
        move_recent = closes[-1] - closes[-2]
        move_prior = closes[-3] - closes[-4]
        if move_recent > 0 and move_recent > move_prior:
            accel = config.WEIGHT_ACCELERATION
        elif move_recent < 0 and move_recent < move_prior:
            accel = -config.WEIGHT_ACCELERATION
        else:
            accel = 0
        score += accel
        breakdown["acceleration"] = accel
    else:
        breakdown["acceleration"] = 0

    # === 4. EMA CROSSOVER 9/21 (weight 1) ===
    if len(closes) >= 21:
        ema9 = _ema(closes, 9)
        ema21 = _ema(closes, 21)
        if ema9[-1] > ema21[-1]:
            ema_signal = config.WEIGHT_EMA_CROSS
        elif ema9[-1] < ema21[-1]:
            ema_signal = -config.WEIGHT_EMA_CROSS
        else:
            ema_signal = 0
        score += ema_signal
        breakdown["ema_cross"] = ema_signal
    else:
        breakdown["ema_cross"] = 0

    # === 5. RSI 14-period (weight 1-2) ===
    rsi_val = _rsi(closes, 14)
    if rsi_val is not None:
        if rsi_val > 75:
            rsi_signal = -config.WEIGHT_RSI  # Overbought = bearish
        elif rsi_val < 25:
            rsi_signal = config.WEIGHT_RSI  # Oversold = bullish
        elif rsi_val > 60:
            rsi_signal = -0.5
        elif rsi_val < 40:
            rsi_signal = 0.5
        else:
            rsi_signal = 0
        score += rsi_signal
        breakdown["rsi"] = {"value": rsi_val, "signal": rsi_signal}
    else:
        breakdown["rsi"] = {"value": None, "signal": 0}

    # === 6. VOLUME SURGE (weight 1) ===
    if len(volumes) >= 6:
        recent_vol = sum(volumes[-3:]) / 3
        prior_vol = sum(volumes[-6:-3]) / 3
        if prior_vol > 0 and recent_vol / prior_vol > 1.5:
            # Volume surge confirms current direction
            vol_dir = 1 if closes[-1] > closes[-3] else -1
            vol_signal = vol_dir * config.WEIGHT_VOLUME_SURGE
            score += vol_signal
            breakdown["volume_surge"] = {"ratio": recent_vol / prior_vol, "signal": vol_signal}
        else:
            breakdown["volume_surge"] = {"ratio": recent_vol / prior_vol if prior_vol > 0 else 0, "signal": 0}
    else:
        breakdown["volume_surge"] = {"ratio": 0, "signal": 0}

    # === 7. TICK TREND (weight 2) — Real-time 2-second polling micro-trend ===
    if tick_prices and len(tick_prices) >= 3:
        ups = sum(1 for i in range(1, len(tick_prices)) if tick_prices[i] > tick_prices[i - 1])
        downs = sum(1 for i in range(1, len(tick_prices)) if tick_prices[i] < tick_prices[i - 1])
        total_moves = ups + downs
        tick_move_pct = (tick_prices[-1] - tick_prices[0]) / tick_prices[0] * 100 if tick_prices[0] else 0

        if total_moves > 0 and abs(tick_move_pct) > 0.005:
            consistency = max(ups, downs) / total_moves
            if consistency >= 0.60:
                tick_dir = 1 if ups > downs else -1
                tick_signal = tick_dir * config.WEIGHT_TICK_TREND
                score += tick_signal
                breakdown["tick_trend"] = {"ups": ups, "downs": downs, "consistency": consistency, "signal": tick_signal}
            else:
                breakdown["tick_trend"] = {"ups": ups, "downs": downs, "consistency": consistency, "signal": 0}
        else:
            breakdown["tick_trend"] = {"signal": 0, "reason": "insufficient_move"}
    else:
        breakdown["tick_trend"] = {"signal": 0, "reason": "no_ticks"}

    # === 8. BOLLINGER POSITION (weight 1) — Mean reversion at extremes ===
    bb_pos = _bollinger_position(closes, period=20, std_dev=2.0)
    if bb_pos is not None:
        if bb_pos > 0.9:
            bb_signal = -config.WEIGHT_BOLLINGER  # Near upper band = bearish reversal
        elif bb_pos < 0.1:
            bb_signal = config.WEIGHT_BOLLINGER  # Near lower band = bullish reversal
        else:
            bb_signal = 0
        score += bb_signal
        breakdown["bollinger"] = {"position": bb_pos, "signal": bb_signal}
    else:
        breakdown["bollinger"] = {"position": None, "signal": 0}

    # === Compute confidence ===
    # Divide by 7 — in a 5-min market, window delta dominates, and
    # this makes confidence easier to reach meaningful levels
    confidence = min(abs(score) / 7.0, 1.0)
    direction = "up" if score > 0 else "down"

    return Signal(
        direction=direction,
        score=score,
        confidence=confidence,
        breakdown=breakdown,
    )
