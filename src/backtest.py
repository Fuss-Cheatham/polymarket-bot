"""Backtester — simulate the strategy against historical BTC data.

Runs hundreds of 5-min windows in seconds using Binance historical klines.
Supports parameter sweeps to find optimal indicator weights.

Usage:
    python -m src.backtest --hours 24 --mode safe
    python -m src.backtest --hours 72 --sweep
"""

import argparse
import json
import time
from dataclasses import dataclass
from itertools import product

from src.binance_feed import SESSION, BINANCE_US_API, BINANCE_API


# === Historical Data Fetcher ===

def fetch_historical_klines(hours: int = 24, interval: str = "1m") -> list[dict]:
    """Fetch historical 1-min BTC candles from Binance."""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (hours * 3600 * 1000)
    all_candles = []
    cursor = start_ms

    print(f"Fetching {hours}h of {interval} candles...")

    while cursor < end_ms:
        for base in [BINANCE_US_API, BINANCE_API]:
            try:
                resp = SESSION.get(
                    f"{base}/klines",
                    params={
                        "symbol": "BTCUSDT",
                        "interval": interval,
                        "startTime": cursor,
                        "endTime": end_ms,
                        "limit": 1000,
                    },
                    timeout=15,
                )
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception:
                data = []
                continue

        if not data:
            break

        for k in data:
            all_candles.append({
                "open_time": k[0],
                "open": float(k[1]),
                "high": float(k[2]),
                "low": float(k[3]),
                "close": float(k[4]),
                "volume": float(k[5]),
            })

        last_time = data[-1][0]
        if last_time <= cursor:
            break
        cursor = last_time + 1
        time.sleep(0.1)

    # Deduplicate
    seen = set()
    unique = []
    for c in all_candles:
        if c["open_time"] not in seen:
            seen.add(c["open_time"])
            unique.append(c)

    print(f"Fetched {len(unique)} candles ({len(unique) / 60:.1f} hours)")
    return unique


# === Strategy Simulation (Pure — no API calls) ===

def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    m = 2.0 / (period + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(v * m + result[-1] * (1 - m))
    return result


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0) for d in deltas]
    losses = [max(-d, 0) for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))


def _bollinger_position(closes: list[float], period: int = 20) -> float | None:
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    std = (sum((x - mean) ** 2 for x in window) / period) ** 0.5
    if std == 0:
        return 0.0
    upper = mean + 2 * std
    lower = mean - 2 * std
    bw = upper - lower
    return (closes[-1] - lower) / bw * 2 - 1 if bw > 0 else 0.0


def simulate_signal(
    candles_before: list[dict],
    window_open: float,
    window_close: float,
    weights: dict,
) -> tuple[str, float, float]:
    """Simulate the composite signal for a single 5-min window.

    Args:
        candles_before: The 30 1-min candles leading up to T-10s
        window_open: BTC price at window open
        window_close: BTC price at ~T-10s (when we'd trade)

    Returns:
        (direction, confidence, score)
    """
    closes = [c["close"] for c in candles_before]
    volumes = [c["volume"] for c in candles_before]
    current_price = window_close
    score = 0.0

    # 1. Window Delta
    window_pct = (current_price - window_open) / window_open * 100
    abs_pct = abs(window_pct)
    if abs_pct >= 0.10:
        w = weights["window_delta"]
    elif abs_pct >= 0.02:
        w = weights["window_delta"] * 0.71  # ~5/7
    elif abs_pct >= 0.005:
        w = weights["window_delta"] * 0.43  # ~3/7
    elif abs_pct >= 0.001:
        w = weights["window_delta"] * 0.14  # ~1/7
    else:
        w = 0
    score += w if window_pct > 0 else -w if window_pct < 0 else 0

    # 2. Micro Momentum
    if len(closes) >= 3:
        d = closes[-1] - closes[-3]
        score += weights["micro_momentum"] if d > 0 else -weights["micro_momentum"]

    # 3. Acceleration
    if len(closes) >= 4:
        mr = closes[-1] - closes[-2]
        mp = closes[-3] - closes[-4]
        if mr > 0 and mr > mp:
            score += weights["acceleration"]
        elif mr < 0 and mr < mp:
            score -= weights["acceleration"]

    # 4. EMA Cross
    if len(closes) >= 21:
        e9 = _ema(closes, 9)[-1]
        e21 = _ema(closes, 21)[-1]
        if e9 > e21:
            score += weights["ema_cross"]
        elif e9 < e21:
            score -= weights["ema_cross"]

    # 5. RSI
    rsi_val = _rsi(closes, 14)
    if rsi_val is not None:
        if rsi_val > 75:
            score -= weights["rsi"]
        elif rsi_val < 25:
            score += weights["rsi"]
        elif rsi_val > 60:
            score -= 0.5
        elif rsi_val < 40:
            score += 0.5

    # 6. Volume Surge
    if len(volumes) >= 6:
        rv = sum(volumes[-3:]) / 3
        pv = sum(volumes[-6:-3]) / 3
        if pv > 0 and rv / pv > 1.5:
            vd = 1 if closes[-1] > closes[-3] else -1
            score += vd * weights["volume_surge"]

    # 7. Bollinger
    bb = _bollinger_position(closes, 20)
    if bb is not None:
        if bb > 0.9:
            score -= weights["bollinger"]
        elif bb < 0.1:
            score += weights["bollinger"]

    confidence = min(abs(score) / 7.0, 1.0)
    direction = "up" if score > 0 else "down"
    return direction, confidence, score


