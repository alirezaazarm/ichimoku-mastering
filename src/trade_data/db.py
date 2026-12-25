"""DuckDB pure-OHLC schema, materialized timeframes (1m..M), real-time incremental rollup, and Parquet export."""

from __future__ import annotations

from pathlib import Path
import duckdb

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PARQUET_DIR = DATA_DIR / "parquet"
DEFAULT_DB_PATH = DATA_DIR / "market.duckdb"

# All canonical timeframes in order. Table names are lowercase for DuckDB portability
# (unquoted SQL SELECT * FROM ohlc_D / ohlc_W / ohlc_M works identically).
TIMEFRAMES: list[tuple[str, str, str]] = [
    ("1m", "ohlc_1m", "date_trunc('minute', ts)"),
    ("5m", "ohlc_5m", "time_bucket(INTERVAL '5 minutes', ts)"),
    ("15m", "ohlc_15m", "time_bucket(INTERVAL '15 minutes', ts)"),
    ("1h", "ohlc_1h", "time_bucket(INTERVAL '1 hour', ts)"),
    ("4h", "ohlc_4h", "time_bucket(INTERVAL '4 hours', ts)"),
    ("D", "ohlc_d", "date_trunc('day', ts)"),
    ("W", "ohlc_w", "date_trunc('week', ts)"),
    ("M", "ohlc_m", "date_trunc('month', ts)"),
]

HIGHER_TIMEFRAMES = TIMEFRAMES[1:]
TF_MAP = {tf: (tbl, expr) for tf, tbl, expr in TIMEFRAMES}


def get_connection(db_path: Path = DEFAULT_DB_PATH, memory_limit: str = "768MB") -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection tuned for low-RAM servers."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = db_path.parent / ".duckdb_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute(f"SET memory_limit = '{memory_limit}'")
    con.execute("SET threads = 2")
    con.execute("SET preserve_insertion_order = false")
    con.execute(f"SET temp_directory = '{tmp_dir}'")
    return con


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    """Create pure-OHLC tables for all 8 timeframes and sync_state metadata table."""
    for _, table_name, _ in TIMEFRAMES:
        con.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                market  VARCHAR NOT NULL,       -- 'crypto' | 'forex'
                source  VARCHAR NOT NULL,       -- e.g. 'bitstamp', 'dukascopy'
                symbol  VARCHAR NOT NULL,       -- e.g. 'BTCUSD', 'EURUSD'
                ts      TIMESTAMPTZ NOT NULL,   -- candle open time (UTC)
                open    DOUBLE NOT NULL,
                high    DOUBLE NOT NULL,
                low     DOUBLE NOT NULL,
                close   DOUBLE NOT NULL
            );
            """
        )

    con.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_state (
            market      VARCHAR NOT NULL,
            source      VARCHAR NOT NULL,
            symbol      VARCHAR NOT NULL,
            timeframe   VARCHAR NOT NULL,
            first_ts    TIMESTAMPTZ,
            last_ts     TIMESTAMPTZ,
            row_count   BIGINT NOT NULL DEFAULT 0,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (market, source, symbol, timeframe)
        );
        """
    )


def get_bounds(
    con: duckdb.DuckDBPyConnection,
    market: str,
    source: str,
    symbol: str,
    timeframe: str = "1m",
) -> tuple[object | None, object | None, int]:
    """Return (min_ts, max_ts, row_count) for a given series and timeframe."""
    table_name = TF_MAP[timeframe][0]
    row = con.execute(
        f"""
        SELECT min(ts), max(ts), count(*)
        FROM {table_name}
        WHERE market = ? AND source = ? AND symbol = ?
        """,
        [market, source, symbol],
    ).fetchone()
    return row[0], row[1], int(row[2])


