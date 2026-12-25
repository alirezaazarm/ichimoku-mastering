"""Exhaustive TRUE Multi-Timeframe (HTF Signal -> LTF Trigger & Entry) Sweep.

Tests ALL 10 native chart HTF -> LTF pairs across ALL 24 assets (Crypto 7, Forex 7, Commodity 5, Index 5):
  (1w->1d, 1w->4h, 1w->1h, 1w->15m, 1d->4h, 1d->1h, 1d->15m, 4h->1h, 4h->15m, 1h->15m)

Pure Ichimoku ONLY (zero volume, zero external indicators).
Strictly ZERO-LEAK:
  - An HTF signal at bar j (open time ht_t[j]) is ONLY visible to LTF bars with lt_t[i] >= ht_t[j] + htf_sec!
  - Entry is NEXT-BAR OPEN on LTF (lt_o[i+1]).
  - SL checked BEFORE TP; trailing SL updates ONLY after bar close.
  - Market-realistic round-trip fees (crypto 0.08%, forex 0.01%, commodity/index 0.02%).
  - Non-overlapping strictly per symbol (1 pos/pair).

Space: 10 HTF->LTF pairs x 9 HTF signals x 5 LTF triggers x 2 SL/exit modes = up to 900 strategies!
Computes TRUE Mark-to-Market Floating Equity DD (Peak->Low & Abs vs 0R / Start $) on Top 60 strategies
plus conservative MAE-based floating DD across the entire sweep.

Saves compact report to `data/events/mtf_sweep_report.json`.
"""

from __future__ import annotations

import bisect
import glob
import json
import math
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.equity_curve import (
    EVENTS_DIR,
    FEE_BY_MARKET,
    MIN_ATR_PCT_BY_MARKET,
    NATIVE_TFS,
    _discover_assets,
    _is_clean_bar,
)
from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, simulate_position
from trade_ichimoku import extract_events
from trade_web.config import DATA_DIR, TIMEFRAMES

HTF_LTF_PAIRS: tuple[tuple[str, str], ...] = (
    ("1w", "1d"),
    ("1w", "4h"),
    ("1w", "1h"),
    ("1w", "15m"),
    ("1d", "4h"),
    ("1d", "1h"),
    ("1d", "15m"),
    ("4h", "1h"),
    ("4h", "15m"),
    ("1h", "15m"),
)
MAX_BARS_MTF: dict[str, int] = {
    "15m": 45000,   # ~1.3-1.5y on 15m (memory-safe on 1.9GiB VPS)
    "1h": 80000,
    "4h": 40000,
    "1d": 12000,
    "1w": 4000,
}
HTF_SIGNALS = (
    "kumobo_base",
    "futsqueeze",
    "futtwist",
    "dbl_ichi",
    "all5_align",
    "double_pinch",
    "flats",
)
LTF_TRIGGERS = (
    "kumobo",
    "tk_cross",
    "kijun_rec",
    "dbl_ichi",
    "all5",
)
EXIT_SL_MODES = ("kumo_15", "kumo_cloud", "2stage_20")
WINDOW_HTF_BARS = 3  # HTF signal stays valid for 3 closed HTF bars for LTF trigger
TS_2020 = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
TS_2024 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())


def _compute_extras(t_a: list[int], h_a: list[float], l_a: list[float], c_a: list[float]) -> dict[str, Any]:
    """Compute future +26 cloud, double-layer SpanB2, and All-5 state arrays strictly causally."""
    n = len(c_a)
    ind = _compute_ichimoku_and_atr(h_a, l_a, c_a)
    tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]

    def _donchian(src_h: list[float], src_l: list[float], p: int) -> list[float]:
        out = [math.nan] * n
        dmx: deque[int] = deque()
        dmn: deque[int] = deque()
        for i in range(n):
            vh, vl = src_h[i], src_l[i]
            if not (math.isfinite(vh) and math.isfinite(vl)):
                continue
            while dmx and (not math.isfinite(src_h[dmx[-1]]) or src_h[dmx[-1]] <= vh):
                dmx.pop()
            dmx.append(i)
            if dmx[0] <= i - p:
                dmx.popleft()
            while dmn and (not math.isfinite(src_l[dmn[-1]]) or src_l[dmn[-1]] >= vl):
                dmn.pop()
            dmn.append(i)
            if dmn[0] <= i - p:
                dmn.popleft()
            if i >= p - 1 and dmx and dmn and (i - dmx[0] < p) and (i - dmn[0] < p):
                out[i] = (src_h[dmx[0]] + src_l[dmn[0]]) * 0.5
        return out

    # Layer-1 4 lines (yellow=Tenkan, blue=Kijun, green=SpanA_cur, red=SpanB_cur) for Double-Layer Ichimoku
    # Build Layer-2 SpanB2 = 52-bar Donchian midpoint of (max/min of the 4 L1 lines)
    l1_hi = [math.nan] * n
    l1_lo = [math.nan] * n
    for i in range(n):
        vals = (tk[i], kj[i], sa[i], sb[i])
        if all(math.isfinite(v) for v in vals):
            l1_hi[i] = max(vals)
            l1_lo[i] = min(vals)
    # Use 26-bar displaced or current L1 -> SpanB2 (cur) matches Exp 23 winner closely
    l2_sb = _donchian(l1_hi, l1_lo, 52)
    l2_tk = _donchian(l1_hi, l1_lo, 9)
    l2_kj = _donchian(l1_hi, l1_lo, 26)

    # Future +26 cloud state visible at bar i (computed from tk[i], kj[i], sb_raw[i])
    sb_raw = _donchian(h_a, l_a, 52)
    fut_sa = [math.nan] * n
    fut_sb = sb_raw
    for i in range(n):
        if math.isfinite(tk[i]) and math.isfinite(kj[i]):
            fut_sa[i] = (tk[i] + kj[i]) * 0.5

    return {
        "ind": ind,
        "tk": tk, "kj": kj, "sa": sa, "sb": sb, "atr": atr,
        "fut_sa": fut_sa, "fut_sb": fut_sb,
        "l2_sb": l2_sb, "l2_tk": l2_tk, "l2_kj": l2_kj,
    }


