"""Ichimoku-native dynamic exit & Bermuda zone simulator (100% causal, zero-leak).

Supports:
  - Fixed 1:2 baseline (SL = 1.0 ATR, TP = 2.0 ATR)
  - Kumo Trailing Stop (trails closed Kumo cloud edge after +1.0 ATR profit, NO fixed TP)
  - Kijun Trailing Stop (trails closed Kijun(26) after +1.0 ATR profit, NO fixed TP)
  - Tenkan Trailing Stop (trails closed Tenkan(9) after +1.0 ATR profit, NO fixed TP)
  - Bermuda TP (SL = 1.0 ATR, TP = nearest untouched causal Bermuda edge)
  - Bermuda Pivot-SL (Bermuda entries with SL behind actual formation pivot extreme + Kumo Trail)

Used both for:
  1. Multi-asset backtest report (`data/events/ichimoku_exits_report.json`)
  2. Live chart Positions overlay (`GET /api/ichimoku/positions`)
"""

from __future__ import annotations

import bisect
import json
import math
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_ichimoku import extract_bermudas, extract_events
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
EXIT_MODES = ("wma100_trail", "kumo_trail", "2stage_near_4r", "kumo_near", "kijun_trail", "tenkan_trail", "bermuda_tp", "fixed_1_2")


def _compute_wma_series(closes: list[float], period: int = 100) -> list[float]:
    n = len(closes)
    out = [math.nan] * n
    if n < period:
        return out
    den = period * (period + 1) * 0.5
    s = sum(closes[:period])
    ws = sum(closes[j] * (j + 1) for j in range(period))
    out[period - 1] = ws / den
    for j in range(period, n):
        ws = ws - s + closes[j] * period
        s = s - closes[j - period] + closes[j]
        out[j] = ws / den
    return out


def _compute_kumo_closed(
    times: list[int], highs: list[float], lows: list[float], closes: list[float], tf_sec: int
) -> tuple[list[int], list[int]]:
    """Return (bar_close_ts_list, kumo_state_list) strictly causal (no lookahead)."""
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


def exits_report_path() -> Path:
    return EVENTS_DIR / "ichimoku_exits_report.json"


def _compute_ichimoku_and_atr(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    disp: int = 26,
    atr_p: int = 14,
) -> dict[str, list[float]]:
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

    tenkan = donchian(tenkan_p)
    kijun = donchian(kijun_p)
    sb_raw = donchian(span_b_p)

    # Displaced cloud aligned to bar index i (strictly causal: uses bars <= i - disp!)
    span_a = [math.nan] * n
    span_b = [math.nan] * n
    for i in range(disp, n):
        src = i - disp
        if not math.isnan(tenkan[src]) and not math.isnan(kijun[src]):
            span_a[i] = (tenkan[src] + kijun[src]) * 0.5
        if not math.isnan(sb_raw[src]):
            span_b[i] = sb_raw[src]

    atr = [math.nan] * n
    if n > 0:
        prev = max(0.0, highs[0] - lows[0])
        atr[0] = prev
        for i in range(1, n):
            tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            prev = ((prev * i + tr) / (i + 1)) if i < atr_p else ((prev * (atr_p - 1) + tr) / atr_p)
            atr[i] = prev

    return {"tenkan": tenkan, "kijun": kijun, "span_a": span_a, "span_b": span_b, "atr": atr}


def _find_causal_bermuda_tp(
    bermuda_list: list[dict[str, Any]],
    entry_idx: int,
    entry_ts: int,
    entry_price: float,
    is_long: bool,
    fallback_dist: float,
) -> float:
    """Return nearest untouched causal Bermuda edge ahead of entry_price."""
    best = None
    for b in bermuda_list:
        if b["endTime"] >= entry_ts:
            continue
        if b["mitigated"] and b["touchTime"] is not None and b["touchTime"] <= entry_ts:
            continue
        if is_long and b["lowPrice"] > entry_price * 1.002:
            if best is None or b["lowPrice"] < best:
                best = b["lowPrice"]
        elif (not is_long) and b["highPrice"] < entry_price * 0.998:
            if best is None or b["highPrice"] > best:
                best = b["highPrice"]
    if best is not None:
        return best
    return (entry_price + fallback_dist) if is_long else (entry_price - fallback_dist)


