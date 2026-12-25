"""Exhaustive 31 TF-subset portfolio sweep across all 10 setups x 3 exits (930 combos).

Uses the zero-leak, fee-adjusted trade datasets in `data/events/equity_curves_{15m,1h,4h,1d,1w}.json`.
Evaluates EVERY non-empty subset of the 5 native chart timeframes (2^5 - 1 = 31 combos)
under BOTH:
  - `per_symbol`: strict 1 open position per symbol across selected TFs (NO risk doubling!)
  - `per_tf`    : 1 open position per (symbol, tf)

Splits results into:
  - `all`     : full history
  - `2020+`   : 2020-01-01 onward
  - `is`      : 2020-2023 (in-sample)
  - `oos`     : 2024-2026 (out-of-sample / live-like check!)

Writes compact cached summary to `data/events/tf_combos_summary.json` for instant Research -> Compare loading.
"""

from __future__ import annotations

import itertools
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from trade_analysis.equity_curve import EVENTS_DIR, NATIVE_TFS, equity_report_path

EXITS = ("kumo_trail", "kijun_trail", "fixed_1_2")
SETUPS = (
    "dbl_ichi",
    "all5_align",
    "double_pinch",
    "kumobo_base",
    "kumobo_mid",
    "futsqueeze",
    "futtwist",
    "proj_tips",
    "bermuda",
    "flats",
)
TS_2020 = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
TS_2024 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
MARKETS = ("ALL", "crypto", "forex", "commodity", "index")

# Precompute all 31 non-empty TF subsets ordered by size then native TF order
TF_SUBSETS: list[tuple[str, ...]] = [
    comb for r in range(1, len(NATIVE_TFS) + 1) for comb in itertools.combinations(NATIVE_TFS, r)
]


def _dedupe_trades(trades: list[tuple[int, int, str, str, float, str]], per_symbol: bool) -> list[tuple[int, int, str, float, str]]:
    """Enforce strictly non-overlapping trades in ENTRY-time order.
    Input tuple: (entry_t, exit_t, sym, tf, r, mkt)
    """
    last_exit: dict[str, int] = {}
    out: list[tuple[int, int, str, float, str]] = []
    for t, ex_t, sym, tf, r, mkt in trades:
        key = sym if per_symbol else f"{sym}|{tf}"
        if t <= last_exit.get(key, -1):
            continue
        last_exit[key] = ex_t
        out.append((t, ex_t, sym, r, mkt))
    return out


def _metrics_from_r(trades: list[tuple[int, int, str, float, str]], total_assets: int) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avgR": 0.0, "pf": 0.0, "totR": 0.0, "ddR": 0.0, "rDd": 0.0, "posA": 0, "totA": total_assets}
    # Sort by exit time for realized equity curve & max drawdown
    ordered = sorted(trades, key=lambda x: (x[1], x[0]))
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    wins = 0
    pos_s = 0.0
    neg_s = 0.0
    by_sym: dict[str, float] = {}
    for _, _, sym, r, _ in ordered:
        cum += r
        if cum > peak:
            peak = cum
        dd = cum - peak
        if dd < max_dd:
            max_dd = dd
        if r > 0:
            wins += 1
            pos_s += r
        else:
            neg_s += -r
        by_sym[sym] = by_sym.get(sym, 0.0) + r
    r_dd = (cum / abs(max_dd)) if max_dd < -1e-6 else (999.0 if cum > 0 else 0.0)
    pf = (pos_s / neg_s) if neg_s > 1e-9 else (99.0 if pos_s > 0 else 0.0)
    pos_a = sum(1 for v in by_sym.values() if v > 0)
    return {
        "n": n,
        "wr": round(100.0 * wins / n, 1),
        "avgR": round(cum / n, 3),
        "pf": round(pf, 2),
        "totR": round(cum, 1),
        "ddR": round(max_dd, 1),
        "rDd": round(r_dd, 1),
        "posA": pos_a,
        "totA": len(by_sym),
    }


