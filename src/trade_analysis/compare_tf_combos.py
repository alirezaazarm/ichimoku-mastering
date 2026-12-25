"""Exhaustive 31 TF-subset portfolio sweep across all 10 setups x 3 exits (930 combos).

Uses the zero-leak, fee-adjusted trade datasets in `data/events/equity_curves_{15m,1h,4h,1d,1w}.json`
(now including exact bar-by-bar `maeR` per trade for Floating Equity Drawdown!).

Evaluates EVERY non-empty subset of the 5 native chart timeframes (2^5 - 1 = 31 combos)
under BOTH:
  - `per_symbol`: strict 1 open position per symbol across selected TFs (NO risk doubling!)
  - `per_tf`    : 1 open position per (symbol, tf)

Computes BOTH:
  - Closed-trade Balance DD (`ddR`)
  - Conservative Open-Position Floating Equity DD (`flDdR`, `flAbsDdR`, `maxOpen`)
    using a sweep-line across ALL simultaneously open trades' exact `maeR`!

Writes compact cached summary to `data/events/tf_combos_summary.json`.
"""

from __future__ import annotations

import itertools
import json
import time
from datetime import datetime, timezone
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

TF_SUBSETS: list[tuple[str, ...]] = [
    comb for r in range(1, len(NATIVE_TFS) + 1) for comb in itertools.combinations(NATIVE_TFS, r)
]


def _dedupe_trades(
    trades: list[tuple[int, int, str, str, float, float, str]], per_symbol: bool
) -> list[tuple[int, int, str, float, float, str]]:
    """Input: (entry_t, exit_t, sym, tf, r, mae_r, mkt)."""
    last_exit: dict[str, int] = {}
    out: list[tuple[int, int, str, float, float, str]] = []
    for t, ex_t, sym, tf, r, mae_r, mkt in trades:
        key = sym if per_symbol else f"{sym}|{tf}"
        if t <= last_exit.get(key, -1):
            continue
        last_exit[key] = ex_t
        out.append((t, ex_t, sym, r, mae_r, mkt))
    return out


def _metrics_with_floating_dd(
    trades: list[tuple[int, int, str, float, float, str]], total_assets: int
) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "n": 0, "wr": 0.0, "avgR": 0.0, "pf": 0.0, "totR": 0.0,
            "ddR": 0.0, "flDdR": 0.0, "flAbsDdR": 0.0, "maxOpen": 0,
            "rDd": 0.0, "flRDd": 0.0, "posA": 0, "totA": total_assets,
        }

    # 1) Balance curve & metrics (sorted by realized exit time)
    ordered = sorted(trades, key=lambda x: (x[1], x[0]))
    cum = peak = max_dd = 0.0
    wins = 0
    pos_s = neg_s = 0.0
    by_sym: dict[str, float] = {}
    for _, _, sym, r, _, _ in ordered:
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

    # 2) Sweep-line Floating Equity DD (conservative envelope: adds each open trade's maeR while open!)
    # Event tuple: (ts, kind, delta_realized, delta_unreal, delta_open)
    # Process exits (kind=0) BEFORE same-timestamp entries (kind=1) to avoid phantom double-count on rollover.
    ev: list[tuple[int, int, float, float, int]] = []
    for t, ex_t, _, r, mae_r, _ in trades:
        adv = min(0.0, mae_r)
        ev.append((t, 1, 0.0, adv, 1))
        ev.append((ex_t, 0, r, -adv, -1))
    ev.sort(key=lambda x: (x[0], x[1]))

    realized = 0.0
    unreal = 0.0
    cur_open = 0
    max_open = 0
    fl_peak = 0.0
    fl_max_dd = 0.0
    fl_min_eq = 0.0
    for _, _, dr, du, do in ev:
        realized += dr
        unreal += du
        cur_open += do
        if cur_open > max_open:
            max_open = cur_open
        fl_eq = realized + unreal
        if fl_eq > fl_peak:
            fl_peak = fl_eq
        if fl_eq < fl_min_eq:
            fl_min_eq = fl_eq
        fdd = fl_eq - fl_peak
        if fdd < fl_max_dd:
            fl_max_dd = fdd

    r_dd = (cum / abs(max_dd)) if max_dd < -1e-6 else (999.0 if cum > 0 else 0.0)
    fl_r_dd = (cum / abs(fl_max_dd)) if fl_max_dd < -1e-6 else (999.0 if cum > 0 else 0.0)
    pf = (pos_s / neg_s) if neg_s > 1e-9 else (99.0 if pos_s > 0 else 0.0)
    pos_a = sum(1 for v in by_sym.values() if v > 0)
    return {
        "n": n,
        "wr": round(100.0 * wins / n, 1),
        "avgR": round(cum / n, 3),
        "pf": round(pf, 2),
        "totR": round(cum, 1),
        "ddR": round(max_dd, 1),
        "flDdR": round(fl_max_dd, 1),
        "flAbsDdR": round(min(0.0, fl_min_eq), 1),
        "maxOpen": max_open,
        "rDd": round(r_dd, 1),
        "flRDd": round(fl_r_dd, 1),
        "posA": pos_a,
        "totA": len(by_sym),
    }