# === Token Price Model ===

def estimate_token_price(delta_pct: float) -> float:
    d = abs(delta_pct)
    if d < 0.005:
        return 0.50
    elif d < 0.02:
        return 0.55
    elif d < 0.05:
        return 0.65
    elif d < 0.10:
        return 0.80
    elif d < 0.15:
        return 0.92
    return 0.97


# === Backtest Engine ===

@dataclass
class BacktestResult:
    total_trades: int
    wins: int
    losses: int
    win_rate: float
    total_pnl: float
    max_drawdown: float
    final_bankroll: float
    sharpe: float
    weights: dict
    mode: str
    trades: list[dict]


def run_backtest(
    candles: list[dict],
    weights: dict,
    mode: str = "safe",
    starting_bankroll: float = 100.0,
    min_bet: float = 1.0,
    min_confidence: float = 0.0,
    verbose: bool = False,
) -> BacktestResult:
    """Backtest the strategy over historical candles.

    Simulates every 5-min window: uses candles up to T-10s to make a call,
    then checks the actual outcome.
    """
    mode_configs = {
        "safe": {"bet_pct": 0.25, "min_confidence": 0.30},
        "aggressive": {"bet_pct": 1.0, "min_confidence": 0.20},
        "degen": {"bet_pct": 1.0, "min_confidence": 0.0},
    }
    cfg = mode_configs.get(mode, mode_configs["safe"])
    if min_confidence > 0:
        cfg["min_confidence"] = min_confidence

    bankroll = starting_bankroll
    original_bankroll = starting_bankroll
    peak_bankroll = starting_bankroll
    max_drawdown = 0.0
    trades = []
    pnls = []

    # Group candles into 5-min windows
    # Each window starts at a timestamp divisible by 300000ms
    if not candles:
        return BacktestResult(0, 0, 0, 0, 0, 0, bankroll, 0, weights, mode, [])

    first_ts = candles[0]["open_time"]
    # Align to 5-min boundary
    window_start_ms = first_ts - (first_ts % 300000) + 300000

    # Build index: open_time -> candle
    candle_idx = {c["open_time"]: c for c in candles}

    window_count = 0
    wins = 0
    losses = 0

    while window_start_ms < candles[-1]["open_time"] - 300000:
        # Get 5 candles for this window (minutes 0-4)
        window_candles = []
        for m in range(5):
            ts = window_start_ms + m * 60000
            if ts in candle_idx:
                window_candles.append(candle_idx[ts])

        if len(window_candles) < 4:
            window_start_ms += 300000
            continue

        # Window open price = open of first candle
        window_open = window_candles[0]["open"]

        # Price at T-10s = close of 4th candle (minute 3, ~4:50 into window)
        price_at_snipe = window_candles[-2]["close"] if len(window_candles) >= 4 else window_candles[-1]["close"]

        # Actual outcome: close of last candle vs open of first
        actual_close = window_candles[-1]["close"]
        actual_outcome = "up" if actual_close >= window_open else "down"

        # Get 30 candles before the snipe point for TA
        snipe_ts = window_start_ms + 4 * 60000  # minute 4
        lookback_candles = []
        for i in range(30):
            ts = snipe_ts - (30 - i) * 60000
            if ts in candle_idx:
                lookback_candles.append(candle_idx[ts])

        if len(lookback_candles) < 15:
            window_start_ms += 300000
            continue

        # Run strategy
        direction, confidence, score = simulate_signal(
            lookback_candles, window_open, price_at_snipe, weights
        )

        # Check confidence threshold
        if confidence < cfg["min_confidence"]:
            window_start_ms += 300000
            continue

        # Calculate bet size
        if bankroll < min_bet:
            bankroll = starting_bankroll  # Reset for backtest

        if mode == "degen":
            bet = bankroll
        elif mode == "aggressive":
            profits = bankroll - original_bankroll
            bet = max(min_bet, profits) if profits > min_bet else min(bankroll, original_bankroll * 0.25)
        else:
            bet = bankroll * cfg["bet_pct"]
        bet = max(min_bet, min(bet, bankroll))

        # Token price based on delta
        delta_pct = (price_at_snipe - window_open) / window_open * 100
        token_price = estimate_token_price(delta_pct)

        # Resolve
        won = (direction == actual_outcome)
        if won:
            shares = bet / token_price
            payout = shares * 1.0
            pnl = payout - bet
            wins += 1
        else:
            pnl = -bet
            losses += 1

        bankroll += pnl
        pnls.append(pnl)

        # Track drawdown
        if bankroll > peak_bankroll:
            peak_bankroll = bankroll
        dd = (peak_bankroll - bankroll) / peak_bankroll if peak_bankroll > 0 else 0
        if dd > max_drawdown:
            max_drawdown = dd

        trades.append({
            "window_ts": window_start_ms // 1000,
            "direction": direction,
            "outcome": actual_outcome,
            "won": won,
            "confidence": round(confidence, 3),
            "score": round(score, 2),
            "delta_pct": round(delta_pct, 4),
            "token_price": token_price,
            "bet": round(bet, 2),
            "pnl": round(pnl, 2),
            "bankroll": round(bankroll, 2),
        })

        window_count += 1
        window_start_ms += 300000

    total = wins + losses
    win_rate = wins / total if total > 0 else 0

    # Sharpe ratio
    if pnls and len(pnls) > 1:
        import statistics
        mean_pnl = statistics.mean(pnls)
        std_pnl = statistics.stdev(pnls)
        sharpe = (mean_pnl / std_pnl * (len(pnls) ** 0.5)) if std_pnl > 0 else 0
    else:
        sharpe = 0

    return BacktestResult(
        total_trades=total,
        wins=wins,
        losses=losses,
        win_rate=win_rate,
        total_pnl=sum(pnls),
        max_drawdown=max_drawdown,
        final_bankroll=bankroll,
        sharpe=sharpe,
        weights=weights,
        mode=mode,
        trades=trades,
    )