def simulate_position(
    times: list[int],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    ind: dict[str, list[float]],
    entry_idx: int,
    entry_price: float,
    is_long: bool,
    init_sl_price: float,
    exit_mode: str,
    *,
    bermudas: list[dict[str, Any]] | None = None,
    max_hold_bars: int = 200,
    fee_pct_rt: float = 0.08,
    record_trail: bool = False,
    be_at_r: float | None = None,
    immediate_trail: bool = False,
    max_gap_sec: int | None = None,
    jump_guard_pct: float | None = None,
) -> dict[str, Any] | None:
    """Simulate ONE limit-entry position bar-by-bar with strictly causal trailing SL.

    - SL is ALWAYS checked BEFORE TP inside the same bar (conservative).
    - Dynamic trail updates ONLY AFTER each bar closes, taking effect on the NEXT bar.
    - Returns dict with exitTime, exitPrice, rMultiple, rNet, outcome, trailPoints.
    """
    n = len(times)
    if entry_idx < 0 or entry_idx >= n:
        return None
    risk = abs(entry_price - init_sl_price)
    if risk <= max(1e-12, abs(entry_price) * 1e-6):
        return None

    atr_ref = ind["atr"][entry_idx - 1] if entry_idx > 0 else ind["atr"][entry_idx]
    if not math.isfinite(atr_ref) or atr_ref <= 0:
        atr_ref = risk

    cur_sl = init_sl_price
    tp_price: float | None = None
    if exit_mode == "fixed_1_2":
        tp_price = (entry_price + 2.0 * risk) if is_long else (entry_price - 2.0 * risk)
    elif exit_mode == "bermuda_tp":
        tp_price = _find_causal_bermuda_tp(
            bermudas or [], entry_idx, int(times[entry_idx]), entry_price, is_long, 8.0 * atr_ref
        )

    trail_pts: list[list[float]] = [[int(times[entry_idx]), float(cur_sl)]] if record_trail else []
    end_idx = min(n - 1, entry_idx + max_hold_bars)
    activated_trail = bool(immediate_trail)
    be_hit = False
    exit_idx = end_idx
    exit_price = closes[end_idx]
    outcome = "open" if end_idx == n - 1 else "timeout"
    mae_r = 0.0  # worst floating adverse excursion in R (<= 0) while position is open!
    peak_fav_r = 0.0  # best favorable excursion in R (used by 2stage_near_4r!)

    wma100_arr = ind.get("wma100")
    if exit_mode == "wma100_trail" and wma100_arr is None:
        wma100_arr = _compute_wma_series(closes, 100)

    # Conservative check on entry bar itself: adverse SL check ONLY (no free TP on entry bar!)
    if closes[entry_idx] <= 0 or lows[entry_idx] <= 0:
        return None
    if (is_long and lows[entry_idx] <= cur_sl) or ((not is_long) and highs[entry_idx] >= cur_sl):
        exit_idx = entry_idx
        exit_price = cur_sl
        outcome = "loss"
        mae_r = min(0.0, ((cur_sl - entry_price) if is_long else (entry_price - cur_sl)) / risk)
    else:
        # Track adverse excursion on entry bar itself
        adv_e = ((lows[entry_idx] - entry_price) if is_long else (entry_price - highs[entry_idx])) / risk
        if adv_e < mae_r:
            mae_r = adv_e
        for i in range(entry_idx + 1, end_idx + 1):
            # Continuity & bad-tick guard: exit cleanly at bar i-1 before any data gap / non-positive / huge jump
            if (max_gap_sec is not None and (times[i] - times[i - 1]) > max_gap_sec) or closes[i] <= 0 or lows[i] <= 0:
                exit_idx = i - 1
                exit_price = closes[i - 1]
                break
            if jump_guard_pct is not None and closes[i - 1] > 0 and abs(closes[i] / closes[i - 1] - 1.0) > jump_guard_pct:
                exit_idx = i - 1
                exit_price = closes[i - 1]
                break
            h = highs[i]
            l = lows[i]
            # 1) Check current active SL FIRST (conservative)
            if (is_long and l <= cur_sl) or ((not is_long) and h >= cur_sl):
                exit_idx = i
                exit_price = cur_sl
                r_raw = ((exit_price - entry_price) if is_long else (entry_price - exit_price)) / risk
                if r_raw < mae_r:
                    mae_r = r_raw
                outcome = "win" if r_raw > 0 else "loss"
                break
            # Track intra-bar floating adverse excursion BEFORE any favorable exit
            adv_i = ((l - entry_price) if is_long else (entry_price - h)) / risk
            if adv_i < mae_r:
                mae_r = adv_i
            fav_hi_r = ((h - entry_price) if is_long else (entry_price - l)) / risk
            if fav_hi_r > peak_fav_r:
                peak_fav_r = fav_hi_r
            # 2) Check TP if this mode uses one
            if tp_price is not None:
                if (is_long and h >= tp_price) or ((not is_long) and l <= tp_price):
                    exit_idx = i
                    exit_price = tp_price
                    outcome = "win"
                    break
            # 3) Update causal breakeven / trailing SL AFTER bar i closes (takes effect at bar i+1!)
            fav_close = (closes[i] - entry_price) if is_long else (entry_price - closes[i])
            if be_at_r is not None and not be_hit and fav_close >= be_at_r * risk:
                be_hit = True
                if is_long and entry_price > cur_sl and entry_price < closes[i]:
                    cur_sl = entry_price
                    if record_trail:
                        trail_pts.append([int(times[i]), round(float(cur_sl), 6)])
                elif (not is_long) and entry_price < cur_sl and entry_price > closes[i]:
                    cur_sl = entry_price
                    if record_trail:
                        trail_pts.append([int(times[i]), round(float(cur_sl), 6)])
            if exit_mode in ("wma100_trail", "kumo_trail", "2stage_near_4r", "kumo_near", "kijun_trail", "tenkan_trail"):
                if fav_close >= 1.0 * atr_ref:
                    activated_trail = True
                if activated_trail:
                    cand = math.nan
                    if exit_mode == "wma100_trail":
                        wv = wma100_arr[i] if wma100_arr is not None else math.nan
                        if math.isfinite(wv):
                            cand = (wv - 0.1 * atr_ref) if is_long else (wv + 0.1 * atr_ref)
                    elif exit_mode == "kumo_trail":
                        sa = ind["span_a"][i]
                        sb = ind["span_b"][i]
                        if math.isfinite(sa) and math.isfinite(sb):
                            # Far edge of cloud gives breathing room for big trend runners!
                            cand = (min(sa, sb) - 0.1 * atr_ref) if is_long else (max(sa, sb) + 0.1 * atr_ref)
                    elif exit_mode == "kumo_near":
                        sa = ind["span_a"][i]
                        sb = ind["span_b"][i]
                        if math.isfinite(sa) and math.isfinite(sb):
                            cand = (max(sa, sb) - 0.05 * atr_ref) if is_long else (min(sa, sb) + 0.05 * atr_ref)
                    elif exit_mode == "2stage_near_4r":
                        sa = ind["span_a"][i]
                        sb = ind["span_b"][i]
                        if math.isfinite(sa) and math.isfinite(sb):
                            if peak_fav_r >= 4.0:
                                # Stage 2: lock trend gains tightly at near cloud edge after +4R!
                                cand = (max(sa, sb) - 0.05 * atr_ref) if is_long else (min(sa, sb) + 0.05 * atr_ref)
                            else:
                                # Stage 1: wide breathing room at far cloud edge
                                cand = (min(sa, sb) - 0.1 * atr_ref) if is_long else (max(sa, sb) + 0.1 * atr_ref)
                    elif exit_mode == "kijun_trail":
                        kj = ind["kijun"][i]
                        if math.isfinite(kj):
                            cand = (kj - 0.05 * atr_ref) if is_long else (kj + 0.05 * atr_ref)
                    elif exit_mode == "tenkan_trail":
                        tk = ind["tenkan"][i]
                        if math.isfinite(tk):
                            cand = (tk - 0.05 * atr_ref) if is_long else (tk + 0.05 * atr_ref)

                    if math.isfinite(cand):
                        # Ratchet strictly favorably only (never widen risk!)
                        if is_long and cand > cur_sl and cand < closes[i]:
                            cur_sl = cand
                            if record_trail:
                                trail_pts.append([int(times[i]), round(float(cur_sl), 6)])
                        elif (not is_long) and cand < cur_sl and cand > closes[i]:
                            cur_sl = cand
                            if record_trail:
                                trail_pts.append([int(times[i]), round(float(cur_sl), 6)])

    r_gross = ((exit_price - entry_price) if is_long else (entry_price - exit_price)) / risk
    fee_r = (fee_pct_rt / 100.0) * entry_price / risk
    r_net = r_gross - fee_r

    if record_trail:
        if not trail_pts or trail_pts[-1][0] != int(times[exit_idx]):
            trail_pts.append([int(times[exit_idx]), round(float(cur_sl), 6)])

    return {
        "entryTime": int(times[entry_idx]),
        "exitTime": int(times[exit_idx]),
        "entryPrice": float(entry_price),
        "initSlPrice": float(init_sl_price),
        "exitPrice": float(exit_price),
        "tpPrice": float(tp_price) if tp_price is not None else None,
        "isLong": bool(is_long),
        "outcome": outcome,
        "rGross": round(float(r_gross), 3),
        "rNet": round(float(r_net), 3),
        "maeR": round(float(mae_r - fee_r), 3),
        "risk": float(risk),
        "barsHeld": int(exit_idx - entry_idx),
        "exitMode": exit_mode,
        "trail": trail_pts if record_trail else None,
    }


