"""Real-time BTC price data from multiple sources.

Tries Binance US first, falls back to CoinGecko, then Coinbase.
"""

import time

import requests

# Binance US (works in the US), regular Binance as fallback
BINANCE_US_API = "https://api.binance.us/api/v3"
BINANCE_API = "https://api.binance.com/api/v3"
COINBASE_API = "https://api.coinbase.com/v2"
COINGECKO_API = "https://api.coingecko.com/api/v3"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "PolymarketBot/1.0"})

# Track which API works
_working_api: str | None = None


def _try_binance_us_price() -> float | None:
    try:
        resp = SESSION.get(f"{BINANCE_US_API}/ticker/price", params={"symbol": "BTCUSDT"}, timeout=5)
        resp.raise_for_status()
        return float(resp.json()["price"])
    except Exception:
        return None


def _try_coinbase_price() -> float | None:
    try:
        resp = SESSION.get(f"{COINBASE_API}/prices/BTC-USD/spot", timeout=5)
        resp.raise_for_status()
        return float(resp.json()["data"]["amount"])
    except Exception:
        return None


def _try_binance_price() -> float | None:
    try:
        resp = SESSION.get(f"{BINANCE_API}/ticker/price", params={"symbol": "BTCUSDT"}, timeout=5)
        resp.raise_for_status()
        return float(resp.json()["price"])
    except Exception:
        return None


def get_btc_price() -> float:
    """Get current BTC/USD price from the best available source."""
    global _working_api

    # Try cached working API first
    sources = [
        ("binance_us", _try_binance_us_price),
        ("coinbase", _try_coinbase_price),
        ("binance", _try_binance_price),
    ]

    # Reorder: put working API first
    if _working_api:
        sources.sort(key=lambda x: 0 if x[0] == _working_api else 1)

    for name, fn in sources:
        price = fn()
        if price is not None:
            _working_api = name
            return price

    raise RuntimeError("All price sources failed")


def _try_binance_us_klines(interval: str, limit: int, **kwargs) -> list | None:
    try:
        params = {"symbol": "BTCUSDT", "interval": interval, "limit": limit, **kwargs}
        resp = SESSION.get(f"{BINANCE_US_API}/klines", params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def _try_binance_klines(interval: str, limit: int, **kwargs) -> list | None:
    try:
        params = {"symbol": "BTCUSDT", "interval": interval, "limit": limit, **kwargs}
        resp = SESSION.get(f"{BINANCE_API}/klines", params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def _get_raw_klines(interval: str, limit: int, **kwargs) -> list:
    """Fetch klines from best available Binance endpoint."""
    for fn in [_try_binance_us_klines, _try_binance_klines]:
        data = fn(interval, limit, **kwargs)
        if data is not None:
            return data
    return []


def get_klines(interval: str = "1m", limit: int = 30) -> list[dict]:
    """Fetch recent BTC/USDT klines.

    Returns list of dicts with: open_time, open, high, low, close, volume.
    """
    raw = _get_raw_klines(interval, limit)
    candles = []
    for k in raw:
        candles.append({
            "open_time": k[0],
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "volume": float(k[5]),
        })
    return candles


def get_window_open_price(window_ts: int) -> float | None:
    """Get BTC price at the start of a 5-min window.

    Tries klines first, falls back to current spot price if the window just started.
    """
    raw = _get_raw_klines("1m", 1, startTime=window_ts * 1000)
    if raw:
        return float(raw[0][1])  # open price

    # Fallback: if window just started, use current price
    now = time.time()
    if now - window_ts < 30:
        return get_btc_price()

    return None


def get_window_result(window_ts: int) -> str | None:
    """Check if BTC went up or down during a 5-min window.

    Returns 'up', 'down', or None if data not yet available.
    """
    end_ts = window_ts + 300
    now = time.time()
    if now < end_ts + 5:
        return None

    raw = _get_raw_klines("1m", 10, startTime=window_ts * 1000, endTime=end_ts * 1000)
    if len(raw) < 2:
        # Fallback: compare open of first minute vs current price
        if raw:
            open_price = float(raw[0][1])
            current = get_btc_price()
            return "up" if current >= open_price else "down"
        return None

    open_price = float(raw[0][1])
    close_price = float(raw[-1][4])

    if close_price >= open_price:
        return "up"
    return "down"
