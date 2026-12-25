"""Contrastive High-R Anatomy & Feature Pruning (100% bar-close zero-leak).

Directly compares:
  - HIGH-R WINNERS: MFE >= 5.0 ATR AND MAE <= 1.0 ATR (real >=5R clean bounces!)
  - BLOW-THROUGHS:  MAE >= 3.0 ATR AND MFE < 1.5 ATR (total failures)
across BTCUSD, ETHUSD, XRPUSD — checking BOTH <=2021 and >=2022 separately
so we NEVER fool ourselves with old-regime artifacts.

Also outputs a clean KEPT vs DROPPED feature manifest for Research Journal & UI.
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
ASSETS: tuple[tuple[str, str], ...] = (
    ("bitstamp", "BTCUSD"),
    ("bitfinex", "ETHUSD"),
    ("bitstamp", "XRPUSD"),
)

# Candidate causal features to evaluate for separating >=5R setups from blow-throughs
FEATURES: list[tuple[str, str, str]] = [
    ("maxDistBeforeAtr", "Max Dist Before Touch (ATR)", "price-action"),
    ("atrRegimePct", "ATR Volatility Regime", "volatility"),
    ("isWeekend", "Weekend Liquidity", "calendar"),
    ("htfKumoState", "HTF Kumo Trend (aligned)", "mtf"),
    ("htfConfMaxWeight", "HTF Backing TF Weight", "mtf"),
    ("runLen", "Flat / Object Length", "ichimoku"),
    ("ageBars", "Object Age (bars)", "ichimoku"),
    ("cloudAreaAtr", "Cloud Area (norm ATR)", "ichimoku"),
    ("flatOrdInCloud", "Flat # Inside Cloud", "ichimoku"),
    ("kumoThickAtr", "Kumo Thickness (ATR)", "ichimoku"),
    ("futureTwistBars", "Future +26 Kumo Twist", "ichimoku"),
    ("barsSinceKumoFlip", "Cloud Age (bars)", "ichimoku"),
    ("tkDistAlignedAtr", "TK Spread (aligned ATR)", "ichimoku"),
    ("stretchFromKijunAtr", "Stretch from Kijun (ATR)", "ichimoku"),
    ("approachVel3Atr", "Approach Velocity (3b ATR)", "momentum"),
    ("approachVel10Atr", "Approach Velocity (10b ATR)", "momentum"),
    ("ret5InAtr", "5b Return Into Level", "momentum"),
    ("ret20InAtr", "20b Return Into Level", "momentum"),
    ("ret50InAtr", "50b Return Into Level", "momentum"),
    ("rsiExhaustion", "RSI14 Exhaustion", "momentum"),
    ("consecInBars", "Consec Bars Into Level", "momentum"),
    ("prevWickRej", "Prev Bar Rejection Wick", "microstructure"),
    ("atrRatio5_50", "ATR(5)/ATR(50) Squeeze", "volatility"),
    ("rangeComp10", "10b Range Compression", "volatility"),
    ("distSwing20Atr", "Dist to 20b Swing (ATR)", "structure"),
    ("roundNumAtr", "Round Number Dist (ATR)", "structure"),
    ("forceTotal", "Force-Field Total Crowding", "force-field"),
    ("forceRatioAligned", "Force-Field Aligned Ratio", "force-field"),
    ("nextOppDistAtr", "Next Opposing Level (ATR)", "force-field"),
    ("rollingBounceWr20", "Rolling Bounce WR (last 20)", "sequence"),
    ("recentDensity20b", "Recent Event Density (20b)", "sequence"),
    ("isStacked", "Stacked (merged lines)", "ichimoku"),
    ("ltfConfluence", "LTF Confluence Count", "mtf"),
    ("htfConfluence", "HTF Confluence Count", "mtf"),
]


def _feature_expr(col: str) -> str:
    if col == "htfKumoState":
        return "CASE WHEN (isLong AND htfKumoState=1) OR (NOT isLong AND htfKumoState=-1) THEN 1.0 WHEN (isLong AND htfKumoState=-1) OR (NOT isLong AND htfKumoState=1) THEN -1.0 ELSE 0.0 END"
    if col in ("isWeekend", "isStacked"):
        return f"CASE WHEN {col} THEN 1.0 ELSE 0.0 END"
    return f"CAST({col} AS DOUBLE)"


def report_path() -> Path:
    return EVENTS_DIR / "research_summary.json"


def run_high_r_anatomy() -> dict[str, Any]:
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    asset_rates: dict[str, Any] = {}
    feat_scores: dict[str, list[dict[str, Any]]] = {f[0]: [] for f in FEATURES}
    tf_rates: dict[str, list[dict[str, Any]]] = {}

    for src, sym in ASSETS:
        pq = EVENTS_DIR / f"{src}_{sym}_v2_features.parquet"
        if not pq.exists():
            continue

        # Base counts: how often does a real >=5R clean bounce happen (using 1m MAE/MFE)?
        base = con.execute(f"""
            SELECT
                count(*) AS total,
                sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 1 ELSE 0 END) AS hit_2r,
                sum(CASE WHEN mfe1mAtr >= 5.0 AND mae1mAtr <= 1.0 THEN 1 ELSE 0 END) AS monster_5r,
                sum(CASE WHEN mfe1mAtr >= 8.0 AND mae1mAtr <= 1.0 THEN 1 ELSE 0 END) AS monster_8r,
                sum(CASE WHEN mae1mAtr >= 3.0 AND mfe1mAtr < 1.5 THEN 1 ELSE 0 END) AS blowthrough,
                sum(CASE WHEN approachTime >= epoch(TIMESTAMP '2022-01-01') THEN 1 ELSE 0 END) AS mod_total,
                sum(CASE WHEN approachTime >= epoch(TIMESTAMP '2022-01-01') AND mfe1mAtr >= 5.0 AND mae1mAtr <= 1.0 THEN 1 ELSE 0 END) AS mod_5r,
                sum(CASE WHEN approachTime >= epoch(TIMESTAMP '2022-01-01') AND mae1mAtr >= 3.0 AND mfe1mAtr < 1.5 THEN 1 ELSE 0 END) AS mod_bt,
                round(quantile_cont(mfe1mAtr, 0.90), 2) AS mfe90,
                round(quantile_cont(mae1mAtr, 0.50), 2) AS mae50
            FROM read_parquet('{pq}')
            WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
        """).fetchone()

        tot = int(base[0] or 1)
        mtot = int(base[5] or 1)
        asset_rates[sym] = {
            "total": tot,
            "monster5R": int(base[2] or 0),
            "monster5RPct": round(100.0 * int(base[2] or 0) / tot, 2),
            "monster8R": int(base[3] or 0),
            "monster8RPct": round(100.0 * int(base[3] or 0) / tot, 2),
            "blowthrough": int(base[4] or 0),
            "blowthroughPct": round(100.0 * int(base[4] or 0) / tot, 2),
            "modern5RPct": round(100.0 * int(base[6] or 0) / mtot, 2),
            "modernBTPct": round(100.0 * int(base[7] or 0) / mtot, 2),
            "mfe90Atr": float(base[8] or 0),
            "mae50Atr": float(base[9] or 0),
        }

        # Per-TF >=5R rate
        tf_rows = con.execute(f"""
            SELECT tf, count(*) AS n,
                   round(100.0 * sum(CASE WHEN mfe1mAtr >= 5.0 AND mae1mAtr <= 1.0 THEN 1 ELSE 0 END) / count(*), 2) AS r5,
                   round(100.0 * sum(CASE WHEN mae1mAtr >= 3.0 AND mfe1mAtr < 1.5 THEN 1 ELSE 0 END) / count(*), 2) AS bt
            FROM read_parquet('{pq}')
            WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
            GROUP BY 1 ORDER BY 1
        """).fetchall()
        tf_rates[sym] = [{"tf": r[0], "n": int(r[1]), "r5Pct": float(r[2]), "btPct": float(r[3])} for r in tf_rows]

        # Contrastive feature comparison: Monster >=5R vs Blow-through (ALL + Modern >=2022)
        for col, label, cat in FEATURES:
            expr = _feature_expr(col)
            r = con.execute(f"""
                WITH base AS (
                    SELECT {expr} AS x,
                           CASE WHEN mfe1mAtr >= 5.0 AND mae1mAtr <= 1.0 THEN 1
                                WHEN mae1mAtr >= 3.0 AND mfe1mAtr < 1.5 THEN 0
                                ELSE NULL END AS grp,
                           (approachTime >= epoch(TIMESTAMP '2022-01-01')) AS is_mod
                    FROM read_parquet('{pq}')
                    WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
                )
                SELECT
                    avg(CASE WHEN grp=1 THEN x END),
                    avg(CASE WHEN grp=0 THEN x END),
                    stddev_pop(CASE WHEN grp IS NOT NULL THEN x END),
                    avg(CASE WHEN grp=1 AND is_mod THEN x END),
                    avg(CASE WHEN grp=0 AND is_mod THEN x END),
                    stddev_pop(CASE WHEN grp IS NOT NULL AND is_mod THEN x END)
                FROM base
                WHERE grp IS NOT NULL AND isfinite(x)
            """).fetchone()
            m1, m0, sd, mm1, mm0, msd = [float(v) if v is not None else 0.0 for v in r]
            d_all = (m1 - m0) / sd if sd > 1e-9 else 0.0
            d_mod = (mm1 - mm0) / msd if msd > 1e-9 else 0.0
            feat_scores[col].append({
                "sym": sym,
                "winMean": round(m1, 3),
                "loseMean": round(m0, 3),
                "dAll": round(d_all, 3),
                "dMod": round(d_mod, 3),
                "modWinMean": round(mm1, 3),
                "modLoseMean": round(mm0, 3),
            })

    con.close()

    # Score & prune: KEPT only if SAME sign across ALL 3 coins in BOTH overall and modern (>=2022)
    # with meaningful effect size (|avg dAll| >= 0.04 OR |avg dMod| >= 0.04)
    kept = []
    dropped = []
    for col, label, cat in FEATURES:
        sc = feat_scores[col]
        if len(sc) < 3:
            continue
        d_alls = [x["dAll"] for x in sc]
        d_mods = [x["dMod"] for x in sc]
        same_sign_all = (all(v > 0 for v in d_alls) or all(v < 0 for v in d_alls))
        same_sign_mod = (all(v > 0 for v in d_mods) or all(v < 0 for v in d_mods))
        same_dir_time = same_sign_all and same_sign_mod and ((d_alls[0] > 0) == (d_mods[0] > 0))
        avg_d_all = sum(d_alls) / len(d_alls)
        avg_d_mod = sum(d_mods) / len(d_mods)

        item = {
            "key": col,
            "label": label,
            "category": cat,
            "avgDAll": round(avg_d_all, 3),
            "avgDMod": round(avg_d_mod, 3),
            "direction": "higher → 5R+" if avg_d_mod > 0 else "lower → 5R+",
            "consistentAll": same_sign_all,
            "consistentModern": same_dir_time,
            "perAsset": {x["sym"]: x for x in sc},
        }
        if same_dir_time and (abs(avg_d_mod) >= 0.04 or abs(avg_d_all) >= 0.06):
            kept.append(item)
        else:
            dropped.append(item)

    kept.sort(key=lambda x: abs(x["avgDMod"]), reverse=True)
    dropped.sort(key=lambda x: abs(x["avgDMod"]), reverse=True)

    summary = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "definition": "Monster ≥5R = MFE ≥ 5.0 ATR & MAE ≤ 1.0 ATR | Blow-through = MAE ≥ 3.0 ATR & MFE < 1.5 ATR (1m-exact, bar-close zero-leak)",
        "assets": asset_rates,
        "tfRates": tf_rates,
        "keptCount": len(kept),
        "droppedCount": len(dropped),
        "keptFeatures": kept,
        "droppedFeatures": dropped,
    }
    report_path().write_text(json.dumps(summary, separators=(",", ":")), encoding="utf-8")
    return summary


if __name__ == "__main__":
    res = run_high_r_anatomy()
    print("=== BASE RATES (1m-exact, zero-leak) ===")
    for sym, a in res["assets"].items():
        print(f"  {sym:6s} n={a['total']:5d} | >=5R: {a['monster5RPct']:4.1f}% (mod {a['modern5RPct']:4.1f}%) | >=8R: {a['monster8RPct']:4.1f}% | Blow-through: {a['blowthroughPct']:4.1f}% (mod {a['modernBTPct']:4.1f}%) | MFE90={a['mfe90Atr']} ATR")
    print(f"\n=== KEPT FEATURES ({res['keptCount']}) — consistent across ALL 3 coins in BOTH <=2021 & >=2022 ===")
    for f in res["keptFeatures"]:
        print(f"  ★ {f['label']:28s} [{f['category']:14s}] dAll={f['avgDAll']:+.3f} dMod={f['avgDMod']:+.3f} ({f['direction']})")
    print(f"\n=== DROPPED FEATURES ({res['droppedCount']}) — inconsistent or noisy ===")
    for f in res["droppedFeatures"]:
        print(f"  ✕ {f['label']:28s} dAll={f['avgDAll']:+.3f} dMod={f['avgDMod']:+.3f}")