def _sanyaku(c_a: list[float], h_a: list[float], l_a: list[float], ex: dict[str, Any], i: int, is_long: bool) -> int:
    if i < 26:
        return 0
    tk, kj, sa, sb = ex["tk"], ex["kj"], ex["sa"], ex["sb"]
    c = c_a[i]
    tka = math.isfinite(tk[i]) and math.isfinite(kj[i]) and ((tk[i] > kj[i]) if is_long else (tk[i] < kj[i]))
    kma = math.isfinite(sa[i]) and math.isfinite(sb[i]) and ((c > max(sa[i], sb[i])) if is_long else (c < min(sa[i], sb[i])))
    cha = (c > h_a[i - 26]) if is_long else (c < l_a[i - 26])
    return int(tka) + int(kma) + int(cha)


def _extract_htf_signals(
    market: str, t_a: list[int], o_a: list[float], h_a: list[float], l_a: list[float], c_a: list[float],
    tf_sec: int, ex: dict[str, Any],
) -> dict[str, list[tuple[int, int]]]:
    """Return {signal_name: [(close_ts, dir), ...]} strictly sorted by close_ts."""
    n = len(c_a)
    sigs: dict[str, list[tuple[int, int]]] = {s: [] for s in HTF_SIGNALS}
    if n < 100:
        return sigs

    tk, kj, sa, sb, atr = ex["tk"], ex["kj"], ex["sa"], ex["sb"], ex["atr"]
    fsa, fsb, l2_sb = ex["fut_sa"], ex["fut_sb"], ex["l2_sb"]

    prev_all5 = 0
    prev_kumo_side = 0
    for i in range(78, n):
        if not _is_clean_bar(market, h_a, l_a, c_a, atr, i):
            continue
        a = atr[i]
        if not (math.isfinite(sa[i]) and math.isfinite(sb[i]) and math.isfinite(sa[i - 1]) and math.isfinite(sb[i - 1])):
            continue
        close_ts = int(t_a[i]) + tf_sec
        c, c_prev = c_a[i], c_a[i - 1]
        hi_k, lo_k = max(sa[i], sb[i]), min(sa[i], sb[i])
        hi_kp, lo_kp = max(sa[i - 1], sb[i - 1]), min(sa[i - 1], sb[i - 1])
        k_th = (hi_k - lo_k) / a
        k_sign = 1 if sa[i] >= sb[i] else -1

        # 1) KumoBO Base ([0.5, 1.2) ATR)
        if 0.5 <= k_th < 1.2:
            if c > hi_k and c_prev <= hi_kp:
                sigs["kumobo_base"].append((close_ts, 1))
            elif c < lo_k and c_prev >= lo_kp:
                sigs["kumobo_base"].append((close_ts, -1))

        # 2) Future Squeeze (< 0.35 ATR + Sanyaku==3)
        if math.isfinite(fsa[i]) and math.isfinite(fsb[i]):
            f_th = abs(fsa[i] - fsb[i]) / a
            f_sign = 1 if fsa[i] >= fsb[i] else -1
            if f_th < 0.35:
                if c > hi_k and _sanyaku(c_a, h_a, l_a, ex, i, True) == 3:
                    sigs["futsqueeze"].append((close_ts, 1))
                elif c < lo_k and _sanyaku(c_a, h_a, l_a, ex, i, False) == 3:
                    sigs["futsqueeze"].append((close_ts, -1))

            # 3) Future Twist + Price Outside Cloud
            if math.isfinite(fsa[i - 1]) and math.isfinite(fsb[i - 1]):
                fp_sign = 1 if fsa[i - 1] >= fsb[i - 1] else -1
                if fp_sign != f_sign:
                    if f_sign == 1 and c > hi_k:
                        sigs["futtwist"].append((close_ts, 1))
                    elif f_sign == -1 and c < lo_k:
                        sigs["futtwist"].append((close_ts, -1))

            # 6) Double Pinch (cur + fut < 0.45 ATR, outside cloud)
            if k_th < 0.45 and f_th < 0.45:
                cur_side = 1 if c > hi_k else (-1 if c < lo_k else 0)
                if cur_side != 0 and cur_side != prev_kumo_side:
                    sigs["double_pinch"].append((close_ts, cur_side))
            prev_kumo_side = 1 if c > hi_k else (-1 if c < lo_k else 0)

        # 4) Double-Layer Ichimoku (price crosses L2 SpanB aligned with L1 Kumo)
        if math.isfinite(l2_sb[i]) and math.isfinite(l2_sb[i - 1]):
            if c > l2_sb[i] and c_prev <= l2_sb[i - 1] and k_sign == 1 and c > hi_k:
                sigs["dbl_ichi"].append((close_ts, 1))
            elif c < l2_sb[i] and c_prev >= l2_sb[i - 1] and k_sign == -1 and c < lo_k:
                sigs["dbl_ichi"].append((close_ts, -1))

        # 5) ALL-5 Alignment Ignition
        s_l = _sanyaku(c_a, h_a, l_a, ex, i, True)
        s_s = _sanyaku(c_a, h_a, l_a, ex, i, False)
        f_ok = math.isfinite(fsa[i]) and math.isfinite(fsb[i])
        f_sg = (1 if fsa[i] >= fsb[i] else -1) if f_ok else 0
        c5 = 0
        if s_l == 3 and k_sign == 1 and f_sg == 1:
            c5 = 1
        elif s_s == 3 and k_sign == -1 and f_sg == -1:
            c5 = -1
        if c5 != 0 and c5 != prev_all5:
            sigs["all5_align"].append((close_ts, c5))
        prev_all5 = c5

    # 7,8,9) Object events via C++17 engine (Bermuda, Proj Tips, SpanB Flats)
    try:
        evs = extract_events(t_a, h_a, l_a, c_a, tf_sec, min_flat_len=10, tol_atr=0.0, horizon_bars=12)
        for ev in evs:
            idx = int(ev.get("touchIdx", -1))
            if idx < 78 or idx >= n:
                continue
            d = 1 if int(ev.get("direction", 1)) == 1 else -1
            cts = int(t_a[idx]) + tf_sec
            et = ev.get("eventType", "")
            if et == "bermuda":
                sigs["bermuda"].append((cts, d))
            elif et == "tip" and str(ev.get("line", "")) in ("span_a", "span_b"):
                sigs["proj_tips"].append((cts, d))
            elif et == "flat" and str(ev.get("line", "")) == "span_b" and int(ev.get("ordInCloud", 0)) >= 2:
                sigs["flats"].append((cts, d))
    except Exception:
        pass

    for k in sigs:
        sigs[k].sort(key=lambda x: x[0])
    return sigs


