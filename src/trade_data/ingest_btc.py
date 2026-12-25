"""BTC/USD pure-OHLC ingestion & real-time multi-timeframe updater (Bitstamp 2011-08-18 -> now)."""

from __future__ import annotations

import datetime as dt
import shutil
import time
from pathlib import Path
import requests

from trade_data.bitstamp import BitstampClient
from trade_data.db import (
    DEFAULT_DB_PATH,
    PARQUET_DIR,
    RAW_DIR,
    export_all_parquet,
    get_bounds,
    get_connection,
    init_schema,
    load_bitstamp_csv,
    rebuild_higher_timeframes,
    refresh_higher_timeframes_since,
    refresh_sync_state,
    upsert_1m_candles,
)

MARKET = "crypto"
SOURCE = "bitstamp"
SYMBOL = "BTCUSD"

# Oldest confirmed candle on Bitstamp BTC/USD API: 2011-08-18 00:00:00 UTC
BITSTAMP_GENESIS_TS = 1313625600
ARCHIVE_2012_END_TS = int(dt.datetime(2012, 1, 1, 0, 0, 0, tzinfo=dt.timezone.utc).timestamp())

HISTORICAL_URL = (
    "https://raw.githubusercontent.com/ff137/bitstamp-btcusd-minute-data/"
    "main/data/historical/btcusd_bitstamp_1min_2012-2025.csv.gz"
)
LATEST_UPDATES_URL = (
    "https://raw.githubusercontent.com/ff137/bitstamp-btcusd-minute-data/"
    "main/data/updates/btcusd_bitstamp_1min_latest.csv"
)


def download_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"[skip] already downloaded: {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
        return dest

    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[download] {url}")
    t0 = time.time()
    with requests.get(url, stream=True, timeout=60, headers={"User-Agent": "trade-data-collector/0.2"}) as r:
        r.raise_for_status()
        total = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
                    total += len(chunk)
    tmp.replace(dest)
    print(f"[done] {dest.name}: {total / 1e6:.1f} MB in {time.time() - t0:.1f}s")
    return dest


def migrate_from_legacy_ohlcv(db_path: Path = DEFAULT_DB_PATH, export_pq: bool = True) -> None:
    """One-time migration from legacy ohlcv (with volume) -> pure OHLC 1m..M tables."""
    con = get_connection(db_path)
    init_schema(con)
    try:
        has_legacy = (
            con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = 'ohlcv'"
            ).fetchone()[0]
            > 0
        )
        if not has_legacy:
            print("[migrate] no legacy ohlcv table found.")
            return

        t0 = time.time()
        print("[migrate] copying pure OHLC (dropping volume/tick_volume/spread) -> ohlc_1m ...")
        con.execute("DELETE FROM ohlc_1m WHERE market = ? AND source = ? AND symbol = ?", [MARKET, SOURCE, SYMBOL])
        con.execute(
            """
            INSERT INTO ohlc_1m (market, source, symbol, ts, open, high, low, close)
            SELECT market, source, symbol, ts, open, high, low, close
            FROM ohlcv
            WHERE market = ? AND source = ? AND symbol = ?
            ORDER BY ts;
            """,
            [MARKET, SOURCE, SYMBOL],
        )
        con.execute("DROP TABLE ohlcv")
        con.execute("DELETE FROM sync_state")
        print(f"[migrate] ohlc_1m populated in {time.time() - t0:.1f}s")

        # Catch up any new minutes since last run
        client = BitstampClient(rate_delay=0.2, max_retries=5)
        update_tail(con, client, refresh_higher=False)

        # Build all higher timeframes: 5m, 15m, 1h, 4h, D, W, M
        t0 = time.time()
        print("[build] materializing timeframes: 5m, 15m, 1h, 4h, D, W, M ...")
        counts = rebuild_higher_timeframes(con, MARKET, SOURCE, SYMBOL)
        print(f"[build] completed in {time.time() - t0:.1f}s -> {counts}")

        # Refresh sync metadata for all 8 timeframes
        refresh_sync_state(con, MARKET, SOURCE, SYMBOL)

        # Reclaim disk space inside DuckDB
        con.execute("CHECKPOINT")
        con.execute("VACUUM")

        # Rebuild clean Parquet directory without volume
        if export_pq:
            legacy_pq = PARQUET_DIR / f"market={MARKET}" / f"source={SOURCE}" / f"symbol={SYMBOL}"
            if legacy_pq.exists():
                shutil.rmtree(legacy_pq)
            t0 = time.time()
            export_all_parquet(con, PARQUET_DIR, MARKET, SOURCE, SYMBOL)
            print(f"[parquet] exported all 8 pure-OHLC timeframes in {time.time() - t0:.1f}s")
    finally:
        con.close()