def refresh_sync_state(
    con: duckdb.DuckDBPyConnection,
    market: str,
    source: str,
    symbol: str,
    timeframes: list[str] | None = None,
) -> list[tuple[str, object | None, object | None, int]]:
    """Update sync_state metadata rows from actual table bounds."""
    targets = timeframes if timeframes is not None else [tf for tf, _, _ in TIMEFRAMES]
    summary = []
    for tf in targets:
        first_ts, last_ts, row_count = get_bounds(con, market, source, symbol, tf)
        con.execute(
            """
            INSERT INTO sync_state (market, source, symbol, timeframe, first_ts, last_ts, row_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (market, source, symbol, timeframe) DO UPDATE SET
                first_ts   = excluded.first_ts,
                last_ts    = excluded.last_ts,
                row_count  = excluded.row_count,
                updated_at = now();
            """,
            [market, source, symbol, tf, first_ts, last_ts, row_count],
        )
        summary.append((tf, first_ts, last_ts, row_count))
    return summary


def load_bitstamp_csv(
    con: duckdb.DuckDBPyConnection,
    csv_path: Path,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> int:
    """Bulk load pure OHLC (dropping volume) from a Bitstamp CSV(.gz) directly via DuckDB."""
    before = get_bounds(con, market, source, symbol, "1m")[2]
    con.execute(
        """
        WITH raw AS (
            SELECT
                to_timestamp(CAST(timestamp AS BIGINT)) AS ts,
                CAST(open AS DOUBLE)  AS open,
                CAST(high AS DOUBLE)  AS high,
                CAST(low AS DOUBLE)   AS low,
                CAST(close AS DOUBLE) AS close
            FROM read_csv_auto(?, header=true)
            WHERE timestamp IS NOT NULL
              AND open IS NOT NULL
              AND high IS NOT NULL
              AND low IS NOT NULL
              AND close IS NOT NULL
        ),
        dedup AS (
            SELECT
                ts,
                first(open) AS open,
                max(high)   AS high,
                min(low)    AS low,
                last(close) AS close
            FROM raw
            GROUP BY ts
        )
        INSERT INTO ohlc_1m (market, source, symbol, ts, open, high, low, close)
        SELECT ?, ?, ?, d.ts, d.open, d.high, d.low, d.close
        FROM dedup d
        ANTI JOIN (
            SELECT ts FROM ohlc_1m
            WHERE market = ? AND source = ? AND symbol = ?
        ) e ON d.ts = e.ts
        ORDER BY d.ts;
        """,
        [str(csv_path), market, source, symbol, market, source, symbol],
    )
    after = get_bounds(con, market, source, symbol, "1m")[2]
    return after - before


def upsert_1m_candles(
    con: duckdb.DuckDBPyConnection,
    candles: list[tuple[int, float, float, float, float]],
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> tuple[int, int | None]:
    """Fast batch-upsert pure OHLC 1m candles: (epoch_sec, open, high, low, close).

    Uses a single bulk VALUES insert inside a transaction so inserting 10,000 candles
    takes milliseconds instead of thousands of round-trips.
    """
    if not candles:
        return 0, None
    unique = {int(c[0]): c for c in candles}
    ts_list = sorted(unique.keys())
    min_ts, max_ts = ts_list[0], ts_list[-1]

    # Build a single multi-row VALUES statement (chunked by 5000 rows).
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            """
            DELETE FROM ohlc_1m
            WHERE market = ? AND source = ? AND symbol = ?
              AND ts >= to_timestamp(?) AND ts <= to_timestamp(?)
            """,
            [market, source, symbol, min_ts, max_ts],
        )
        m_esc = market.replace("'", "''")
        s_esc = source.replace("'", "''")
        sym_esc = symbol.replace("'", "''")
        chunk_size = 5000
        for i in range(0, len(ts_list), chunk_size):
            part = ts_list[i : i + chunk_size]
            values_sql = ",".join(
                f"('{m_esc}','{s_esc}','{sym_esc}',to_timestamp({ts}),"
                f"{unique[ts][1]},{unique[ts][2]},{unique[ts][3]},{unique[ts][4]})"
                for ts in part
            )
            con.execute(
                f"INSERT INTO ohlc_1m (market, source, symbol, ts, open, high, low, close) VALUES {values_sql}"
            )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return len(ts_list), min_ts


def upsert_tf_candles(
    con: duckdb.DuckDBPyConnection,
    timeframe: str,
    candles: list[tuple[int, float, float, float, float]],
    market: str,
    source: str,
    symbol: str,
) -> int:
    """Fast batch-upsert pure OHLC candles into any timeframe table without losing older history."""
    if not candles:
        return 0
    table_name = TF_MAP[timeframe][0]
    unique = {int(c[0]): c for c in candles}
    ts_list = sorted(unique.keys())
    min_ts, max_ts = ts_list[0], ts_list[-1]

    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            f"""
            DELETE FROM {table_name}
            WHERE market = ? AND source = ? AND symbol = ?
              AND ts >= to_timestamp(?) AND ts <= to_timestamp(?)
            """,
            [market, source, symbol, min_ts, max_ts],
        )
        m_esc = market.replace("'", "''")
        s_esc = source.replace("'", "''")
        sym_esc = symbol.replace("'", "''")
        chunk_size = 5000
        for i in range(0, len(ts_list), chunk_size):
            part = ts_list[i : i + chunk_size]
            values_sql = ",".join(
                f"('{m_esc}','{s_esc}','{sym_esc}',to_timestamp({ts}),"
                f"{unique[ts][1]},{unique[ts][2]},{unique[ts][3]},{unique[ts][4]})"
                for ts in part
            )
            con.execute(
                f"INSERT INTO {table_name} (market, source, symbol, ts, open, high, low, close) VALUES {values_sql}"
            )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return len(ts_list)