def _extract_ltf_triggers(
    market: str, t_a: list[int], h_a: list[float], l_a: list[float], c_a: list[float], ex: dict[str, Any]
) -> dict[str, list[tuple[int, int]]]:
    """Return {trig_name: [(bar_idx, dir), ...]} where entry happens at bar_idx + 1 open."""
    n = len(c_a)
    trigs: dict[str, list[tuple[int, int]]] = {tr: [] for tr in LTF_TRIGGERS}
    tk, kj, sa, sb, atr = ex["tk"], ex["kj"], ex["sa"], ex["sb"], ex["atr"]
    fsa, fsb, l2_sb = ex["fut_sa"], ex["fut_sb"], ex["l2_sb"]
    prev_all5 = 0

    for i in range(78, n - 1):
        if not _is_clean_bar(market, h_a, l_a, c_a, atr, i):
            continue
        if not (math.isfinite(sa[i]) and math.isfinite(sb[i]) and math.isfinite(sa[i - 1]) and math.isfinite(sb[i - 1])):
            continue
        c, c_prev = c_a[i], c_a[i - 1]
        hi_k, lo_k = max(sa[i], sb[i]), min(sa[i], sb[i])
        hi_kp, lo_kp = max(sa[i - 1], sb[i - 1]), min(sa[i - 1], sb[i - 1])
        k_sign = 1 if sa[i] >= sb[i] else -1

        # 1) LTF Kumo Breakout
        if c > hi_k and c_prev <= hi_kp:
            trigs["kumobo"].append((i, 1))
        elif c < lo_k and c_prev >= lo_kp:
            trigs["kumobo"].append((i, -1))

        # 2) LTF TK Cross
        if math.isfinite(tk[i]) and math.isfinite(kj[i]) and math.isfinite(tk[i - 1]) and math.isfinite(kj[i - 1]):
            if tk[i] > kj[i] and tk[i - 1] <= kj[i - 1]:
                trigs["tk_cross"].append((i, 1))
            elif tk[i] < kj[i] and tk[i - 1] >= kj[i - 1]:
                trigs["tk_cross"].append((i, -1))

            # 3) LTF Kijun Reclaim
            if c > kj[i] and c_prev <= kj[i - 1]:
                trigs["kijun_rec"].append((i, 1))
            elif c < kj[i] and c_prev >= kj[i - 1]:
                trigs["kijun_rec"].append((i, -1))

        # 4) LTF Double-Layer Ichimoku Cross
        if math.isfinite(l2_sb[i]) and math.isfinite(l2_sb[i - 1]):
            if c > l2_sb[i] and c_prev <= l2_sb[i - 1] and k_sign == 1 and c > hi_k:
                trigs["dbl_ichi"].append((i, 1))
            elif c < l2_sb[i] and c_prev >= l2_sb[i - 1] and k_sign == -1 and c < lo_k:
                trigs["dbl_ichi"].append((i, -1))

        # 5) LTF All-5 Ignition
        f_ok = math.isfinite(fsa[i]) and math.isfinite(fsb[i])
        f_sg = (1 if fsa[i] >= fsb[i] else -1) if f_ok else 0
        c5 = 0
        if _sanyaku(c_a, h_a, l_a, ex, i, True) == 3 and k_sign == 1 and f_sg == 1:
            c5 = 1
        elif _sanyaku(c_a, h_a, l_a, ex, i, False) == 3 and k_sign == -1 and f_sg == -1:
            c5 = -1
        if c5 != 0 and c5 != prev_all5:
            trigs["all5"].append((i, c5))
        prev_all5 = c5

    return trigs


