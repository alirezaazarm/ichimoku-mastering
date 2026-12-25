"""CLI for managing the pure-OHLC multi-timeframe market database."""

from __future__ import annotations

import argparse
from trade_data.db import DEFAULT_DB_PATH, PARQUET_DIR, export_all_parquet, get_connection, init_schema
from trade_data.ingest_btc import migrate_from_legacy_ohlcv, run_full_ingest, run_update
from trade_data.ingest_crypto import CRYPTO_PAIRS, ingest_many, update_all_pairs
from trade_data.ingest_markets import MARKET_SPECS, ingest_all_markets, update_all_markets


def cmd_init() -> None:
    con = get_connection(DEFAULT_DB_PATH)
    init_schema(con)
    con.close()
    print(f"Initialized pure-OHLC schema (1m, 5m, 15m, 1h, 4h, D, W, M) at {DEFAULT_DB_PATH}")


def cmd_status() -> None:
    con = get_connection(DEFAULT_DB_PATH)
    init_schema(con)
    rows = con.execute(
        """
        SELECT market, source, symbol, timeframe, first_ts, last_ts, row_count
        FROM sync_state
        ORDER BY market, symbol, source,
            CASE timeframe
                WHEN '1m' THEN 1 WHEN '5m' THEN 2 WHEN '15m' THEN 3 WHEN '1h' THEN 4
                WHEN '4h' THEN 5 WHEN 'D' THEN 6 WHEN 'W' THEN 7 WHEN 'M' THEN 8 ELSE 9
            END
        """
    ).fetchall()
    con.close()
    if not rows:
        print("No datasets ingested yet.")
        return
    print(f"{'market':<8} {'source':<10} {'symbol':<9} {'tf':<4} {'first_ts':<26} {'last_ts':<26} {'rows':>12}")
    print("-" * 102)
    for r in rows:
        print(f"{r[0]:<8} {r[1]:<10} {r[2]:<9} {r[3]:<4} {str(r[4]):<26} {str(r[5]):<26} {r[6]:>12,}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Market pure-OHLC multi-timeframe collector")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize pure-OHLC DuckDB tables (1m..M)")
    sub.add_parser("migrate-btc", help="Migrate legacy BTC/USD ohlcv -> pure-OHLC 1m..M tables & Parquet")

    p_ingest = sub.add_parser("ingest-btc", help="Full BTC/USD pure-OHLC ingest (2011-08-18 -> now)")
    p_ingest.add_argument("--keep-raw", action="store_true", help="Keep downloaded raw CSV files")
    p_ingest.add_argument("--no-parquet", action="store_true", help="Skip Parquet export")

    p_ic = sub.add_parser("ingest-crypto", help="Backfill one or more crypto pairs from oldest verified source")
    p_ic.add_argument("symbols", nargs="+", help=f"Symbols: {[p.symbol for p in CRYPTO_PAIRS]}")
    p_ic.add_argument("--no-parquet", action="store_true", help="Skip Parquet export")

    p_upd = sub.add_parser("update-btc", help="Real-time BTC/USD update across all 8 timeframes")
    p_upd.add_argument("--export-parquet", action="store_true", help="Re-export Parquet after update")
    p_upd.add_argument("--loop", action="store_true", help="Run continuously in real-time loop")
    p_upd.add_argument("--interval", type=int, default=60, help="Seconds between updates in --loop mode")

    p_ua = sub.add_parser("update-all", help="Real-time update for all crypto (and optional forex/index/commodity)")
    p_ua.add_argument("--symbols", nargs="*", help="Optional subset of crypto symbols")
    p_ua.add_argument("--include-markets", action="store_true", help="Also refresh Yahoo forex/commodity/index")
    p_ua.add_argument("--export-parquet", action="store_true", help="Re-export Parquet after each update")
    p_ua.add_argument("--loop", action="store_true", help="Run continuously in real-time loop")
    p_ua.add_argument("--interval", type=int, default=60, help="Seconds between cycles in --loop mode")

    p_im = sub.add_parser("ingest-markets", help="Backfill Forex majors, Commodities, and Indices via Yahoo")
    p_im.add_argument("--markets", nargs="*", help="Optional subset: forex commodity index")
    p_im.add_argument("--no-parquet", action="store_true", help="Skip Parquet export")

    p_um = sub.add_parser("update-markets", help="Incremental update for Forex, Commodities, and Indices")
    p_um.add_argument("--no-parquet", action="store_true", help="Skip Parquet export")

    sub.add_parser("status", help="Show ingested series metadata for all timeframes")
    sub.add_parser("export-parquet", help="Export all pairs & timeframes to Parquet")

    args = parser.parse_args()
    if args.command == "init":
        cmd_init()
    elif args.command == "migrate-btc":
        migrate_from_legacy_ohlcv()
    elif args.command == "ingest-btc":
        run_full_ingest(cleanup_raw=not args.keep_raw, export_pq=not args.no_parquet)
    elif args.command == "ingest-crypto":
        ingest_many(args.symbols, export_pq=not args.no_parquet)
    elif args.command == "update-btc":
        run_update(export_pq=args.export_parquet, loop=args.loop, interval=args.interval)
    elif args.command == "update-all":
        if args.include_markets and args.loop:
            import time as _t
            cycle = 0
            while True:
                update_all_pairs(symbols=args.symbols, export_pq=args.export_parquet, loop=False)
                # Refresh Yahoo forex/commodity/index every 5 cycles (~5 min) to stay light & polite.
                if cycle % 5 == 0:
                    update_all_markets(export_pq=args.export_parquet)
                cycle += 1
                _t.sleep(max(15, args.interval))
        else:
            update_all_pairs(symbols=args.symbols, export_pq=args.export_parquet, loop=args.loop, interval=args.interval)
            if args.include_markets:
                update_all_markets(export_pq=args.export_parquet)
    elif args.command == "ingest-markets":
        ingest_all_markets(export_pq=not args.no_parquet, markets=args.markets)
    elif args.command == "update-markets":
        update_all_markets(export_pq=not args.no_parquet)
    elif args.command == "status":
        cmd_status()
    elif args.command == "export-parquet":
        con = get_connection(DEFAULT_DB_PATH)
        for spec in CRYPTO_PAIRS:
            out = export_all_parquet(con, PARQUET_DIR, "crypto", spec.source, spec.symbol)
            print(f"{spec.symbol}: exported {len(out)} timeframes")
        con.close()


if __name__ == "__main__":
    main()
