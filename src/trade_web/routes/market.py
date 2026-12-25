"""Market data endpoints (symbols & OHLC candles)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..config import TIMEFRAMES
from ..market_repo import discover_symbols, fetch_candles

router = APIRouter(prefix="/api", tags=["market"])


@router.get("/symbols")
def get_symbols() -> dict[str, Any]:
    return {"symbols": discover_symbols(), "timeframes": list(TIMEFRAMES.keys())}


@router.get("/candles")
def get_candles(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    market: str = Query("crypto", min_length=1, max_length=32),
    source: str = Query("bitstamp", min_length=1, max_length=32),
    tf: str = Query("1m"),
    before: int | None = Query(None, description="Unix timestamp (seconds)"),
    after: int | None = Query(None, description="Unix timestamp (seconds)"),
    limit: int = Query(1500, ge=50, le=5000),
) -> dict[str, Any]:
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    try:
        candles, has_more = fetch_candles(market, source, symbol, tf, before=before, after=after, limit=limit)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "symbol": symbol,
        "market": market,
        "source": source,
        "tf": tf,
        "hasMore": has_more,
        "earliest": candles[0]["time"] if candles else None,
        "latest": candles[-1]["time"] if candles else None,
        "candles": candles,
    }