def compute_chart_positions(
    times: list[int],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    tf_sec: int,
    *,
    opens: list[float] | None = None,
    exit_mode: str = "kumo_trail",
    obj_filter: str = "kumobo_mid",   # "kumobo_mid" | "futsqueeze" | "futtwist" | "combined" | "proj_tips" | "bermuda" | "flats" | "all"
    sniper_only: bool = True,
    min_flat_len: int = 2,
    tol_atr: float = 0.0,
    max_positions: int = 250,
    htf_kumo: tuple[list[int], list[int]] | None = None,
) -> dict[str, Any]:
    """Compute EXACTLY the same zero-leak positions shown in Research -> Equity.

    Supports:
      - `kumobo_mid`: Kumo Breakout MID [0.5, 1.2) ATR (next-bar open, SL=1.5 ATR)
      - `futsqueeze`: Future +26 Kumo Squeeze < 0.35 ATR + Sanyaku==3 (next-bar open, SL=1.5 ATR)
      - `futtwist`:   Future +26 Kumo Twist + Price Outside Cloud (next-bar open, SL=1.5 ATR)
      - `proj_tips`:  Projected Cloud Tips (Sanyaku>=2 + clen<=15 + vel3<1.8, single-use)
      - `bermuda`:    Bermuda Sniper zones
      - `flats`:      Flats (SpanB Ord>=2 + Sanyaku==3 + HTF Kumo+ + vel3<1.8)
      - `combined`:   Non-overlapping `kumobo_mid` + `proj_tips` + `bermuda`
      - `all`:        All setups combined
    """
    n = len(times)
    if n < 60:
        return {"positions": [], "stats": {"n": 0}}
    if exit_mode not in EXIT_MODES:
        exit_mode = "kumo_trail"

    ind = _compute_ichimoku_and_atr(highs, lows, closes)
    tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]
    bermudas = extract_bermudas(times, highs, lows, tf_sec, closes=closes, include_touched=True, tol_atr=tol_atr)

    # Projected cloud (+26 forward, strictly causally known!)
    disp = 26
    m = n + disp
    sa_f = [math.nan] * m
    sb_f = [math.nan] * m
    for i in range(n):
        if math.isfinite(tk[i]) and math.isfinite(kj[i]):
            sa_f[i + disp] = 0.5 * (tk[i] + kj[i])
        if i >= 51:
            sb_f[i + disp] = 0.5 * (max(highs[i - 51 : i + 1]) + min(lows[i - 51 : i + 1]))

    clouds: list[tuple[int, int]] = []
    cs_i = -1
    cs_s = 0
    for i in range(m):
        if not (math.isfinite(sa_f[i]) and math.isfinite(sb_f[i])):
            if cs_i != -1:
                clouds.append((cs_i, i - 1))
                cs_i = -1
                cs_s = 0
            continue
        s = 1 if sa_f[i] >= sb_f[i] else -1
        if cs_i == -1:
            cs_i = i
            cs_s = s
        elif s != cs_s:
            clouds.append((cs_i, i - 1))
            cs_i = i
            cs_s = s
    if cs_i != -1:
        clouds.append((cs_i, m - 1))

    def _sanyaku(ref: int, is_long: bool) -> int:
        if ref < 26:
            return 0
        c_ref = closes[ref]
        tk_al = math.isfinite(tk[ref]) and math.isfinite(kj[ref]) and ((tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref]))
        km_al = math.isfinite(sa[ref]) and math.isfinite(sb[ref]) and ((c_ref > max(sa[ref], sb[ref])) if is_long else (c_ref < min(sa[ref], sb[ref])))
        ch_al = (c_ref > highs[ref - 26]) if is_long else (c_ref < lows[ref - 26])
        return int(tk_al) + int(km_al) + int(ch_al)

    want_kbo_base = obj_filter in ("kumobo_base",)
    want_kbo = obj_filter in ("kumobo_mid", "combined", "all")
    want_fsq = obj_filter in ("futsqueeze", "all")
    want_ftw = obj_filter in ("futtwist", "all")
    want_dbl = obj_filter in ("dbl_ichi", "all")
    want_all5 = obj_filter in ("all5_align", "all")
    want_dp = obj_filter in ("double_pinch", "all")
    want_tips = obj_filter in ("proj_tips", "combined", "all", "tip")
    want_berm = obj_filter in ("bermuda", "combined", "all")
    want_flat = obj_filter in ("flats", "flat", "all")
    open_arr = opens if (opens is not None and len(opens) == n) else closes

    candidates: list[dict[str, Any]] = []
    prev_be = -10**9

    h_ts, h_st = htf_kumo if htf_kumo else ([], [])

    def _htf_al(ts_val: int, is_long: bool) -> int:
        if not h_ts:
            return 0
        hi = bisect.bisect_right(h_ts, int(ts_val)) - 1
        if hi < 0:
            return 0
        s = h_st[hi]
        if (is_long and s == 1) or ((not is_long) and s == -1):
            return 1
        if (is_long and s == -1) or ((not is_long) and s == 1):
            return -1
        return 0

    for c_s, c_e in clouds:
        if c_e - c_s < 2:
            continue
        clen = c_e - c_s + 1
        confirm_i = c_e - disp
        order_i = confirm_i + 2
        if confirm_i < 28 or order_i >= n - 2:
            continue

        mx_v = -1e18; mx_i = -1; mx_l = ""
        mn_v = 1e18; mn_i = -1; mn_l = ""
        c_lo = 1e18; c_hi = -1e18; area_raw = 0.0
        for k in range(c_s, c_e + 1):
            a_v, b_v = sa_f[k], sb_f[k]
            if math.isfinite(a_v):
                if a_v > mx_v: mx_v = a_v; mx_i = k; mx_l = "span_a"
                if a_v < mn_v: mn_v = a_v; mn_i = k; mn_l = "span_a"
                if a_v < c_lo: c_lo = a_v
                if a_v > c_hi: c_hi = a_v
            if math.isfinite(b_v):
                if b_v > mx_v: mx_v = b_v; mx_i = k; mx_l = "span_b"
                if b_v < mn_v: mn_v = b_v; mn_i = k; mn_l = "span_b"
                if b_v < c_lo: c_lo = b_v
                if b_v > c_hi: c_hi = b_v
            if math.isfinite(a_v) and math.isfinite(b_v):
                area_raw += abs(a_v - b_v)

        if want_tips:
            seen_tip_prices: set[float] = set()
            for tip_i, tip_v, tip_l in ((mx_i, mx_v, mx_l), (mn_i, mn_v, mn_l)):
                if sniper_only and clen > 15:
                    continue
                if not (c_s < tip_i < c_e):
                    continue
                rk = round(tip_v, 6)
                if rk in seen_tip_prices:
                    continue
                seen_tip_prices.add(rk)
                if tip_i < order_i and any(lows[k] <= tip_v <= highs[k] for k in range(tip_i + 1, order_i)):
                    continue
                touch_i = -1
                for k in range(max(tip_i + 1, order_i), min(n, c_e + 1)):
                    a_k = atr[k - 1] if k > 0 and math.isfinite(atr[k - 1]) else 0.0
                    pad = tol_atr * a_k
                    if highs[k] >= tip_v - pad and lows[k] <= tip_v + pad:
                        touch_i = k
                        break
                if touch_i == -1 or touch_i < 1:
                    continue
                ref = touch_i - 1
                a = atr[ref]
                if not math.isfinite(a) or a <= 0:
                    continue
                is_long = closes[ref] >= tip_v
                vel3 = ((-1 if is_long else 1) * (closes[ref] - closes[ref - 3]) / a) if ref >= 3 else 0.0
                if sniper_only and (vel3 >= 1.8 or _sanyaku(ref, is_long) < 2):
                    continue
                sl = (tip_v - a) if is_long else (tip_v + a)
                candidates.append({
                    "ei": touch_i, "ep": float(tip_v), "isLong": is_long, "sl": float(sl),
                    "objKind": "proj_tips", "line": tip_l, "runLen": clen, "prio": 1,
                })

        if want_berm and c_e < n - 2 and math.isfinite(c_lo) and math.isfinite(c_hi):
            if not any(highs[k] >= c_lo and lows[k] <= c_hi for k in range(c_s, c_e + 1)):
                is_bull = sa_f[c_s] >= sb_f[c_s]
                is_b2b = (c_s - prev_be) <= 5
                prev_be = c_e
                atr_e = atr[c_e] if (math.isfinite(atr[c_e]) and atr[c_e] > 0) else c_hi * 0.01
                avg_thick = (area_raw / atr_e) / max(1, c_e - c_s + 1)
                zh_atr = (c_hi - c_lo) / atr_e
                touch_b = -1
                for k in range(c_e + 1, n):
                    a_k = atr[k - 1] if k > 0 and math.isfinite(atr[k - 1]) else 0.0
                    pad = tol_atr * a_k
                    if highs[k] >= c_lo - pad and lows[k] <= c_hi + pad:
                        touch_b = k
                        break
                if touch_b != -1 and touch_b >= 1:
                    ref = touch_b - 1
                    a = atr[ref]
                    if math.isfinite(a) and a > 0:
                        is_long = closes[ref] >= 0.5 * (c_lo + c_hi)
                        ep = c_hi if is_long else c_lo
                        opp = c_lo if is_long else c_hi
                        is_anom = (is_long and is_bull) or ((not is_long) and (not is_bull))
                        vel3 = ((-1 if is_long else 1) * (closes[ref] - closes[ref - 3]) / a) if ref >= 3 else 0.0
                        if sniper_only:
                            if not (avg_thick < 1.5 and zh_atr < 4.0 and vel3 < 1.8 and (is_anom or is_b2b) and _sanyaku(ref, is_long) >= 2):
                                continue
                        sl = (ep - a) if is_long else (ep + a)
                        if sniper_only:
                            sl = (ep - a) if is_long else (ep + a)
                        elif abs(opp - ep) > 0.25 * a:
                            sl = (opp - 0.1 * a) if is_long else (opp + 0.1 * a)
                        candidates.append({
                            "ei": touch_b, "ep": float(ep), "isLong": is_long, "sl": float(sl),
                            "objKind": "bermuda", "line": "bermuda", "runLen": c_e - c_s + 1, "prio": 0,
                        })

    if want_flat:
        flat_lines = ("span_b",) if sniper_only else ("tenkan", "kijun", "span_b")
        fl_evs = extract_events(
            times, highs, lows, closes, tf_sec,
            include=("flat",), lines=flat_lines,
            min_flat_len=max(2, int(min_flat_len)), tol_atr=max(0.0, float(tol_atr)),
            horizon_bars=120, max_out=25000,
        )
        for e in fl_evs:
            if not (e["approached"] and (tol_atr > 0.0 or e["exactTouched"]) and 28 <= e["approachIdx"] < n):
                continue
            ei = int(e["approachIdx"])
            ref = ei - 1
            a = atr[ref]
            if not math.isfinite(a) or a <= 0:
                continue
            is_long = bool(e["isLong"])
            if sniper_only:
                if not (e["flatOrdInCloud"] >= 2 and float(e["approachVel3Atr"]) < 1.8 and _sanyaku(ref, is_long) >= 3):
                    continue
                if h_ts and _htf_al(int(times[ei]), is_long) != 1:
                    continue
            ep = float(e["price"])
            sl = (ep - a) if is_long else (ep + a)
            candidates.append({
                "ei": ei, "ep": ep, "isLong": is_long, "sl": float(sl),
                "objKind": "flat", "line": e["line"], "runLen": int(e["runLen"]), "prio": 2,
            })

    if want_kbo_base or want_kbo or want_fsq or want_ftw or want_dbl or want_all5 or want_dp:
        def _kstate(idx: int) -> int:
            if not (math.isfinite(sa[idx]) and math.isfinite(sb[idx])):
                return 0
            if closes[idx] > max(sa[idx], sb[idx]):
                return 1
            if closes[idx] < min(sa[idx], sb[idx]):
                return -1
            return 0

        # Precompute Layer-2 displaced SpanB2 if requested (from 4 Layer-1 Ichimoku lines!)
        sb2_disp = [math.nan] * n
        if want_dbl:
            h2 = [math.nan] * n
            l2 = [math.nan] * n
            for i in range(n):
                vals = (tk[i], kj[i], sa[i], sb[i])
                if all(math.isfinite(v) for v in vals):
                    h2[i] = max(vals)
                    l2[i] = min(vals)
            first_ok = next((i for i in range(n) if math.isfinite(h2[i])), -1)
            if first_ok != -1 and n - first_ok > 80:
                dq_mx: deque[int] = deque()
                dq_mn: deque[int] = deque()
                sb2_raw = [math.nan] * n
                for i in range(first_ok, n):
                    while dq_mx and h2[dq_mx[-1]] <= h2[i]:
                        dq_mx.pop()
                    dq_mx.append(i)
                    if dq_mx[0] <= i - 52:
                        dq_mx.popleft()
                    while dq_mn and l2[dq_mn[-1]] >= l2[i]:
                        dq_mn.pop()
                    dq_mn.append(i)
                    if dq_mn[0] <= i - 52:
                        dq_mn.popleft()
                    if i >= first_ok + 51:
                        sb2_raw[i] = 0.5 * (h2[dq_mx[0]] + l2[dq_mn[0]])
                for i in range(disp, n):
                    sb2_disp[i] = sb2_raw[i - disp]

        prev_all5 = 0
        for i in range(80, n - 2):
            a = atr[i]
            if not (
                math.isfinite(a) and a > 0
                and math.isfinite(sa[i]) and math.isfinite(sb[i])
                and math.isfinite(tk[i]) and math.isfinite(kj[i])
                and math.isfinite(tk[i - 1]) and math.isfinite(kj[i - 1])
            ):
                continue
            hi_k = max(sa[i], sb[i])
            lo_k = min(sa[i], sb[i])
            ks = _kstate(i)
            if ks == 0:
                prev_all5 = 0
                continue
            ksp = _kstate(i - 1)
            k_thick = (hi_k - lo_k) / a
            fsa = 0.5 * (tk[i] + kj[i])
            fsb = 0.5 * (max(highs[i - 51 : i + 1]) + min(lows[i - 51 : i + 1]))
            pfsa = 0.5 * (tk[i - 1] + kj[i - 1])
            pfsb = 0.5 * (max(highs[i - 52 : i]) + min(lows[i - 52 : i]))
            fthick = abs(fsa - fsb) / a
            pfthick = abs(pfsa - pfsb) / a
            is_long = ks == 1
            ep = float(open_arr[i + 1])
            sl = (ep - 1.5 * a) if is_long else (ep + 1.5 * a)
            sl20 = (ep - 2.0 * a) if is_long else (ep + 2.0 * a)

            if want_kbo_base and ksp != ks and 0.5 <= k_thick < 1.2:
                candidates.append({
                    "ei": i + 1, "ep": ep, "isLong": is_long, "sl": float(sl),
                    "objKind": "kumobo_base", "line": "kumo", "runLen": 1, "prio": 0, "maxHold": 150,
                })
            if want_kbo and ksp != ks:
                fut_al = (fsa > fsb) if is_long else (fsa < fsb)
                if (not sniper_only) or (0.5 <= k_thick < 1.2 and fut_al):
                    candidates.append({
                        "ei": i + 1, "ep": ep, "isLong": is_long,
                        "sl": float(sl20 if sniper_only else sl),
                        "objKind": "kumobo_mid", "line": "kumo", "runLen": 1, "prio": 0,
                        "maxHold": 150, "beAtR": 1.0 if sniper_only else None,
                    })
            if want_fsq and pfthick >= 0.35 and fthick < 0.35:
                tk_al = (tk[i] > kj[i]) if is_long else (tk[i] < kj[i])
                ch_al = (closes[i] > highs[i - disp]) if is_long else (closes[i] < lows[i - disp])
                if (not sniper_only) or (tk_al and ch_al):
                    candidates.append({
                        "ei": i + 1, "ep": ep, "isLong": is_long, "sl": float(sl),
                        "objKind": "futsqueeze", "line": "kumo_fut", "runLen": 1, "prio": 1, "maxHold": 150,
                    })
            if want_ftw:
                tw_up = pfsa <= pfsb and fsa > fsb and ks == 1
                tw_dn = pfsa >= pfsb and fsa < fsb and ks == -1
                if tw_up or tw_dn:
                    candidates.append({
                        "ei": i + 1, "ep": ep, "isLong": is_long, "sl": float(sl),
                        "objKind": "futtwist", "line": "kumo_twist", "runLen": 1, "prio": 2, "maxHold": 150,
                    })
            if want_dbl and i >= 110 and math.isfinite(sb2_disp[i]) and math.isfinite(sb2_disp[i - 1]):
                up = closes[i - 1] <= sb2_disp[i - 1] and closes[i] > sb2_disp[i] and ks == 1
                dn = closes[i - 1] >= sb2_disp[i - 1] and closes[i] < sb2_disp[i] and ks == -1
                if up or dn:
                    sl_k = (lo_k - 0.1 * a) if up else (hi_k + 0.1 * a)
                    risk_k = abs(ep - sl_k)
                    if ((up and sl_k < ep) or (dn and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                        candidates.append({
                            "ei": i + 1, "ep": ep, "isLong": up, "sl": float(sl_k),
                            "objKind": "dbl_ichi", "line": "span_b2", "runLen": 2, "prio": 0,
                            "maxHold": 200, "immediateTrail": True,
                        })
            if want_all5 and i >= 110:
                l5 = (ks == 1 and tk[i] > kj[i] and closes[i] > tk[i] and fsa > fsb and closes[i] > highs[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and closes[i] > max(sa[i - disp], sb[i - disp]))
                s5 = (ks == -1 and tk[i] < kj[i] and closes[i] < tk[i] and fsa < fsb and closes[i] < lows[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and closes[i] < min(sa[i - disp], sb[i - disp]))
                c5 = 1 if l5 else (-1 if s5 else 0)
                if c5 != 0 and c5 != prev_all5:
                    candidates.append({
                        "ei": i + 1, "ep": ep, "isLong": c5 == 1, "sl": float(sl20),
                        "objKind": "all5_align", "line": "all5", "runLen": 5, "prio": 1,
                        "maxHold": 200, "beAtR": 1.0, "immediateTrail": True,
                    })
                prev_all5 = c5
            if want_dp and i >= 110 and ksp != ks and k_thick < 0.45 and fthick < 0.45:
                sl_k = (lo_k - 0.1 * a) if is_long else (hi_k + 0.1 * a)
                risk_k = abs(ep - sl_k)
                if ((is_long and sl_k < ep) or ((not is_long) and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                    candidates.append({
                        "ei": i + 1, "ep": ep, "isLong": is_long, "sl": float(sl_k),
                        "objKind": "double_pinch", "line": "kumo_pinch", "runLen": 1, "prio": 2,
                        "maxHold": 200, "immediateTrail": True,
                    })

    # Chronological non-overlapping execution (exact same discipline as Research -> Equity!)
    candidates.sort(key=lambda c: (c["ei"], c["prio"]))
    last_exit_ts = -10**18
    positions_all: list[dict[str, Any]] = []
    for c in candidates:
        ei = c["ei"]
        if int(times[ei]) <= last_exit_ts:
            continue
        pos = simulate_position(
            times, highs, lows, closes, ind,
            ei, c["ep"], c["isLong"], c["sl"], exit_mode,
            bermudas=bermudas, max_hold_bars=int(c.get("maxHold", 120)),
            record_trail=True, be_at_r=c.get("beAtR"),
            immediate_trail=bool(c.get("immediateTrail", False)),
        )
        if pos is None:
            continue
        pos["objKind"] = c["objKind"]
        pos["line"] = c["line"]
        pos["runLen"] = c["runLen"]
        last_exit_ts = int(pos["exitTime"])
        positions_all.append(pos)

    positions = list(reversed(positions_all[-max_positions:]))
    closed = [p for p in positions if p["outcome"] in ("win", "loss", "timeout")]
    wins = sum(1 for p in closed if p["rNet"] > 0)
    avg_g = sum(p["rGross"] for p in closed) / len(closed) if closed else 0.0
    avg_n = sum(p["rNet"] for p in closed) / len(closed) if closed else 0.0
    best_r = max((p["rNet"] for p in closed), default=0.0)
    return {
        "positions": positions,
        "stats": {
            "n": len(positions),
            "closed": len(closed),
            "winRate": round(100.0 * wins / len(closed), 1) if closed else 0.0,
            "avgRGross": round(avg_g, 3),
            "avgRNet": round(avg_n, 3),
            "bestR": round(best_r, 2),
        },
    }


def _agg(rs: list[tuple[float, float, int]]) -> dict[str, Any]:
    """rs = list of (r_gross, r_net, approach_ts)."""
    if not rs:
        return {"n": 0, "wr": 0.0, "avgG": 0.0, "avgN": 0.0, "pf": 0.0, "p90": 0.0, "modN": 0, "modAvgN": 0.0}
    n = len(rs)
    gs = [x[0] for x in rs]
    ns = [x[1] for x in rs]
    wins = sum(1 for g in gs if g > 0)
    pos_sum = sum(g for g in gs if g > 0)
    neg_sum = -sum(g for g in gs if g <= 0)
    pf = (pos_sum / neg_sum) if neg_sum > 1e-9 else 0.0
    sgs = sorted(gs)
    p90 = sgs[int(0.9 * (len(sgs) - 1))]
    split = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
    mod = [x[1] for x in rs if x[2] >= split]
    return {
        "n": n,
        "wr": round(100.0 * wins / n, 1),
        "avgG": round(sum(gs) / n, 3),
        "avgN": round(sum(ns) / n, 3),
        "pf": round(pf, 2),
        "p90": round(p90, 2),
        "modN": len(mod),
        "modAvgN": round(sum(mod) / len(mod), 3) if mod else 0.0,
    }


def run_exit_comparison(assets: tuple[tuple[str, str], ...] = (("bitstamp", "BTCUSD"), ("bitfinex", "ETHUSD"), ("bitstamp", "XRPUSD"))) -> dict[str, Any]:
    """Compare Fixed 1:2 vs Kumo Trail vs Kijun Trail vs Tenkan Trail vs Bermuda TP vs Bermuda Zone Pivot-SL."""
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    modes = ["fixed_1_2", "kumo_trail", "kijun_trail", "tenkan_trail", "bermuda_tp"]
    all_res: dict[str, dict[str, list[tuple[float, float, int]]]] = {m: {} for m in modes}
    berm_zone_res: dict[str, dict[str, list[tuple[float, float, int]]]] = {
        "near_kumo": {}, "mid_kumo": {}, "near_fixed": {},
    }

    for src, sym in assets:
        for tf in ("4h", "1d"):
            tf_dir, tf_sec = TIMEFRAMES[tf]
            rows = con.execute(
                f"SELECT epoch(ts)::BIGINT, high, low, close "
                f"FROM read_parquet('{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet') "
                f"ORDER BY ts ASC"
            ).fetchall()
            if not rows:
                continue
            times = [int(r[0]) for r in rows]
            highs = [float(r[1]) for r in rows]
            lows = [float(r[2]) for r in rows]
            closes = [float(r[3]) for r in rows]
            ind = _compute_ichimoku_and_atr(highs, lows, closes)
            bermudas = extract_bermudas(times, highs, lows, tf_sec, closes=closes, include_touched=True, tol_atr=0.0)
            events = extract_events(
                times, highs, lows, closes, tf_sec,
                include=("flat", "tip", "bermuda"),
                lines=("tenkan", "kijun", "span_b", "span_a"),
                min_flat_len=5, tol_atr=0.0, horizon_bars=150, max_out=25000,
            )
            filled = [e for e in events if e["approached"] and e["exactTouched"] and not e["isCensored"] and 1 <= e["approachIdx"] < len(times) - 2]
            for e in filled:
                ei = int(e["approachIdx"])
                ep = float(e["price"])
                is_long = bool(e["isLong"])
                atr = ind["atr"][ei - 1]
                if not math.isfinite(atr) or atr <= 0:
                    continue
                sl = (ep - 1.0 * atr) if is_long else (ep + 1.0 * atr)
                for m in modes:
                    p = simulate_position(times, highs, lows, closes, ind, ei, ep, is_long, sl, m, bermudas=bermudas, max_hold_bars=150)
                    if p:
                        all_res[m].setdefault(sym, []).append((p["rGross"], p["rNet"], int(times[ei])))

                # Bermuda Zone Pivot-SL test (TRUE fill waiting for mid_p!)
                if e["objKind"] == "bermuda" and abs(e["zoneOtherEdge"] - ep) > 0.25 * atr:
                    opp = float(e["zoneOtherEdge"])
                    piv_sl = (opp - 0.1 * atr) if is_long else (opp + 0.1 * atr)
                    p1 = simulate_position(times, highs, lows, closes, ind, ei, ep, is_long, piv_sl, "kumo_trail", max_hold_bars=150)
                    p2 = simulate_position(times, highs, lows, closes, ind, ei, ep, is_long, piv_sl, "fixed_1_2", max_hold_bars=150)
                    mid_p = 0.5 * (ep + opp)
                    fill_i = -1
                    for k in range(ei, min(len(times) - 1, ei + 100)):
                        if lows[k] <= mid_p <= highs[k]:
                            fill_i = k
                            break
                    p3 = (
                        simulate_position(times, highs, lows, closes, ind, fill_i, mid_p, is_long, piv_sl, "kumo_trail", max_hold_bars=150)
                        if fill_i != -1 else None
                    )
                    if p1:
                        berm_zone_res["near_kumo"].setdefault(sym, []).append((p1["rGross"], p1["rNet"], int(times[ei])))
                    if p2:
                        berm_zone_res["near_fixed"].setdefault(sym, []).append((p2["rGross"], p2["rNet"], int(times[ei])))
                    if p3:
                        berm_zone_res["mid_kumo"].setdefault(sym, []).append((p3["rGross"], p3["rNet"], int(times[fill_i])))

    con.close()

    report = {
        "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "scope": "4h + 1d · min_flat_len=5 · exact limit entry · SL checked before TP · 0.08% fee",
        "exitComparison": {m: {sym: _agg(vals) for sym, vals in d.items()} for m, d in all_res.items()},
        "bermudaPivotSL": {k: {sym: _agg(vals) for sym, vals in d.items()} for k, d in berm_zone_res.items()},
    }
    exits_report_path().write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_exit_comparison()
    print("=== ICHIMOKU DYNAMIC EXIT COMPARISON (4h+1d, ZERO-LEAK, 0.08% FEE) ===")
    for mode, by_sym in rep["exitComparison"].items():
        parts = [f"{sym}: WR={v['wr']:4.1f}% avgG={v['avgG']:+.3f}R avgN={v['avgN']:+.3f}R PF={v['pf']:.2f} p90={v['p90']:+.1f}R modN={v['modAvgN']:+.3f}R" for sym, v in by_sym.items()]
        print(f"  {mode:13s} | " + " | ".join(parts))
    print("\n=== BERMUDA AS ZONE (PIVOT-SL) ===")
    for mode, by_sym in rep["bermudaPivotSL"].items():
        parts = [f"{sym}: n={v['n']} WR={v['wr']:4.1f}% avgN={v['avgN']:+.3f}R PF={v['pf']:.2f} p90={v['p90']:+.1f}R modN={v['modAvgN']:+.3f}R" for sym, v in by_sym.items()]
        print(f"  {mode:13s} | " + " | ".join(parts))
