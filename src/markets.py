"""Fetch and explore Polymarket markets."""

import requests

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"


def get_active_markets(limit=10):
    """Fetch active, open markets from the Gamma API."""
    response = requests.get(
        f"{GAMMA_URL}/markets",
        params={"limit": limit, "active": "true", "closed": "false"},
    )
    response.raise_for_status()
    return response.json()


def get_market(condition_id: str):
    """Fetch details for a specific market from the CLOB API."""
    response = requests.get(f"{CLOB_URL}/markets/{condition_id}")
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    markets = get_active_markets(limit=10)
    for market in markets:
        question = market.get("question", "Unknown")
        end_date = market.get("endDate", "?")[:10]
        print(f"  {question}")
        print(f"    Ends: {end_date}")
        print()
