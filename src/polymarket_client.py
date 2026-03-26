"""Polymarket API client — market discovery, pricing, and order execution."""

import json
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.config import CLOB_API, GAMMA_API, POLY_API_KEY, POLY_API_SECRET, POLY_API_PASSPHRASE, POLY_PRIVATE_KEY


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=0.1, status_forcelist=[429, 500, 502, 503, 504])
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=retry)
    session.mount("https://", adapter)
    session.headers.update({"User-Agent": "PolymarketBot/1.0", "Accept": "application/json"})
    return session


SESSION = _build_session()


# === Market Discovery ===

def get_current_window_ts() -> int:
    """Get the Unix timestamp of the current 5-min window."""
    now = int(time.time())
    return now - (now % 300)


def get_market_slug(window_ts: int) -> str:
    """Deterministic slug for a BTC 5-min market."""
    return f"btc-updown-5m-{window_ts}"


def get_market(window_ts: int) -> dict | None:
    """Fetch a BTC 5-min market by its window timestamp.

    Returns dict with: slug, up_token_id, down_token_id, up_price, down_price,
    closed, outcome, accepting_orders.
    """
    slug = get_market_slug(window_ts)
    try:
        resp = SESSION.get(f"{GAMMA_API}/events", params={"slug": slug}, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if not data:
            return None

        event = data[0]
        markets = event.get("markets", [])
        if not markets:
            return None

        m = markets[0]
        token_ids = json.loads(m.get("clobTokenIds", "[]"))
        prices = json.loads(m.get("outcomePrices", "[0.5, 0.5]"))

        up_token = token_ids[0] if len(token_ids) > 0 else None
        down_token = token_ids[1] if len(token_ids) > 1 else None
        up_price = float(prices[0]) if prices else 0.5
        down_price = float(prices[1]) if len(prices) > 1 else 0.5

        # Determine outcome
        outcome = None
        is_closed = m.get("closed", False)
        if is_closed and (up_price > 0.99 or down_price > 0.99):
            outcome = "up" if up_price > 0.99 else "down"

        return {
            "slug": slug,
            "timestamp": window_ts,
            "up_token_id": up_token,
            "down_token_id": down_token,
            "up_price": up_price,
            "down_price": down_price,
            "closed": is_closed,
            "outcome": outcome,
            "accepting_orders": m.get("acceptingOrders", False),
            "volume": event.get("volume", 0),
        }
    except Exception as e:
        print(f"[polymarket] Error fetching {slug}: {e}")
        return None


def get_orderbook(token_id: str) -> dict:
    """Get order book for a token."""
    try:
        resp = SESSION.get(f"{CLOB_API}/book", params={"token_id": token_id}, timeout=5)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"[polymarket] Error fetching orderbook: {e}")
        return {}


# === Token Pricing ===

def estimate_token_price(window_delta_pct: float) -> float:
    """Estimate token price based on BTC delta from window open.

    Reflects how the market prices certainty. Used for dry-run simulation.
    """
    d = abs(window_delta_pct)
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
    else:
        return 0.97


# === Order Execution ===

def place_order(token_id: str, amount_usd: float, side: str = "BUY") -> dict | None:
    """Place a Fill-or-Kill market buy order via the CLOB API.

    Requires API credentials in .env. Returns order response or None on failure.
    """
    if not POLY_API_KEY:
        print("[polymarket] No API credentials — cannot place live orders.")
        return None

    try:
        from py_clob_client.client import ClobClient
        from py_clob_client.clob_types import OrderArgs, OrderType

        client = ClobClient(
            CLOB_API,
            key=POLY_PRIVATE_KEY,
            chain_id=137,  # Polygon
            signature_type=1,
            funder=POLY_FUNDER_ADDRESS if POLY_FUNDER_ADDRESS else None,
        )
        client.set_api_creds(client.create_or_derive_api_creds())

        # Build FOK market buy order
        order_args = OrderArgs(
            token_id=token_id,
            price=0.99,  # Max price we'll pay (FOK will fill at market)
            size=amount_usd / 0.99,  # Convert USD to shares
        )
        signed_order = client.create_order(order_args)
        resp = client.post_order(signed_order, OrderType.FOK)
        print(f"[polymarket] Order placed: {resp}")
        return resp
    except Exception as e:
        print(f"[polymarket] Order failed: {e}")
        return None


def place_limit_order(token_id: str, price: float, amount_usd: float) -> dict | None:
    """Place a GTC limit buy as fallback when no market liquidity."""
    if not POLY_API_KEY:
        print("[polymarket] No API credentials — cannot place live orders.")
        return None

    try:
        from py_clob_client.client import ClobClient
        from py_clob_client.clob_types import OrderArgs, OrderType

        client = ClobClient(
            CLOB_API,
            key=POLY_PRIVATE_KEY,
            chain_id=137,
            signature_type=1,
            funder=POLY_FUNDER_ADDRESS if POLY_FUNDER_ADDRESS else None,
        )
        client.set_api_creds(client.create_or_derive_api_creds())

        order_args = OrderArgs(
            token_id=token_id,
            price=price,
            size=amount_usd / price,
        )
        signed_order = client.create_order(order_args)
        resp = client.post_order(signed_order, OrderType.GTC)
        print(f"[polymarket] Limit order placed at ${price}: {resp}")
        return resp
    except Exception as e:
        print(f"[polymarket] Limit order failed: {e}")
        return None
