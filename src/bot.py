"""Main trading engine — timing, analysis, execution, and bankroll management.

Usage:
    python -m src.bot --dry-run --mode safe
    python -m src.bot --dry-run --mode aggressive
    python -m src.bot --dry-run --mode degen
    python -m src.bot --mode safe              # LIVE TRADING (requires API keys)
    python -m src.bot --dry-run --max-trades 20
"""

import argparse
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from src import config
from src.binance_feed import get_btc_price, get_window_open_price, get_window_result
from src.polymarket_client import (
    estimate_token_price,
    get_current_window_ts,
    get_market,
    place_limit_order,
    place_order,
)
from src.strategy import Signal, analyze


# === Trade Record ===

@dataclass
class Trade:
    timestamp: int
    direction: str
    amount: float
    entry_price: float
    confidence: float
    score: float
    mode: str
    paper: bool
    outcome: str | None = None
    won: bool | None = None
    pnl: float = 0.0
    window_delta_pct: float = 0.0


# === Bankroll Management ===

MODE_CONFIG = {
    "safe": {"bet_pct": 0.25, "min_confidence": 0.30},
    "aggressive": {"bet_pct": 1.0, "min_confidence": 0.20},  # Only bets profits after first trade
    "degen": {"bet_pct": 1.0, "min_confidence": 0.0},
}


def calculate_bet_size(bankroll: float, mode: str, original_bankroll: float) -> float:
    """Calculate bet size based on mode and bankroll."""
    cfg = MODE_CONFIG[mode]
    if mode == "aggressive":
        # Risk only profits (bankroll - original), or original on first trade
        profits = bankroll - original_bankroll
        if profits > config.MIN_BET:
            return profits
        return min(bankroll, original_bankroll * cfg["bet_pct"])
    elif mode == "degen":
        return bankroll  # ALL IN
    else:  # safe
        return bankroll * cfg["bet_pct"]


# === Core Trading Loop ===

def wait_for_snipe_window(window_ts: int) -> float:
    """Sleep until T-10 seconds before window close. Returns seconds remaining."""
    close_time = window_ts + config.WINDOW_SECONDS
    target = close_time - config.SNIPE_SECONDS_BEFORE_CLOSE
    now = time.time()
    wait = target - now
    if wait > 0:
        print(f"  Sleeping {wait:.0f}s until snipe window (T-{config.SNIPE_SECONDS_BEFORE_CLOSE}s)...")
        time.sleep(wait)
    return close_time - time.time()


def run_snipe_loop(window_open_price: float, window_ts: int, mode: str) -> Signal:
    """Poll every 2 seconds during the snipe window, tracking best signal.

    Returns the best signal seen, or fires early on a spike.
    """
    close_time = window_ts + config.WINDOW_SECONDS
    hard_deadline = close_time - config.HARD_DEADLINE_SECONDS
    min_confidence = MODE_CONFIG[mode]["min_confidence"]

    tick_prices: list[float] = []
    best_signal: Signal | None = None
    prev_score: float | None = None

    while time.time() < hard_deadline:
        # Collect tick
        try:
            price = get_btc_price()
            tick_prices.append(price)
        except Exception:
            pass

        # Run analysis
        try:
            signal = analyze(window_open_price, tick_prices)
        except Exception as e:
            print(f"  [!] Analysis error: {e}")
            time.sleep(2)
            continue

        # Track best signal
        if best_signal is None or abs(signal.score) > abs(best_signal.score):
            best_signal = signal

        # Spike detection: score jumped >= 1.5 between checks
        if prev_score is not None and abs(signal.score - prev_score) >= 1.5:
            print(f"  [SPIKE] Score jumped {prev_score:+.2f} -> {signal.score:+.2f} — firing!")
            return signal

        # Confidence threshold met
        if signal.confidence >= min_confidence and abs(signal.score) > 0:
            print(f"  Signal: {signal} — firing!")
            return signal

        prev_score = signal.score
        time.sleep(2)

    # Hard deadline — use best signal we've seen
    if best_signal is None:
        best_signal = analyze(window_open_price, tick_prices)
    print(f"  [DEADLINE] Using best signal: {best_signal}")
    return best_signal


