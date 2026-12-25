"""DuckDB + Hive-partitioned Parquet repository for market symbols and OHLC candles."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from .config import MARKET_DB_PATH, PARQUET_DIR, TIMEFRAMES

_duck_lock = threading.Lock()
_duck_con: duckdb.DuckDBPyConnection | None = None


def _get_duck() -> duckdb.DuckDBPyConnection:
    """Return a shared, low-memory in-memory DuckDB connection for Parquet reads."""
    global _duck_con
    if _duck_con is None:
        con = duckdb.connect(":memory:")
        con.execute("SET memory_limit = '256MB'")
        con.execute("SET threads = 2")
        con.execute("SET preserve_insertion_order = false")
        _duck_con = con
    return _duck_con


def resolve_parquet_files(
    market: str,
    source: str,
    symbol: str,
    tf_dir_name: str,
    start_ts: int | None = None,
    end_ts: int | None = None,
) -> list[str]:
    """Resolve Parquet files for a symbol/timeframe, pruning by year when partitioned."""
    symbol_dir = PARQUET_DIR / f"market={market}" / f"source={source}" / f"symbol={symbol}"
    tf_dir = symbol_dir / f"timeframe={tf_dir_name}"
    if not tf_dir.is_dir():
        return []

    year_dirs: list[tuple[int, Path]] = []
    for y_dir in tf_dir.glob("year=*"):
        if not y_dir.is_dir():
            continue
        try:
            year_dirs.append((int(y_dir.name.split("=", 1)[1]), y_dir))
        except ValueError:
            continue

    if year_dirs:
        year_dirs.sort(key=lambda item: item[0])
        min_year = datetime.fromtimestamp(start_ts, tz=timezone.utc).year if start_ts is not None else None
        max_year = datetime.fromtimestamp(end_ts, tz=timezone.utc).year if end_ts is not None else None
        files: list[str] = []
        for year, y_dir in year_dirs:
            if min_year is not None and year < min_year:
                continue
            if max_year is not None and year > max_year:
                continue
            files.extend(str(pq) for pq in sorted(y_dir.glob("*.parquet")))
        return files

    return [str(pq) for pq in sorted(tf_dir.glob("*.parquet"))]


def discover_symbols() -> list[dict[str, Any]]:
    """Discover available market/source/symbol series enriched with latest daily prices."""
    series_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not PARQUET_DIR.exists():
        return []

    for market_dir in sorted(PARQUET_DIR.glob("market=*")):
        market = market_dir.name.split("=", 1)[1]
        for source_dir in sorted(market_dir.glob("source=*")):
            source = source_dir.name.split("=", 1)[1]
            for symbol_dir in sorted(source_dir.glob("symbol=*")):
                symbol = symbol_dir.name.split("=", 1)[1]
                tf1m_dir = symbol_dir / "timeframe=1m"
                year_root = tf1m_dir if tf1m_dir.is_dir() else symbol_dir
                years = sorted(
                    int(y.name.split("=", 1)[1])
                    for y in year_root.glob("year=*")
                    if y.is_dir() and any(y.glob("*.parquet"))
                )
                has_parquet = bool(years) or any(symbol_dir.glob("timeframe=*/*.parquet"))
                if not has_parquet:
                    continue
                series_map[(market, source, symbol)] = {
                    "market": market,
                    "source": source,
                    "symbol": symbol,
                    "min_year": years[0] if years else None,
                    "max_year": years[-1] if years else None,
                    "first_ts": None,
                    "last_ts": None,
                    "row_count": None,
                    "last_price": None,
                    "change_pct": None,
                }

    if MARKET_DB_PATH.exists() and series_map:
        try:
            con = duckdb.connect(str(MARKET_DB_PATH), read_only=True)
            rows = con.execute(
                "SELECT market, source, symbol, first_ts, last_ts, row_count "
                "FROM sync_state WHERE timeframe = '1m'"
            ).fetchall()
            con.close()
            for market, source, symbol, first_ts, last_ts, row_count in rows:
                entry = series_map.get((market, source, symbol))
                if entry is not None:
                    entry["first_ts"] = int(first_ts.timestamp()) if first_ts else None
                    entry["last_ts"] = int(last_ts.timestamp()) if last_ts else None
                    entry["row_count"] = int(row_count)
        except Exception:
            pass

    with _duck_lock:
        dcon = _get_duck()
        for (market, source, symbol), entry in series_map.items():
            d_files = resolve_parquet_files(market, source, symbol, "D")
            if not d_files:
                continue
            try:
                last_rows = dcon.execute(
                    "SELECT close FROM read_parquet(?) ORDER BY ts DESC LIMIT 2",
                    [d_files],
                ).fetchall()
                if last_rows:
                    last_close = float(last_rows[0][0])
                    entry["last_price"] = last_close
                    if len(last_rows) >= 2 and float(last_rows[1][0]) > 0:
                        prev_close = float(last_rows[1][0])
                        entry["change_pct"] = round(((last_close - prev_close) / prev_close) * 100.0, 2)
            except Exception:
                pass

    return list(series_map.values())


def fetch_candles(
    market: str,
    source: str,
    symbol: str,
    tf: str,
    before: int | None = None,
    after: int | None = None,
    limit: int = 1500,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch paginated OHLC candles ordered chronologically ascending."""
    tf_dir_name, tf_sec = TIMEFRAMES[tf]
    all_files = resolve_parquet_files(market, source, symbol, tf_dir_name)
    if not all_files:
        raise FileNotFoundError(f"No data found for {market}/{source}/{symbol} ({tf})")

    est_span = limit * tf_sec * 4
    files_start = after if after is not None else (before - est_span if before is not None else None)
    files_end = before if before is not None else (after + est_span if after is not None else None)

    def _run_query(pq_files: list[str]) -> list[tuple]:
        if not pq_files:
            return []
        where_clauses: list[str] = []
        params: list[Any] = [pq_files]
        if before is not None:
            where_clauses.append("ts < to_timestamp(?)")
            params.append(before)
        if after is not None:
            where_clauses.append("ts > to_timestamp(?)")
            params.append(after)
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        order_dir = "ASC" if (after is not None and before is None) else "DESC"
        sql = f"""
            SELECT epoch(ts)::BIGINT AS time, open, high, low, close
            FROM read_parquet(?)
            {where_sql}
            ORDER BY ts {order_dir}
            LIMIT ?
        """
        params.append(limit + 1)
        with _duck_lock:
            return _get_duck().execute(sql, params).fetchall()

    if before is None and after is None:
        initial_slice = all_files[-2:] if len(all_files) >= 2 else all_files
        rows = _run_query(initial_slice)
        if len(rows) < limit + 1 and len(initial_slice) < len(all_files):
            rows = _run_query(all_files)
    else:
        pruned = resolve_parquet_files(market, source, symbol, tf_dir_name, files_start, files_end)
        rows = _run_query(pruned)
        if len(rows) < limit + 1 and len(pruned) < len(all_files):
            widened = resolve_parquet_files(
                market,
                source,
                symbol,
                tf_dir_name,
                after if after is not None else None,
                before if before is not None else None,
            )
            if len(widened) > len(pruned):
                rows = _run_query(widened)

    has_more = len(rows) > limit
    rows = rows[:limit]
    if not (after is not None and before is None):
        rows.reverse()

    candles = [
        {
            "time": int(r[0]),
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
        }
        for r in rows
    ]
    return candles, has_more