def main() -> None:
    t0 = time.perf_counter()
    buckets: dict[tuple[str, str, str], list[tuple[int, int, str, str, float, float, str]]] = {}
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
                mae_r = float(val[3]) if len(val) > 3 else min(0.0, float(val[0]))
                key = (k, ex, tf)
                buckets.setdefault(key, []).append((ent, int(val[1]), sym, tf, float(val[0]), mae_r, mkt))

    for key in buckets:
        buckets[key].sort(key=lambda x: x[0])

    tot_assets = len(all_assets)
    summary_all: dict[str, list[dict[str, Any]]] = {}
    summary_2020: dict[str, list[dict[str, Any]]] = {}

    for per_sym in (True, False):
        mode = "per_symbol" if per_sym else "per_tf"
        rows_all = []
        rows_2020 = []
        for setup in SETUPS:
            for ex in EXITS:
                for subset in TF_SUBSETS:
                    merged: list[tuple[int, int, str, str, float, float, str]] = []
                    for tf in subset:
                        merged.extend(buckets.get((setup, ex, tf), ()))
                    if not merged:
                        continue
                    if len(subset) > 1:
                        merged.sort(key=lambda x: x[0])
                    deduped = _dedupe_trades(merged, per_sym)
                    tf_label = "+".join(subset)
                    m_all = _metrics_with_floating_dd(deduped, tot_assets)
                    t_2020 = [x for x in deduped if x[0] >= TS_2020]
                    t_is = [x for x in t_2020 if x[0] < TS_2024]
                    t_oos = [x for x in deduped if x[0] >= TS_2024]
                    m_2020 = _metrics_with_floating_dd(t_2020, tot_assets)
                    m_is = _metrics_with_floating_dd(t_is, tot_assets)
                    m_oos = _metrics_with_floating_dd(t_oos, tot_assets)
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
        rows_all.sort(key=lambda r: r["flRDd"], reverse=True)
        rows_2020.sort(key=lambda r: r["flRDd"], reverse=True)
        summary_all[mode] = rows_all
        summary_2020[mode] = rows_2020

    print("\n=== TOP 10 ALL-TIME (per_symbol, n>=50, sorted by FLOATING R/DD!) ===")
    for i, r in enumerate([x for x in summary_all["per_symbol"] if x["n"] >= 50][:10], 1):
        print(f"  {i:2d}. {r['s']:13s} {r['tfs']:18s} {r['e']:11s} n={r['n']:5d} tot={r['totR']:+7.1f}R balDD={r['ddR']:6.1f}R flDD={r['flDdR']:6.1f}R flAbs={r['flAbsDdR']:5.1f}R flR/DD={r['flRDd']:4.1f} opn={r['maxOpen']:2d} pos={r['posA']}/{r['totA']} OOS={r['oosAvgR']:+.3f}R")

    print("\n=== TOP 10 2020+ (per_symbol, n>=50, sorted by FLOATING R/DD!) ===")
    for i, r in enumerate([x for x in summary_2020["per_symbol"] if x["n"] >= 50][:10], 1):
        print(f"  {i:2d}. {r['s']:13s} {r['tfs']:18s} {r['e']:11s} n={r['n']:5d} tot={r['totR']:+7.1f}R balDD={r['ddR']:6.1f}R flDD={r['flDdR']:6.1f}R flAbs={r['flAbsDdR']:5.1f}R flR/DD={r['flRDd']:4.1f} opn={r['maxOpen']:2d} pos={r['posA']}/{r['totA']} IS={r['isAvgR']:+.3f}R OOS={r['oosAvgR']:+.3f}R")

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
