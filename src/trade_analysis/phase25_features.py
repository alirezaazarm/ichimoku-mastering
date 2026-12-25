"""Phase 2.5: Causal Feature Enrichment & Cross-Asset Feature Discovery.

Enriches the Phase 1 portable Parquet files (~22 base features -> ~52 causal,
ATR-normalized features) without reloading 1m data or exceeding ~150MB RAM:
  1. HTF confluence anatomy (tight ±0.25 ATR, wide ±1.0 ATR, nearest distance, max TF weight, max runLen).
  2. Causal Ichimoku geometry (TK spread, price vs Kijun/Tenkan, cloud thickness, future +26 twist, cloud age).
  3. Price-action & microstructure (ret5/20/50 ATR, RSI14 exhaustion, ATR 5/50 ratio, range compression,
     consecutive bars into level, prev rejection wick, 20/50-bar swing distance, round-number distance).
  4. Calendar/liquidity (hour UTC, sin/cos hour, day of week, weekend).
  5. Sequence/regime memory (rolling bounce rate of last 10 causally-closed same-TF events,
     recent event density in last 20 bars).
  6. Refined Force-Field (total crowding, directional force asymmetry ratio).

Writes `data/events/{source}_{symbol}_v2_features.parquet` and `data/events/phase25_feature_report.json`.
"""

from __future__ import annotations

import bisect
import gc
import json
import math
import os
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.phase1 import PHASE1_TFS, TF_MAX_BARS, TF_WEIGHTS, _load_tf_ohlc
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
P0 = 1.0 / 3.0


def v2_parquet_path(source: str, symbol: str) -> Path:
    return EVENTS_DIR / f"{source}_{symbol}_v2_features.parquet"


def phase25_report_path() -> Path:
    return EVENTS_DIR / "phase25_feature_report.json"