# === Parameter Sweep ===

DEFAULT_WEIGHTS = {
    "window_delta": 7.0,
    "micro_momentum": 2.0,
    "acceleration": 1.5,
    "ema_cross": 1.0,
    "rsi": 1.5,
    "volume_surge": 1.0,
    "bollinger": 1.0,
}

SWEEP_GRID = {
    "window_delta": [5.0, 7.0, 9.0],
    "micro_momentum": [1.0, 2.0, 3.0],
    "acceleration": [0.5, 1.5, 2.5],
    "ema_cross": [0.0, 1.0, 2.0],
    "rsi": [0.5, 1.5, 2.5],
    "volume_surge": [0.0, 1.0, 2.0],
    "bollinger": [0.0, 1.0, 2.0],
}


def parameter_sweep(candles: list[dict], mode: str = "safe", top_n: int = 10) -> list[BacktestResult]:
    """Test all weight combinations and return the top N by P&L."""
    keys = list(SWEEP_GRID.keys())
    combos = list(product(*[SWEEP_GRID[k] for k in keys]))
    total = len(combos)
    print(f"Running {total} parameter combinations...")

    results = []
    for i, values in enumerate(combos):
        weights = dict(zip(keys, values))
        result = run_backtest(candles, weights, mode=mode)
        results.append(result)

        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{total} done...")

    # Sort by win rate first, then P&L
    results.sort(key=lambda r: (r.win_rate, r.total_pnl), reverse=True)
    return results[:top_n]