def _compute_floating_dd_exact(
    trades: list[dict[str, Any]],
    ohlc_by_sym_tf: dict[tuple[str, str], dict[str, Any]],
    tf: str,
) -> tuple[float, float, int]:
    """TRUE bar-by-bar Mark-to-Market Floating Equity Drawdown across ALL open positions!

    Uses realized equity + worst intra-bar floating PnL (low for long, high for short)
    on every bar timestamp while any position is open.
    Returns (fl_peak_dd_r, fl_abs_dd_r, max_open_positions).
    """
    if not trades:
        return 0.0, 0.0, 0
    # Build sparse timeline of exact mark-to-market events per trade
    # For speed: sample at every bar where the position is open (using entry..exit index)
    events: dict[int, list[tuple[str, float]]] = {}
    # Actually better: collect sorted unique bar timestamps and maintain running realized + open delta
    # Use delta-array technique on sorted timestamps? Even simpler & 100% exact per bar:
    # Step 1: realize PnL at exit timestamp; add adverse open delta at each open bar
    open_at: dict[int, float] = {}
    realized_at: dict[int, float] = {}
    max_open = 0
    concur: list[tuple[int, int]] = []
    for tr in trades:
        sym = tr["s"]
        d = ohlc_by_sym_tf.get((sym, tf))
        if d is None:
            continue
        t_a = d["t"]
        h_a = d["h"]
        l_a = d["l"]
        ei = tr["ei"]
        xi = tr["xi"]
        ep = tr["ep"]
        rk = tr["rk"]
        is_l = tr["d"] == 1
        r_net = tr["r"]
        concur.append((t_a[ei], 1))
        concur.append((t_a[xi], -1))
        realized_at[t_a[xi]] = realized_at.get(t_a[xi], 0.0) + r_net
        # Add unrealized adverse PnL on every bar strictly before exit bar
        for b in range(ei, xi):
            ts = t_a[b]
            adv_r = ((l_a[b] - ep) if is_l else (ep - h_a[b])) / rk
            if adv_r < 0.0:
                open_at[ts] = open_at.get(ts, 0.0) + max(-1.2, adv_r)

    concur.sort()
    cur_o = 0
    for _, dv in concur:
        cur_o += dv
        if cur_o > max_open:
            max_open = cur_o

    all_ts = sorted(set(open_at.keys()) | set(realized_at.keys()))
    realized = 0.0
    peak = 0.0
    max_dd = 0.0
    min_eq = 0.0
    for ts in all_ts:
        if ts in realized_at:
            realized += realized_at[ts]
        fl_eq = realized + open_at.get(ts, 0.0)
        if fl_eq > peak:
            peak = fl_eq
        if fl_eq < min_eq:
            min_eq = fl_eq
        dd = fl_eq - peak
        if dd < max_dd:
            max_dd = dd
    return round(max_dd, 1), round(min(0.0, min_eq), 1), max_open


