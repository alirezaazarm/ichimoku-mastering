"""Low-memory, causal, ATR-normalized Phase 1 MTF event-study builder.

Key guarantees:
- Zero survivorship bias: keeps every approached object (incl. blow-throughs/failures).
- Near-miss capture: uses causal ATR(14) approach zone [price - tol*ATR, price + tol*ATR].
- Scale-free targets: MAE and MFE measured in ATR(approach-1) units (no 1/depth explosion).
- Exact-price deduplication: merges identical Donchian levels across lines (e.g. kijun+span_b).
- Causal MTF confluence & Force-Field pressure across timeframes.
- Bounded-RAM 1m intra-candle barrier resolution (one year at a time).
"""

from __future__ import annotations

import bisect
import ctypes
import gc
import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_ichimoku import extract_events
from trade_ichimoku.engine import resolve_barriers_1m_batch
from trade_web.config import DATA_DIR, PARQUET_DIR, TIMEFRAMES
from trade_web.market_repo import resolve_parquet_files

EVENTS_DIR = DATA_DIR / "events"

# Ordered lowest -> highest
PHASE1_TFS: tuple[str, ...] = ("15m", "1h", "4h", "1d", "1w")
TF_WEIGHTS: dict[str, float] = {
    "15m": 0.5,
    "1h": 1.0,
    "4h": 2.0,
    "1d": 4.0,
    "1w": 8.0,
}
TF_MAX_BARS: dict[str, int] = {
    "15m": 150000,   # ~4.3 years on 15m to keep RAM & file size crisp
    "1h": 200000,    # full BTC history (134k bars)
    "4h": 100000,    # full BTC history (33k bars)
    "1d": 50000,     # full BTC history (5.6k bars)
    "1w": 10000,     # full BTC history (802 bars)
}
# Horizon in bars per TF (roughly comparable structural reaction windows)
TF_HORIZONS: dict[str, int] = {
    "15m": 96,   # 24h
    "1h": 96,    # 4d
    "4h": 90,    # 15d
    "1d": 60,    # 2mo
    "1w": 36,    # 9mo
}
# Which TFs get 1m intra-candle barrier resolution (skip 15m? no, resolve 1h/4h/1d/1w strictly)
TF_RESOLVE_1M: set[str] = {"1h", "4h", "1d", "1w"}


def events_parquet_path(source: str, symbol: str) -> Path:
    return EVENTS_DIR / f"{source}_{symbol}_phase1_events.parquet"


def summary_path_for(source: str, symbol: str) -> Path:
    return EVENTS_DIR / f"{source}_{symbol}_phase1_summary.json"


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _fmt_date(ts: int | None) -> str:
    if not ts:
        return "OPEN"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _fmt_dt(ts: int | None) -> str:
    if not ts:
        return "OPEN"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _load_tf_ohlc(
    con: duckdb.DuckDBPyConnection,
    market: str,
    source: str,
    symbol: str,
    tf: str,
    max_bars: int,
) -> tuple[list[int], list[float], list[float], list[float]]:
    tf_dir_name, _ = TIMEFRAMES[tf]
    files = resolve_parquet_files(market, source, symbol, tf_dir_name)
    if not files:
        return [], [], [], []
    rows = con.execute(
        """
        SELECT epoch(ts)::BIGINT, high, low, close
        FROM (
            SELECT ts, high, low, close
            FROM read_parquet(?)
            ORDER BY ts DESC
            LIMIT ?
        )
        ORDER BY ts ASC
        """,
        [files, max_bars],
    ).fetchall()
    if not rows:
        return [], [], [], []
    return (
        [int(r[0]) for r in rows],
        [float(r[1]) for r in rows],
        [float(r[2]) for r in rows],
        [float(r[3]) for r in rows],
    )


def _compute_kumo_state_series(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    disp: int = 26,
) -> list[int]:
    """Causal Kumo state (+1 above, 0 inside, -1 below) aligned to bar indices."""
    from collections import deque

    n = len(closes)
    if n == 0:
        return []

    def donchian(period: int) -> list[float]:
        out = [math.nan] * (n + disp)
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

    t = donchian(tenkan_p)
    k = donchian(kijun_p)
    sb_raw = donchian(span_b_p)
    states = [0] * n
    for i in range(n):
        src = i - disp
        if src < 0:
            continue
        ta, ka, sb = t[src], k[src], sb_raw[src]
        if math.isnan(ta) or math.isnan(ka) or math.isnan(sb):
            continue
        sa = (ta + ka) * 0.5
        k_hi = sa if sa >= sb else sb
        k_lo = sb if sa >= sb else sa
        c = closes[i]
        if c > k_hi:
            states[i] = 1
        elif c < k_lo:
            states[i] = -1
        else:
            states[i] = 0
    return states