def execute_trade(
    signal: Signal,
    market: dict,
    bet_amount: float,
    dry_run: bool,
    window_delta_pct: float,
) -> Trade | None:
    """Place the trade (live or simulated)."""
    token_id = market["up_token_id"] if signal.direction == "up" else market["down_token_id"]

    if not token_id:
        print("  [!] No token ID available — skipping.")
        return None

    if dry_run:
        # Simulate: use delta-based pricing
        entry_price = estimate_token_price(window_delta_pct)
        print(f"  [DRY RUN] Would buy {signal.direction.upper()} @ ${entry_price:.2f} for ${bet_amount:.2f}")
    else:
        # Live: FOK market buy
        entry_price = market["up_price"] if signal.direction == "up" else market["down_price"]
        resp = place_order(token_id, bet_amount)
        if resp is None:
            # Fallback: limit order at $0.95
            resp = place_limit_order(token_id, 0.95, bet_amount)
        if resp is None:
            print("  [!] Order failed — skipping.")
            return None
        print(f"  [LIVE] Bought {signal.direction.upper()} @ ~${entry_price:.2f} for ${bet_amount:.2f}")

    return Trade(
        timestamp=market["timestamp"],
        direction=signal.direction,
        amount=bet_amount,
        entry_price=entry_price,
        confidence=signal.confidence,
        score=signal.score,
        mode=config.BOT_MODE,
        paper=dry_run,
        window_delta_pct=window_delta_pct,
    )


def resolve_trade(trade: Trade) -> Trade:
    """Wait for window to close and check the outcome."""
    close_time = trade.timestamp + config.WINDOW_SECONDS
    now = time.time()
    if now < close_time:
        wait = close_time - now + 5  # Wait for window to close + buffer
        print(f"  Waiting {wait:.0f}s for resolution...")
        time.sleep(wait)

    # Check result via Binance
    for attempt in range(5):
        result = get_window_result(trade.timestamp)
        if result:
            break
        time.sleep(3)

    if result is None:
        print("  [!] Could not determine outcome from Binance.")
        return trade

    trade.outcome = result
    trade.won = (trade.direction == result)

    if trade.won:
        shares = trade.amount / trade.entry_price
        payout = shares * 1.0  # $1 per share on win
        trade.pnl = payout - trade.amount
    else:
        trade.pnl = -trade.amount

    status = "WIN" if trade.won else "LOSS"
    print(f"  [{status}] Outcome: {result.upper()} | P&L: ${trade.pnl:+.2f}")
    return trade


# === Main Loop ===