def rebuild_higher_timeframes(
    con: duckdb.DuckDBPyConnection,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> dict[str, int]:
    """Full materialized rebuild of 5m, 15m, 1h, 4h, D, W, M from ohlc_1m."""
    counts: dict[str, int] = {}
    for tf, table_name, bucket_expr in HIGHER_TIMEFRAMES:
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"DELETE FROM {table_name} WHERE market = ? AND source = ? AND symbol = ?",
                [market, source, symbol],
            )
            con.execute(
                f"""
                INSERT INTO {table_name} (market, source, symbol, ts, open, high, low, close)
                SELECT
                    market,
                    source,
                    symbol,
                    {bucket_expr} AS ts,
                    arg_min(open, ts)  AS open,
                    max(high)          AS high,
                    min(low)           AS low,
                    arg_max(close, ts) AS close
                FROM ohlc_1m
                WHERE market = ? AND source = ? AND symbol = ?
                GROUP BY market, source, symbol, {bucket_expr}
                ORDER BY ts;
                """,
                [market, source, symbol],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        counts[tf] = get_bounds(con, market, source, symbol, tf)[2]
    return counts


def refresh_higher_timeframes_since(
    con: duckdb.DuckDBPyConnection,
    since_epoch_sec: int,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> dict[str, int]:
    """Real-time incremental rollup: recompute only affected buckets >= since_epoch_sec."""
    updated: dict[str, int] = {}
    for tf, table_name, bucket_expr in HIGHER_TIMEFRAMES:
        bucket_start = con.execute(
            f"SELECT {bucket_expr.replace('ts', 'to_timestamp(?)')}",
            [int(since_epoch_sec)],
        ).fetchone()[0]

        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"""
                DELETE FROM {table_name}
                WHERE market = ? AND source = ? AND symbol = ? AND ts >= ?
                """,
                [market, source, symbol, bucket_start],
            )
            con.execute(
                f"""
                INSERT INTO {table_name} (market, source, symbol, ts, open, high, low, close)
                SELECT
                    market,
                    source,
                    symbol,
                    {bucket_expr} AS ts,
                    arg_min(open, ts)  AS open,
                    max(high)          AS high,
                    min(low)           AS low,
                    arg_max(close, ts) AS close
                FROM ohlc_1m
                WHERE market = ? AND source = ? AND symbol = ? AND ts >= ?
                GROUP BY market, source, symbol, {bucket_expr}
                ORDER BY ts;
                """,
                [market, source, symbol, bucket_start],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        updated[tf] = con.execute(
            f"""
            SELECT count(*) FROM {table_name}
            WHERE market = ? AND source = ? AND symbol = ? AND ts >= ?
            """,
            [market, source, symbol, bucket_start],
        ).fetchone()[0]
    return updated


def export_all_parquet(
    con: duckdb.DuckDBPyConnection,
    out_dir: Path = PARQUET_DIR,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> dict[str, Path]:
    """Export pure-OHLC ZSTD-compressed Parquet files for all 8 timeframes."""
    paths: dict[str, Path] = {}
    base = out_dir / f"market={market}" / f"source={source}" / f"symbol={symbol}"
    for tf, table_name, _ in TIMEFRAMES:
        tf_dir = base / f"timeframe={tf}"
        tf_dir.mkdir(parents=True, exist_ok=True)
        if tf == "1m":
            con.execute(
                f"""
                COPY (
                    SELECT ts, open, high, low, close, year(ts) AS year
                    FROM {table_name}
                    WHERE market = '{market}' AND source = '{source}' AND symbol = '{symbol}'
                    ORDER BY ts
                ) TO '{tf_dir}' (
                    FORMAT PARQUET,
                    PARTITION_BY (year),
                    COMPRESSION ZSTD,
                    OVERWRITE_OR_IGNORE true
                );
                """
            )
            paths[tf] = tf_dir
        else:
            out_file = tf_dir / "data.parquet"
            tmp_file = tf_dir / ".data.parquet.tmp"
            con.execute(
                f"""
                COPY (
                    SELECT ts, open, high, low, close
                    FROM {table_name}
                    WHERE market = '{market}' AND source = '{source}' AND symbol = '{symbol}'
                    ORDER BY ts
                ) TO '{tmp_file}' (
                    FORMAT PARQUET,
                    COMPRESSION ZSTD
                );
                """
            )
            tmp_file.replace(out_file)
            paths[tf] = out_file
    return paths


def export_recent_parquet(
    con: duckdb.DuckDBPyConnection,
    since_year: int,
    out_dir: Path = PARQUET_DIR,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
) -> None:
    """Fast atomic Parquet refresh for live updates: only rewrites 1m year >= since_year plus 5m..M."""
    base = out_dir / f"market={market}" / f"source={source}" / f"symbol={symbol}"
    for tf, table_name, _ in TIMEFRAMES:
        tf_dir = base / f"timeframe={tf}"
        tf_dir.mkdir(parents=True, exist_ok=True)
        if tf == "1m":
            years = [
                int(r[0])
                for r in con.execute(
                    f"""
                    SELECT DISTINCT year(ts) FROM {table_name}
                    WHERE market = ? AND source = ? AND symbol = ? AND year(ts) >= ?
                    ORDER BY 1
                    """,
                    [market, source, symbol, int(since_year)],
                ).fetchall()
            ]
            for yr in years:
                yr_dir = tf_dir / f"year={yr}"
                yr_dir.mkdir(parents=True, exist_ok=True)
                out_file = yr_dir / "data_0.parquet"
                tmp_file = yr_dir / ".data_0.parquet.tmp"
                con.execute(
                    f"""
                    COPY (
                        SELECT ts, open, high, low, close
                        FROM {table_name}
                        WHERE market = '{market}' AND source = '{source}' AND symbol = '{symbol}'
                          AND year(ts) = {yr}
                        ORDER BY ts
                    ) TO '{tmp_file}' (
                        FORMAT PARQUET,
                        COMPRESSION ZSTD
                    );
                    """
                )
                tmp_file.replace(out_file)
        else:
            out_file = tf_dir / "data.parquet"
            tmp_file = tf_dir / ".data.parquet.tmp"
            con.execute(
                f"""
                COPY (
                    SELECT ts, open, high, low, close
                    FROM {table_name}
                    WHERE market = '{market}' AND source = '{source}' AND symbol = '{symbol}'
                    ORDER BY ts
                ) TO '{tmp_file}' (
                    FORMAT PARQUET,
                    COMPRESSION ZSTD
                );
                """
            )
            tmp_file.replace(out_file)