def fetch_high_low_series(
    market: str,
    source: str,
    symbol: str,
    tf: str,
    max_bars: int = 150000,
) -> tuple[list[int], list[float], list[float]]:
    """Fetch ascending (times, highs, lows) arrays for C++ strategy computation."""
    tf_dir_name, _ = TIMEFRAMES[tf]
    all_files = resolve_parquet_files(market, source, symbol, tf_dir_name)
    if not all_files:
        raise FileNotFoundError(f"No data found for {market}/{source}/{symbol} ({tf})")

    scan_files = all_files[-2:] if (tf_dir_name == "1m" and len(all_files) > 2) else all_files
    with _duck_lock:
        rows = _get_duck().execute(
            """
            SELECT epoch(ts)::BIGINT AS t, high, low
            FROM (
                SELECT ts, high, low
                FROM read_parquet(?)
                ORDER BY ts DESC
                LIMIT ?
            )
            ORDER BY ts ASC
            """,
            [scan_files, max_bars],
        ).fetchall()

    if not rows:
        return [], [], []
    return [int(r[0]) for r in rows], [float(r[1]) for r in rows], [float(r[2]) for r in rows]


def fetch_ohlc_series(
    market: str,
    source: str,
    symbol: str,
    tf: str,
    max_bars: int = 200000,
) -> tuple[list[int], list[float], list[float], list[float], list[float]]:
    """Fetch ascending (times, opens, highs, lows, closes) arrays for analytics."""
    tf_dir_name, _ = TIMEFRAMES[tf]
    all_files = resolve_parquet_files(market, source, symbol, tf_dir_name)
    if not all_files:
        raise FileNotFoundError(f"No data found for {market}/{source}/{symbol} ({tf})")

    scan_files = all_files[-2:] if (tf_dir_name == "1m" and len(all_files) > 2) else all_files
    with _duck_lock:
        rows = _get_duck().execute(
            """
            SELECT epoch(ts)::BIGINT AS t, open, high, low, close
            FROM (
                SELECT ts, open, high, low, close
                FROM read_parquet(?)
                ORDER BY ts DESC
                LIMIT ?
            )
            ORDER BY ts ASC
            """,
            [scan_files, max_bars],
        ).fetchall()

    if not rows:
        return [], [], [], [], []
    return (
        [int(r[0]) for r in rows],
        [float(r[1]) for r in rows],
        [float(r[2]) for r in rows],
        [float(r[3]) for r in rows],
        [float(r[4]) for r in rows],
    )