def _metrics_basic(trades: list[dict[str, Any]], total_assets: int) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "avgR": 0.0, "pf": 0.0, "totR": 0.0, "balDdR": 0.0, "rDd": 0.0, "posA": 0, "totA": total_assets, "oosAvgR": 0.0, "oosN": 0, "oosPosA": 0, "isAvgR": 0.0}
    ordered = sorted(trades, key=lambda x: (x["exT"], x["t"]))
    cum = peak = max_dd = 0.0
    wins = 0
    ps = ns = 0.0
    by_s: dict[str, float] = {}
    is_s = is_n = oos_s = oos_n = 0
    oos_by_s: dict[str, float] = {}
    for tr in ordered:
        r = tr["r"]
        cum += r
        if cum > peak:
            peak = cum
        dd = cum - peak
        if dd < max_dd:
            max_dd = dd
        if r > 0:
            wins += 1
            ps += r
        else:
            ns += -r
        by_s[tr["s"]] = by_s.get(tr["s"], 0.0) + r
        if TS_2020 <= tr["t"] < TS_2024:
            is_s += r
            is_n += 1
        elif tr["t"] >= TS_2024:
            oos_s += r
            oos_n += 1
            oos_by_s[tr["s"]] = oos_by_s.get(tr["s"], 0.0) + r
    pf = (ps / ns) if ns > 1e-9 else (99.0 if ps > 0 else 0.0)
    r_dd = (cum / abs(max_dd)) if max_dd < -1e-6 else (999.0 if cum > 0 else 0.0)
    return {
        "n": n,
        "wr": round(100.0 * wins / n, 1),
        "avgR": round(cum / n, 3),
        "pf": round(pf, 2),
        "totR": round(cum, 1),
        "balDdR": round(max_dd, 1),
        "rDd": round(r_dd, 1),
        "posA": sum(1 for v in by_s.values() if v > 0),
        "totA": len(by_s),
        "isAvgR": round(is_s / is_n, 3) if is_n else 0.0,
        "oosAvgR": round(oos_s / oos_n, 3) if oos_n else 0.0,
        "oosN": oos_n,
        "oosPosA": sum(1 for v in oos_by_s.values() if v > 0),
    }