# === Main ===

def main():
    parser = argparse.ArgumentParser(description="Backtest BTC 5-min strategy")
    parser.add_argument("--hours", type=int, default=24, help="Hours of historical data")
    parser.add_argument("--mode", default="safe", choices=["safe", "aggressive", "degen"])
    parser.add_argument("--sweep", action="store_true", help="Run parameter sweep")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    # Fetch data
    candles = fetch_historical_klines(hours=args.hours)
    if not candles:
        print("No candle data fetched. Exiting.")
        return

    if args.sweep:
        # Parameter sweep
        results = parameter_sweep(candles, mode=args.mode, top_n=10)
        print(f"\n{'=' * 70}")
        print(f"TOP 10 CONFIGURATIONS ({args.mode} mode, {args.hours}h data)")
        print(f"{'=' * 70}")
        for i, r in enumerate(results):
            print(f"\n#{i + 1}: Win Rate: {r.win_rate:.1%} | P&L: ${r.total_pnl:+.2f} | "
                  f"Trades: {r.total_trades} | Sharpe: {r.sharpe:.2f} | "
                  f"Max DD: {r.max_drawdown:.1%}")
            print(f"   Weights: {json.dumps({k: v for k, v in r.weights.items()}, separators=(',', ':'))}")

        # Save best weights
        if results:
            best = results[0]
            print(f"\n{'─' * 50}")
            print(f"BEST CONFIG:")
            print(f"  Win Rate: {best.win_rate:.1%}")
            print(f"  Total P&L: ${best.total_pnl:+.2f}")
            print(f"  Trades: {best.total_trades}")
            print(f"  Weights: {json.dumps(best.weights, indent=2)}")

            with open("best_weights.json", "w") as f:
                json.dump({"weights": best.weights, "win_rate": best.win_rate,
                           "total_pnl": best.total_pnl, "mode": args.mode}, f, indent=2)
            print(f"\nSaved to best_weights.json")
    else:
        # Single backtest with default weights
        result = run_backtest(candles, DEFAULT_WEIGHTS, mode=args.mode, verbose=args.verbose)

        print(f"\n{'=' * 50}")
        print(f"BACKTEST RESULTS ({args.mode} mode, {args.hours}h)")
        print(f"{'=' * 50}")
        print(f"  Trades:       {result.total_trades}")
        print(f"  Wins:         {result.wins}")
        print(f"  Losses:       {result.losses}")
        print(f"  Win Rate:     {result.win_rate:.1%}")
        print(f"  Total P&L:    ${result.total_pnl:+.2f}")
        print(f"  Final Bank:   ${result.final_bankroll:.2f}")
        print(f"  Max Drawdown: {result.max_drawdown:.1%}")
        print(f"  Sharpe Ratio: {result.sharpe:.2f}")

        # Show last 10 trades
        if result.trades:
            print(f"\nLast 10 trades:")
            for t in result.trades[-10:]:
                status = "W" if t["won"] else "L"
                print(f"  [{status}] {t['direction'].upper():>4} | "
                      f"conf={t['confidence']:.0%} | delta={t['delta_pct']:+.3f}% | "
                      f"P&L=${t['pnl']:+.2f} | bank=${t['bankroll']:.2f}")


if __name__ == "__main__":
    main()