def _dedupe_tf_events(tf: str, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate levels on the same TF (e.g., identical Donchian price on kijun & span_b)."""
    if not raw_events:
        return []
    # Sort by price so near-identical levels sit adjacent.
    ordered = sorted(raw_events, key=lambda e: (e["price"], -e["runLen"], e["endIdx"]))
    merged: list[dict[str, Any]] = []

    line_bit = {"tenkan": 1, "kijun": 2, "span_b": 4, "span_a": 8, "bermuda_edge": 16}

    for ev in ordered:
        ev_bit = line_bit.get(ev["line"], 0)
        matched = None
        # Check last few entries within price tolerance
        for prev in reversed(merged):
            tol = 0.02 * max(prev["atrRef"], ev["atrRef"], prev["price"] * 1e-4)
            if abs(ev["price"] - prev["price"]) > tol:
                if ev["price"] - prev["price"] > tol * 2.0:
                    break
                continue
            same_approach = (
                ev["approached"] == prev["approached"]
                and (
                    (ev["approached"] and abs(ev["approachIdx"] - prev["approachIdx"]) <= 2)
                    or (not ev["approached"] and abs(ev["endIdx"] - prev["endIdx"]) <= 30)
                )
            )
            if same_approach:
                matched = prev
                break

        if matched is None:
            rec = dict(ev)
            rec["tf"] = tf
            rec["lineMask"] = ev_bit
            rec["mergedCount"] = 1
            rec["isStacked"] = False
            rec["hasFlat"] = ev["objKind"] == "flat"
            rec["hasTip"] = ev["objKind"] == "tip"
            rec["hasBermuda"] = ev["objKind"] == "bermuda"
            merged.append(rec)
        else:
            # Prefer longer run / flat over tip if tied
            matched["lineMask"] |= ev_bit
            matched["mergedCount"] += 1
            matched["isStacked"] = True
            matched["hasFlat"] = matched["hasFlat"] or (ev["objKind"] == "flat")
            matched["hasTip"] = matched["hasTip"] or (ev["objKind"] == "tip")
            matched["hasBermuda"] = matched["hasBermuda"] or (ev["objKind"] == "bermuda")
            if ev["cloudAreaAtr"] > matched["cloudAreaAtr"]:
                matched["cloudAreaAtr"] = ev["cloudAreaAtr"]
            if ev["runLen"] > matched["runLen"] and ev["objKind"] == "flat":
                matched["runLen"] = ev["runLen"]
                matched["line"] = ev["line"]
                matched["objKind"] = ev["objKind"]
                matched["flatOrdInCloud"] = max(matched["flatOrdInCloud"], ev["flatOrdInCloud"])
            if ev["startTime"] < matched["startTime"]:
                matched["startTime"] = ev["startTime"]
            if ev["endTime"] > matched["endTime"]:
                matched["endTime"] = ev["endTime"]

    return merged


def _attach_mtf_and_force_field(
    events_by_tf: dict[str, list[dict[str, Any]]],
    kumo_by_tf: dict[str, tuple[list[int], list[int]]],
) -> list[dict[str, Any]]:
    """Compute strictly bar-close-causal MTF confluence, Force-Field pressure, and HTF Kumo trend.

    ZERO-LEAK GUARANTEE (fixes Leak #4):
    - Every bar timestamp in Parquet is bar-OPEN UTC (e.g. 00:00 UTC for daily).
    - An object on TF `o` is only visible if `endTime + o_sec < t_ref` (formation bar CLOSED).
    - An object is only excluded as touched if `exactTouchTime + o_sec <= t_ref` (touch bar CLOSED).
    - HTF Kumo state uses the latest HTF bar whose `bar_open + htf_sec <= t_ref` (CLOSED bar).
    """
    tf_rank = {tf: i for i, tf in enumerate(PHASE1_TFS)}

    # Convert HTF Kumo timestamps to bar-CLOSE timestamps
    kumo_closed_by_tf: dict[str, tuple[list[int], list[int]]] = {}
    for tf, (kt, ks) in kumo_by_tf.items():
        tf_sec = TIMEFRAMES[tf][1]
        kumo_closed_by_tf[tf] = ([int(t) + tf_sec for t in kt], ks)

    # Build per-TF price-sorted index for O(log M) neighborhood queries.
    # Each tuple: (price, end_close_ts, act_close_ts, weight, run_len)
    price_index: dict[str, tuple[list[float], list[tuple[int, int, float, int]]]] = {}
    for tf, evs in events_by_tf.items():
        tf_sec = TIMEFRAMES[tf][1]
        w = TF_WEIGHTS[tf]
        items = []
        for e in evs:
            end_close = int(e["endTime"]) + tf_sec
            act_close = (int(e["exactTouchTime"]) + tf_sec) if e["exactTouchTime"] is not None else 10**18
            items.append((e["price"], end_close, act_close, w, e["runLen"]))
        items.sort(key=lambda x: x[0])
        price_index[tf] = ([x[0] for x in items], [(x[1], x[2], x[3], x[4]) for x in items])

    all_events: list[dict[str, Any]] = []
    for tf in PHASE1_TFS:
        evs = events_by_tf.get(tf, [])
        my_rank = tf_rank[tf]
        htf_name = PHASE1_TFS[my_rank + 1] if my_rank + 1 < len(PHASE1_TFS) else None
        htf_close_times, htf_states = kumo_closed_by_tf.get(htf_name, ([], [])) if htf_name else ([], [])

        for e in evs:
            p = e["price"]
            atr = max(e["atrRef"], p * 1e-4)
            t_ref = e["approachTime"] if e["approached"] else e["endTime"]
            if not t_ref:
                t_ref = e["endTime"]

            # HTF Kumo state from latest CLOSED HTF bar (close_ts <= t_ref)
            htf_kumo = 0
            if htf_close_times:
                idx = bisect.bisect_right(htf_close_times, t_ref) - 1
                if idx >= 0:
                    htf_kumo = htf_states[idx]

            htf_conf = 0
            ltf_conf = 0
            force_sup = 0.0
            force_res = 0.0
            next_opp_dist = 20.0
            found_opp = False
            conf_band = 0.5 * atr
            field_band = 10.0 * atr
            is_long = e["isLong"]

            for other_tf in PHASE1_TFS:
                p_list, meta_list = price_index.get(other_tf, ([], []))
                if not p_list:
                    continue
                other_rank = tf_rank[other_tf]
                lo_i = bisect.bisect_left(p_list, p - field_band)
                hi_i = bisect.bisect_right(p_list, p + field_band)
                for j in range(lo_i, hi_i):
                    end_close, act_close, w, run_len = meta_list[j]
                    # Strictly bar-close causal: formed before t_ref AND not yet closed-bar touched before t_ref
                    if end_close >= t_ref or act_close <= t_ref:
                        continue
                    op = p_list[j]
                    diff = op - p
                    abs_d = abs(diff)
                    dist_atr = abs_d / atr
                    if other_tf != tf and abs_d <= conf_band:
                        if other_rank > my_rank:
                            htf_conf += 1
                        else:
                            ltf_conf += 1
                    elif abs_d > 0.05 * atr:
                        strength = w * math.log1p(max(1, run_len)) * math.exp(-dist_atr / 3.0)
                        if diff < 0.0:
                            force_sup += strength
                            if not is_long and other_rank >= my_rank and dist_atr < next_opp_dist:
                                next_opp_dist = dist_atr
                                found_opp = True
                        else:
                            force_res += strength
                            if is_long and other_rank >= my_rank and dist_atr < next_opp_dist:
                                next_opp_dist = dist_atr
                                found_opp = True

            force_net = (force_sup - force_res) if is_long else (force_res - force_sup)
            e["htfConfluence"] = htf_conf
            e["ltfConfluence"] = ltf_conf
            e["forceSupport"] = round(force_sup, 4)
            e["forceResist"] = round(force_res, 4)
            e["forceNet"] = round(force_net, 4)
            e["nextOppDistAtr"] = round(next_opp_dist if found_opp else 20.0, 3)
            e["htfKumoState"] = htf_kumo
            e["resolvedBy1m"] = False
            e["hit1m_1atr_2r"] = e["barrierHit1Atr"]
            e["hit1m_15atr_2r"] = e["barrierHit15Atr"]
            e["mae1mAtr"] = e["maeAtr"]
            e["mfe1mAtr"] = e["mfeAtr"]
            all_events.append(e)

    return all_events


def _resolve_with_1m_year_by_year(
    con: duckdb.DuckDBPyConnection,
    market: str,
    source: str,
    symbol: str,
    events: list[dict[str, Any]],
) -> int:
    """Resolve exact intra-candle barrier outcomes in C++ using 1m parquet ONE YEAR at a time."""
    targets = [
        ev for ev in events
        if ev["approached"] and ev["tf"] in TF_RESOLVE_1M and ev["approachTime"] is not None
    ]
    if not targets:
        return 0

    tf1m_dir = PARQUET_DIR / f"market={market}" / f"source={source}" / f"symbol={symbol}" / "timeframe=1m"
    if not tf1m_dir.is_dir():
        return 0

    year_to_idxs: dict[int, list[int]] = {}
    for idx, ev in enumerate(targets):
        t0 = ev["approachTime"]
        t1 = ev["horizonEndTime"] + TIMEFRAMES[ev["tf"]][1]
        y0 = datetime.fromtimestamp(t0, tz=timezone.utc).year
        y1 = datetime.fromtimestamp(t1, tz=timezone.utc).year
        for y in range(y0, y1 + 1):
            year_to_idxs.setdefault(y, []).append(idx)

    n_all = len(targets)
    done1_all = [0] * n_all
    res1_all = [0.0] * n_all
    done15_all = [0] * n_all
    res15_all = [0.0] * n_all
    mae_all = [-1e9] * n_all
    mfe_all = [0.0] * n_all
    touched_all = [0] * n_all

    for year in sorted(year_to_idxs.keys()):
        y_dir = tf1m_dir / f"year={year}"
        if not y_dir.is_dir():
            continue
        pq_files = sorted(str(p) for p in y_dir.glob("*.parquet"))
        if not pq_files:
            continue
        rows = con.execute(
            "SELECT epoch(ts)::BIGINT, high, low FROM read_parquet(?) ORDER BY ts ASC",
            [pq_files],
        ).fetchall()
        if not rows:
            continue

        n_m = len(rows)
        ts_c = (ctypes.c_int64 * n_m)(*(int(r[0]) for r in rows))
        hi_c = (ctypes.c_double * n_m)(*(float(r[1]) for r in rows))
        lo_c = (ctypes.c_double * n_m)(*(float(r[2]) for r in rows))
        del rows

        idxs = year_to_idxs[year]
        ne = len(idxs)
        ev_s = (ctypes.c_int64 * ne)(*(int(targets[i]["approachTime"]) for i in idxs))
        ev_e = (ctypes.c_int64 * ne)(*(int(targets[i]["horizonEndTime"] + TIMEFRAMES[targets[i]["tf"]][1]) for i in idxs))
        ev_p = (ctypes.c_double * ne)(*(float(targets[i]["price"]) for i in idxs))
        ev_a = (ctypes.c_double * ne)(*(float(targets[i]["atrRef"]) for i in idxs))
        ev_l = (ctypes.c_int32 * ne)(*(1 if targets[i]["isLong"] else 0 for i in idxs))
        b_d1 = (ctypes.c_int32 * ne)(*(done1_all[i] for i in idxs))
        b_r1 = (ctypes.c_double * ne)(*(res1_all[i] for i in idxs))
        b_d15 = (ctypes.c_int32 * ne)(*(done15_all[i] for i in idxs))
        b_r15 = (ctypes.c_double * ne)(*(res15_all[i] for i in idxs))
        b_mae = (ctypes.c_double * ne)(*(mae_all[i] for i in idxs))
        b_mfe = (ctypes.c_double * ne)(*(mfe_all[i] for i in idxs))
        b_tch = (ctypes.c_int32 * ne)(*(touched_all[i] for i in idxs))

        resolve_barriers_1m_batch(
            ts_c, hi_c, lo_c, n_m,
            ev_s, ev_e, ev_p, ev_a, ev_l, ne,
            b_d1, b_r1, b_d15, b_r15, b_mae, b_mfe, b_tch,
        )

        for k, i in enumerate(idxs):
            done1_all[i] = b_d1[k]
            res1_all[i] = b_r1[k]
            done15_all[i] = b_d15[k]
            res15_all[i] = b_r15[k]
            mae_all[i] = b_mae[k]
            mfe_all[i] = b_mfe[k]
            touched_all[i] = b_tch[k]

        del ts_c, hi_c, lo_c
        gc.collect()

    resolved_count = 0
    for i, ev in enumerate(targets):
        if touched_all[i]:
            ev["resolvedBy1m"] = True
            ev["hit1m_1atr_2r"] = res1_all[i]
            ev["hit1m_15atr_2r"] = res15_all[i]
            if mae_all[i] > -1e8:
                ev["mae1mAtr"] = round(mae_all[i], 4)
            ev["mfe1mAtr"] = round(mfe_all[i], 4)
            resolved_count += 1
        else:
            # Never filled at exact limit price inside the horizon (true near-miss).
            ev["resolvedBy1m"] = True
            ev["hit1m_1atr_2r"] = 0.0
            ev["hit1m_15atr_2r"] = 0.0

    return resolved_count


def _bucket_stats(subset: list[dict[str, Any]], label: str, *, allow_unfilled: bool = False) -> dict[str, Any]:
    """Compute dimensionless ATR-normalized MAE/MFE & fee-aware 1:2 expectancy.

    Unless allow_unfilled=True, excludes unfilled near-misses from EV/WR/MAE/MFE so
    ex-post selection bias never pollutes tradable statistics.
    """
    n_total = len(subset)
    if n_total == 0:
        return {
            "label": label, "n": 0, "maeQ50": 0.0, "maeQ80": 0.0, "maeQ90": 0.0,
            "mfeQ50": 0.0, "mfeQ75": 0.0, "winRate2R": 0.0, "stopRate1ATR": 0.0,
            "ev2R": 0.0, "ev2R_net08": 0.0, "ev2R_15ATR": 0.0, "nearMissPct": 0.0,
        }
    nm = sum(1 for e in subset if e["isNearMiss"])
    tradable = subset if allow_unfilled else [e for e in subset if e["exactTouched"]]
    n = len(tradable)
    if n == 0:
        return {
            "label": label, "n": 0, "maeQ50": 0.0, "maeQ80": 0.0, "maeQ90": 0.0,
            "mfeQ50": 0.0, "mfeQ75": 0.0, "winRate2R": 0.0, "stopRate1ATR": 0.0,
            "ev2R": 0.0, "ev2R_net08": 0.0, "ev2R_15ATR": 0.0,
            "nearMissPct": round((nm / n_total) * 100.0, 1),
        }

    maes = sorted(e["mae1mAtr"] for e in tradable)
    mfes = sorted(e["mfe1mAtr"] for e in tradable)
    wins = 0
    stops = 0
    net_sum = 0.0
    for e in tradable:
        h = e["hit1m_1atr_2r"]
        fee_r = min(1.5, 0.08 / max(e["atrPct"], 0.02))
        if h >= 2.0:
            wins += 1
            net_sum += (2.0 - fee_r)
        elif h <= -1.0:
            stops += 1
            net_sum += (-1.0 - fee_r)
    decided = wins + stops
    wr = (wins / decided) if decided > 0 else 0.0
    ev_1 = (wins * 2.0 - stops * 1.0) / decided if decided > 0 else 0.0
    ev_net = (net_sum / decided) if decided > 0 else 0.0

    wins15 = sum(1 for e in tradable if e["hit1m_15atr_2r"] >= 2.0)
    stops15 = sum(1 for e in tradable if e["hit1m_15atr_2r"] <= -1.0)
    decided15 = wins15 + stops15
    ev_15 = (wins15 * 2.0 - stops15 * 1.0) / decided15 if decided15 > 0 else 0.0

    return {
        "label": label,
        "n": n,
        "maeQ50": round(_quantile(maes, 0.50), 3),
        "maeQ80": round(_quantile(maes, 0.80), 3),
        "maeQ90": round(_quantile(maes, 0.90), 3),
        "mfeQ50": round(_quantile(mfes, 0.50), 3),
        "mfeQ75": round(_quantile(mfes, 0.75), 3),
        "winRate2R": round(wr * 100.0, 1),
        "stopRate1ATR": round((stops / decided) * 100.0, 1) if decided > 0 else 0.0,
        "ev2R": round(ev_1, 3),
        "ev2R_net08": round(ev_net, 3),
        "ev2R_15ATR": round(ev_15, 3),
        "nearMissPct": round((nm / n_total) * 100.0, 1),
    }


def _build_slice_summary(approached: list[dict[str, Any]], all_evs: list[dict[str, Any]]) -> dict[str, Any]:
    uncensored = [e for e in approached if not e["isCensored"]]
    eval_set = uncensored if uncensored else approached

    flats = [e for e in eval_set if e["hasFlat"] or e["objKind"] == "flat"]
    # Quartiles for cloud area on flats
    ca_sorted = sorted(e["cloudAreaAtr"] for e in flats if e["cloudAreaAtr"] > 0)
    q1 = _quantile(ca_sorted, 0.25)
    q2 = _quantile(ca_sorted, 0.50)
    q3 = _quantile(ca_sorted, 0.75)

    split_ts = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
    early = [e for e in eval_set if (e["approachTime"] or 0) < split_ts]
    recent = [e for e in eval_set if (e["approachTime"] or 0) >= split_ts]

    return {
        "totalEvents": len(all_evs),
        "approached": len(approached),
        "open": len(all_evs) - len(approached),
        "uncensored": len(uncensored),
        "nearMissCount": sum(1 for e in approached if e["isNearMiss"]),
        "resolved1mCount": sum(1 for e in approached if e["resolvedBy1m"]),
        "stackedCount": sum(1 for e in all_evs if e["isStacked"]),
        "overall": _bucket_stats(eval_set, "All"),
        "byObject": [
            _bucket_stats([e for e in eval_set if e["objKind"] == "flat"], "Flat"),
            _bucket_stats([e for e in eval_set if e["objKind"] == "tip"], "Tip"),
            _bucket_stats([e for e in eval_set if e["objKind"] == "bermuda"], "Bermuda"),
        ],
        "byDirection": [
            _bucket_stats([e for e in eval_set if e["isLong"]], "Long"),
            _bucket_stats([e for e in eval_set if not e["isLong"]], "Short"),
        ],
        "byFlatLen": [
            _bucket_stats([e for e in flats if 2 <= e["runLen"] <= 4], "2-4"),
            _bucket_stats([e for e in flats if 5 <= e["runLen"] <= 10], "5-10"),
            _bucket_stats([e for e in flats if 11 <= e["runLen"] <= 24], "11-24"),
            _bucket_stats([e for e in flats if e["runLen"] >= 25], "25+"),
        ],
        "byCloudArea": [
            _bucket_stats([e for e in flats if e["cloudAreaAtr"] <= q1], f"Q1 ≤{q1:.2f}"),
            _bucket_stats([e for e in flats if q1 < e["cloudAreaAtr"] <= q2], f"Q2 ≤{q2:.2f}"),
            _bucket_stats([e for e in flats if q2 < e["cloudAreaAtr"] <= q3], f"Q3 ≤{q3:.2f}"),
            _bucket_stats([e for e in flats if e["cloudAreaAtr"] > q3], f"Q4 >{q3:.2f}"),
        ],
        "byFlatOrd": [
            _bucket_stats([e for e in flats if e["flatOrdInCloud"] == 1], "#1"),
            _bucket_stats([e for e in flats if e["flatOrdInCloud"] == 2], "#2"),
            _bucket_stats([e for e in flats if e["flatOrdInCloud"] >= 3], "#3+"),
        ],
        "byHtfConfluence": [
            _bucket_stats([e for e in eval_set if e["htfConfluence"] == 0], "0 HTF"),
            _bucket_stats([e for e in eval_set if e["htfConfluence"] == 1], "1 HTF"),
            _bucket_stats([e for e in eval_set if e["htfConfluence"] >= 2], "2+ HTF"),
        ],
        "byVelocity": [
            _bucket_stats([e for e in eval_set if e["approachVel3Atr"] < 0.5], "Slow <0.5"),
            _bucket_stats([e for e in eval_set if 0.5 <= e["approachVel3Atr"] < 1.8], "Mid 0.5-1.8"),
            _bucket_stats([e for e in eval_set if e["approachVel3Atr"] >= 1.8], "Spike ≥1.8"),
        ],
        "byForceNet": [
            _bucket_stats([e for e in eval_set if e["forceNet"] < -2.0], "Against"),
            _bucket_stats([e for e in eval_set if -2.0 <= e["forceNet"] <= 2.0], "Neutral"),
            _bucket_stats([e for e in eval_set if e["forceNet"] > 2.0], "With Bounce"),
        ],
        "byTouchType": [
            _bucket_stats([e for e in eval_set if e["exactTouched"]], "Exact Filled"),
            _bucket_stats([e for e in eval_set if e["isNearMiss"]], "Near-Miss (ex-post)", allow_unfilled=True),
            _bucket_stats([e for e in eval_set if e["isStacked"]], "Stacked"),
            _bucket_stats([e for e in eval_set if not e["isStacked"]], "Single"),
        ],
        "timeStability": [
            _bucket_stats(early, "≤2021"),
            _bucket_stats(recent, "≥2022"),
        ],
    }


def _write_events_parquet(
    con: duckdb.DuckDBPyConnection,
    events: list[dict[str, Any]],
    out_path: Path,
) -> None:
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tmp:
        tmp_path = tmp.name
        for e in events:
            tmp.write(json.dumps(e, separators=(",", ":")) + "\n")
    try:
        con.execute(
            f"COPY (SELECT * FROM read_json_auto('{tmp_path}', maximum_object_size=1048576)) "
            f"TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def run_phase1(
    *,
    market: str = "crypto",
    source: str = "bitstamp",
    symbol: str = "BTCUSD",
    tol_atr: float = 0.35,
    min_flat_len: int = 2,
    atr_period: int = 14,
    resolve_1m: bool = True,
) -> dict[str, Any]:
    """Run full Phase 1 MTF event study, persist Parquet + summary JSON, return summary."""
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")
    con.execute("SET threads = 2")
    con.execute("SET preserve_insertion_order = false")

    raw_counts: dict[str, int] = {}
    bars_counts: dict[str, int] = {}
    events_by_tf: dict[str, list[dict[str, Any]]] = {}
    kumo_by_tf: dict[str, tuple[list[int], list[int]]] = {}

    for tf in PHASE1_TFS:
        times, highs, lows, closes = _load_tf_ohlc(
            con, market, source, symbol, tf, max_bars=TF_MAX_BARS[tf]
        )
        if not times:
            continue
        bars_counts[tf] = len(times)
        _, tf_sec = TIMEFRAMES[tf]
        kumo_states = _compute_kumo_state_series(highs, lows, closes)
        kumo_by_tf[tf] = (times, kumo_states)

        raw = extract_events(
            times, highs, lows, closes, tf_sec,
            include=("flat", "tip", "bermuda"),
            lines=("tenkan", "kijun", "span_b", "span_a"),
            min_flat_len=min_flat_len,
            atr_period=atr_period,
            tol_atr=tol_atr,
            horizon_bars=TF_HORIZONS[tf],
            max_out=250000,
        )
        raw_counts[tf] = len(raw)
        deduped = _dedupe_tf_events(tf, raw)
        print(f"[phase1] {tf}: bars={len(times)} raw={len(raw)} dedup={len(deduped)} ({time.perf_counter()-t0:.1f}s)", flush=True)
        events_by_tf[tf] = deduped
        del raw, highs, lows, closes
        gc.collect()

    print(f"[phase1] attaching MTF confluence & Force-Field...", flush=True)
    all_events = _attach_mtf_and_force_field(events_by_tf, kumo_by_tf)
    print(f"[phase1] MTF done ({len(all_events)} events, {time.perf_counter()-t0:.1f}s)", flush=True)
    del events_by_tf, kumo_by_tf
    gc.collect()

    resolved_1m = 0
    if resolve_1m:
        print(f"[phase1] resolving 1m intra-candle barriers in C++...", flush=True)
        resolved_1m = _resolve_with_1m_year_by_year(con, market, source, symbol, all_events)
        print(f"[phase1] 1m done ({resolved_1m} resolved, {time.perf_counter()-t0:.1f}s)", flush=True)

    # Save portable Parquet for Colab / Phase 2-3 ML
    pq_path = events_parquet_path(source, symbol)
    _write_events_parquet(con, all_events, pq_path)
    con.close()

    approached_all = [e for e in all_events if e["approached"]]
    by_tf_slices: dict[str, Any] = {}
    tf_table: list[dict[str, Any]] = []
    for tf in PHASE1_TFS:
        tf_all = [e for e in all_events if e["tf"] == tf]
        if not tf_all:
            continue
        tf_app = [e for e in tf_all if e["approached"]]
        sl = _build_slice_summary(tf_app, tf_all)
        by_tf_slices[tf] = sl
        row = dict(sl["overall"])
        row["tf"] = tf
        row["bars"] = bars_counts.get(tf, 0)
        row["rawCount"] = raw_counts.get(tf, 0)
        row["dedupCount"] = len(tf_all)
        row["approached"] = len(tf_app)
        row["open"] = len(tf_all) - len(tf_app)
        row["horizon"] = TF_HORIZONS[tf]
        row["resolved1m"] = sl["resolved1mCount"]
        tf_table.append(row)

    # Capture notable near-misses (especially recent daily/4h ones like 2026-09-21!)
    near_misses = [
        e for e in approached_all
        if e["isNearMiss"] and e["tf"] in ("1d", "4h", "1w")
    ]
    near_misses.sort(key=lambda e: (e["approachTime"] or 0), reverse=True)
    spotlight = [
        {
            "tf": e["tf"],
            "line": e["line"],
            "objKind": e["objKind"],
            "price": round(e["price"], 2),
            "runLen": e["runLen"],
            "formDate": f"{_fmt_date(e['startTime'])}..{_fmt_date(e['endTime'])}",
            "approachDate": _fmt_dt(e["approachTime"]),
            "maeTouchAtr": round(e["maeTouchBarAtr"], 3),
            "maeAtr": round(e["mae1mAtr"], 3),
            "mfeAtr": round(e["mfe1mAtr"], 3),
            "htfConf": e["htfConfluence"],
        }
        for e in near_misses[:8]
    ]

    summary: dict[str, Any] = {
        "market": market,
        "source": source,
        "symbol": symbol,
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "computeSec": round(time.perf_counter() - t0, 2),
        "params": {
            "tolAtr": tol_atr,
            "atrPeriod": atr_period,
            "minFlatLen": min_flat_len,
            "tfs": list(PHASE1_TFS),
            "horizons": TF_HORIZONS,
            "resolve1m": resolve_1m,
        },
        "rawTotal": sum(raw_counts.values()),
        "dedupTotal": len(all_events),
        "resolved1mTotal": resolved_1m,
        "parquetPath": str(pq_path.relative_to(DATA_DIR.parent)),
        "parquetSizeMB": round(pq_path.stat().st_size / (1024 * 1024), 2) if pq_path.exists() else 0.0,
        "tfTable": tf_table,
        "all": _build_slice_summary(approached_all, all_events),
        "byTf": by_tf_slices,
        "nearMissSpotlight": spotlight,
    }

    out_json = summary_path_for(source, symbol)
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, separators=(",", ":")), encoding="utf-8")
    return summary


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Run Phase 1 ATR-normalized MTF event study")
    ap.add_argument("--market", default="crypto")
    ap.add_argument("--source", default="bitstamp")
    ap.add_argument("--symbol", default="BTCUSD")
    ap.add_argument("--tol-atr", type=float, default=0.35)
    ap.add_argument("--min-flat-len", type=int, default=2)
    ap.add_argument("--no-1m", action="store_true")
    args = ap.parse_args()

    res = run_phase1(
        market=args.market,
        source=args.source,
        symbol=args.symbol,
        tol_atr=args.tol_atr,
        min_flat_len=args.min_flat_len,
        resolve_1m=not args.no_1m,
    )
    print(
        f"DONE {res['symbol']} in {res['computeSec']}s | "
        f"raw={res['rawTotal']} dedup={res['dedupTotal']} 1m_resolved={res['resolved1mTotal']} | "
        f"parquet={res['parquetSizeMB']} MB"
    )
    for r in res["tfTable"]:
        print(
            f"  {r['tf']:3s} bars={r['bars']:6d} raw={r['rawCount']:5d} dedup={r['dedupCount']:5d} "
            f"app={r['approached']:5d} nm={r['nearMissPct']:4.1f}% | "
            f"MAE q50={r['maeQ50']:+.2f} q80={r['maeQ80']:+.2f} q90={r['maeQ90']:+.2f} | "
            f"MFE q50={r['mfeQ50']:.2f} q75={r['mfeQ75']:.2f} | WR@2R={r['winRate2R']:4.1f}% EV={r['ev2R']:+.3f}"
        )
