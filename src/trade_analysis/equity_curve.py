"""Generate compact, zero-leak trade-by-trade Equity Curve dataset across ALL markets.

Auto-discovers ALL 24 assets in `data/parquet/market=*/source=*/symbol=*`:
  - crypto    (7): BTCUSD, ETHUSD, XRPUSD, DOGEUSDT, TRXUSD, DASHUSD, ZECUSD (0.08% fee)
  - forex     (7): AUDUSD, EURUSD, GBPUSD, NZDUSD, USDCAD, USDCHF, USDJPY  (0.01% fee)
  - commodity (5): NATGAS, UKOIL, USOIL, XAGUSD, XAUUSD                    (0.02% fee)
  - index     (5): DE40, NDX100, SPX500, UK100, US30                       (0.02% fee)

Setups (strictly causal, zero-leak, non-overlapping per symbol/TF):
  - `kumobo_base`: KumoBO MID [0.5, 1.2) ATR, next-bar open, SL=1.5 ATR (universal 24-asset king!)
  - `kumobo_mid` : KumoBO MID [0.5, 1.2) + FutKumo+ + SL=2.0 ATR + BE@+1R (low-DD!)
  - `futsqueeze` : Future +26 Kumo Squeeze < 0.35 ATR + Sanyaku==3, SL=1.5 ATR
  - `futtwist`   : Future +26 Kumo Twist + Price Outside Cloud, SL=1.5 ATR
  - `proj_tips`  : Projected Cloud Tips (Sanyaku>=2 + clen<=15 + vel3<1.8), SL=1.0 ATR
  - `bermuda`    : Bermuda Sniper (Clean + Anom/B2B + Sanyaku>=2), SL=1.0 ATR
  - `flats`      : SpanB Flats (Ord>=2 + Sanyaku==3 + HTF Kumo+ + vel3<1.8), SL=1.0 ATR
  - `combined`   : Non-overlapping `kumobo_base` + `proj_tips` + `bermuda`

Stores compact trades in `data/events/equity_curves.json` for instant filtering in Research -> Equity.
"""

from __future__ import annotations

import bisect
from collections import deque
import glob
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.bermuda_study import _compute_kumo_closed
from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, simulate_position
from trade_ichimoku import extract_events
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
NATIVE_TFS: tuple[str, ...] = ("15m", "1h", "4h", "1d", "1w")
MAX_BARS_BY_TF: dict[str, int] = {
    "15m": 90000,   # ~2.5-3 yrs of 15m across all 24 assets (fast + compact)
    "1h": 140000,   # full history
    "4h": 60000,    # full history
    "1d": 20000,    # full history
    "1w": 5000,     # full history
}
FEE_BY_MARKET: dict[str, float] = {
    "crypto": 0.08,
    "forex": 0.01,
    "commodity": 0.02,
    "index": 0.02,
}
MIN_ATR_PCT_BY_MARKET: dict[str, float] = {
    "crypto": 0.0025,
    "forex": 0.0002,
    "commodity": 0.0005,
    "index": 0.0005,
}


def equity_report_path(tf: str = "4h") -> Path:
    if tf in NATIVE_TFS:
        return EVENTS_DIR / f"equity_curves_{tf}.json"
    return EVENTS_DIR / "equity_curves.json"


def _discover_assets() -> list[tuple[str, str, str]]:
    """Return sorted list of (market, source, symbol) across all parquet markets."""
    pattern = str(DATA_DIR / "parquet" / "market=*" / "source=*" / "symbol=*")
    out: list[tuple[str, str, str]] = []
    for d in sorted(glob.glob(pattern)):
        parts = Path(d).parts
        mkt = next((p.split("=", 1)[1] for p in parts if p.startswith("market=")), "")
        src = next((p.split("=", 1)[1] for p in parts if p.startswith("source=")), "")
        sym = next((p.split("=", 1)[1] for p in parts if p.startswith("symbol=")), "")
        if mkt and src and sym:
            out.append((mkt, src, sym))
    return out


def _is_clean_bar(market: str, h_a: list[float], l_a: list[float], c_a: list[float], atr: list[float], idx: int) -> bool:
    if idx < 70:
        return False
    a = atr[idx]
    if not (math.isfinite(a) and a > 0 and c_a[idx] > 0):
        return False
    if a / c_a[idx] < MIN_ATR_PCT_BY_MARKET.get(market, 0.0005):
        return False
    if sum(1 for j in range(idx - 19, idx + 1) if h_a[j] <= l_a[j]) >= 2:
        return False
    return True


