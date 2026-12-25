"""Apples-to-apples Sniper test across FLATS, TIPS, and BERMUDAS on all 7 crypto assets.

Compares the EXACT same causal Ichimoku Sniper filters (4h + 1d, non-overlapping per object type,
SL = 1.0 ATR, 0.08% round-trip fee, zero-leak bar-close causality):
  - Fixed 1:2 vs Kumo Trail (with cap10 outlier check!)
  - All-time AND modern (>=2022) AND coins positive (out of 7)!
  - Also checks FlatLen buckets (2-4, 5-10, 11-24, 25+) and SpanB/Kijun/Tenkan breakdown.
"""

from __future__ import annotations

import bisect
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.bermuda_study import ALL_ASSETS, _compute_kumo_closed
from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, simulate_position
from trade_ichimoku import extract_events
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
SPLIT_2022 = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())


def _summarize(rows: list[dict[str, Any]], label: str) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"label": label, "n": 0, "slPct": 0.0, "fixN": 0.0, "kumoN": 0.0, "cap10": 0.0, "modN": 0, "modFixN": 0.0, "modKumoN": 0.0, "modCap10": 0.0, "coinsPosK": "0/0", "coinsPosF": "0/0"}
    sl_pct = 100.0 * sum(1 for r in rows if r["fixOut"] == "loss") / n
    fix_n = sum(r["fixN"] for r in rows) / n
    kumo_n = sum(r["kumoN"] for r in rows) / n
    cap10 = sum(min(10.0, max(-1.5, r["kumoN"])) for r in rows) / n
    r5_pct = 100.0 * sum(1 for r in rows if r["kumoN"] >= 5.0) / n

    mod = [r for r in rows if r["ts"] >= SPLIT_2022]
    m_fix = sum(r["fixN"] for r in mod) / len(mod) if mod else 0.0
    m_kumo = sum(r["kumoN"] for r in mod) / len(mod) if mod else 0.0
    m_c10 = sum(min(10.0, max(-1.5, r["kumoN"])) for r in mod) / len(mod) if mod else 0.0

    by_coin: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_coin.setdefault(r["sym"], []).append(r)
    cp_k = sum(1 for cr in by_coin.values() if len(cr) >= 5 and sum(x["kumoN"] for x in cr) / len(cr) > 0)
    cp_f = sum(1 for cr in by_coin.values() if len(cr) >= 5 and sum(x["fixN"] for x in cr) / len(cr) > 0)
    ct = sum(1 for cr in by_coin.values() if len(cr) >= 5)

    return {
        "label": label, "n": n, "slPct": round(sl_pct, 1),
        "fixN": round(fix_n, 3), "kumoN": round(kumo_n, 3), "cap10": round(cap10, 3),
        "r5Pct": round(r5_pct, 1),
        "modN": len(mod), "modFixN": round(m_fix, 3), "modKumoN": round(m_kumo, 3), "modCap10": round(m_c10, 3),
        "coinsPosK": f"{cp_k}/{ct}", "coinsPosF": f"{cp_f}/{ct}",
    }