def _compute_tf_indicators(
    times: list[int],
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
) -> dict[str, list[float]]:
    """Compute strictly causal per-bar Ichimoku, momentum, vol, and structure arrays."""
    n = len(closes)

    def donchian(period: int) -> list[float]:
        out = [math.nan] * n
        dq_max: deque[int] = deque()
        dq_min: deque[int] = deque()
        for i in range(n):
            while dq_max and highs[dq_max[-1]] <= highs[i]:
                dq_max.pop()
            dq_max.append(i)
            if dq_max[0] <= i - period:
                dq_max.popleft()
            while dq_min and lows[dq_min[-1]] >= lows[i]:
                dq_min.pop()
            dq_min.append(i)
            if dq_min[0] <= i - period:
                dq_min.popleft()
            if i >= period - 1:
                out[i] = (highs[dq_max[0]] + lows[dq_min[0]]) * 0.5
        return out

    def wilder_atr(period: int) -> list[float]:
        out = [math.nan] * n
        if n == 0:
            return out
        prev = max(0.0, highs[0] - lows[0])
        out[0] = prev
        for i in range(1, n):
            tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            if i < period:
                prev = (prev * i + tr) / (i + 1)
            else:
                prev = (prev * (period - 1) + tr) / period
            out[i] = prev
        return out

    def rolling_extrema(arr: list[float], period: int, want_max: bool) -> list[float]:
        out = [math.nan] * n
        dq: deque[int] = deque()
        for i in range(n):
            if want_max:
                while dq and arr[dq[-1]] <= arr[i]:
                    dq.pop()
            else:
                while dq and arr[dq[-1]] >= arr[i]:
                    dq.pop()
            dq.append(i)
            if dq[0] <= i - period:
                dq.popleft()
            out[i] = arr[dq[0]]
        return out

    tenkan = donchian(9)
    kijun = donchian(26)
    span_b_raw = donchian(52)
    atr5 = wilder_atr(5)
    atr14 = wilder_atr(14)
    atr50 = wilder_atr(50)
    hi10 = rolling_extrema(highs, 10, True)
    lo10 = rolling_extrema(lows, 10, False)
    hi20 = rolling_extrema(highs, 20, True)
    lo20 = rolling_extrema(lows, 20, False)
    hi50 = rolling_extrema(highs, 50, True)
    lo50 = rolling_extrema(lows, 50, False)

    # Displaced cloud arrays: at bar i, span_a_proj[k] for k in [i..i+26] is CAUSALLY known!
    disp = 26
    m = n + disp
    span_a = [math.nan] * m
    span_b = [math.nan] * m
    for i in range(n):
        if not math.isnan(tenkan[i]) and not math.isnan(kijun[i]):
            span_a[i + disp] = (tenkan[i] + kijun[i]) * 0.5
        if not math.isnan(span_b_raw[i]):
            span_b[i + disp] = span_b_raw[i]

    # Cloud sign & bars since last flip (causal at bar i)
    cloud_sign = [0] * m
    for k in range(m):
        if not math.isnan(span_a[k]) and not math.isnan(span_b[k]):
            cloud_sign[k] = 1 if span_a[k] >= span_b[k] else -1

    bars_since_flip = [0] * n
    last_s = 0
    age = 0
    for i in range(n):
        s = cloud_sign[i]
        if s == 0:
            bars_since_flip[i] = 0
        elif s != last_s:
            age = 1
            last_s = s
            bars_since_flip[i] = age
        else:
            age += 1
            bars_since_flip[i] = age

    # RSI(14) Wilder
    rsi = [50.0] * n
    avg_g = 0.0
    avg_l = 0.0
    for i in range(1, n):
        d = closes[i] - closes[i - 1]
        g = d if d > 0 else 0.0
        l = -d if d < 0 else 0.0
        if i <= 14:
            avg_g = (avg_g * (i - 1) + g) / i
            avg_l = (avg_l * (i - 1) + l) / i
        else:
            avg_g = (avg_g * 13.0 + g) / 14.0
            avg_l = (avg_l * 13.0 + l) / 14.0
        if avg_l <= 1e-12:
            rsi[i] = 100.0 if avg_g > 0 else 50.0
        else:
            rs = avg_g / avg_l
            rsi[i] = 100.0 - 100.0 / (1.0 + rs)

    # Consecutive same-direction closes (positive = green run, negative = red run)
    consec = [0] * n
    run = 0
    for i in range(n):
        if closes[i] >= opens[i]:
            run = run + 1 if run > 0 else 1
        else:
            run = run - 1 if run < 0 else -1
        consec[i] = run

    return {
        "times": times, "opens": opens, "highs": highs, "lows": lows, "closes": closes,
        "tenkan": tenkan, "kijun": kijun, "span_a": span_a, "span_b": span_b,
        "cloud_sign": cloud_sign, "bars_since_flip": bars_since_flip,
        "atr5": atr5, "atr14": atr14, "atr50": atr50,
        "hi10": hi10, "lo10": lo10, "hi20": hi20, "lo20": lo20, "hi50": hi50, "lo50": lo50,
        "rsi": rsi, "consec": consec,
    }


def _round_num_dist_pct(price: float) -> float:
    """Distance (%) to nearest psychological round number scaled to price magnitude."""
    if price <= 0:
        return 0.0
    mag = 10.0 ** math.floor(math.log10(price))
    # Use step of 0.5 * mag (e.g., 50k/100k on BTC, 500/1000 on ETH, 0.5/1.0 on XRP)
    step = mag * 0.5
    nearest = round(price / step) * step
    return abs(price - nearest) / price * 100.0


