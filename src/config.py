import os
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("POLYMARKET_API_KEY")
SECRET = os.getenv("POLYMARKET_SECRET")
PASSPHRASE = os.getenv("POLYMARKET_PASSPHRASE")
PRIVATE_KEY = os.getenv("PRIVATE_KEY")

# Polymarket CLOB API base URL
CLOB_URL = "https://clob.polymarket.com"