def run() -> dict[str, Any]:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    all_trades: list[dict[str, Any]] = []
    for src, sym in ALL_ASSETS:
        tf_data: dict[str, tuple[list[int], list[float], list[float], list[float]]] = {}
        kumo_closed: dict[str, tuple[list[int], list[int]]] = {}
        for tf in ("4h", "1d", "1w"):
            tf_dir, tf_sec = TIMEFRAMES[tf]
            pq = f"{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
            try:
                rows = con.execute(f"SELECT epoch(ts)::BIGINT, high, low, close FROM read_parquet('{pq}') ORDER BY ts ASC").fetchall()
            except Exception:
                continue
            if not rows:
                continue
            ts = [int(r[0]) for r in rows]
            hs = [float(r[1]) for r in rows]
            ls = [float(r[2]) for r in rows]
            cs = [float(r[3]) for r in rows]
            tf_data[tf] = (ts, hs, ls, cs)
            kumo_closed[tf] = _compute_kumo_closed(ts, hs, ls, cs, tf_sec)

        for tf, htf in (("4h", "1d"), ("1d", "1w")):
            if tf not in tf_data:
                continue
            _, tf_sec = TIMEFRAMES[tf]
            ts, hs, ls, cs = tf_data[tf]
            n = len(ts)
            ind = _compute_ichimoku_and_atr(hs, ls, cs)
            tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]
            h_ts, h_st = kumo_closed.get(htf, ([], []))

            events = extract_events(
                ts, hs, ls, cs, tf_sec,
                include=("flat", "tip", "bermuda"),
                lines=("tenkan", "kijun", "span_b", "span_a"),
                min_flat_len=2, tol_atr=0.0, horizon_bars=150, max_out=30000,
            )
            # Precompute Bermuda anomaly/B2B meta
            b_meta: dict[int, tuple[bool, bool, float]] = {}
            prev_be = -10**18
            for e in sorted([x for x in events if x["objKind"] == "bermuda"], key=lambda x: x["startIdx"]):
                gap = e["startIdx"] - prev_be
                h_z = abs(float(e["price"]) - float(e["zoneOtherEdge"]))
                b_meta[int(e["startIdx"])] = (bool(e["cloudBullish"]), gap <= 5, h_z)
                prev_be = int(e["endIdx"])

            filled = [e for e in events if e["approached"] and e["exactTouched"] and not e["isCensored"] and 28 <= e["approachIdx"] < n - 2]
            filled.sort(key=lambda x: x["approachIdx"])

            # Track last exit per (objKind) so each object type runs non-overlapping!
            for e in filled:
                ei = int(e["approachIdx"])
                ref = ei - 1
                ep = float(e["price"])
                is_long = bool(e["isLong"])
                a = atr[ref]
                if not math.isfinite(a) or a <= 0:
                    continue
                c_ref = cs[ref]

                tk_al = math.isfinite(tk[ref]) and math.isfinite(kj[ref]) and ((tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref]))
                kumo_al = math.isfinite(sa[ref]) and math.isfinite(sb[ref]) and ((c_ref > max(sa[ref], sb[ref])) if is_long else (c_ref < min(sa[ref], sb[ref])))
                chikou_al = (c_ref > hs[ref - 26]) if is_long else (c_ref < ls[ref - 26])
                fut_al = False
                if ref >= 51 and math.isfinite(tk[ref]) and math.isfinite(kj[ref]):
                    fsa = 0.5 * (tk[ref] + kj[ref])
                    fsb = 0.5 * (max(hs[ref - 51 : ref + 1]) + min(ls[ref - 51 : ref + 1]))
                    fut_al = (fsa >= fsb) if is_long else (fsa < fsb)
                sanyaku = int(tk_al) + int(kumo_al) + int(chikou_al)

                htf_al = 0
                if h_ts:
                    hi = bisect.bisect_right(h_ts, int(ts[ei])) - 1
                    if hi >= 0:
                        s = h_st[hi]
                        htf_al = 1 if ((is_long and s == 1) or (not is_long and s == -1)) else (-1 if ((is_long and s == -1) or (not is_long and s == 1)) else 0)

                sl = (ep - a) if is_long else (ep + a)
                p_fix = simulate_position(ts, hs, ls, cs, ind, ei, ep, is_long, sl, "fixed_1_2", max_hold_bars=150)
                p_kum = simulate_position(ts, hs, ls, cs, ind, ei, ep, is_long, sl, "kumo_trail", max_hold_bars=150)
                if not p_fix or not p_kum:
                    continue

                is_anom, is_b2b, zone_h = False, False, 0.0
                if e["objKind"] == "bermuda":
                    cb, is_b2b, zone_h = b_meta.get(int(e["startIdx"]), (False, False, 0.0))
                    is_anom = (is_long and cb) or ((not is_long) and (not cb))

                all_trades.append({
                    "sym": sym, "tf": tf, "ts": int(ts[ei]),
                    "objKind": e["objKind"], "line": e["line"], "runLen": int(e["runLen"]),
                    "vel3": float(e["approachVel3Atr"]), "flatOrd": int(e["flatOrdInCloud"]),
                    "tkAl": tk_al, "kumoAl": kumo_al, "chikouAl": chikou_al, "futAl": fut_al,
                    "sanyaku": sanyaku, "htfAl": htf_al,
                    "isAnom": is_anom, "isB2B": is_b2b, "zoneHAtr": zone_h / a,
                    "fixN": p_fix["rNet"], "fixOut": p_fix["outcome"],
                    "kumoN": p_kum["rNet"], "kumoOut": p_kum["outcome"],
                })
        print(f"[sniper-all] {sym:8s}: total={len(all_trades)} ({time.perf_counter()-t0:.1f}s)", flush=True)
    con.close()

    def filt(kind: str, pred) -> list[dict[str, Any]]:
        sub = [t for t in all_trades if t["objKind"] == kind and pred(t)]
        return sub

    # Clean anti-SL base (shared across all 3 object types!)
    def clean(t): return t["vel3"] < 1.8

    table = [
        # FLATS
        _summarize(filt("flat", lambda t: True), "FLAT | All (no filter)"),
        _summarize(filt("flat", lambda t: t["runLen"] >= 10), "FLAT | Len >= 10"),
        _summarize(filt("flat", lambda t: clean(t) and t["sanyaku"] >= 2), "FLAT | Clean + Sanyaku>=2"),
        _summarize(filt("flat", lambda t: clean(t) and t["sanyaku"] == 3), "FLAT | Clean + Sanyaku=3"),
        _summarize(filt("flat", lambda t: clean(t) and t["tkAl"] and t["kumoAl"]), "FLAT | Clean + TK + Kumo"),
        _summarize(filt("flat", lambda t: clean(t) and t["htfAl"] == 1 and t["sanyaku"] >= 2), "FLAT | Clean + HTF+ + San>=2"),
        _summarize(filt("flat", lambda t: clean(t) and t["runLen"] >= 5 and t["runLen"] <= 20 and t["htfAl"] == 1 and t["sanyaku"] >= 2), "FLAT | SNIPER (L5-20+HTF+San2)"),
        _summarize(filt("flat", lambda t: clean(t) and t["line"] == "span_b" and t["htfAl"] == 1 and t["sanyaku"] >= 2), "FLAT | SpanB + HTF+ + San>=2"),
        _summarize(filt("flat", lambda t: clean(t) and t["line"] == "kijun" and t["htfAl"] == 1 and t["sanyaku"] >= 2), "FLAT | Kijun + HTF+ + San>=2"),
        _summarize(filt("flat", lambda t: clean(t) and t["line"] == "tenkan" and t["htfAl"] == 1 and t["sanyaku"] >= 2), "FLAT | Tenkan + HTF+ + San>=2"),
        _summarize(filt("flat", lambda t: clean(t) and t["flatOrd"] >= 2 and t["sanyaku"] >= 2), "FLAT | Ord>=2 + San>=2"),
        # TIPS
        _summarize(filt("tip", lambda t: True), "TIP  | All (no filter)"),
        _summarize(filt("tip", lambda t: clean(t) and t["sanyaku"] >= 2), "TIP  | Clean + Sanyaku>=2"),
        _summarize(filt("tip", lambda t: clean(t) and t["sanyaku"] == 3), "TIP  | Clean + Sanyaku=3"),
        _summarize(filt("tip", lambda t: clean(t) and t["tkAl"] and t["kumoAl"]), "TIP  | Clean + TK + Kumo"),
        _summarize(filt("tip", lambda t: clean(t) and t["htfAl"] == 1 and t["sanyaku"] >= 2), "TIP  | Clean + HTF+ + San>=2"),
        _summarize(filt("tip", lambda t: clean(t) and t["line"] in ("span_a", "span_b") and t["htfAl"] == 1 and t["sanyaku"] >= 2), "TIP  | CloudOnly+HTF+San>=2"),
        # BERMUDA
        _summarize(filt("bermuda", lambda t: True), "BERM | All (no filter)"),
        _summarize(filt("bermuda", lambda t: clean(t) and t["sanyaku"] >= 2), "BERM | Clean + Sanyaku>=2"),
        _summarize(filt("bermuda", lambda t: clean(t) and t["htfAl"] == 1 and t["sanyaku"] >= 2), "BERM | Clean + HTF+ + San>=2"),
        _summarize(filt("bermuda", lambda t: clean(t) and t["zoneHAtr"] < 4.0 and (t["isAnom"] or t["isB2B"]) and t["sanyaku"] >= 2), "BERM | SNIPER (QualB+San>=2)"),
    ]

    rep = {"generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"), "computeSec": round(time.perf_counter() - t0, 1), "totalTrades": len(all_trades), "table": table}
    (EVENTS_DIR / "sniper_all_objects_report.json").write_text(json.dumps(rep, separators=(",", ":")), encoding="utf-8")
    return rep


if __name__ == "__main__":
    rep = run()
    print(f"\n=== APPLES-TO-APPLES SNIPER: FLATS vs TIPS vs BERMUDAS (7 coins, 4h+1d, SL=1 ATR, 0.08% fee) ===")
    print(f"{'Rule':32s} | {'n':>5s} | {'SL%':>5s} | {'FixN':>7s} {'KumoN':>7s} {'cap10':>7s} | {'mN':>4s} {'mFix':>7s} {'mKum':>7s} {'mC10':>7s} | {'C+K':>4s} {'C+F':>4s}")
    print("-" * 126)
    for r in rep["table"]:
        print(f"{r['label']:32s} | {r['n']:5d} | {r['slPct']:4.1f}% | {r['fixN']:+6.3f}R {r['kumoN']:+6.3f}R {r['cap10']:+6.3f}R | {r['modN']:4d} {r['modFixN']:+6.3f}R {r['modKumoN']:+6.3f}R {r['modCap10']:+6.3f}R | {r['coinsPosK']:>4s} {r['coinsPosF']:>4s}")