def run(dry_run: bool = True, mode: str = "safe", max_trades: int = 0, once: bool = False):
    """Main bot loop."""
    print("=" * 60)
    print(f"  POLYMARKET BTC 5-MIN BOT")
    print(f"  Mode: {mode.upper()} | Dry Run: {dry_run}")
    print(f"  Bankroll: ${config.STARTING_BANKROLL:.2f} | Min Bet: ${config.MIN_BET:.2f}")
    print("=" * 60)

    bankroll = config.STARTING_BANKROLL
    original_bankroll = bankroll
    trades: list[Trade] = []
    wins = 0
    losses = 0

    trade_count = 0
    log_path = Path("trades.jsonl")

    while True:
        # Check bankroll
        if bankroll < config.MIN_BET:
            print(f"\n[!] Bankroll ${bankroll:.2f} below minimum ${config.MIN_BET:.2f}.")
            if dry_run:
                print("  Resetting bankroll for dry run...")
                bankroll = config.STARTING_BANKROLL
            else:
                print("  Stopping.")
                break

        # Check max trades
        if max_trades > 0 and trade_count >= max_trades:
            print(f"\n[!] Reached max trades ({max_trades}). Stopping.")
            break

        # Find current window
        window_ts = get_current_window_ts()
        close_time = window_ts + config.WINDOW_SECONDS
        now = time.time()
        remaining = close_time - now

        print(f"\n{'─' * 50}")
        print(f"  Window: {datetime.fromtimestamp(window_ts, tz=timezone.utc).strftime('%H:%M:%S')} UTC")
        print(f"  Time remaining: {remaining:.0f}s")
        print(f"  Bankroll: ${bankroll:.2f} | W/L: {wins}/{losses}")

        # If too early in the window, skip to next
        if remaining > config.SNIPE_SECONDS_BEFORE_CLOSE + 30:
            # Wait for snipe window
            pass
        elif remaining < config.HARD_DEADLINE_SECONDS:
            # Too late for this window, wait for next
            next_window = window_ts + config.WINDOW_SECONDS
            wait = next_window - now + 1
            print(f"  Too late for this window. Waiting {wait:.0f}s for next...")
            time.sleep(wait)
            continue

        # Get window open price from Binance
        window_open_price = get_window_open_price(window_ts)
        if window_open_price is None:
            print("  [!] Could not get window open price. Skipping...")
            time.sleep(10)
            continue

        print(f"  BTC open: ${window_open_price:,.2f}")

        # Fetch market info
        market = get_market(window_ts)
        if market is None:
            print("  [!] Market not found on Polymarket. Skipping...")
            time.sleep(10)
            continue

        if market["closed"]:
            print("  Market already closed. Waiting for next window...")
            time.sleep(max(0, close_time - time.time()) + 1)
            continue

        print(f"  Market: {market['slug']}")
        print(f"  Prices — Up: ${market['up_price']:.2f} | Down: ${market['down_price']:.2f}")

        # Wait for snipe window
        wait_for_snipe_window(window_ts)

        # Run analysis loop
        print("  Running analysis...")
        signal = run_snipe_loop(window_open_price, window_ts, mode)

        # Calculate bet size
        bet_amount = calculate_bet_size(bankroll, mode, original_bankroll)
        bet_amount = max(config.MIN_BET, min(bet_amount, bankroll))

        # Current price delta
        current_price = get_btc_price()
        window_delta_pct = (current_price - window_open_price) / window_open_price * 100

        # Execute
        trade = execute_trade(signal, market, bet_amount, dry_run, window_delta_pct)
        if trade is None:
            time.sleep(5)
            continue

        # Resolve
        trade = resolve_trade(trade)
        trades.append(trade)
        trade_count += 1

        # Update bankroll
        bankroll += trade.pnl
        if trade.won:
            wins += 1
        elif trade.won is False:
            losses += 1

        # Log trade
        with open(log_path, "a") as f:
            f.write(json.dumps(asdict(trade)) + "\n")

        # Summary
        total_pnl = sum(t.pnl for t in trades)
        win_rate = wins / (wins + losses) * 100 if (wins + losses) > 0 else 0
        print(f"\n  === Session: {wins}W/{losses}L ({win_rate:.0f}%) | Total P&L: ${total_pnl:+.2f} | Bankroll: ${bankroll:.2f} ===")

        if once:
            break

        # Brief pause before next cycle
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description="Polymarket BTC 5-Min Trading Bot")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Simulate trades (default: true)")
    parser.add_argument("--live", action="store_true", help="Enable live trading (overrides --dry-run)")
    parser.add_argument("--mode", choices=["safe", "aggressive", "degen"], default="safe")
    parser.add_argument("--max-trades", type=int, default=0, help="Stop after N trades (0 = unlimited)")
    parser.add_argument("--once", action="store_true", help="Run a single trade cycle")
    args = parser.parse_args()

    dry_run = not args.live
    run(dry_run=dry_run, mode=args.mode, max_trades=args.max_trades, once=args.once)


if __name__ == "__main__":
    main()
