"""Phase 2: Causal, Fee-Adjusted, Cross-Asset Statistical Validation.

Tests every Phase 1 hypothesis rigorously using DuckDB over the portable Phase 1
Parquet files (zero extra RAM overhead, runs in ~1-2 seconds):
  1. Causal Tip verdict (after fixing end_idx = cloud_end).
  2. Fee-adjusted net expectancy (0.04% maker / 0.08% mixed / 0.12% taker round-trip).
  3. Statistical significance (z-score vs 33.33% random-walk null, 95% CI).
  4. Dissecting HTF Confluence, ForceNet Against, Stacked, and FlatLen 25+ (incl. breakout flip!).
  5. Multi-feature interaction matrix.
  6. Cross-Asset out-of-sample validation: BTCUSD -> ETHUSD -> XRPUSD.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_web.config import DATA_DIR

EVENTS_DIR = DATA_DIR / "events"
P0 = 1.0 / 3.0  # Null win rate for 1:2 R:R random walk


def phase2_report_path() -> Path:
    return EVENTS_DIR / "phase2_report.json"


def _wilson_z(wins: int, n: int) -> tuple[float, float, float]:
    """Return (z_vs_random_walk, ci95_lo_pct, ci95_hi_pct)."""
    if n <= 0:
        return 0.0, 0.0, 0.0
    p = wins / n
    se0 = math.sqrt(P0 * (1.0 - P0) / n)
    z = (p - P0) / se0 if se0 > 0 else 0.0
    z95 = 1.96
    denom = 1.0 + z95 * z95 / n
    center = (p + z95 * z95 / (2.0 * n)) / denom
    half = z95 * math.sqrt((p * (1.0 - p) + z95 * z95 / (4.0 * n)) / n) / denom
    return round(z, 2), round(max(0.0, (center - half) * 100.0), 1), round(min(100.0, (center + half) * 100.0), 1)


def _eval_sql_slice(
    con: duckdb.DuckDBPyConnection,
    pq: Path,
    where_sql: str,
    *,
    sl_col: str = "hit1m_1atr_2r",
    sl_mult: float = 1.0,
    fee_pct_rt: float = 0.08,
    flip_breakout: bool = False,
) -> dict[str, Any]:
    """Evaluate exact 1m-resolved trades under a filter."""
    row = con.execute(
        f"""
        SELECT
            count(*) AS n,
            sum(CASE WHEN {sl_col} >= 2.0 THEN 1 ELSE 0 END) AS wins,
            sum(CASE WHEN {sl_col} <= -1.0 THEN 1 ELSE 0 END) AS stops,
            avg(LEAST(1.5, {fee_pct_rt} / GREATEST(atrPct * {sl_mult}, 0.02))) AS avg_fee_r,
            quantile_cont(mae1mAtr, 0.50) AS mae50,
            quantile_cont(mae1mAtr, 0.80) AS mae80,
            quantile_cont(mfe1mAtr, 0.50) AS mfe50
        FROM read_parquet('{pq}')
        WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
          AND {sl_col} IN (-1.0, 2.0)
          AND ({where_sql})
        """
    ).fetchone()
    n = int(row[0] or 0)
    wins = int(row[1] or 0)
    stops = int(row[2] or 0)
    if flip_breakout:
        # Rough directional symmetry check for SL=1R, TP=1R/2R intuition: report raw stop rate
        wins_b = stops
        stops_b = wins
        wins, stops = wins_b, stops_b
    avg_fee_r = float(row[3] or 0.0)
    if n == 0:
        return {"n": 0, "wins": 0, "wr": 0.0, "evGross": 0.0, "evNet": 0.0, "feeR": 0.0, "z": 0.0, "ciLo": 0.0, "ciHi": 0.0, "mae80": 0.0, "mfe50": 0.0}
    wr = wins / n
    ev_gross = (wins * 2.0 - stops * 1.0) / n
    ev_net = ev_gross - avg_fee_r
    z, lo, hi = _wilson_z(wins, n)
    return {
        "n": n,
        "wins": wins,
        "wr": round(wr * 100.0, 2),
        "evGross": round(ev_gross, 3),
        "evNet": round(ev_net, 3),
        "feeR": round(avg_fee_r, 3),
        "z": z,
        "ciLo": lo,
        "ciHi": hi,
        "mae80": round(float(row[5] or 0.0), 2),
        "mfe50": round(float(row[6] or 0.0), 2),
    }


def _year_series(con: duckdb.DuckDBPyConnection, pq: Path, where_sql: str) -> list[dict[str, Any]]:
    rows = con.execute(
        f"""
        SELECT
            year(to_timestamp(approachTime)) AS yr,
            count(*) AS n,
            sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 1 ELSE 0 END) AS wins,
            avg(LEAST(1.5, 0.08 / GREATEST(atrPct, 0.02))) AS avg_fee_r
        FROM read_parquet('{pq}')
        WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
          AND hit1m_1atr_2r IN (-1.0, 2.0)
          AND ({where_sql})
        GROUP BY 1 ORDER BY 1
        """
    ).fetchall()
    out = []
    for yr, n, wins, fee_r in rows:
        n_i, w_i = int(n), int(wins)
        if n_i < 20:
            continue
        ev_g = (w_i * 2.0 - (n_i - w_i)) / n_i
        out.append({
            "year": int(yr),
            "n": n_i,
            "wr": round(100.0 * w_i / n_i, 1),
            "evGross": round(ev_g, 3),
            "evNet": round(ev_g - float(fee_r or 0.0), 3),
        })
    return out


def _asset_summary(con: duckdb.DuckDBPyConnection, source: str, symbol: str) -> dict[str, Any]:
    pq = EVENTS_DIR / f"{source}_{symbol}_phase1_events.parquet"
    if not pq.exists():
        return {"source": source, "symbol": symbol, "available": False}

    hypotheses = [
        ("baseline", "All 1m-Exact", "1=1"),
        ("obj_flat", "Flat (all)", "objKind = 'flat'"),
        ("obj_tip", "Tip (causal cloud_end)", "objKind = 'tip'"),
        ("obj_bermuda", "Bermuda", "objKind = 'bermuda'"),
        ("htf_0", "HTF Conf = 0", "htfConfluence = 0"),
        ("htf_1p", "HTF Conf ≥ 1", "htfConfluence >= 1"),
        ("htf_2p", "HTF Conf ≥ 2", "htfConfluence >= 2"),
        ("stacked", "Stacked (merged lines)", "isStacked = true"),
        ("single", "Single (unmerged)", "isStacked = false"),
        ("flat_short", "Flat Len 2-4", "objKind = 'flat' AND runLen BETWEEN 2 AND 4"),
        ("flat_mid", "Flat Len 5-10", "objKind = 'flat' AND runLen BETWEEN 5 AND 10"),
        ("flat_long", "Flat Len 25+", "objKind = 'flat' AND runLen >= 25"),
        ("force_against", "ForceNet Against (<-2)", "forceNet < -2.0"),
        ("force_with", "ForceNet With (>+2)", "forceNet > 2.0"),
        ("vel_slow", "Velocity Slow (<0.5)", "approachVel3Atr < 0.5"),
        ("vel_spike", "Velocity Spike (≥1.8)", "approachVel3Atr >= 1.8"),
        ("with_trend", "With HTF Kumo Trend", "(isLong AND htfKumoState = 1) OR (NOT isLong AND htfKumoState = -1)"),
        ("counter_trend", "Counter HTF Kumo Trend", "(isLong AND htfKumoState = -1) OR (NOT isLong AND htfKumoState = 1)"),
        # Combo interactions
        ("combo_htf_force", "HTF≥1 + Force Against", "htfConfluence >= 1 AND forceNet < -2.0"),
        ("combo_htf_trend", "HTF≥1 + With HTF Trend", "htfConfluence >= 1 AND ((isLong AND htfKumoState = 1) OR (NOT isLong AND htfKumoState = -1))"),
        ("combo_wknd_highvol", "Weekend + HighVol", "extract(dow from to_timestamp(approachTime)) IN (0,6) AND atrRegimePct >= 0.75"),
        ("combo_clean_setup", "WithTrend + MidDist(2-12) + Age≤200", "((isLong AND htfKumoState = 1) OR (NOT isLong AND htfKumoState = -1)) AND maxDistBeforeAtr BETWEEN 2 AND 12 AND ageBars <= 200"),
        ("combo_clean_hivol", "WithTrend + HighVol + Flat≤10", "((isLong AND htfKumoState = 1) OR (NOT isLong AND htfKumoState = -1)) AND atrRegimePct >= 0.75 AND runLen <= 10"),
        ("combo_4h1d_clean", "4h+1d · WithTrend + HighVol", "tf IN ('4h','1d') AND ((isLong AND htfKumoState = 1) OR (NOT isLong AND htfKumoState = -1)) AND atrRegimePct >= 0.75"),
        ("combo_htf_not_cntr", "HTF≥1 + Not Counter-Trend", "htfConfluence >= 1 AND NOT ((isLong AND htfKumoState = -1) OR (NOT isLong AND htfKumoState = 1))"),
        ("combo_htf_stacked", "HTF≥1 + Stacked", "htfConfluence >= 1 AND isStacked = true"),
        ("combo_htf_tip", "HTF≥1 + Causal Tip", "htfConfluence >= 1 AND objKind = 'tip'"),
        ("combo_4h_htf", "4h+1d · HTF≥1", "tf IN ('4h','1d') AND htfConfluence >= 1"),
        ("combo_4h_force", "4h+1d · Force Against", "tf IN ('4h','1d') AND forceNet < -2.0"),
        ("combo_4h_htf_force", "4h+1d · HTF≥1 + Force Against", "tf IN ('4h','1d') AND htfConfluence >= 1 AND forceNet < -2.0"),
    ]

    results = []
    for key, label, where_sql in hypotheses:
        r10 = _eval_sql_slice(con, pq, where_sql, sl_col="hit1m_1atr_2r", sl_mult=1.0, fee_pct_rt=0.08)
        r15 = _eval_sql_slice(con, pq, where_sql, sl_col="hit1m_15atr_2r", sl_mult=1.5, fee_pct_rt=0.08)
        r10_maker = _eval_sql_slice(con, pq, where_sql, sl_col="hit1m_1atr_2r", sl_mult=1.0, fee_pct_rt=0.04)
        results.append({
            "key": key,
            "label": label,
            "sl1": r10,
            "sl15": r15,
            "makerNetEV": r10_maker["evNet"],
        })

    # Fee drag per timeframe
    fee_by_tf = []
    for tf, n, avg_atr, fee04, fee08, fee12, wr, ev_g in con.execute(
        f"""
        SELECT tf, count(*),
               round(avg(atrPct), 3),
               round(avg(LEAST(1.5, 0.04 / GREATEST(atrPct, 0.02))), 3),
               round(avg(LEAST(1.5, 0.08 / GREATEST(atrPct, 0.02))), 3),
               round(avg(LEAST(1.5, 0.12 / GREATEST(atrPct, 0.02))), 3),
               round(100.0 * sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 1 ELSE 0 END) / count(*), 2),
               round(sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 2.0 ELSE -1.0 END) / count(*), 3)
        FROM read_parquet('{pq}')
        WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
          AND hit1m_1atr_2r IN (-1.0, 2.0)
        GROUP BY 1 ORDER BY avg(atrPct) ASC
        """
    ).fetchall():
        fee_by_tf.append({
            "tf": tf, "n": int(n), "avgAtrPct": float(avg_atr),
            "fee04R": float(fee04), "fee08R": float(fee08), "fee12R": float(fee12),
            "wr": float(wr), "evGross": float(ev_g),
            "evNet04": round(float(ev_g) - float(fee04), 3),
            "evNet08": round(float(ev_g) - float(fee08), 3),
            "evNet12": round(float(ev_g) - float(fee12), 3),
        })

    # Yearly stability for the top hypotheses
    yearly = {
        "htf_1p": _year_series(con, pq, "htfConfluence >= 1"),
        "force_against": _year_series(con, pq, "forceNet < -2.0"),
        "obj_tip": _year_series(con, pq, "objKind = 'tip'"),
        "combo_htf_force": _year_series(con, pq, "htfConfluence >= 1 AND forceNet < -2.0"),
    }

    # Verdict flags for Flat 25+ breakdown (fade vs trend breakout intuition)
    flat25_by_dir = {
        "long": _eval_sql_slice(con, pq, "objKind = 'flat' AND runLen >= 25 AND isLong = true"),
        "short": _eval_sql_slice(con, pq, "objKind = 'flat' AND runLen >= 25 AND isLong = false"),
        "withTrend": _eval_sql_slice(con, pq, "objKind = 'flat' AND runLen >= 25 AND ((isLong AND htfKumoState=1) OR (NOT isLong AND htfKumoState=-1))"),
        "counterTrend": _eval_sql_slice(con, pq, "objKind = 'flat' AND runLen >= 25 AND ((isLong AND htfKumoState=-1) OR (NOT isLong AND htfKumoState=1))"),
    }

    return {
        "source": source,
        "symbol": symbol,
        "available": True,
        "hypotheses": results,
        "feeByTf": fee_by_tf,
        "yearly": yearly,
        "flat25Detail": flat25_by_dir,
    }


def run_phase2(assets: tuple[tuple[str, str], ...] = (("bitstamp", "BTCUSD"), ("bitfinex", "ETHUSD"), ("bitstamp", "XRPUSD"))) -> dict[str, Any]:
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")
    asset_reports = {}
    for src, sym in assets:
        rep = _asset_summary(con, src, sym)
        asset_reports[sym] = rep
    con.close()

    # Cross-asset consensus table (compare each hypothesis across available assets!)
    avail = [r for r in asset_reports.values() if r.get("available")]
    cross_asset = []
    if avail:
        keys = [h["key"] for h in avail[0]["hypotheses"]]
        labels = {h["key"]: h["label"] for h in avail[0]["hypotheses"]}
        for k in keys:
            row = {"key": k, "label": labels[k], "assets": {}}
            evs = []
            net_evs = []
            for a in avail:
                h = next((x for x in a["hypotheses"] if x["key"] == k), None)
                if h:
                    row["assets"][a["symbol"]] = {
                        "n": h["sl1"]["n"],
                        "wr": h["sl1"]["wr"],
                        "evGross": h["sl1"]["evGross"],
                        "evNet": h["sl1"]["evNet"],
                        "makerNetEV": h["makerNetEV"],
                        "z": h["sl1"]["z"],
                    }
                    if h["sl1"]["n"] >= 50:
                        evs.append(h["sl1"]["evGross"])
                        net_evs.append(h["sl1"]["evNet"])
            row["allPositiveGross"] = len(evs) == len(avail) and all(v > 0 for v in evs)
            row["allPositiveNet"] = len(net_evs) == len(avail) and all(v > 0 for v in net_evs)
            row["avgGrossEV"] = round(sum(evs) / len(evs), 3) if evs else 0.0
            row["avgNetEV"] = round(sum(net_evs) / len(net_evs), 3) if net_evs else 0.0
            cross_asset.append(row)

    report = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "assetsAnalyzed": [a["symbol"] for a in avail],
        "feeModelNote": "Maker+Taker round-trip = 0.08% (Maker+Maker = 0.04%, Taker+Taker = 0.12%). Fee in R = fee% / (SL_mult * ATR%).",
        "crossAsset": cross_asset,
        "assets": asset_reports,
    }
    out = phase2_report_path()
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_phase2()
    print(f"=== PHASE 2 REPORT ({', '.join(rep['assetsAnalyzed'])}) ===")
    for row in rep["crossAsset"]:
        parts = []
        for sym, v in row["assets"].items():
            parts.append(f"{sym}: {v['wr']:4.1f}% (g{v['evGross']:+.3f}/n{v['evNet']:+.3f}, z={v['z']:+.1f}, N={v['n']})")
        flag = "★★" if row["allPositiveNet"] else ("★" if row["allPositiveGross"] else "  ")
        print(f"{flag} {row['label']:30s} | " + " | ".join(parts))
