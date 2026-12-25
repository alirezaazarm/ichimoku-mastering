"""Sniper Ichimoku Stack & Stop-Out Killer Evaluation across all 7 crypto assets.

Tests the FULL classic Ichimoku family on Bermudas (zero-leak, bar-close causal, 0.08% fee):
  1. TK Alignment (Tenkan > Kijun for Long, Tenkan < Kijun for Short)
  2. Chikou Span Clear (close[t-1] > high[t-27] for Long, < low[t-27] for Short — FIRST TIME tested!)
  3. Current Kumo Agreement (close[t-1] outside Kumo in trade direction)
  4. Future +26 Kumo Color Agreement (causally known from bars <= t-1!)
  5. Sanyaku Score (0..3: Kumo + TK + Chikou aligned)
  6. Combined Sniper Filter: Anti-Stop-Out + Quality Bermuda + Ichimoku Alignment + Kumo Trail!

Checks BOTH all-time AND modern (>=2022) AND cap10 (no single-outlier illusion!) AND coins positive (out of 7).
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.bermuda_study import ALL_ASSETS, STUDY_TFS
from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"


def sniper_report_path() -> Path:
    return EVENTS_DIR / "sniper_ichimoku_report.json"


def run_sniper_study() -> dict[str, Any]:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    pq_in = EVENTS_DIR / "bermudas_all7.parquet"
    cur = con.execute(f"SELECT * FROM read_parquet('{pq_in}') WHERE NOT isCensored")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    # Group by (source, symbol, tf) so we load each OHLC series exactly once
    by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for r in rows:
        by_key.setdefault((r["source"], r["symbol"], r["tf"]), []).append(r)

    enriched: list[dict[str, Any]] = []
    for (src, sym, tf), recs in by_key.items():
        tf_dir, _ = TIMEFRAMES[tf]
        pq_ohlc = f"{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
        ohlc = con.execute(
            f"SELECT epoch(ts)::BIGINT, high, low, close FROM read_parquet('{pq_ohlc}') ORDER BY ts ASC"
        ).fetchall()
        if not ohlc:
            continue
        times = [int(x[0]) for x in ohlc]
        highs = [float(x[1]) for x in ohlc]
        lows = [float(x[2]) for x in ohlc]
        closes = [float(x[3]) for x in ohlc]
        ind = _compute_ichimoku_and_atr(highs, lows, closes)
        tk, kj, sa, sb = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"]
        ts_map = {t: i for i, t in enumerate(times)}
        n = len(times)

        for r in recs:
            ti = ts_map.get(int(r["touchTime"]), -1)
            if ti < 28 or ti >= n:
                continue
            ref = ti - 1  # strictly closed bar BEFORE touch!
            is_long = bool(r["isLong"])
            c = closes[ref]

            # 1) TK cross alignment
            tk_al = False
            if math.isfinite(tk[ref]) and math.isfinite(kj[ref]):
                tk_al = (tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref])

            # 2) Chikou Span (Lagging Span) in open air (vs bar 26 periods earlier!)
            past_i = ref - 26
            chikou_clear = False
            if past_i >= 0:
                chikou_clear = (c > highs[past_i]) if is_long else (c < lows[past_i])
            chikou_vs_close = False
            if past_i >= 0:
                chikou_vs_close = (c > closes[past_i]) if is_long else (c < closes[past_i])

            # 3) Price vs Current Kumo (strictly closed bar ref)
            kumo_al = False
            if math.isfinite(sa[ref]) and math.isfinite(sb[ref]):
                k_hi = max(sa[ref], sb[ref])
                k_lo = min(sa[ref], sb[ref])
                kumo_al = (c > k_hi) if is_long else (c < k_lo)

            # 4) Future +26 Kumo color (CAUSALLY computed from tenkan/kijun/span_b at bar `ref`!)
            fut_kumo_al = False
            if ref >= 51 and math.isfinite(tk[ref]) and math.isfinite(kj[ref]):
                fut_sa = 0.5 * (tk[ref] + kj[ref])
                fut_sb = 0.5 * (max(highs[ref - 51 : ref + 1]) + min(lows[ref - 51 : ref + 1]))
                fut_kumo_al = (fut_sa >= fut_sb) if is_long else (fut_sa < fut_sb)

            # 5) Kijun slope aligned (equilibrium moving in trade direction over last 5 bars)
            kj_slope_al = False
            if ref >= 5 and math.isfinite(kj[ref]) and math.isfinite(kj[ref - 5]):
                kj_slope_al = (kj[ref] > kj[ref - 5]) if is_long else (kj[ref] < kj[ref - 5])

            sanyaku = int(tk_al) + int(chikou_clear) + int(kumo_al)
            r["tkAligned"] = tk_al
            r["chikouClear"] = chikou_clear
            r["chikouCloseAl"] = chikou_vs_close
            r["kumoAligned"] = kumo_al
            r["futKumoAligned"] = fut_kumo_al
            r["kijunSlopeAl"] = kj_slope_al
            r["sanyaku"] = sanyaku
            enriched.append(r)

    # Save enriched dataframe into DuckDB temp table for ultra-fast slicing
    pq_tmp = EVENTS_DIR / "bermudas_sniper_all7.parquet"
    import os, tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tmp:
        tp = tmp.name
        for e in enriched:
            tmp.write(json.dumps(e, separators=(",", ":")) + "\n")
    try:
        con.execute(f"COPY (SELECT * FROM read_json_auto('{tp}', maximum_object_size=1048576)) TO '{pq_tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        if os.path.exists(tp):
            os.remove(tp)

    # Evaluate individual Ichimoku members + Sniper filter combinations!
    clean_base = "avgThickAtr < 1.5 AND fillRatio >= 0.35 AND vel3Atr < 1.8"
    quality_b = "(isAnomalyColor OR isBackToBack)"

    specs = [
        ("BASE", "All Bermudas (no filter)", "1=1"),
        ("CLEAN_ONLY", "Anti-SL Base (drop thick/sliver/spike)", clean_base),
        ("TK_ON", "TK Aligned (Tenkan vs Kijun)", "tkAligned = true"),
        ("TK_OFF", "TK Against", "tkAligned = false"),
        ("CHIKOU_ON", "Chikou Clear (vs H/L -26)", "chikouClear = true"),
        ("CHIKOU_OFF", "Chikou Blocked", "chikouClear = false"),
        ("KUMO_ON", "Price Outside Kumo (Aligned)", "kumoAligned = true"),
        ("KUMO_OFF", "Price Inside/Against Kumo", "kumoAligned = false"),
        ("FUT_KUMO_ON", "Future +26 Kumo Aligned", "futKumoAligned = true"),
        ("FUT_KUMO_OFF", "Future +26 Kumo Against", "futKumoAligned = false"),
        ("KJ_SLOPE_ON", "Kijun Slope Aligned (5b)", "kijunSlopeAl = true"),
        ("KJ_SLOPE_OFF", "Kijun Slope Against", "kijunSlopeAl = false"),
        ("SANYAKU_0", "Sanyaku = 0 (all against)", "sanyaku = 0"),
        ("SANYAKU_1", "Sanyaku = 1", "sanyaku = 1"),
        ("SANYAKU_2", "Sanyaku = 2", "sanyaku = 2"),
        ("SANYAKU_3", "Sanyaku = 3 (FULL PERFECT!)", "sanyaku = 3"),
        ("QUAL_B", "Quality Bermuda (Anom OR B2B)", quality_b),
        ("QUAL_B_CLEAN", "Clean + Quality Bermuda", f"{clean_base} AND {quality_b}"),
        ("SNIPER_S2", "SNIPER: Clean + Sanyaku≥2", f"{clean_base} AND sanyaku >= 2"),
        ("SNIPER_S3", "SNIPER: Clean + Sanyaku=3", f"{clean_base} AND sanyaku = 3"),
        ("SNIPER_A", "SNIPER: Clean + QualB + Sanyaku≥2", f"{clean_base} AND {quality_b} AND sanyaku >= 2"),
        ("SNIPER_B", "SNIPER: Clean + QualB + Chikou + FutK", f"{clean_base} AND {quality_b} AND chikouClear AND futKumoAligned"),
        ("SNIPER_C", "SNIPER: Clean + HTF_With + Sanyaku≥2", f"{clean_base} AND htfKumoAligned = 1 AND sanyaku >= 2"),
        ("SNIPER_D", "SNIPER: Clean + QualB + HTF_With", f"{clean_base} AND {quality_b} AND htfKumoAligned = 1"),
        ("SNIPER_E", "SNIPER 4h+1d: Clean + Sanyaku=3", f"tf IN ('4h','1d') AND {clean_base} AND sanyaku = 3"),
        ("SNIPER_F", "SNIPER 4h+1d: Clean + QualB + Sanyaku≥2", f"tf IN ('4h','1d') AND {clean_base} AND {quality_b} AND sanyaku >= 2"),
        ("SNIPER_G", "SNIPER 4h+1d: Clean + QualB + HTF_With", f"tf IN ('4h','1d') AND {clean_base} AND {quality_b} AND htfKumoAligned = 1"),
        ("SNIPER_H", "SNIPER: Clean + ANOM + B2B + Sanyaku≥2", f"{clean_base} AND isAnomalyColor AND isBackToBack AND sanyaku >= 2"),
    ]

    results = []
    split_ts = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
    for key, label, wsql in specs:
        r = con.execute(f"""
            SELECT
                count(*) AS n,
                round(100.0 * avg(CASE WHEN aStopped THEN 1.0 ELSE 0.0 END), 1) AS sl_pct,
                round(avg(aFixN), 3) AS fix_n,
                round(avg(aKumoN), 3) AS kumo_n,
                round(avg(LEAST(10.0, GREATEST(-1.5, aKumoN))), 3) AS cap10_n,
                round(100.0 * avg(CASE WHEN mfeAtr >= 5 AND maeAtr <= 1 THEN 1.0 ELSE 0.0 END), 1) AS r5_pct,
                round(sum(CASE WHEN touchTime >= {split_ts} THEN 1 ELSE 0 END), 0) AS mod_n,
                round(avg(CASE WHEN touchTime >= {split_ts} THEN aKumoN END), 3) AS mod_kumo_n,
                round(avg(CASE WHEN touchTime >= {split_ts} THEN LEAST(10.0, GREATEST(-1.5, aKumoN)) END), 3) AS mod_cap10_n,
                round(quantile_cont(mfeAtr, 0.75), 2) AS mfe75
            FROM read_parquet('{pq_tmp}')
            WHERE {wsql}
        """).fetchone()
        n_c = int(r[0] or 0)
        if n_c == 0:
            continue
        # Count how many of the 7 coins have positive avg aKumoN
        coin_rows = con.execute(f"""
            SELECT symbol, count(*), avg(aKumoN)
            FROM read_parquet('{pq_tmp}') WHERE {wsql} GROUP BY 1
        """).fetchall()
        coins_pos = sum(1 for _, cn, av in coin_rows if cn >= 3 and (av or 0) > 0)
        coins_tot = sum(1 for _, cn, _ in coin_rows if cn >= 3)

        results.append({
            "key": key, "label": label, "n": n_c,
            "slPct": float(r[1] or 0),
            "fixN": float(r[2] or 0),
            "kumoN": float(r[3] or 0),
            "cap10N": float(r[4] or 0),
            "r5Pct": float(r[5] or 0),
            "mfe75": float(r[9] or 0),
            "modN": int(r[6] or 0),
            "modKumoN": float(r[7] or 0),
            "modCap10N": float(r[8] or 0),
            "coinsPos": f"{coins_pos}/{coins_tot}",
        })

    con.close()
    rep = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "computeSec": round(time.perf_counter() - t0, 1),
        "totalRows": len(enriched),
        "results": results,
    }
    sniper_report_path().write_text(json.dumps(rep, separators=(",", ":")), encoding="utf-8")
    return rep


if __name__ == "__main__":
    rep = run_sniper_study()
    print(f"\n=== ICHIMOKU SNIPER STUDY ({rep['totalRows']} Bermudas across 7 coins, {rep['computeSec']}s) ===")
    print(f"{'Filter':40s} | {'n':>4s} | {'SL%':>5s} | {'FixN':>7s} {'KumoN':>7s} {'cap10':>7s} | {'≥5R%':>5s} | {'mN':>4s} {'mKumo':>7s} {'mC10':>7s} | {'Coins+'}")
    print("-" * 130)
    for r in rep["results"]:
        print(f"{r['label']:40s} | {r['n']:4d} | {r['slPct']:4.1f}% | {r['fixN']:+6.3f}R {r['kumoN']:+6.3f}R {r['cap10N']:+6.3f}R | {r['r5Pct']:4.1f}% | {r['modN']:4d} {r['modKumoN']:+6.3f}R {r['modCap10N']:+6.3f}R | {r['coinsPos']}")
