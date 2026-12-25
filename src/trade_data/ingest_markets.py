"""Forex majors, Commodities, and Indices pure-OHLC ingestion via Yahoo Finance."""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path

from trade_data.db import (
    DEFAULT_DB_PATH,
    PARQUET_DIR,
    export_all_parquet,
    export_recent_parquet,
    get_connection,
    init_schema,
    refresh_sync_state,
    upsert_tf_candles,
)
from trade_data.yahoo import YahooClient, aggregate_4h_from_1h

SOURCE = "yahoo"


@dataclass(frozen=True)
class MarketSpec:
    market: str      # 'forex' | 'commodity' | 'index'
    symbol: str      # Canonical DB symbol
    yf_symbol: str   # Yahoo Finance ticker


MARKET_SPECS: list[MarketSpec] = [
    # Major Forex pairs (7)
    MarketSpec("forex", "EURUSD", "EURUSD=X"),
    MarketSpec("forex", "GBPUSD", "GBPUSD=X"),
    MarketSpec("forex", "USDJPY", "USDJPY=X"),
    MarketSpec("forex", "USDCHF", "USDCHF=X"),
    MarketSpec("forex", "USDCAD", "USDCAD=X"),
    MarketSpec("forex", "AUDUSD", "AUDUSD=X"),
    MarketSpec("forex", "NZDUSD", "NZDUSD=X"),
    # Commodities (5)
    MarketSpec("commodity", "XAUUSD", "GC=F"),
    MarketSpec("commodity", "XAGUSD", "SI=F"),
    MarketSpec("commodity", "USOIL", "CL=F"),
    MarketSpec("commodity", "UKOIL", "BZ=F"),
    MarketSpec("commodity", "NATGAS", "NG=F"),
    # Indices (5)
    MarketSpec("index", "SPX500", "^GSPC"),
    MarketSpec("index", "NDX100", "^NDX"),
    MarketSpec("index", "US30", "^DJI"),
    MarketSpec("index", "DE40", "^GDAXI"),
    MarketSpec("index", "UK100", "^FTSE"),
]


def _sync_one_spec(
    con,
    client: YahooClient,
    spec: MarketSpec,
    *,
    full: bool,
    export_pq: bool = True,
) -> dict[str, int]:
    """Fetch and upsert all 8 timeframes for one Yahoo Finance market series."""
    now = int(time.time())
    counts: dict[str, int] = {}

    if full:
        # Full available history for each Yahoo interval
        bars_m = client.fetch_chart(spec.yf_symbol, "1mo", period1=0, period2=now)
        bars_w = client.fetch_chart(spec.yf_symbol, "1wk", period1=0, period2=now)
        bars_d = client.fetch_chart(spec.yf_symbol, "1d", period1=0, period2=now)
        bars_1h = client.fetch_chart(spec.yf_symbol, "1h", range_str="730d")
        bars_15m = client.fetch_chart(spec.yf_symbol, "15m", range_str="60d")
        bars_5m = client.fetch_chart(spec.yf_symbol, "5m", range_str="60d")
        bars_1m = client.fetch_chart(spec.yf_symbol, "1m", range_str="7d")
    else:
        # Fast incremental refresh windows
        bars_m = client.fetch_chart(spec.yf_symbol, "1mo", range_str="3mo")
        bars_w = client.fetch_chart(spec.yf_symbol, "1wk", range_str="1mo")
        bars_d = client.fetch_chart(spec.yf_symbol, "1d", range_str="10d")
        bars_1h = client.fetch_chart(spec.yf_symbol, "1h", range_str="5d")
        bars_15m = client.fetch_chart(spec.yf_symbol, "15m", range_str="5d")
        bars_5m = client.fetch_chart(spec.yf_symbol, "5m", range_str="5d")
        bars_1m = client.fetch_chart(spec.yf_symbol, "1m", range_str="1d")

    bars_4h = aggregate_4h_from_1h(bars_1h)

    mapping = [
        ("1m", bars_1m),
        ("5m", bars_5m),
        ("15m", bars_15m),
        ("1h", bars_1h),
        ("4h", bars_4h),
        ("D", bars_d),
        ("W", bars_w),
        ("M", bars_m),
    ]
    for tf, bars in mapping:
        counts[tf] = upsert_tf_candles(con, tf, bars, spec.market, SOURCE, spec.symbol)

    refresh_sync_state(con, spec.market, SOURCE, spec.symbol)

    if export_pq:
        if full:
            export_all_parquet(con, PARQUET_DIR, spec.market, SOURCE, spec.symbol)
        else:
            yr = dt.datetime.now(dt.timezone.utc).year
            export_recent_parquet(con, yr, PARQUET_DIR, spec.market, SOURCE, spec.symbol)
    return counts


def ingest_all_markets(
    db_path: Path = DEFAULT_DB_PATH,
    export_pq: bool = True,
    markets: list[str] | None = None,
) -> None:
    """Full backfill of all 17 Forex, Commodity, and Index symbols."""
    selected = [s for s in MARKET_SPECS if not markets or s.market in markets]
    client = YahooClient(rate_delay=0.12, max_retries=4)
    con = get_connection(db_path)
    init_schema(con)
    try:
        for spec in selected:
            t0 = time.time()
            try:
                counts = _sync_one_spec(con, client, spec, full=True, export_pq=export_pq)
                print(
                    f"[{spec.market:<9} | {spec.symbol:<7}] synced in {time.time() - t0:.1f}s -> "
                    f"1m={counts['1m']:,} 5m={counts['5m']:,} 1h={counts['1h']:,} D={counts['D']:,} M={counts['M']:,}"
                )
            except Exception as exc:
                print(f"[{spec.market:<9} | {spec.symbol:<7}] ERROR: {exc}")
    finally:
        con.close()


def update_all_markets(
    db_path: Path = DEFAULT_DB_PATH,
    export_pq: bool = True,
) -> None:
    """Fast live update of all 17 Forex, Commodity, and Index symbols."""
    client = YahooClient(rate_delay=0.1, max_retries=3)
    con = get_connection(db_path)
    init_schema(con)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        for spec in MARKET_SPECS:
            t0 = time.time()
            try:
                counts = _sync_one_spec(con, client, spec, full=False, export_pq=export_pq)
                print(
                    f"[{stamp} UTC] {spec.market:<9} {spec.symbol:<7}: "
                    f"1m={counts['1m']:>4} D={counts['D']:>2} ({(time.time() - t0)*1000:.0f} ms)"
                )
            except Exception as exc:
                print(f"[{stamp} UTC] {spec.market:<9} {spec.symbol:<7}: ERROR {exc}")
    finally:
        con.close()
