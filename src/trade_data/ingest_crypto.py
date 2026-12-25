"""Multi-symbol crypto pure-OHLC registry, resumable backfill, and real-time updater."""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path

from trade_data.binance_vision import BinanceVisionClient
from trade_data.bitfinex import BitfinexClient
from trade_data.bitstamp import BitstampClient
from trade_data.db import (
    DEFAULT_DB_PATH,
    PARQUET_DIR,
    export_all_parquet,
    export_recent_parquet,
    get_bounds,
    get_connection,
    init_schema,
    rebuild_higher_timeframes,
    refresh_higher_timeframes_since,
    refresh_sync_state,
    upsert_1m_candles,
)

MARKET = "crypto"


@dataclass(frozen=True)
class CryptoPairSpec:
    symbol: str           # Canonical DB symbol (e.g. BTCUSD, DOGEUSDT)
    source: str           # 'bitstamp' | 'bitfinex' | 'binance'
    api_symbol: str       # Exchange-specific ticker (e.g. btcusd, tDSHUSD, DOGEUSDT)
    genesis_date: str     # Earliest confirmed 1m date (YYYY-MM-DD UTC)


# Oldest confirmed 1m source for each requested crypto asset (verified live on this server)
CRYPTO_PAIRS: list[CryptoPairSpec] = [
    CryptoPairSpec("BTCUSD", "bitstamp", "btcusd", "2011-08-18"),
    CryptoPairSpec("ETHUSD", "bitfinex", "tETHUSD", "2016-03-09"),
    CryptoPairSpec("XRPUSD", "bitstamp", "xrpusd", "2016-12-16"),
    CryptoPairSpec("ZECUSD", "bitfinex", "tZECUSD", "2016-10-29"),
    CryptoPairSpec("DASHUSD", "bitfinex", "tDSHUSD", "2017-03-03"),
    CryptoPairSpec("TRXUSD", "bitfinex", "tTRXUSD", "2018-01-24"),
    CryptoPairSpec("DOGEUSDT", "binance", "DOGEUSDT", "2019-07-01"),
]

PAIR_MAP = {p.symbol: p for p in CRYPTO_PAIRS}


def _date_to_ts(d: str) -> int:
    return int(dt.datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp())


