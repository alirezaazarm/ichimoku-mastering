"""Deep Bermuda Study across all 7 crypto assets (100% causal, zero-leak).

Tests every user hypothesis on Bermudas:
  1. Color-vs-Side anomaly (GREEN Bermuda below price / RED Bermuda above price).
  2. Back-to-back Bermuda clusters (gap <= 3 bars, trailing 30-bar density).
  3. Total Bermuda cloud area, average thickness, zone height (ATR-norm), fill ratio.
  4. Flats & Tips inside the Bermuda (Span B flat count, max flat len, edge is flat, interior peak).
  5. Approach/context (age, max dist before, velocity, weekend, ATR regime, HTF Kumo trend).
  6. Stop-Out Killer search (simple filters that cut SL hits across 7 coins AND >=2022!).

Saves `data/events/bermuda_study_report.json` and `data/events/bermudas_all7.parquet`.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, simulate_position
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
ALL_ASSETS: tuple[tuple[str, str], ...] = (
    ("bitstamp", "BTCUSD"),
    ("bitfinex", "ETHUSD"),
    ("bitstamp", "XRPUSD"),
    ("binance", "DOGEUSDT"),
    ("bitfinex", "TRXUSD"),
    ("bitfinex", "DASHUSD"),
    ("bitfinex", "ZECUSD"),
)
STUDY_TFS: tuple[str, ...] = ("1h", "4h", "1d", "1w")


def bermuda_report_path() -> Path:
    return EVENTS_DIR / "bermuda_study_report.json"


def _extract_rich_bermudas(
    source: str,
    symbol: str,
    tf: str,
    times: list[int],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    htf_closed_kumo: tuple[list[int], list[int]] | None,
) -> list[dict[str, Any]]:
    n = len(times)
    if n < 80:
        return []
    ind = _compute_ichimoku_and_atr(highs, lows, closes)
    sa = ind["span_a"]
    sb = ind["span_b"]
    atr = ind["atr"]

    # Build finished Kumo cloud segments (strictly inside available bar range so c.end < n)
    clouds: list[tuple[int, int]] = []
    cur_s = -1
    cur_sign = 0
    for i in range(n):
        if not (math.isfinite(sa[i]) and math.isfinite(sb[i])):
            if cur_s != -1:
                clouds.append((cur_s, i - 1))
                cur_s = -1
                cur_sign = 0
            continue
        sgn = 1 if sa[i] >= sb[i] else -1
        if cur_s == -1:
            cur_s = i
            cur_sign = sgn
        elif sgn != cur_sign:
            clouds.append((cur_s, i - 1))
            cur_s = i
            cur_sign = sgn
    if cur_s != -1:
        clouds.append((cur_s, n - 1))

    # Trailing ATR% percentile helper (simple 100-bar rank)
    atr_pct_arr = [(atr[i] / closes[i] * 100.0) if (math.isfinite(atr[i]) and closes[i] > 0) else 0.0 for i in range(n)]

    records: list[dict[str, Any]] = []
    prev_berm_ends: list[int] = []

    for c_start, c_end in clouds:
        if c_end >= n - 2:
            continue
        cloud_lo = math.inf
        cloud_hi = -math.inf
        area_raw = 0.0
        for k in range(c_start, c_end + 1):
            a_v, b_v = sa[k], sb[k]
            if a_v < cloud_lo: cloud_lo = a_v
            if b_v < cloud_lo: cloud_lo = b_v
            if a_v > cloud_hi: cloud_hi = a_v
            if b_v > cloud_hi: cloud_hi = b_v
            area_raw += abs(a_v - b_v)
        if not (math.isfinite(cloud_lo) and math.isfinite(cloud_hi)) or cloud_hi < cloud_lo:
            continue

        # Must be untouched during its own formation [c_start, c_end]
        touched_form = False
        for k in range(c_start, c_end + 1):
            if highs[k] >= cloud_lo and lows[k] <= cloud_hi:
                touched_form = True
                break
        if touched_form:
            continue

        cloud_len = c_end - c_start + 1
        is_bull = bool(sa[c_start] >= sb[c_start])
        atr_end = atr[c_end] if (math.isfinite(atr[c_end]) and atr[c_end] > 0) else (cloud_hi * 0.01)
        zone_h = cloud_hi - cloud_lo
        area_atr = area_raw / atr_end
        avg_thick_atr = area_atr / max(1, cloud_len)
        zone_h_atr = zone_h / atr_end
        box_area = zone_h * cloud_len
        fill_ratio = (area_raw / box_area) if box_area > 1e-12 else 0.0

        # Flats & Tips inside the Bermuda cloud segment (Span B runs >= 2)
        flat_count = 0
        max_flat_len = 0
        edge_lo_flat = False
        edge_hi_flat = False
        eps = 1e-9
        i = c_start
        while i <= c_end:
            v = sb[i]
            j = i + 1
            while j <= c_end and abs(sb[j] - v) <= eps * max(1.0, abs(v)):
                j += 1
            rlen = j - i
            if rlen >= 2:
                flat_count += 1
                if rlen > max_flat_len:
                    max_flat_len = rlen
                if abs(v - cloud_lo) <= eps * max(1.0, abs(cloud_lo)):
                    edge_lo_flat = True
                if abs(v - cloud_hi) <= eps * max(1.0, abs(cloud_hi)):
                    edge_hi_flat = True
            i = j

        # Strict interior peak/trough (Tip inside Bermuda)
        max_k = -1; max_v = -math.inf
        min_k = -1; min_v = math.inf
        for k in range(c_start, c_end + 1):
            hi_k = max(sa[k], sb[k])
            lo_k = min(sa[k], sb[k])
            if hi_k > max_v: max_v = hi_k; max_k = k
            if lo_k < min_v: min_v = lo_k; min_k = k
        has_int_peak = bool((c_start < max_k < c_end) or (c_start < min_k < c_end))

        # Back-to-back cluster features (strictly causal: prior Bermudas only!)
        gap_prev = (c_start - prev_berm_ends[-1]) if prev_berm_ends else 9999
        prior_30 = sum(1 for pe in prev_berm_ends if c_start - pe <= 30)
        is_b2b = gap_prev <= 5
        prev_berm_ends.append(c_end)

        # Find FIRST exact touch strictly after c_end
        touch_idx = -1
        for k in range(c_end + 1, n):
            if highs[k] >= cloud_lo and lows[k] <= cloud_hi:
                touch_idx = k
                break
        if touch_idx == -1 or touch_idx <= 0 or touch_idx >= n - 2:
            continue

        ref_i = touch_idx - 1
        ref_close = closes[ref_i]
        # Did price approach from above (Long bounce) or below (Short bounce)?
        mid_z = 0.5 * (cloud_lo + cloud_hi)
        is_long = ref_close >= mid_z
        entry_edge = cloud_hi if is_long else cloud_lo
        far_edge = cloud_lo if is_long else cloud_hi
        entry_edge_is_flat = edge_hi_flat if is_long else edge_lo_flat

        # COLOR-VS-SIDE ANOMALY! (user's exact hypothesis!)
        # Below price (is_long=True) is normally RED; GREEN below price is RARE!
        # Above price (is_long=False) is normally GREEN; RED above price is RARE!
        is_anomaly_color = bool((is_long and is_bull) or ((not is_long) and (not is_bull)))

        atr_ref = atr[ref_i] if (math.isfinite(atr[ref_i]) and atr[ref_i] > 0) else (entry_edge * 0.01)
        age_bars = touch_idx - c_end
        is_censored = (touch_idx + 120 >= n)

        # Max favorable distance traveled away before returning
        if is_long:
            mx_prev = max(highs[c_end + 1 : touch_idx]) if touch_idx > c_end + 1 else highs[c_end]
            max_dist_atr = max(0.0, (mx_prev - entry_edge) / atr_ref)
        else:
            mn_prev = min(lows[c_end + 1 : touch_idx]) if touch_idx > c_end + 1 else lows[c_end]
            max_dist_atr = max(0.0, (entry_edge - mn_prev) / atr_ref)

        vel3 = 0.0
        if ref_i >= 3:
            mv = closes[ref_i] - closes[ref_i - 3]
            vel3 = (-mv if is_long else mv) / atr_ref

        # ATR regime percentile over trailing 100 bars
        w_start = max(0, ref_i - 99)
        cur_ap = atr_pct_arr[ref_i]
        cnt_leq = sum(1 for k in range(w_start, ref_i + 1) if atr_pct_arr[k] <= cur_ap)
        atr_reg = cnt_leq / max(1, ref_i - w_start + 1)

        t_touch = int(times[touch_idx])
        is_wknd = datetime.fromtimestamp(t_touch, tz=timezone.utc).weekday() >= 5

        htf_aligned = 0
        if htf_closed_kumo:
            hts, hst = htf_closed_kumo
            hi_k = bisect.bisect_right(hts, t_touch) - 1
            if hi_k >= 0:
                s = hst[hi_k]
                if (is_long and s == 1) or ((not is_long) and s == -1):
                    htf_aligned = 1
                elif (is_long and s == -1) or ((not is_long) and s == 1):
                    htf_aligned = -1

        # Simulate 3 causal positions (SL checked BEFORE TP, 0.08% fee!)
        # 1) Zone SL (behind opposite edge + 0.1 ATR) + Kumo Trail
        zone_sl = (far_edge - 0.1 * atr_ref) if is_long else (far_edge + 0.1 * atr_ref)
        zone_risk = abs(entry_edge - zone_sl)
        # Skip ultra-thin degenerate zones < 0.2 ATR for zone-SL comparison
        p_zone_kumo = simulate_position(times, highs, lows, closes, ind, touch_idx, entry_edge, is_long, zone_sl, "kumo_trail", max_hold_bars=120) if zone_risk >= 0.2 * atr_ref else None
        p_zone_fix = simulate_position(times, highs, lows, closes, ind, touch_idx, entry_edge, is_long, zone_sl, "fixed_1_2", max_hold_bars=120) if zone_risk >= 0.2 * atr_ref else None
        # 2) Standard 1.0 ATR SL + Fixed 2R (clean apples-to-apples)
        atr_sl = (entry_edge - 1.0 * atr_ref) if is_long else (entry_edge + 1.0 * atr_ref)
        p_atr_fix = simulate_position(times, highs, lows, closes, ind, touch_idx, entry_edge, is_long, atr_sl, "fixed_1_2", max_hold_bars=120)
        p_atr_kumo = simulate_position(times, highs, lows, closes, ind, touch_idx, entry_edge, is_long, atr_sl, "kumo_trail", max_hold_bars=120)

        # Raw MAE / MFE over 60 bars after touch (ATR units) & zone penetration ratio
        h_end = min(n - 1, touch_idx + 60)
        if is_long:
            worst = min(lows[touch_idx : h_end + 1])
            best = max(highs[touch_idx + 1 : h_end + 1]) if touch_idx + 1 <= h_end else entry_edge
            mae_atr = (entry_edge - worst) / atr_ref
            mfe_atr = max(0.0, (best - entry_edge) / atr_ref)
        else:
            worst = max(highs[touch_idx : h_end + 1])
            best = min(lows[touch_idx + 1 : h_end + 1]) if touch_idx + 1 <= h_end else entry_edge
            mae_atr = (worst - entry_edge) / atr_ref
            mfe_atr = max(0.0, (entry_edge - best) / atr_ref)

        # Shallow penetration on touch bar itself (ATR units)
        t_pen = ((entry_edge - lows[touch_idx]) if is_long else (highs[touch_idx] - entry_edge)) / atr_ref
        pen_zone_ratio = (t_pen * atr_ref / zone_h) if zone_h > 1e-9 else 0.0
        # Did it survive the first touch bar without blowing through the far edge?
        clean_hold_zone = (mae_atr * atr_ref) <= zone_h

        records.append({
            "source": source, "symbol": symbol, "tf": tf,
            "startTime": int(times[c_start]), "endTime": int(times[c_end]), "touchTime": t_touch,
            "isLong": is_long, "isBullish": is_bull, "isAnomalyColor": is_anomaly_color,
            "isCensored": is_censored,
            "cloudLen": cloud_len, "areaAtr": round(area_atr, 3),
            "avgThickAtr": round(avg_thick_atr, 3), "zoneHeightAtr": round(zone_h_atr, 3),
            "fillRatio": round(fill_ratio, 3),
            "flatCount": flat_count, "maxFlatLen": max_flat_len,
            "hasIntPeak": has_int_peak, "entryEdgeIsFlat": entry_edge_is_flat,
            "gapPrevBars": int(gap_prev), "priorCluster30": int(prior_30), "isBackToBack": is_b2b,
            "ageBars": age_bars, "maxDistBeforeAtr": round(max_dist_atr, 3),
            "vel3Atr": round(vel3, 3), "atrRegimePct": round(atr_reg, 3),
            "isWeekend": is_wknd, "htfKumoAligned": htf_aligned,
            "touchPenAtr": round(t_pen, 3), "touchPenZoneRatio": round(pen_zone_ratio, 3),
            "maeAtr": round(mae_atr, 3), "mfeAtr": round(mfe_atr, 3),
            "cleanHoldZone": clean_hold_zone,
            "zKumoG": p_zone_kumo["rGross"] if p_zone_kumo else None,
            "zKumoN": p_zone_kumo["rNet"] if p_zone_kumo else None,
            "zFixG": p_zone_fix["rGross"] if p_zone_fix else None,
            "zFixN": p_zone_fix["rNet"] if p_zone_fix else None,
            "zStopped": (p_zone_fix["outcome"] == "loss") if p_zone_fix else None,
            "aFixG": p_atr_fix["rGross"] if p_atr_fix else None,
            "aFixN": p_atr_fix["rNet"] if p_atr_fix else None,
            "aStopped": (p_atr_fix["outcome"] == "loss") if p_atr_fix else None,
            "aKumoG": p_atr_kumo["rGross"] if p_atr_kumo else None,
            "aKumoN": p_atr_kumo["rNet"] if p_atr_kumo else None,
        })
    return records


def _compute_kumo_closed(times: list[int], highs: list[float], lows: list[float], closes: list[float], tf_sec: int) -> tuple[list[int], list[int]]:
    ind = _compute_ichimoku_and_atr(highs, lows, closes)
    sa, sb = ind["span_a"], ind["span_b"]
    st = []
    for i in range(len(closes)):
        if math.isnan(sa[i]) or math.isnan(sb[i]):
            st.append(0)
        elif closes[i] > max(sa[i], sb[i]):
            st.append(1)
        elif closes[i] < min(sa[i], sb[i]):
            st.append(-1)
        else:
            st.append(0)
    return ([int(t) + tf_sec for t in times], st)


def run_bermuda_study() -> dict[str, Any]:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    all_rows: list[dict[str, Any]] = []
    for src, sym in ALL_ASSETS:
        tf_data: dict[str, tuple[list[int], list[float], list[float], list[float]]] = {}
        kumo_closed: dict[str, tuple[list[int], list[int]]] = {}
        for tf in STUDY_TFS:
            tf_dir, tf_sec = TIMEFRAMES[tf]
            pq_glob = f"{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
            try:
                rows = con.execute(f"SELECT epoch(ts)::BIGINT, high, low, close FROM read_parquet('{pq_glob}') ORDER BY ts ASC").fetchall()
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

        for idx, tf in enumerate(STUDY_TFS):
            if tf not in tf_data:
                continue
            htf = STUDY_TFS[idx + 1] if idx + 1 < len(STUDY_TFS) else None
            ts, hs, ls, cs = tf_data[tf]
            recs = _extract_rich_bermudas(src, sym, tf, ts, hs, ls, cs, kumo_closed.get(htf))
            all_rows.extend(recs)
        print(f"[bermuda] {sym:8s}: total cumulative={len(all_rows)} ({time.perf_counter()-t0:.1f}s)", flush=True)

    # Save portable Parquet
    pq_out = EVENTS_DIR / "bermudas_all7.parquet"
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tmp:
        tmp_path = tmp.name
        for r in all_rows:
            tmp.write(json.dumps(r, separators=(",", ":")) + "\n")
    try:
        con.execute(
            f"COPY (SELECT * FROM read_json_auto('{tmp_path}', maximum_object_size=1048576)) "
            f"TO '{pq_out}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    # Evaluate every hypothesis & stop-out killer cleanly (ALL vs Modern >=2022)
    tests = [
        ("ALL", "All Bermudas (Baseline)", "1=1"),
        ("ANOM_COLOR", "Anomaly Color (Green↓ / Red↑)", "isAnomalyColor = true"),
        ("NORM_COLOR", "Normal Color (Red↓ / Green↑)", "isAnomalyColor = false"),
        ("B2B_YES", "Back-to-Back (gap ≤ 5b)", "isBackToBack = true"),
        ("B2B_NO", "Isolated (gap > 5b)", "isBackToBack = false"),
        ("CLUSTER_2P", "Clustered (≥2 in 30b)", "priorCluster30 >= 2"),
        ("AREA_SMALL", "Small Cloud Area (< 5 ATR)", "areaAtr < 5"),
        ("AREA_MID", "Mid Cloud Area (5–15 ATR)", "areaAtr BETWEEN 5 AND 15"),
        ("AREA_BIG", "Big Cloud Area (> 15 ATR)", "areaAtr > 15"),
        ("THICK_THIN", "Thin Cloud (avgThick < 0.8 ATR)", "avgThickAtr < 0.8"),
        ("THICK_FAT", "Thick Cloud (avgThick ≥ 1.5 ATR)", "avgThickAtr >= 1.5"),
        ("ZONE_TIGHT", "Tight Zone (height < 2 ATR)", "zoneHeightAtr < 2"),
        ("ZONE_WIDE", "Wide Zone (height ≥ 4 ATR)", "zoneHeightAtr >= 4"),
        ("EDGE_FLAT", "Entry Edge is SpanB Flat", "entryEdgeIsFlat = true"),
        ("EDGE_NOFLAT", "Entry Edge NOT Flat", "entryEdgeIsFlat = false"),
        ("MAXFLAT_0", "No SpanB Flat Inside", "maxFlatLen = 0"),
        ("MAXFLAT_5P", "Has Flat Len ≥ 5 Inside", "maxFlatLen >= 5"),
        ("MAXFLAT_15P", "Has Flat Len ≥ 15 Inside", "maxFlatLen >= 15"),
        ("INT_PEAK", "Has Interior Tip/Peak", "hasIntPeak = true"),
        ("NO_PEAK", "No Interior Peak", "hasIntPeak = false"),
        ("HTF_WITH", "With HTF Kumo Trend", "htfKumoAligned = 1"),
        ("HTF_CNTR", "Counter HTF Kumo Trend", "htfKumoAligned = -1"),
        ("WEEKEND", "Weekend Touch", "isWeekend = true"),
        ("WEEKDAY", "Weekday Touch", "isWeekend = false"),
        ("VEL_SLOW", "Slow Approach (< 0.5 ATR/3b)", "vel3Atr < 0.5"),
        ("VEL_FAST", "Fast Spike (≥ 1.8 ATR/3b)", "vel3Atr >= 1.8"),
        ("AGE_FRESH", "Fresh (≤ 30 bars)", "ageBars <= 30"),
        ("AGE_OLD", "Old (> 100 bars)", "ageBars > 100"),
        ("HIGHVOL", "High Vol Regime (≥ 0.75)", "atrRegimePct >= 0.75"),
        ("LOWVOL", "Low Vol Regime (< 0.25)", "atrRegimePct < 0.25"),
        ("FILL_LOW", "Sliver Cloud (fillRatio < 0.35)", "fillRatio < 0.35"),
        ("FILL_HIGH", "Block Cloud (fillRatio ≥ 0.55)", "fillRatio >= 0.55"),
        # Simple candidate Stop-Out Killer combos
        ("K_ANOM_HIGHVOL", "Anomaly Color + HighVol", "isAnomalyColor AND atrRegimePct >= 0.75"),
        ("K_ANOM_WITHTR", "Anomaly Color + With HTF Trend", "isAnomalyColor AND htfKumoAligned = 1"),
        ("K_AREA_SMALL_B2B", "Small Area (<5) + Back-to-Back", "areaAtr < 5 AND isBackToBack"),
        ("K_WIDE_WITHTR", "Wide Zone (≥4) + With HTF Trend", "zoneHeightAtr >= 4 AND htfKumoAligned = 1"),
        ("K_FLAT_WITHTR", "EntryFlat + With HTF Trend", "entryEdgeIsFlat AND htfKumoAligned = 1"),
        ("K_4H1D_ANOM", "4h+1d · Anomaly Color", "tf IN ('4h','1d') AND isAnomalyColor"),
        ("K_4H1D_SMALL", "4h+1d · Small Area (<5)", "tf IN ('4h','1d') AND areaAtr < 5"),
        ("K_4H1D_BIG", "4h+1d · Big Area (>15)", "tf IN ('4h','1d') AND areaAtr > 15"),
        ("K_4H1D_B2B", "4h+1d · Back-to-Back", "tf IN ('4h','1d') AND isBackToBack"),
        ("K_4H1D_WITHTR", "4h+1d · With HTF Trend", "tf IN ('4h','1d') AND htfKumoAligned = 1"),
    ]

    results = []
    for key, label, where_sql in tests:
        r = con.execute(f"""
            SELECT
                count(*) AS n,
                round(100.0 * avg(CASE WHEN aStopped THEN 1.0 ELSE 0.0 END), 1) AS a_sl_pct,
                round(100.0 * avg(CASE WHEN zStopped THEN 1.0 ELSE 0.0 END), 1) AS z_sl_pct,
                round(avg(aFixN), 3) AS a_fix_n,
                round(avg(aKumoN), 3) AS a_kumo_n,
                round(avg(zKumoN), 3) AS z_kumo_n,
                round(quantile_cont(touchPenAtr, 0.50), 2) AS pen50,
                round(100.0 * avg(CASE WHEN mfeAtr >= 5 AND maeAtr <= 1 THEN 1.0 ELSE 0.0 END), 1) AS r5_pct,
                round(100.0 * avg(CASE WHEN touchTime >= epoch(TIMESTAMP '2022-01-01') AND aStopped THEN 1.0 ELSE NULL END), 1) AS mod_a_sl,
                sum(CASE WHEN touchTime >= epoch(TIMESTAMP '2022-01-01') THEN 1 ELSE 0 END) AS mod_n,
                round(avg(CASE WHEN touchTime >= epoch(TIMESTAMP '2022-01-01') THEN aFixN END), 3) AS mod_a_fix_n,
                round(avg(CASE WHEN touchTime >= epoch(TIMESTAMP '2022-01-01') THEN zKumoN END), 3) AS mod_z_kumo_n,
                round(avg(CASE WHEN touchTime >= epoch(TIMESTAMP '2022-01-01') THEN aKumoN END), 3) AS mod_a_kumo_n,
                count(DISTINCT CASE WHEN zKumoN > 0 THEN symbol END) AS coins_pos_zk
            FROM read_parquet('{pq_out}')
            WHERE NOT isCensored AND ({where_sql})
        """).fetchone()
        # Check how many distinct coins have lower stop-out rate vs baseline
        if not r or not r[0]:
            continue
        results.append({
            "key": key, "label": label, "n": int(r[0]),
            "aStopPct": float(r[1] or 0), "zStopPct": float(r[2] or 0),
            "aFixN": float(r[3] or 0), "aKumoN": float(r[4] or 0), "zKumoN": float(r[5] or 0),
            "pen50": float(r[6] or 0), "r5Pct": float(r[7] or 0),
            "modN": int(r[9] or 0),
            "modAStopPct": float(r[8] or 0),
            "modAFixN": float(r[10] or 0),
            "modZKumoN": float(r[11] or 0),
            "modAKumoN": float(r[12] or 0),
        })

    # Per-asset breakdown for baseline + top anomalies
    per_asset = {}
    for _, sym in ALL_ASSETS:
        row = con.execute(f"""
            SELECT count(*),
                   round(100.0 * avg(CASE WHEN aStopped THEN 1.0 ELSE 0.0 END), 1),
                   round(100.0 * avg(CASE WHEN isAnomalyColor THEN 1.0 ELSE 0.0 END), 1),
                   round(avg(CASE WHEN isAnomalyColor THEN aFixN END), 3),
                   round(avg(CASE WHEN NOT isAnomalyColor THEN aFixN END), 3),
                   round(avg(zKumoN), 3)
            FROM read_parquet('{pq_out}')
            WHERE NOT isCensored AND symbol = '{sym}'
        """).fetchone()
        per_asset[sym] = {
            "n": int(row[0] or 0), "aStopPct": float(row[1] or 0),
            "anomPct": float(row[2] or 0),
            "anomAFixN": float(row[3] or 0), "normAFixN": float(row[4] or 0),
            "zKumoN": float(row[5] or 0),
        }

    con.close()
    report = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "assets": [s for _, s in ALL_ASSETS],
        "tfs": list(STUDY_TFS),
        "totalBermudas": len(all_rows),
        "computeSec": round(time.perf_counter() - t0, 1),
        "results": results,
        "perAsset": per_asset,
    }
    bermuda_report_path().write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_bermuda_study()
    print(f"\n=== BERMUDA DEEP STUDY ({rep['totalBermudas']} total across 7 coins, {rep['computeSec']}s) ===")
    print(f"{'Label':33s} | {'n':>5s} | {'SL%':>5s} {'zSL%':>5s} | {'aFixN':>7s} {'aKumo':>7s} {'zKumo':>7s} | {'pen50':>5s} {'≥5R%':>5s} | {'mN':>4s} {'mAFix':>7s} {'mZKum':>7s}")
    print("-" * 120)
    for r in rep["results"]:
        print(f"{r['label']:33s} | {r['n']:5d} | {r['aStopPct']:4.1f}% {r['zStopPct']:4.1f}% | {r['aFixN']:+6.3f}R {r['aKumoN']:+6.3f}R {r['zKumoN']:+6.3f}R | {r['pen50']:4.2f}  {r['r5Pct']:4.1f}% | {r['modN']:4d} {r['modAFixN']:+6.3f}R {r['modZKumoN']:+6.3f}R")
    print("\n=== ANOMALY COLOR PER COIN ===")
    for sym, a in rep["perAsset"].items():
        print(f"  {sym:8s}: n={a['n']:4d} | anom={a['anomPct']:4.1f}% | anom_aFixN={a['anomAFixN']:+.3f}R vs norm={a['normAFixN']:+.3f}R | zKumoN={a['zKumoN']:+.3f}R")
