"""Application configuration, paths, and timeframe definitions."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
PARQUET_DIR = DATA_DIR / "parquet"
MARKET_DB_PATH = DATA_DIR / "market.duckdb"

# Maps API timeframe key -> (parquet directory name, duration in seconds)
TIMEFRAMES: dict[str, tuple[str, int]] = {
    "1m": ("1m", 60),
    "5m": ("5m", 300),
    "15m": ("15m", 900),
    "1h": ("1h", 3600),
    "4h": ("4h", 14400),
    "1d": ("D", 86400),
    "1w": ("W", 604800),
    "1M": ("M", 2592000),
}

SESSION_COOKIE = "trade_owner_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 14  # 14 days

SECRET_KEY = os.environ.get("TRADE_SECRET_KEY") or secrets.token_hex(32)
ADMIN_PASSWORD = os.environ.get("TRADE_ADMIN_PASSWORD") or ""