def _enrich_asset(con: duckdb.DuckDBPyConnection, market: str, source: str, symbol: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    in_pq = EVENTS_DIR / f"{source}_{symbol}_phase1_events.parquet"
    if not in_pq.exists():
        return {"symbol": symbol, "ok": False}

    # Fetch all rows as dicts
    cur = con.execute(f"SELECT * FROM read_parquet('{in_pq}')")
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    events = [dict(zip(cols, r)) for r in rows]
    del rows

    # Build causal HTF price index across all TFs (same pattern as Phase 1, richer metadata)
    tf_rank = {tf: i for i, tf in enumerate(PHASE1_TFS)}
    price_index: dict[str, tuple[list[float], list[tuple[int, int, float, int, str]]]] = {}
    by_tf_events: dict[str, list[dict[str, Any]]] = {tf: [] for tf in PHASE1_TFS}
    for e in events:
        tf = e["tf"]
        by_tf_events.setdefault(tf, []).append(e)

    for tf, evs in by_tf_events.items():
        w = TF_WEIGHTS.get(tf, 1.0)
        tf_sec_o = TIMEFRAMES[tf][1]
        items = []
        for e in evs:
            # STRICT BAR-CLOSE CAUSALITY (fixes Leak #4)
            end_close = int(e["endTime"]) + tf_sec_o
            act_close = (int(e["exactTouchTime"]) + tf_sec_o) if e["exactTouchTime"] is not None else 10**18
            items.append((e["price"], end_close, act_close, w, int(e["runLen"]), str(e["objKind"])))
        items.sort(key=lambda x: x[0])
        price_index[tf] = ([x[0] for x in items], [(x[1], x[2], x[3], x[4], x[5]) for x in items])

    # Load OHLC + compute TF indicators ONE TF at a time to keep RAM tiny (<120MB!)
    for tf in PHASE1_TFS:
        evs = by_tf_events.get(tf, [])
        if not evs:
            continue
        tf_dir_name, tf_sec = TIMEFRAMES[tf]
        files = con.execute(
            f"""
            SELECT epoch(ts)::BIGINT, open, high, low, close
            FROM (
                SELECT ts, open, high, low, close
                FROM read_parquet('{DATA_DIR}/parquet/market={market}/source={source}/symbol={symbol}/timeframe={tf_dir_name}/**/*.parquet')
                ORDER BY ts DESC
                LIMIT {TF_MAX_BARS[tf]}
            )
            ORDER BY ts ASC
            """
        ).fetchall()
        if not files:
            continue
        times = [int(r[0]) for r in files]
        opens = [float(r[1]) for r in files]
        highs = [float(r[2]) for r in files]
        lows = [float(r[3]) for r in files]
        closes = [float(r[4]) for r in files]
        del files
        ind = _compute_tf_indicators(times, opens, highs, lows, closes)
        n_bars = len(times)

        # Rolling causal memory of resolved exact outcomes on this TF (horizon bar CLOSED <= t_ref)
        resolved_closed = sorted(
            [
                (int(e["horizonEndTime"]) + tf_sec, 1 if e["hit1m_1atr_2r"] >= 2.0 else 0)
                for e in evs
                if e["approached"] and e["exactTouched"] and e["resolvedBy1m"] and e["hit1m_1atr_2r"] in (-1.0, 2.0)
            ],
            key=lambda x: x[0],
        )
        res_ts = [x[0] for x in resolved_closed]
        res_win = [x[1] for x in resolved_closed]
        # Prefix sum for O(log N) rolling bounce rate of last 20 resolved events
        res_pref = [0]
        for w_i in res_win:
            res_pref.append(res_pref[-1] + w_i)

        # Sorted approach timestamps for recent event density
        app_ts_sorted = sorted(int(e["approachTime"]) for e in evs if e["approached"] and e["approachTime"] is not None)

        my_rank = tf_rank[tf]
        for e in evs:
            p = float(e["price"])
            atr = max(float(e["atrRef"]), p * 1e-4)
            is_long = bool(e["isLong"])
            t_ref = int(e["approachTime"]) if (e["approached"] and e["approachTime"] is not None) else int(e["endTime"])

            # Locate causal bar index right BEFORE approach
            if e["approached"] and e["approachIdx"] is not None and e["approachIdx"] >= 1:
                bi = min(n_bars - 1, max(0, int(e["approachIdx"]) - 1))
            else:
                bi = max(0, min(n_bars - 1, bisect.bisect_left(times, t_ref) - 1))

            c = closes[bi]
            # 1) Causal Ichimoku geometry
            tk = ind["tenkan"][bi]
            kj = ind["kijun"][bi]
            tk_dist = ((tk - kj) / atr) if (not math.isnan(tk) and not math.isnan(kj)) else 0.0
            tk_aligned = tk_dist if is_long else -tk_dist
            p_vs_kj = ((c - kj) / atr) if not math.isnan(kj) else 0.0
            p_vs_tk = ((c - tk) / atr) if not math.isnan(tk) else 0.0
            stretch_kj = (-p_vs_kj) if is_long else p_vs_kj  # positive = stretched into our bounce entry

            sa_c = ind["span_a"][bi]
            sb_c = ind["span_b"][bi]
            kumo_thick = (abs(sa_c - sb_c) / atr) if (not math.isnan(sa_c) and not math.isnan(sb_c)) else 0.0
            f_idx = min(len(ind["span_a"]) - 1, bi + 26)
            sa_f = ind["span_a"][f_idx]
            sb_f = ind["span_b"][f_idx]
            fut_thick = (abs(sa_f - sb_f) / atr) if (not math.isnan(sa_f) and not math.isnan(sb_f)) else 0.0

            cur_cs = ind["cloud_sign"][bi]
            twist_bars = 0
            for k in range(1, 27):
                fk = bi + k
                if fk < len(ind["cloud_sign"]) and ind["cloud_sign"][fk] != 0 and cur_cs != 0 and ind["cloud_sign"][fk] != cur_cs:
                    twist_bars = k
                    break

            # 2) Momentum / vol / microstructure
            ret5 = ((c - closes[bi - 5]) / atr) if bi >= 5 else 0.0
            ret20 = ((c - closes[bi - 20]) / atr) if bi >= 20 else 0.0
            ret50 = ((c - closes[bi - 50]) / atr) if bi >= 50 else 0.0
            ret5_in = (-ret5 if is_long else ret5)   # positive = dropping fast into long / ripping into short
            ret20_in = (-ret20 if is_long else ret20)
            ret50_in = (-ret50 if is_long else ret50)

            rsi_raw = ind["rsi"][bi]
            rsi_exh = (100.0 - rsi_raw) if is_long else rsi_raw  # higher = more exhausted into our level!

            a5 = ind["atr5"][bi]
            a50 = ind["atr50"][bi]
            atr_ratio = (a5 / a50) if (not math.isnan(a5) and not math.isnan(a50) and a50 > 1e-12) else 1.0
            rng10 = ((ind["hi10"][bi] - ind["lo10"][bi]) / (10.0 * atr)) if not math.isnan(ind["hi10"][bi]) else 1.0

            cs_raw = ind["consec"][bi]
            consec_in = (-cs_raw if is_long else cs_raw)  # positive = consecutive bars driving INTO level

            bar_rng = highs[bi] - lows[bi]
            if bar_rng > 1e-12:
                # Rejection wick pointing in the bounce direction
                wick = (min(opens[bi], closes[bi]) - lows[bi]) if is_long else (highs[bi] - max(opens[bi], closes[bi]))
                prev_wick_rej = max(0.0, wick / bar_rng)
            else:
                prev_wick_rej = 0.0

            dist_sw20 = ((ind["hi20"][bi] - p) / atr) if is_long else ((p - ind["lo20"][bi]) / atr)
            dist_sw50 = ((ind["hi50"][bi] - p) / atr) if is_long else ((p - ind["lo50"][bi]) / atr)
            rn_pct = _round_num_dist_pct(p)
            rn_atr = (rn_pct / max(float(e["atrPct"]), 0.02))

            # 3) Calendar / session
            dt = datetime.fromtimestamp(t_ref, tz=timezone.utc)
            hr = dt.hour
            dow = dt.weekday()
            is_wknd = dow >= 5

            # 4) Sequence & market memory (strictly causal: resolved before t_ref!)
            pos = bisect.bisect_left(res_ts, t_ref)
            if pos >= 5:
                lo_pos = max(0, pos - 20)
                cnt = pos - lo_pos
                roll_wr = (res_pref[pos] - res_pref[lo_pos]) / cnt
            else:
                roll_wr = P0

            d_lo = bisect.bisect_left(app_ts_sorted, t_ref - 20 * tf_sec)
            d_hi = bisect.bisect_left(app_ts_sorted, t_ref)
            recent_density = d_hi - d_lo

            # 5) Refined HTF confluence anatomy
            htf_tight = 0
            htf_wide = 0
            htf_min_dist = 10.0
            htf_max_w = 0.0
            htf_max_len = 0
            htf_has_flat = False
            htf_has_tip = False
            for o_tf in PHASE1_TFS:
                if tf_rank[o_tf] <= my_rank:
                    continue
                p_list, m_list = price_index.get(o_tf, ([], []))
                if not p_list:
                    continue
                lo_i = bisect.bisect_left(p_list, p - 1.5 * atr)
                hi_i = bisect.bisect_right(p_list, p + 1.5 * atr)
                for j in range(lo_i, hi_i):
                    end_close, act_close, w_o, rlen_o, ok_o = m_list[j]
                    if end_close >= t_ref or act_close <= t_ref:
                        continue
                    d_atr = abs(p_list[j] - p) / atr
                    if d_atr < htf_min_dist:
                        htf_min_dist = d_atr
                    if d_atr <= 0.25:
                        htf_tight += 1
                    if d_atr <= 1.0:
                        htf_wide += 1
                        if w_o > htf_max_w:
                            htf_max_w = w_o
                        if rlen_o > htf_max_len:
                            htf_max_len = rlen_o
                        if ok_o == "flat":
                            htf_has_flat = True
                        elif ok_o == "tip":
                            htf_has_tip = True

            # 6) Force-Field asymmetry
            fs = float(e["forceSupport"])
            fr = float(e["forceResist"])
            ftot = fs + fr
            f_ratio_aligned = ((fs / ftot) if is_long else (fr / ftot)) if ftot > 1e-6 else 0.5

            e.update({
                "tkDistAlignedAtr": round(tk_aligned, 4),
                "stretchFromKijunAtr": round(stretch_kj, 4),
                "kumoThickAtr": round(kumo_thick, 4),
                "futureKumoThickAtr": round(fut_thick, 4),
                "futureTwistBars": int(twist_bars),
                "barsSinceKumoFlip": int(ind["bars_since_flip"][bi]),
                "ret5InAtr": round(ret5_in, 4),
                "ret20InAtr": round(ret20_in, 4),
                "ret50InAtr": round(ret50_in, 4),
                "rsiExhaustion": round(rsi_exh, 2),
                "atrRatio5_50": round(atr_ratio, 4),
                "rangeComp10": round(rng10, 4),
                "consecInBars": int(consec_in),
                "prevWickRej": round(prev_wick_rej, 4),
                "distSwing20Atr": round(dist_sw20, 4),
                "distSwing50Atr": round(dist_sw50, 4),
                "roundNumPct": round(rn_pct, 4),
                "roundNumAtr": round(min(20.0, rn_atr), 4),
                "hourUtc": int(hr),
                "sinHour": round(math.sin(2.0 * math.pi * hr / 24.0), 4),
                "cosHour": round(math.cos(2.0 * math.pi * hr / 24.0), 4),
                "dayOfWeek": int(dow),
                "isWeekend": bool(is_wknd),
                "rollingBounceWr20": round(roll_wr, 4),
                "recentDensity20b": int(recent_density),
                "htfConfTight025": int(htf_tight),
                "htfConfWide10": int(htf_wide),
                "distNearestHtfAtr": round(htf_min_dist, 4),
                "htfConfMaxWeight": float(htf_max_w),
                "htfConfMaxRunLen": int(htf_max_len),
                "htfConfHasFlat": bool(htf_has_flat),
                "htfConfHasTip": bool(htf_has_tip),
                "forceTotal": round(ftot, 4),
                "forceRatioAligned": round(f_ratio_aligned, 4),
            })

        del ind, times, opens, highs, lows, closes
        gc.collect()

    out_pq = v2_parquet_path(source, symbol)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tmp:
        tmp_path = tmp.name
        for e in events:
            tmp.write(json.dumps(e, separators=(",", ":")) + "\n")
    try:
        con.execute(
            f"COPY (SELECT * FROM read_json_auto('{tmp_path}', maximum_object_size=1048576)) "
            f"TO '{out_pq}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    sz = round(out_pq.stat().st_size / (1024 * 1024), 2)
    print(f"[phase2.5] {symbol}: enriched {len(events)} rows -> {sz} MB ({time.perf_counter()-t0:.1f}s)", flush=True)
    return {"symbol": symbol, "source": source, "ok": True, "rows": len(events), "parquetMB": sz}


def _rank_features(con: duckdb.DuckDBPyConnection, assets: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Evaluate every new & key existing feature across ALL 3 coins on exact 1m fills."""
    specs = [
        ("htfConfTight025", "HTF Conf ±0.25 ATR", "CASE WHEN htfConfTight025=0 THEN '0' ELSE '1+' END"),
        ("htfConfWide10", "HTF Conf ±1.0 ATR", "CASE WHEN htfConfWide10=0 THEN '0' WHEN htfConfWide10=1 THEN '1' ELSE '2+' END"),
        ("htfConfMaxWeight", "HTF Max TF Weight", "CASE WHEN htfConfMaxWeight=0 THEN 'None' WHEN htfConfMaxWeight<=2 THEN '4h' ELSE '1d/1w' END"),
        ("htfConfMaxRunLen", "HTF Backing Flat Len", "CASE WHEN htfConfMaxRunLen=0 THEN 'None' WHEN htfConfMaxRunLen<=4 THEN '1:2-4' ELSE '2:5+' END"),
        ("distNearestHtfAtr", "Dist Nearest HTF (ATR)", "CASE WHEN distNearestHtfAtr<=0.25 THEN '1:<=0.25' WHEN distNearestHtfAtr<=0.5 THEN '2:0.25-0.5' WHEN distNearestHtfAtr<=1.0 THEN '3:0.5-1.0' ELSE '4:>1.0' END"),
        ("tkDistAlignedAtr", "TK Spread (Aligned ATR)", "CASE WHEN tkDistAlignedAtr<-1 THEN '1:Bear<-1' WHEN tkDistAlignedAtr<1 THEN '2:Flat' ELSE '3:Bull>1' END"),
        ("stretchFromKijunAtr", "Stretch from Kijun", "CASE WHEN stretchFromKijunAtr<0 THEN '1:With<0' WHEN stretchFromKijunAtr<2 THEN '2:0-2' ELSE '3:Stretch2+' END"),
        ("kumoThickAtr", "Kumo Thickness (ATR)", "CASE WHEN kumoThickAtr<1 THEN '1:Thin<1' WHEN kumoThickAtr<3 THEN '2:1-3' ELSE '3:Thick3+' END"),
        ("futureTwistBars", "Future +26 Kumo Twist", "CASE WHEN futureTwistBars=0 THEN 'No Twist' WHEN futureTwistBars<=13 THEN 'Soon <=13' ELSE 'Far 14-26' END"),
        ("barsSinceKumoFlip", "Cloud Age (bars)", "CASE WHEN barsSinceKumoFlip<=15 THEN '1:Young<=15' WHEN barsSinceKumoFlip<=60 THEN '2:Mid16-60' ELSE '3:Old60+' END"),
        ("ret5InAtr", "5b Return Into Level", "CASE WHEN ret5InAtr<0 THEN '1:Away<0' WHEN ret5InAtr<1.5 THEN '2:Mod0-1.5' ELSE '3:Drop1.5+' END"),
        ("ret20InAtr", "20b Return Into Level", "CASE WHEN ret20InAtr<-2 THEN '1:WithTrend' WHEN ret20InAtr<2 THEN '2:Range' ELSE '3:Against2+' END"),
        ("ret50InAtr", "50b Return Into Level", "CASE WHEN ret50InAtr<-3 THEN '1:WithTrend' WHEN ret50InAtr<3 THEN '2:Range' ELSE '3:Against3+' END"),
        ("rsiExhaustion", "RSI14 Exhaustion", "CASE WHEN rsiExhaustion<40 THEN '1:<40' WHEN rsiExhaustion<60 THEN '2:40-60' ELSE '3:>60' END"),
        ("atrRatio5_50", "ATR(5)/ATR(50) Squeeze", "CASE WHEN atrRatio5_50<0.8 THEN '1:Squeeze' WHEN atrRatio5_50<1.2 THEN '2:Normal' ELSE '3:Expand' END"),
        ("rangeComp10", "10b Range Compression", "CASE WHEN rangeComp10<0.35 THEN '1:Coil' WHEN rangeComp10<0.6 THEN '2:Mid' ELSE '3:Wide' END"),
        ("consecInBars", "Consec Bars Into Level", "CASE WHEN consecInBars<=0 THEN '1:<=0' WHEN consecInBars<=2 THEN '2:1-2' ELSE '3:3+' END"),
        ("prevWickRej", "Prev Bar Rejection Wick", "CASE WHEN prevWickRej<0.15 THEN '1:Low' WHEN prevWickRej<0.45 THEN '2:Mid' ELSE '3:High' END"),
        ("distSwing20Atr", "Dist to 20b Swing", "CASE WHEN distSwing20Atr<2 THEN '1:<2' WHEN distSwing20Atr<5 THEN '2:2-5' ELSE '3:5+' END"),
        ("roundNumAtr", "Round Number Dist (ATR)", "CASE WHEN roundNumAtr<0.5 THEN '1:Near<0.5' WHEN roundNumAtr<2 THEN '2:0.5-2' ELSE '3:Far2+' END"),
        ("isWeekend", "Weekend Liquidity", "CASE WHEN isWeekend THEN 'Weekend' ELSE 'Weekday' END"),
        ("rollingBounceWr20", "Rolling Bounce WR (last 20)", "CASE WHEN rollingBounceWr20<0.28 THEN '1:Cold<28%' WHEN rollingBounceWr20<0.40 THEN '2:Mid' ELSE '3:Hot>=40%' END"),
        ("recentDensity20b", "Recent Event Density", "CASE WHEN recentDensity20b<=5 THEN '1:Quiet<=5' WHEN recentDensity20b<=12 THEN '2:Mid' ELSE '3:Busy12+' END"),
        ("forceTotal", "Force-Field Total Crowding", "CASE WHEN forceTotal<8 THEN '1:Sparse' WHEN forceTotal<20 THEN '2:Mid' ELSE '3:Crowded' END"),
        ("forceRatioAligned", "Force-Field Aligned Ratio", "CASE WHEN forceRatioAligned<0.3 THEN '1:Against<0.3' WHEN forceRatioAligned<0.7 THEN '2:Bal' ELSE '3:With>=0.7' END"),
        ("ageBars", "Object Age (bars)", "CASE WHEN ageBars<=10 THEN '1:<=10' WHEN ageBars<=50 THEN '2:11-50' WHEN ageBars<=200 THEN '3:51-200' ELSE '4:200+' END"),
        ("maxDistBeforeAtr", "Max Dist Before Touch", "CASE WHEN maxDistBeforeAtr<2 THEN '1:<2' WHEN maxDistBeforeAtr<5 THEN '2:2-5' WHEN maxDistBeforeAtr<12 THEN '3:5-12' ELSE '4:12+' END"),
        ("atrRegimePct", "ATR Volatility Regime", "CASE WHEN atrRegimePct<0.25 THEN '1:LowVol' WHEN atrRegimePct<0.75 THEN '2:MidVol' ELSE '3:HighVol' END"),
    ]

    ranked = []
    for key, label, expr in specs:
        per_asset = {}
        best_labels = []
        spreads = []
        for src, sym in assets:
            pq = v2_parquet_path(src, sym)
            if not pq.exists():
                continue
            rows = con.execute(
                f"""
                SELECT {expr} AS b,
                       count(*) AS n,
                       round(100.0 * sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 1 ELSE 0 END) / count(*), 2) AS wr,
                       round(sum(CASE WHEN hit1m_1atr_2r >= 2.0 THEN 2.0 ELSE -1.0 END) / count(*), 3) AS ev
                FROM read_parquet('{pq}')
                WHERE approached AND NOT isCensored AND resolvedBy1m AND exactTouched
                  AND hit1m_1atr_2r IN (-1.0, 2.0)
                GROUP BY 1 HAVING count(*) >= 80
                ORDER BY 1
                """
            ).fetchall()
            if len(rows) < 2:
                continue
            buckets = [{"b": str(r[0]), "n": int(r[1]), "wr": float(r[2]), "ev": float(r[3])} for r in rows]
            hi = max(buckets, key=lambda x: x["wr"])
            lo = min(buckets, key=lambda x: x["wr"])
            sp = round(hi["wr"] - lo["wr"], 2)
            spreads.append(sp)
            best_labels.append(hi["b"])
            per_asset[sym] = {"buckets": buckets, "spreadWr": sp, "best": hi["b"], "bestWr": hi["wr"], "bestEv": hi["ev"], "worst": lo["b"], "worstWr": lo["wr"]}

        if len(spreads) == len(assets):
            consistent = len(set(best_labels)) == 1
            avg_spread = round(sum(spreads) / len(spreads), 2)
            ranked.append({
                "key": key,
                "label": label,
                "avgSpreadWr": avg_spread,
                "consistentBest": consistent,
                "bestBucket": best_labels[0] if consistent else "mixed",
                "assets": per_asset,
            })

    ranked.sort(key=lambda x: (1 if x["consistentBest"] else 0, x["avgSpreadWr"]), reverse=True)
    return ranked


def run_phase25(assets: tuple[tuple[str, str], ...] = (("bitstamp", "BTCUSD"), ("bitfinex", "ETHUSD"), ("bitstamp", "XRPUSD"))) -> dict[str, Any]:
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")
    con.execute("SET threads = 2")
    asset_meta = []
    for src, sym in assets:
        asset_meta.append(_enrich_asset(con, "crypto", src, sym))
    ranked = _rank_features(con, list(assets))
    con.close()

    report = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "assets": asset_meta,
        "featureRanking": ranked,
    }
    phase25_report_path().write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_phase25()
    print("=== PHASE 2.5 FEATURE RANKING (BTC / ETH / XRP) ===")
    for f in rep["featureRanking"]:
        mark = "★★" if (f["consistentBest"] and f["avgSpreadWr"] >= 4.0) else ("★ " if f["consistentBest"] else "  ")
        a_str = " | ".join(
            f"{sym}:{v['bestWr']:.1f}-{v['worstWr']:.1f}({v['best']})"
            for sym, v in f["assets"].items()
        )
        print(f"{mark} {f['avgSpreadWr']:5.2f}pp  {f['label']:28s} | {a_str}")