def _extract_symbol_tf_trades(
    con: duckdb.DuckDBPyConnection,
    market: str,
    src: str,
    sym: str,
    tf: str,
    htf_kumo: tuple[list[int], list[int]] | None,
) -> list[dict[str, Any]]:
    tf_dir, tf_sec = TIMEFRAMES[tf]
    lim = MAX_BARS_BY_TF.get(tf, 60000)
    pq = f"{DATA_DIR}/parquet/market={market}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
    try:
        rows = con.execute(
            f"SELECT epoch(ts)::BIGINT, open, high, low, close FROM ("
            f"SELECT ts, open, high, low, close FROM read_parquet('{pq}') ORDER BY ts DESC LIMIT {lim}"
            f") ORDER BY ts ASC"
        ).fetchall()
    except Exception:
        return []
    if len(rows) < 90:
        return []

    t_a = [int(r[0]) for r in rows]
    o_a = [float(r[1]) for r in rows]
    h_a = [float(r[2]) for r in rows]
    l_a = [float(r[3]) for r in rows]
    c_a = [float(r[4]) for r in rows]
    del rows
    n = len(t_a)
    disp = 26
    m = n + disp
    fee = FEE_BY_MARKET.get(market, 0.08)
    ind = _compute_ichimoku_and_atr(h_a, l_a, c_a)
    tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]

    sa_f = [math.nan] * m
    sb_f = [math.nan] * m
    for i in range(n):
        if math.isfinite(tk[i]) and math.isfinite(kj[i]):
            sa_f[i + disp] = 0.5 * (tk[i] + kj[i])
        if i >= 51:
            sb_f[i + disp] = 0.5 * (max(h_a[i - 51 : i + 1]) + min(l_a[i - 51 : i + 1]))

    clouds = []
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

    trades: list[dict[str, Any]] = []
    prev_be = -10**9

    def _run_three_exits(
        ei: int, ep: float, is_long: bool, sl: float, max_hold: int = 120, be_at_r: float | None = None, immediate_trail: bool = False
    ) -> dict[str, list[float]] | None:
        pk = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "kumo_trail", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        pj = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "kijun_trail", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        pf = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "fixed_1_2", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        if not (pk and pj and pf):
            return None
        return {
            "kumo_trail": [round(pk["rNet"], 3), int(pk["exitTime"]), round(pk["exitPrice"], 5), round(pk["maeR"], 3)],
            "kijun_trail": [round(pj["rNet"], 3), int(pj["exitTime"]), round(pj["exitPrice"], 5), round(pj["maeR"], 3)],
            "fixed_1_2": [round(pf["rNet"], 3), int(pf["exitTime"]), round(pf["exitPrice"], 5), round(pf["maeR"], 3)],
        }

    def _sanyaku(ref: int, is_long: bool) -> int:
        c_ref = c_a[ref]
        tk_al = math.isfinite(tk[ref]) and math.isfinite(kj[ref]) and ((tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref]))
        km_al = math.isfinite(sa[ref]) and math.isfinite(sb[ref]) and ((c_ref > max(sa[ref], sb[ref])) if is_long else (c_ref < min(sa[ref], sb[ref])))
        ch_al = (c_ref > h_a[ref - 26]) if is_long else (c_ref < l_a[ref - 26])
        return int(tk_al) + int(km_al) + int(ch_al)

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

    def _push(kind: str, ts_in: int, is_long: bool, ep: float, ex: dict[str, list[float]]) -> None:
        trades.append({
            "m": market, "s": sym, "tf": tf, "k": kind,
            "t": int(ts_in), "d": 1 if is_long else 0,
            "ep": round(float(ep), 5), "e": ex,
        })

    # 1) Projected Cloud Tips (Sniper: Sanyaku>=2 + clen<=15 + vel3<1.8) & 2) Bermuda Sniper
    for c_s, c_e in clouds:
        if c_e - c_s < 2:
            continue
        clen = c_e - c_s + 1
        confirm_i = c_e - disp
        order_i = confirm_i + 2
        if confirm_i < 28 or order_i >= n - 5:
            continue
        mx_v = -1e18; mx_i = -1; mn_v = 1e18; mn_i = -1
        c_lo = 1e18; c_hi = -1e18; area_raw = 0.0
        for k in range(c_s, c_e + 1):
            a_v, b_v = sa_f[k], sb_f[k]
            if math.isfinite(a_v):
                if a_v > mx_v: mx_v = a_v; mx_i = k
                if a_v < mn_v: mn_v = a_v; mn_i = k
                if a_v < c_lo: c_lo = a_v
                if a_v > c_hi: c_hi = a_v
            if math.isfinite(b_v):
                if b_v > mx_v: mx_v = b_v; mx_i = k
                if b_v < mn_v: mn_v = b_v; mn_i = k
                if b_v < c_lo: c_lo = b_v
                if b_v > c_hi: c_hi = b_v
            if math.isfinite(a_v) and math.isfinite(b_v):
                area_raw += abs(a_v - b_v)

        seen_tip_prices: set[float] = set()
        for tip_i, tip_v in ((mx_i, mx_v), (mn_i, mn_v)):
            if clen > 15 or not (c_s < tip_i < c_e):
                continue
            rk = round(tip_v, 6)
            if rk in seen_tip_prices:
                continue
            seen_tip_prices.add(rk)
            if tip_i < order_i and any(l_a[k] <= tip_v <= h_a[k] for k in range(tip_i + 1, order_i)):
                continue
            touch_i = -1
            for k in range(max(tip_i + 1, order_i), min(n, c_e + 1)):
                if l_a[k] <= tip_v <= h_a[k]:
                    touch_i = k
                    break
            if touch_i == -1 or touch_i + 5 >= n:
                continue
            ref = touch_i - 1
            if not _is_clean_bar(market, h_a, l_a, c_a, atr, ref):
                continue
            a = atr[ref]
            is_long = c_a[ref] >= tip_v
            vel3 = ((-1 if is_long else 1) * (c_a[ref] - c_a[ref - 3]) / a) if ref >= 3 else 0.0
            if vel3 >= 1.8 or _sanyaku(ref, is_long) < 2:
                continue
            sl = (tip_v - a) if is_long else (tip_v + a)
            ex = _run_three_exits(touch_i, tip_v, is_long, sl, max_hold=150)
            if ex:
                _push("proj_tips", int(t_a[touch_i]), is_long, tip_v, ex)

        if c_e < n - 5 and math.isfinite(c_lo) and math.isfinite(c_hi):
            if not any(h_a[k] >= c_lo and l_a[k] <= c_hi for k in range(c_s, c_e + 1)):
                is_bull = sa_f[c_s] >= sb_f[c_s]
                is_b2b = (c_s - prev_be) <= 5
                prev_be = c_e
                atr_e = atr[c_e] if (math.isfinite(atr[c_e]) and atr[c_e] > 0) else c_hi * 0.01
                avg_thick = (area_raw / atr_e) / max(1, c_e - c_s + 1)
                zh_atr = (c_hi - c_lo) / atr_e
                touch_b = -1
                for k in range(c_e + 1, n):
                    if h_a[k] >= c_lo and l_a[k] <= c_hi:
                        touch_b = k
                        break
                if touch_b != -1 and touch_b + 5 < n and _is_clean_bar(market, h_a, l_a, c_a, atr, touch_b - 1):
                    ref = touch_b - 1
                    a = atr[ref]
                    is_long = c_a[ref] >= 0.5 * (c_lo + c_hi)
                    ep = c_hi if is_long else c_lo
                    is_anom = (is_long and is_bull) or ((not is_long) and (not is_bull))
                    vel3 = ((-1 if is_long else 1) * (c_a[ref] - c_a[ref - 3]) / a) if ref >= 3 else 0.0
                    if avg_thick < 1.5 and zh_atr < 4.0 and vel3 < 1.8 and (is_anom or is_b2b) and _sanyaku(ref, is_long) >= 2:
                        sl = (ep - a) if is_long else (ep + a)
                        ex = _run_three_exits(touch_b, ep, is_long, sl, max_hold=150)
                        if ex:
                            _push("bermuda", int(t_a[touch_b]), is_long, ep, ex)

    # 3) Flats (SpanB Sniper)
    fl_evs = extract_events(
        t_a, h_a, l_a, c_a, tf_sec,
        include=("flat",), lines=("span_b",),
        min_flat_len=2, tol_atr=0.0, horizon_bars=120, max_out=12000 if tf == "15m" else 25000,
    )
    fl_evs = [
        e for e in fl_evs
        if e["approached"] and e["exactTouched"]
        and 28 <= e["approachIdx"] < n - 5
        and e["flatOrdInCloud"] >= 2
        and e["approachVel3Atr"] < 1.8
    ]
    fl_evs.sort(key=lambda e: e["approachIdx"])
    last_fl_ex = -1
    for e in fl_evs:
        ei = int(e["approachIdx"])
        if int(t_a[ei]) <= last_fl_ex or not _is_clean_bar(market, h_a, l_a, c_a, atr, ei - 1):
            continue
        ref = ei - 1
        a = atr[ref]
        is_long = bool(e["isLong"])
        if _sanyaku(ref, is_long) < 3:
            continue
        if h_ts and _htf_al(t_a[ei], is_long) != 1:
            continue
        ep = float(e["price"])
        sl = (ep - a) if is_long else (ep + a)
        ex = _run_three_exits(ei, ep, is_long, sl, max_hold=150)
        if ex:
            last_fl_ex = ex["kumo_trail"][1]
            _push("flats", int(t_a[ei]), is_long, ep, ex)

    # 4) Pure-Ichimoku Behavior Setups (next-bar OPEN entry, 100% causal!)
    def _kstate(idx: int) -> int:
        if not (math.isfinite(sa[idx]) and math.isfinite(sb[idx])):
            return 0
        if c_a[idx] > max(sa[idx], sb[idx]):
            return 1
        if c_a[idx] < min(sa[idx], sb[idx]):
            return -1
        return 0

    last_ex = {"kumobo_base": -1, "kumobo_mid": -1, "futsqueeze": -1, "futtwist": -1}
    for i in range(80, n - 5):
        if not _is_clean_bar(market, h_a, l_a, c_a, atr, i):
            continue
        if not (
            math.isfinite(sa[i]) and math.isfinite(sb[i])
            and math.isfinite(tk[i]) and math.isfinite(kj[i])
            and math.isfinite(tk[i - 1]) and math.isfinite(kj[i - 1])
        ):
            continue
        ks = _kstate(i)
        if ks == 0:
            continue
        ksp = _kstate(i - 1)
        a = atr[i]
        k_thick = abs(sa[i] - sb[i]) / a
        fsa = 0.5 * (tk[i] + kj[i])
        fsb = 0.5 * (max(h_a[i - 51 : i + 1]) + min(l_a[i - 51 : i + 1]))
        pfsa = 0.5 * (tk[i - 1] + kj[i - 1])
        pfsb = 0.5 * (max(h_a[i - 52 : i]) + min(l_a[i - 52 : i]))
        fthick = abs(fsa - fsb) / a
        pfthick = abs(pfsa - pfsb) / a

        ep = o_a[i + 1]
        ts_in = int(t_a[i + 1])
        is_long = ks == 1
        sl15 = (ep - 1.5 * a) if is_long else (ep + 1.5 * a)
        sl20 = (ep - 2.0 * a) if is_long else (ep + 2.0 * a)
        fut_al = (fsa > fsb) if is_long else (fsa < fsb)

        # 4a) UNIVERSAL 24-ASSET WINNER: KumoBO MID Base [0.5, 1.2) ATR (SL=1.5)
        if ksp != ks and 0.5 <= k_thick < 1.2 and ts_in > last_ex["kumobo_base"]:
            ex = _run_three_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["kumobo_base"] = ex["kumo_trail"][1]
                _push("kumobo_base", ts_in, is_long, ep, ex)

        # 4b) LOW-DD CRYPTO/COMBINED WINNER: KumoBO MID + FutKumo+ + SL=2.0 + BE@+1R
        if ksp != ks and 0.5 <= k_thick < 1.2 and fut_al and ts_in > last_ex["kumobo_mid"]:
            ex = _run_three_exits(i + 1, ep, is_long, sl20, max_hold=150, be_at_r=1.0)
            if ex:
                last_ex["kumobo_mid"] = ex["kumo_trail"][1]
                _push("kumobo_mid", ts_in, is_long, ep, ex)

        # 4c) Future Kumo Squeeze < 0.35 ATR + Sanyaku == 3
        if pfthick >= 0.35 and fthick < 0.35 and ts_in > last_ex["futsqueeze"]:
            tk_al = (tk[i] > kj[i]) if is_long else (tk[i] < kj[i])
            ch_al = (c_a[i] > h_a[i - disp]) if is_long else (c_a[i] < l_a[i - disp])
            if tk_al and ch_al:
                ex = _run_three_exits(i + 1, ep, is_long, sl15, max_hold=150)
                if ex:
                    last_ex["futsqueeze"] = ex["kumo_trail"][1]
                    _push("futsqueeze", ts_in, is_long, ep, ex)

        # 4d) Future Kumo Twist + Price Outside Cloud
        tw_up = pfsa <= pfsb and fsa > fsb and ks == 1
        tw_dn = pfsa >= pfsb and fsa < fsb and ks == -1
        if (tw_up or tw_dn) and ts_in > last_ex["futtwist"]:
            ex = _run_three_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["futtwist"] = ex["kumo_trail"][1]
                _push("futtwist", ts_in, is_long, ep, ex)

    # 5) Raw Ichimoku Breakthrough Setups (Exp 23: 22/24 assets positive across ALL 4 markets!)
    #    - dbl_ichi:     Price crosses displaced Layer-2 yellow line (SpanB2), SL & trail behind Layer-1 Kumo
    #    - all5_align:   Unanimous 5-element alignment ignition, SL=2.0 ATR + BE@+1R + immediate Kumo trail
    #    - double_pinch: Kumo breakout with BOTH current & future +26 cloud < 0.45 ATR, SL & trail behind Layer-1 Kumo
    h2 = [math.nan] * n
    l2 = [math.nan] * n
    for i in range(n):
        vals = (tk[i], kj[i], sa[i], sb[i])
        if all(math.isfinite(v) for v in vals):
            h2[i] = max(vals)
            l2[i] = min(vals)
    sb2_disp = [math.nan] * n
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

    last_raw = {"dbl_ichi": -1, "all5_align": -1, "double_pinch": -1}
    prev_all5 = 0
    for i in range(110, n - 3):
        if not _is_clean_bar(market, h_a, l_a, c_a, atr, i):
            continue
        if not all(math.isfinite(x) for x in (tk[i], kj[i], sa[i], sb[i], sa[i - 1], sb[i - 1])):
            continue
        a = atr[i]
        hi_k = max(sa[i], sb[i])
        lo_k = min(sa[i], sb[i])
        ks = _kstate(i)
        if ks == 0:
            prev_all5 = 0
            continue
        ksp = _kstate(i - 1)
        is_long = ks == 1
        ep = o_a[i + 1]
        ts_in = int(t_a[i + 1])
        fsa = 0.5 * (tk[i] + kj[i])
        fsb = 0.5 * (max(h_a[i - 51 : i + 1]) + min(l_a[i - 51 : i + 1]))
        k_th = (hi_k - lo_k) / a
        f_th = abs(fsa - fsb) / a

        # 5a) Double-Layer Ichimoku (22/24 assets on 1d, ALL 4 markets green!)
        if math.isfinite(sb2_disp[i]) and math.isfinite(sb2_disp[i - 1]) and ts_in > last_raw["dbl_ichi"]:
            up = c_a[i - 1] <= sb2_disp[i - 1] and c_a[i] > sb2_disp[i] and ks == 1
            dn = c_a[i - 1] >= sb2_disp[i - 1] and c_a[i] < sb2_disp[i] and ks == -1
            if up or dn:
                sl_k = (lo_k - 0.1 * a) if up else (hi_k + 0.1 * a)
                risk_k = abs(ep - sl_k)
                if ((up and sl_k < ep) or (dn and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                    ex = _run_three_exits(i + 1, ep, up, sl_k, max_hold=200, immediate_trail=True)
                    if ex:
                        last_raw["dbl_ichi"] = ex["kumo_trail"][1]
                        _push("dbl_ichi", ts_in, up, ep, ex)

        # 5b) ALL-5 Alignment Ignition (21/24 on 1d, 20/24 on 1h!)
        l5 = (ks == 1 and tk[i] > kj[i] and c_a[i] > tk[i] and fsa > fsb and c_a[i] > h_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] > max(sa[i - disp], sb[i - disp]))
        s5 = (ks == -1 and tk[i] < kj[i] and c_a[i] < tk[i] and fsa < fsb and c_a[i] < l_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] < min(sa[i - disp], sb[i - disp]))
        c5 = 1 if l5 else (-1 if s5 else 0)
        if c5 != 0 and c5 != prev_all5 and ts_in > last_raw["all5_align"]:
            sl20 = (ep - 2.0 * a) if c5 == 1 else (ep + 2.0 * a)
            ex = _run_three_exits(i + 1, ep, c5 == 1, sl20, max_hold=200, be_at_r=1.0, immediate_trail=True)
            if ex:
                last_raw["all5_align"] = ex["kumo_trail"][1]
                _push("all5_align", ts_in, c5 == 1, ep, ex)
        prev_all5 = c5

        # 5c) Double Pinch (current + future cloud < 0.45 ATR, all 4 markets green on 1d!)
        if ksp != ks and k_th < 0.45 and f_th < 0.45 and ts_in > last_raw["double_pinch"]:
            sl_k = (lo_k - 0.1 * a) if is_long else (hi_k + 0.1 * a)
            risk_k = abs(ep - sl_k)
            if ((is_long and sl_k < ep) or ((not is_long) and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                ex = _run_three_exits(i + 1, ep, is_long, sl_k, max_hold=200, immediate_trail=True)
                if ex:
                    last_raw["double_pinch"] = ex["kumo_trail"][1]
                    _push("double_pinch", ts_in, is_long, ep, ex)

    return trades


def run_equity_builder(tfs: tuple[str, ...] = NATIVE_TFS) -> dict[str, Any]:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    assets = _discover_assets()
    asset_markets: dict[str, str] = {sym: mkt for mkt, _, sym in assets}
    kumo_cache: dict[tuple[str, str], tuple[list[int], list[int]]] = {}
    for mkt, src, sym in assets:
        for htf in ("1h", "4h", "1d", "1w"):
            tf_dir, tf_sec = TIMEFRAMES[htf]
            pq = f"{DATA_DIR}/parquet/market={mkt}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
            try:
                rows = con.execute(f"SELECT epoch(ts)::BIGINT, high, low, close FROM read_parquet('{pq}') ORDER BY ts ASC").fetchall()
            except Exception:
                continue
            if rows:
                kumo_cache[(sym, htf)] = _compute_kumo_closed(
                    [int(r[0]) for r in rows], [float(r[1]) for r in rows],
                    [float(r[2]) for r in rows], [float(r[3]) for r in rows], tf_sec,
                )

    htf_map = {"15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}
    summary: dict[str, Any] = {}
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    for tf in tfs:
        t_tf = time.perf_counter()
        tf_trades: list[dict[str, Any]] = []
        htf = htf_map.get(tf)
        for mkt, src, sym in assets:
            hk = kumo_cache.get((sym, htf)) if htf else None
            tf_trades.extend(_extract_symbol_tf_trades(con, mkt, src, sym, tf, hk))
        tf_trades.sort(key=lambda x: x["t"])
        payload = {
            "generatedAt": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
            "tf": tf,
            "markets": ["crypto", "forex", "commodity", "index"],
            "assets": [s for _, _, s in assets],
            "assetMarkets": asset_markets,
            "setups": ["dbl_ichi", "all5_align", "double_pinch", "kumobo_base", "kumobo_mid", "futsqueeze", "futtwist", "combined", "proj_tips", "bermuda", "flats"],
            "exits": ["kumo_trail", "kijun_trail", "fixed_1_2"],
            "tfs": ["15m", "1h", "4h", "1d", "1w"],
            "feeNote": "Market-realistic round-trip fees: crypto 0.08% · forex 0.01% · commodity/index 0.02% · non-overlapping per symbol/TF",
            "trades": tf_trades,
        }
        out = equity_report_path(tf)
        out.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        if tf == "4h":
            equity_report_path("default").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        sz_kb = round(out.stat().st_size / 1024, 1)
        print(f"[equity:{tf:3s}] saved {len(tf_trades):6d} trades -> {out.name} ({sz_kb:7.1f} KB, {time.perf_counter()-t_tf:.1f}s)", flush=True)
        summary[tf] = {"trades": len(tf_trades), "sizeKb": sz_kb}

    con.close()
    print(f"[equity] ALL {len(tfs)} TFs done in {time.perf_counter()-t0:.1f}s")
    return summary


if __name__ == "__main__":
    run_equity_builder()