def update_tail(con, client: BitstampClient, refresh_higher: bool = True) -> tuple[int, dict[str, int]]:
    """Real-time update: re-fetch last 2 minutes (in case in-progress bar changed) through now."""
    _, last_ts, _ = get_bounds(con, MARKET, SOURCE, SYMBOL, "1m")
    now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())
    if last_ts is None:
        start_ts = BITSTAMP_GENESIS_TS
    else:
        # Overlap by 2 minutes so the latest open/forming candle gets updated cleanly.
        start_ts = max(BITSTAMP_GENESIS_TS, int(last_ts.timestamp()) - 120)

    total_written = 0
    earliest_touched: int | None = None
    for batch in client.iter_range(start_ts, now_ts, pair="btcusd", step=60):
        written, batch_min = upsert_1m_candles(con, batch, MARKET, SOURCE, SYMBOL)
        total_written += written
        if batch_min is not None and (earliest_touched is None or batch_min < earliest_touched):
            earliest_touched = batch_min

    refreshed: dict[str, int] = {}
    if refresh_higher and earliest_touched is not None:
        refreshed = refresh_higher_timeframes_since(con, earliest_touched, MARKET, SOURCE, SYMBOL)
        refresh_sync_state(con, MARKET, SOURCE, SYMBOL)
    return total_written, refreshed


def run_full_ingest(
    db_path: Path = DEFAULT_DB_PATH,
    cleanup_raw: bool = True,
    export_pq: bool = True,
) -> None:
    """Full BTC/USD pure-OHLC ingest (2011-08-18 -> now) across all 8 timeframes."""
    con = get_connection(db_path)
    init_schema(con)
    client = BitstampClient(rate_delay=0.2, max_retries=5)

    try:
        hist_path = download_file(HISTORICAL_URL, RAW_DIR / "btcusd_bitstamp_1min_2012-2025.csv.gz")
        added_hist = load_bitstamp_csv(con, hist_path, MARKET, SOURCE, SYMBOL)
        print(f"[load] historical archive inserted {added_hist:,} new rows")

        latest_path = download_file(LATEST_UPDATES_URL, RAW_DIR / "btcusd_bitstamp_1min_latest.csv")
        added_latest = load_bitstamp_csv(con, latest_path, MARKET, SOURCE, SYMBOL)
        print(f"[load] latest updates CSV inserted {added_latest:,} new rows")

        print("[backfill 2011] fetching Bitstamp API 2011-08-18 -> 2012-01-01 ...")
        for batch in client.iter_range(BITSTAMP_GENESIS_TS, ARCHIVE_2012_END_TS, pair="btcusd", step=60):
            upsert_1m_candles(con, batch, MARKET, SOURCE, SYMBOL)

        update_tail(con, client, refresh_higher=False)
        counts = rebuild_higher_timeframes(con, MARKET, SOURCE, SYMBOL)
        refresh_sync_state(con, MARKET, SOURCE, SYMBOL)
        print(f"[build] all higher timeframes built: {counts}")

        if export_pq:
            export_all_parquet(con, PARQUET_DIR, MARKET, SOURCE, SYMBOL)
            print("[parquet] exported all 8 timeframes")

        if cleanup_raw:
            for p in (hist_path, latest_path):
                if p.exists():
                    p.unlink()
    finally:
        con.close()


def run_update(
    db_path: Path = DEFAULT_DB_PATH,
    export_pq: bool = False,
    loop: bool = False,
    interval: int = 60,
) -> None:
    """Real-time updater for BTC/USD across all 8 timeframes (1m, 5m, 15m, 1h, 4h, D, W, M)."""
    client = BitstampClient(rate_delay=0.2, max_retries=5)
    while True:
        con = get_connection(db_path)
        init_schema(con)
        try:
            t0 = time.time()
            written, refreshed = update_tail(con, client, refresh_higher=True)
            _, last_ts, total = get_bounds(con, MARKET, SOURCE, SYMBOL, "1m")
            print(
                f"[{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC] "
                f"upserted {written} 1m bars -> refreshed {refreshed} | "
                f"total 1m={total:,} | last={last_ts} ({(time.time() - t0)*1000:.0f} ms)"
            )
            if export_pq and written > 0:
                export_all_parquet(con, PARQUET_DIR, MARKET, SOURCE, SYMBOL)
        finally:
            con.close()

        if not loop:
            break
        time.sleep(max(10, interval))