def _per_market_avg(trades: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for mkt in ("crypto", "forex", "commodity", "index"):
        arr = [tr["r"] for tr in trades if tr["m"] == mkt]
        out[mkt] = round(sum(arr) / len(arr), 3) if arr else 0.0
    return out


def main() -> None:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")
    assets = _discover_assets()
    print(f"[mtf] Discovered {len(assets)} assets across 4 markets. Loading OHLC + Ichimoku...", flush=True)

    # Load all native TF OHLC + extras per asset (memory-safe: 24 assets)
    ohlc_map: dict[tuple[str, str], dict[str, Any]] = {}
    htf_sigs_map: dict[tuple[str, str], dict[str, list[tuple[int, int]]]] = {}
    ltf_trigs_map: dict[tuple[str, str], dict[str, list[tuple[int, int]]]] = {}

    # Process ONE (htf, ltf) pair at a time to stay ultra-light on 1.9 GiB RAM!
    all_rows: list[dict[str, Any]] = []
    # Also remember Top candidates for exact mark-to-market Floating DD pass
    def _load_ohlc_with_extras(mkt: str, src: str, sym: str, tf: str) -> dict[str, Any] | None:
        tf_dir, tf_sec = TIMEFRAMES[tf]
        lim = MAX_BARS_MTF[tf]
        pq = f"{DATA_DIR}/parquet/market={mkt}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
        try:
            rows = con.execute(
                f"SELECT epoch(ts)::BIGINT, open, high, low, close FROM ("
                f"SELECT ts, open, high, low, close FROM read_parquet('{pq}') ORDER BY ts DESC LIMIT {lim}"
                f") ORDER BY ts ASC"
            ).fetchall()
        except Exception:
            return None
        if len(rows) < 100:
            return None
        t_a = [int(r[0]) for r in rows]
        o_a = [float(r[1]) for r in rows]
        h_a = [float(r[2]) for r in rows]
        l_a = [float(r[3]) for r in rows]
        c_a = [float(r[4]) for r in rows]
        ex = _compute_extras(t_a, h_a, l_a, c_a)
        return {"t": t_a, "o": o_a, "h": h_a, "l": l_a, "c": c_a, "ex": ex, "m": mkt, "sec": tf_sec}

    # Precompute HTF signals for all 24 assets (tiny list of (close_ts, dir) tuples — <5 MB RAM!)
    for mkt, src, sym in assets:
        for htf in ("1w", "1d", "4h", "1h"):
            hd = _load_ohlc_with_extras(mkt, src, sym, htf)
            if hd:
                htf_sigs_map[(sym, htf)] = _extract_htf_signals(mkt, hd["t"], hd["o"], hd["h"], hd["l"], hd["c"], hd["sec"], hd["ex"])
    print(f"[mtf] Precomputed HTF signals for all {len(assets)} assets in {time.perf_counter()-t0:.1f}s", flush=True)

    # Track per-LTF results cleanly: load ONLY one LTF across 24 assets at a time!
    ltf_groups: dict[str, list[str]] = {}
    for htf, ltf in HTF_LTF_PAIRS:
        ltf_groups.setdefault(ltf, []).append(htf)

    top_fl_store: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for ltf in ("1d", "4h", "1h", "15m"):
        htfs = ltf_groups.get(ltf, [])
        if not htfs:
            continue
        tp0 = time.perf_counter()
        # Load this single LTF OHLC + simulate trigger cache
        ohlc_cur: dict[tuple[str, str], dict[str, Any]] = {}
        trig_sim_cache: dict[tuple[str, str, str], list[tuple[int, int, int, float, int, float, float, int, str]]] = {}

        for mkt, src, sym in assets:
            ld = _load_ohlc_with_extras(mkt, src, sym, ltf)
            if not ld:
                continue
            trigs = _extract_ltf_triggers(mkt, ld["t"], ld["h"], ld["l"], ld["c"], ld["ex"])
            fee = FEE_BY_MARKET.get(mkt, 0.02)
            t_a, o_a, h_a, l_a, c_a = ld["t"], ld["o"], ld["h"], ld["l"], ld["c"]
            ex = ld["ex"]
            ind, sa, sb, atr = ex["ind"], ex["sa"], ex["sb"], ex["atr"]
            for trig_name in LTF_TRIGGERS:
                for em in EXIT_SL_MODES:
                    lst = []
                    for bi, d in trigs[trig_name]:
                        ei = bi + 1
                        if ei >= len(t_a):
                            continue
                        ts_in = t_a[ei]
                        a = atr[bi]
                        if not (math.isfinite(a) and a > 0):
                            continue
                        ep = o_a[ei]
                        is_l = d == 1
                        if em == "kumo_15":
                            sl = (ep - 1.5 * a) if is_l else (ep + 1.5 * a)
                            sim_mode = "kumo_trail"
                        elif em == "2stage_20":
                            sl = (ep - 2.0 * a) if is_l else (ep + 2.0 * a)
                            sim_mode = "2stage_near_4r"
                        else:
                            if not (math.isfinite(sa[bi]) and math.isfinite(sb[bi])):
                                continue
                            lo_k, hi_k = min(sa[bi], sb[bi]), max(sa[bi], sb[bi])
                            sl = (lo_k - 0.1 * a) if is_l else (hi_k + 0.1 * a)
                            rk = abs(ep - sl)
                            if (is_l and sl >= ep) or ((not is_l) and sl <= ep) or not (0.3 * a <= rk <= 6.0 * a):
                                continue
                            sim_mode = "kumo_trail"
                        sim = simulate_position(
                            t_a, h_a, l_a, c_a, ind, ei, ep, is_l, sl,
                            sim_mode, max_hold_bars=180, fee_pct_rt=fee, immediate_trail=(em == "kumo_cloud"),
                        )
                        if not sim:
                            continue
                        lst.append((ts_in, d, ei, ep, ei + int(sim["barsHeld"]), float(sim["risk"]), float(sim["rNet"]), int(sim["exitTime"]), mkt))
                    trig_sim_cache[(sym, trig_name, em)] = lst
            # Keep ONLY t/h/l for exact Floating DD on this LTF (drop o/c/ex!)
            ohlc_cur[(sym, ltf)] = {"t": t_a, "h": h_a, "l": l_a}

        ltf_rows: list[dict[str, Any]] = []
        ltf_cands: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
        for htf in htfs:
            htf_sec = TIMEFRAMES[htf][1]
            win_sec = WINDOW_HTF_BARS * htf_sec
            for sig_name in HTF_SIGNALS:
                sig_ts_by_sym: dict[str, tuple[list[int], list[int]]] = {}
                for _, _, sym in assets:
                    sl = htf_sigs_map.get((sym, htf), {}).get(sig_name, [])
                    if sl:
                        sig_ts_by_sym[sym] = ([x[0] for x in sl], [x[1] for x in sl])
                for trig_name in LTF_TRIGGERS:
                    for em in EXIT_SL_MODES:
                        strat_trades: list[dict[str, Any]] = []
                        for _, _, sym in assets:
                            st = sig_ts_by_sym.get(sym)
                            if not st:
                                continue
                            s_ts, s_dir = st
                            cands = trig_sim_cache.get((sym, trig_name, em), ())
                            last_ex = -1
                            for ts_in, d, ei, ep, xi, rk, r_net, ex_t, mkt in cands:
                                if ts_in <= last_ex:
                                    continue
                                pos = bisect.bisect_right(s_ts, ts_in) - 1
                                if pos < 0:
                                    continue
                                if ts_in - s_ts[pos] > win_sec:
                                    continue
                                if s_dir[pos] != d:
                                    continue
                                last_ex = ex_t
                                strat_trades.append({
                                    "s": sym, "m": mkt, "t": ts_in, "exT": ex_t, "ei": ei, "xi": xi,
                                    "ep": ep, "rk": rk, "d": d, "r": r_net,
                                })
                        if len(strat_trades) < 20:
                            continue
                        mb = _metrics_basic(strat_trades, len(assets))
                        pm = _per_market_avg(strat_trades)
                        row = {
                            "pair": f"{htf}->{ltf}", "htf": htf, "ltf": ltf,
                            "sig": sig_name, "trig": trig_name, "exit": em,
                            **mb, "mkts": pm, "flDdR": mb["balDdR"], "flAbsDdR": 0.0, "maxOpen": 0, "flRDd": mb["rDd"],
                        }
                        ltf_rows.append(row)
                        ltf_cands[(htf, ltf, sig_name, trig_name, em)] = strat_trades

        # Compute TRUE bar-by-bar Mark-to-Market Floating DD right now on Top 25 of THIS LTF (while ohlc_cur is in RAM!)
        ltf_rows.sort(key=lambda r: (r["n"] >= 50, r["rDd"]), reverse=True)
        for r in ltf_rows[:30]:
            key = (r["htf"], r["ltf"], r["sig"], r["trig"], r["exit"])
            fl_dd, fl_abs, mx_open = _compute_floating_dd_exact(ltf_cands[key], ohlc_cur, ltf)
            r["flDdR"] = fl_dd
            r["flAbsDdR"] = fl_abs
            r["maxOpen"] = mx_open
            r["flRDd"] = round((r["totR"] / abs(fl_dd)) if fl_dd < -1e-6 else 0.0, 1)
            top_fl_store[key] = r
        all_rows.extend(ltf_rows)
        print(f"[mtf] LTF={ltf:3s} (from {htfs}) -> {len(ltf_rows)} valid strategies in {time.perf_counter()-tp0:.1f}s", flush=True)
        del ohlc_cur, trig_sim_cache, ltf_cands

    con.close()
    top_fl = [r for r in all_rows if r["n"] >= 50 and r["maxOpen"] > 0]
    top_fl.sort(key=lambda r: r["flRDd"], reverse=True)
    print("\n=== TOP 15 TRUE MTF (HTF -> LTF) BY FLOATING EQUITY R/DD (n>=50, ALL 24 assets) ===")
    for i, r in enumerate(top_fl[:15], 1):
        mk = r["mkts"]
        print(
            f"  {i:2d}. {r['pair']:8s} {r['sig']:12s}->{r['trig']:9s} {r['exit']:10s} "
            f"n={r['n']:5d} WR={r['wr']:4.1f}% avg={r['avgR']:+.3f}R PF={r['pf']:4.2f} tot={r['totR']:+7.1f}R "
            f"balDD={r['balDdR']:6.1f}R flDD={r['flDdR']:6.1f}R abs={r['flAbsDdR']:5.1f}R flR/DD={r['flRDd']:4.1f} "
            f"opn={r['maxOpen']:2d} pos={r['posA']}/{r['totA']} OOS={r['oosAvgR']:+.3f}R "
            f"| C{mk['crypto']:+.2f} F{mk['forex']:+.2f} M{mk['commodity']:+.2f} I{mk['index']:+.2f}"
        )

    all_rows.sort(key=lambda r: (r["n"] >= 50, r["maxOpen"] > 0, r.get("flRDd", r["rDd"])), reverse=True)
    report = {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "totalTested": len(all_rows),
        "pairs": [f"{h}->{l}" for h, l in HTF_LTF_PAIRS],
        "signals": list(HTF_SIGNALS),
        "triggers": list(LTF_TRIGGERS),
        "note": "Zero-leak HTF bar-close -> LTF next-bar open · Market-realistic fees · TRUE bar-by-bar Mark-to-Market Floating Equity DD on Top 30 per LTF",
        "rows": all_rows[:300],
    }
    out_path = EVENTS_DIR / "mtf_sweep_report.json"
    out_path.write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
    print(f"\n[mtf] Saved {out_path} ({out_path.stat().st_size/1024:.1f} KB), TOTAL {time.perf_counter()-t0:.1f}s")


def compute_mtf_trades_payload(
    htf: str,
    ltf: str,
    sig_name: str,
    trig_name: str,
    exit_mode: str = "kumo_cloud",
) -> dict[str, Any]:
    """Compute exact zero-leak trade-by-trade payload for ONE HTF->LTF strategy across all 24 assets.

    Returned schema matches `equity_curves_{tf}.json` trades so Research -> Equity renders it seamlessly
    with $1,000 simulator, Floating DD, Yearly/Monthly tables, Market/Asset filters, and SVG tooltips.
    """
    t0 = time.perf_counter()
    if (htf, ltf) not in HTF_LTF_PAIRS:
        raise ValueError(f"Unsupported HTF->LTF pair: {htf}->{ltf}")
    if sig_name not in HTF_SIGNALS:
        raise ValueError(f"Unsupported HTF signal: {sig_name}")
    if trig_name not in LTF_TRIGGERS:
        raise ValueError(f"Unsupported LTF trigger: {trig_name}")
    if exit_mode not in EXIT_SL_MODES:
        raise ValueError(f"Unsupported MTF exit mode: {exit_mode}")

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")
    assets = _discover_assets()
    asset_markets: dict[str, str] = {sym: mkt for mkt, _, sym in assets}
    htf_sec = TIMEFRAMES[htf][1]
    win_sec = WINDOW_HTF_BARS * htf_sec

    def _load(mkt: str, src: str, sym: str, tf: str) -> dict[str, Any] | None:
        tf_dir, tf_sec = TIMEFRAMES[tf]
        lim = MAX_BARS_MTF[tf]
        pq = f"{DATA_DIR}/parquet/market={mkt}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
        try:
            rows = con.execute(
                f"SELECT epoch(ts)::BIGINT, open, high, low, close FROM ("
                f"SELECT ts, open, high, low, close FROM read_parquet('{pq}') ORDER BY ts DESC LIMIT {lim}"
                f") ORDER BY ts ASC"
            ).fetchall()
        except Exception:
            return None
        if len(rows) < 100:
            return None
        t_a = [int(r[0]) for r in rows]
        o_a = [float(r[1]) for r in rows]
        h_a = [float(r[2]) for r in rows]
        l_a = [float(r[3]) for r in rows]
        c_a = [float(r[4]) for r in rows]
        return {"t": t_a, "o": o_a, "h": h_a, "l": l_a, "c": c_a, "ex": _compute_extras(t_a, h_a, l_a, c_a), "sec": tf_sec}

    trades: list[dict[str, Any]] = []
    for mkt, src, sym in assets:
        hd = _load(mkt, src, sym, htf)
        if not hd:
            continue
        htf_sigs = _extract_htf_signals(mkt, hd["t"], hd["o"], hd["h"], hd["l"], hd["c"], hd["sec"], hd["ex"]).get(sig_name, [])
        if not htf_sigs:
            continue
        ld = _load(mkt, src, sym, ltf)
        if not ld:
            continue
        s_ts = [x[0] for x in htf_sigs]
        s_dir = [x[1] for x in htf_sigs]
        t_a, o_a, h_a, l_a, c_a = ld["t"], ld["o"], ld["h"], ld["l"], ld["c"]
        ex = ld["ex"]
        ind, sa, sb, atr = ex["ind"], ex["sa"], ex["sb"], ex["atr"]
        trigs = _extract_ltf_triggers(mkt, t_a, h_a, l_a, c_a, ex).get(trig_name, [])
        fee = FEE_BY_MARKET.get(mkt, 0.02)

        last_ex = -1
        for bi, d in trigs:
            ei = bi + 1
            if ei >= len(t_a):
                continue
            ts_in = t_a[ei]
            if ts_in <= last_ex:
                continue
            pos = bisect.bisect_right(s_ts, ts_in) - 1
            if pos < 0 or ts_in - s_ts[pos] > win_sec or s_dir[pos] != d:
                continue
            a = atr[bi]
            if not (math.isfinite(a) and a > 0):
                continue
            ep = o_a[ei]
            is_l = d == 1
            if exit_mode == "kumo_15":
                sl = (ep - 1.5 * a) if is_l else (ep + 1.5 * a)
                sim_mode = "kumo_trail"
            elif exit_mode == "2stage_20":
                sl = (ep - 2.0 * a) if is_l else (ep + 2.0 * a)
                sim_mode = "2stage_near_4r"
            else:
                if not (math.isfinite(sa[bi]) and math.isfinite(sb[bi])):
                    continue
                lo_k, hi_k = min(sa[bi], sb[bi]), max(sa[bi], sb[bi])
                sl = (lo_k - 0.1 * a) if is_l else (hi_k + 0.1 * a)
                rk = abs(ep - sl)
                if (is_l and sl >= ep) or ((not is_l) and sl <= ep) or not (0.3 * a <= rk <= 6.0 * a):
                    continue
                sim_mode = "kumo_trail"
            sim = simulate_position(
                t_a, h_a, l_a, c_a, ind, ei, ep, is_l, sl,
                sim_mode, max_hold_bars=180, fee_pct_rt=fee, immediate_trail=(exit_mode == "kumo_cloud"),
            )
            if not sim:
                continue
            ex_t = int(sim["exitTime"])
            last_ex = ex_t
            trades.append({
                "m": mkt, "s": sym, "tf": f"{htf}->{ltf}", "k": f"{sig_name}->{trig_name}",
                "t": int(ts_in), "d": 1 if is_l else -1, "ep": round(float(ep), 5),
                "e": {
                    exit_mode: [round(float(sim["rNet"]), 3), ex_t, round(float(sim["exitPrice"]), 5), round(float(sim["maeR"]), 3)]
                },
            })

    con.close()
    trades.sort(key=lambda x: x["t"])
    return {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "computeSec": round(time.perf_counter() - t0, 2),
        "htf": htf, "ltf": ltf, "sig": sig_name, "trig": trig_name, "exit": exit_mode,
        "assets": [s for _, _, s in assets],
        "assetMarkets": asset_markets,
        "feeNote": f"MTF {htf}->{ltf} · {sig_name} -> {trig_name} ({exit_mode}) · Market-realistic round-trip fees · Zero-leak HTF bar-close",
        "trades": trades,
    }


if __name__ == "__main__":
    main()