def ingest_pair(
    spec: CryptoPairSpec,
    db_path: Path = DEFAULT_DB_PATH,
    export_pq: bool = True,
) -> None:
    """Resumable full 1m backfill + higher timeframe build + Parquet export for one pair."""
    con = get_connection(db_path)
    init_schema(con)
    try:
        _, last_ts, existing_rows = get_bounds(con, MARKET, spec.source, spec.symbol, "1m")
        now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())
        genesis_ts = _date_to_ts(spec.genesis_date)

        if last_ts is None:
            start_ts = genesis_ts
            print(f"\n=== [{spec.symbol} | {spec.source}] starting full backfill from {spec.genesis_date} ===")
        else:
            start_ts = max(genesis_ts, int(last_ts.timestamp()) - 120)
            print(
                f"\n=== [{spec.symbol} | {spec.source}] resuming from {last_ts} "
                f"(existing: {existing_rows:,} rows) ==="
            )

        t0 = time.time()
        total_written = 0

        if spec.source == "bitfinex":
            client = BitfinexClient(rate_delay=2.2, max_retries=8)
            chunks = 0
            for batch in client.iter_range(spec.api_symbol, start_ts, now_ts):
                n, _ = upsert_1m_candles(con, batch, MARKET, spec.source, spec.symbol)
                total_written += n
                chunks += 1
                if chunks % 10 == 0 or len(batch) < 10000:
                    last_dt = dt.datetime.fromtimestamp(batch[-1][0], dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
                    print(f"  [{spec.symbol}] chunk {chunks}: up to {last_dt} (+{total_written:,} rows)")

        elif spec.source == "bitstamp":
            client = BitstampClient(rate_delay=0.25, max_retries=6)
            chunks = 0
            for batch in client.iter_range(start_ts, now_ts, pair=spec.api_symbol, step=60):
                n, _ = upsert_1m_candles(con, batch, MARKET, spec.source, spec.symbol)
                total_written += n
                chunks += 1
                if chunks % 250 == 0:
                    last_dt = dt.datetime.fromtimestamp(batch[-1][0], dt.timezone.utc).strftime("%Y-%m-%d")
                    print(f"  [{spec.symbol}] chunk {chunks}: up to {last_dt} (+{total_written:,} rows)")

        elif spec.source == "binance":
            client = BinanceVisionClient(rate_delay=0.15, max_retries=5)
            # Only download monthly ZIPs when starting from scratch or missing full months
            if last_ts is None:
                gd = dt.datetime.strptime(spec.genesis_date, "%Y-%m-%d")
                for yr, mo, rows in client.iter_monthly_archives(spec.api_symbol, gd.year, gd.month):
                    n, _ = upsert_1m_candles(con, rows, MARKET, spec.source, spec.symbol)
                    total_written += n
                    if mo in (1, 7) or yr == dt.datetime.now(dt.timezone.utc).year:
                        print(f"  [{spec.symbol}] archive {yr}-{mo:02d}: +{n:,} (total +{total_written:,})")
                _, last_ts, _ = get_bounds(con, MARKET, spec.source, spec.symbol, "1m")
                if last_ts is not None:
                    start_ts = int(last_ts.timestamp()) + 60
            # Live tail via data-api.binance.vision
            for batch in client.iter_live_range(spec.api_symbol, start_ts, now_ts):
                n, _ = upsert_1m_candles(con, batch, MARKET, spec.source, spec.symbol)
                total_written += n

        else:
            raise ValueError(f"Unsupported source: {spec.source}")

        print(f"  [{spec.symbol}] 1m sync done (+{total_written:,} written) in {time.time() - t0:.1f}s")

        # Build all 7 higher timeframes (5m, 15m, 1h, 4h, D, W, M)
        t1 = time.time()
        counts = rebuild_higher_timeframes(con, MARKET, spec.source, spec.symbol)
        refresh_sync_state(con, MARKET, spec.source, spec.symbol)
        print(f"  [{spec.symbol}] built higher timeframes in {time.time() - t1:.1f}s -> {counts}")

        if export_pq:
            t2 = time.time()
            export_all_parquet(con, PARQUET_DIR, MARKET, spec.source, spec.symbol)
            print(f"  [{spec.symbol}] exported Parquet in {time.time() - t2:.1f}s")
    finally:
        con.close()


def ingest_many(symbols: list[str], db_path: Path = DEFAULT_DB_PATH, export_pq: bool = True) -> None:
    for sym in symbols:
        key = sym.upper()
        if key not in PAIR_MAP:
            raise ValueError(f"Unknown symbol '{sym}'. Valid: {list(PAIR_MAP.keys())}")
        ingest_pair(PAIR_MAP[key], db_path=db_path, export_pq=export_pq)


def update_all_pairs(
    symbols: list[str] | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    export_pq: bool = False,
    loop: bool = False,
    interval: int = 60,
) -> None:
    """Real-time updater across all configured crypto pairs & all 8 timeframes."""
    targets = [PAIR_MAP[s.upper()] for s in symbols] if symbols else CRYPTO_PAIRS
    bs = BitstampClient(rate_delay=0.2, max_retries=5)
    bf = BitfinexClient(rate_delay=1.5, max_retries=5)
    bn = BinanceVisionClient(rate_delay=0.2, max_retries=5)

    while True:
        con = get_connection(db_path)
        init_schema(con)
        try:
            now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            for spec in targets:
                _, last_ts, _ = get_bounds(con, MARKET, spec.source, spec.symbol, "1m")
                if last_ts is None:
                    print(f"[{stamp} UTC] {spec.symbol}: not ingested yet, skip.")
                    continue
                start_ts = max(_date_to_ts(spec.genesis_date), int(last_ts.timestamp()) - 120)
                t0 = time.time()
                written = 0
                earliest: int | None = None
                try:
                    if spec.source == "bitstamp":
                        it = bs.iter_range(start_ts, now_ts, pair=spec.api_symbol, step=60)
                    elif spec.source == "bitfinex":
                        it = bf.iter_range(spec.api_symbol, start_ts, now_ts)
                    else:
                        it = bn.iter_live_range(spec.api_symbol, start_ts, now_ts)

                    for batch in it:
                        n, bmin = upsert_1m_candles(con, batch, MARKET, spec.source, spec.symbol)
                        written += n
                        if bmin is not None and (earliest is None or bmin < earliest):
                            earliest = bmin

                    if earliest is not None:
                        refresh_higher_timeframes_since(con, earliest, MARKET, spec.source, spec.symbol)
                        refresh_sync_state(con, MARKET, spec.source, spec.symbol)
                        if export_pq:
                            since_year = dt.datetime.fromtimestamp(earliest, dt.timezone.utc).year
                            export_recent_parquet(con, since_year, PARQUET_DIR, MARKET, spec.source, spec.symbol)

                    _, new_last, total = get_bounds(con, MARKET, spec.source, spec.symbol, "1m")
                    print(
                        f"[{stamp} UTC] {spec.symbol:<8} ({spec.source:<8}): "
                        f"upserted {written:>4} 1m | total={total:>9,} | last={new_last} ({(time.time()-t0)*1000:.0f} ms)"
                    )
                except Exception as exc:
                    print(f"[{stamp} UTC] {spec.symbol:<8} ({spec.source:<8}): ERROR {exc}")
        finally:
            con.close()

        if not loop:
            break
        time.sleep(max(15, interval))
