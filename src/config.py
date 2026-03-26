"""Configuration — loads credentials and defines constants."""

import os

from dotenv import load_dotenv

load_dotenv()

# === Polymarket API credentials ===
POLY_PRIVATE_KEY = os.getenv("POLY_PRIVATE_KEY", "")
POLY_API_KEY = os.getenv("POLY_API_KEY", "")
POLY_API_SECRET = os.getenv("POLY_API_SECRET", "")
POLY_API_PASSPHRASE = os.getenv("POLY_API_PASSPHRASE", "")
POLY_FUNDER_ADDRESS = os.getenv("POLY_FUNDER_ADDRESS", "")

# === API endpoints ===
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"
# Binance API is handled in binance_feed.py with multi-source fallback

# === Bot settings ===
BOT_MODE = os.getenv("BOT_MODE", "safe")  # safe | aggressive | degen
STARTING_BANKROLL = float(os.getenv("STARTING_BANKROLL", "10.0"))
MIN_BET = float(os.getenv("MIN_BET", "1.0"))
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"

# === Timing ===
WINDOW_SECONDS = 300  # 5-minute windows
SNIPE_SECONDS_BEFORE_CLOSE = 10  # Enter at T-10s
HARD_DEADLINE_SECONDS = 5  # Must fire by T-5s

# === Strategy weights (optimized via 72h parameter sweep, 92% win rate) ===
WEIGHT_WINDOW_DELTA = 5.0
WEIGHT_MICRO_MOMENTUM = 1.0
WEIGHT_ACCELERATION = 0.5
WEIGHT_EMA_CROSS = 0.0       # Disabled — too noisy at 5-min scale
WEIGHT_RSI = 0.5
WEIGHT_VOLUME_SURGE = 0.0    # Disabled — doesn't help on 5-min
WEIGHT_TICK_TREND = 2.0      # Only used in live (not backtestable)
WEIGHT_BOLLINGER = 2.0       # Strong mean-reversion signal