def main() -> None:
    t0 = time.perf_counter()
    # Index raw trades by (setup, exit, tf) -> sorted by entry_t
    buckets: dict[tuple[str, str, str], list[tuple[int, int, str, str, float, str]]] = {}
    asset_markets: dict[str, str] = {}
    all_assets: list[str] = []

    for tf in NATIVE_TFS:
        p = equity_report_path(tf)
        d = json.loads(p.read_text(encoding="utf-8"))
        if not all_assets:
            all_assets = list(d.get("assets", []))
            asset_markets = dict(d.get("assetMarkets", {}))
        for tr in d.get("trades", []):
            k = tr["k"]
            if k not in SETUPS:
                continue
            mkt = tr.get("m", "crypto")
            sym = tr["s"]
            ent = int(tr["t"])
            e_map = tr.get("e", {})
            for ex in EXITS:
                val = e_map.get(ex)
                if val is None:
                    continue
                key = (k, ex, tf)
                if key not in buckets:
                    buckets[key] = []
                buckets[key].append((ent, int(val[1]), sym, tf, float(val[0]), mkt))

    for key in buckets:
        buckets[key].sort(key=lambda x: x[0])

    mkt_counts = {
        "ALL": len(all_assets),
        **{m: sum(1 for s in all_assets if asset_markets.get(s, "crypto") == m) for m in MARKETS if m != "ALL"},
    }

    # Build compact per-market / per-overlap top tables (all 930 combos saved for ALL & 2020+!)
    summary_all: dict[str, list[dict[str, Any]]] = {}
    summary_2020: dict[str, list[dict[str, Any]]] = {}
    for per_sym in (True, False):
        mode = "per_symbol" if per_sym else "per_tf"
        rows_all = []
        rows_2020 = []
        for setup in SETUPS:
            for ex in EXITS:
                for subset in TF_SUBSETS:
                    merged: list[tuple[int, int, str, str, float, str]] = []
                    for tf in subset:
                        merged.extend(buckets.get((setup, ex, tf), ()))
                    if not merged:
                        continue
                    if len(subset) > 1:
                        merged.sort(key=lambda x: x[0])
                    deduped = _dedupe_trades(merged, per_sym)
                    tf_label = "+".join(subset)
                    m_all = _metrics_from_r(deduped, mkt_counts["ALL"])
                    t_2020 = [x for x in deduped if x[0] >= TS_2020]
                    t_is = [x for x in t_2020 if x[0] < TS_2024]
                    t_oos = [x for x in deduped if x[0] >= TS_2024]
                    m_2020 = _metrics_from_r(t_2020, mkt_counts["ALL"])
                    m_is = _metrics_from_r(t_is, mkt_counts["ALL"])
                    m_oos = _metrics_from_r(t_oos, mkt_counts["ALL"])
                    rows_all.append({
                        "s": setup, "e": ex, "tfs": tf_label, "ntf": len(subset),
                        **m_all,
                        "isAvgR": m_is["avgR"], "oosAvgR": m_oos["avgR"], "oosN": m_oos["n"], "oosTotR": m_oos["totR"], "oosPosA": m_oos["posA"],
                    })
                    rows_2020.append({
                        "s": setup, "e": ex, "tfs": tf_label, "ntf": len(subset),
                        **m_2020,
                        "isAvgR": m_is["avgR"], "oosAvgR": m_oos["avgR"], "oosN": m_oos["n"], "oosTotR": m_oos["totR"], "oosPosA": m_oos["posA"],
                    })
        rows_all.sort(key=lambda r: r["rDd"], reverse=True)
        rows_2020.sort(key=lambda r: r["rDd"], reverse=True)
        summary_all[mode] = rows_all
        summary_2020[mode] = rows_2020

    # Print key discoveries
    for mode in ("per_symbol", "per_tf"):
        print(f"\n=== TOP 10 ALL-TIME ({mode}, n>=50, ALL 24 assets) ===")
        top = [r for r in summary_all[mode] if r["n"] >= 50][:10]
        for i, r in enumerate(top, 1):
            print(f"  {i:2d}. {r['s']:13s} {r['tfs']:18s} {r['e']:11s} n={r['n']:5d} WR={r['wr']:4.1f}% avg={r['avgR']:+.3f}R PF={r['pf']:4.2f} tot={r['totR']:+7.1f}R DD={r['ddR']:6.1f}R R/DD={r['rDd']:5.1f} pos={r['posA']}/{r['totA']} | OOS={r['oosAvgR']:+.3f}R ({r['oosPosA']}/{r['totA']})")

        print(f"\n=== TOP 10 2020+ ({mode}, n>=50, ALL 24 assets) ===")
        top20 = [r for r in summary_2020[mode] if r["n"] >= 50][:10]
        for i, r in enumerate(top20, 1):
            print(f"  {i:2d}. {r['s']:13s} {r['tfs']:18s} {r['e']:11s} n={r['n']:5d} WR={r['wr']:4.1f}% avg={r['avgR']:+.3f}R PF={r['pf']:4.2f} tot={r['totR']:+7.1f}R DD={r['ddR']:6.1f}R R/DD={r['rDd']:5.1f} pos={r['posA']}/{r['totA']} | IS={r['isAvgR']:+.3f}R OOS={r['oosAvgR']:+.3f}R ({r['oosPosA']}/{r['totA']})")

    # Also find BEST "durable" multi-TF combos where BOTH IS (2020-23) AND OOS (2024-26) are strongly positive AND posA >= 18/24!
    print("\n=== TOP 10 DURABLE 2020+ (per_symbol, n>=100, IS>0, OOS>0, OOS pos>=16) ===")
    dur = [
        r for r in summary_2020["per_symbol"]
        if r["n"] >= 100 and r["isAvgR"] > 0.05 and r["oosAvgR"] > 0.05 and r["oosPosA"] >= 16
    ]
    dur.sort(key=lambda r: (r["oosAvgR"] * (r["rDd"] ** 0.5)), reverse=True)
    for i, r in enumerate(dur[:10], 1):
        print(f"  {i:2d}. {r['s']:13s} {r['tfs']:18s} {r['e']:11s} n={r['n']:5d} tot={r['totR']:+7.1f}R DD={r['ddR']:6.1f}R R/DD={r['rDd']:5.1f} pos={r['posA']}/{r['totA']} | IS={r['isAvgR']:+.3f}R OOS={r['oosAvgR']:+.3f}R ({r['oosPosA']} pos)")

    out = {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "comboCount": len(summary_all["per_symbol"]),
        "tfSubsetsCount": len(TF_SUBSETS),
        "allTime": summary_all,
        "from2020": summary_2020,
    }
    out_path = EVENTS_DIR / "tf_combos_summary.json"
    out_path.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    print(f"\nSaved {out_path} ({out_path.stat().st_size/1024:.1f} KB) in {time.perf_counter()-t0:.1f}s")


if __name__ == "__main__":
    main()
