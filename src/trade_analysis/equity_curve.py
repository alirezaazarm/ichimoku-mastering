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

from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, _compute_kumo_closed, simulate_position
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

    # Exp 30: O(n) WMA(200) macro-trend filter on 15m/1h/4h/1d (skip 1w: 200 wks = 4 yrs hurt 8/8 setups!)
    wma200 = [math.nan] * n
    if tf != "1w" and n >= 200:
        w_p = 200
        w_den = w_p * (w_p + 1) * 0.5
        w_s = sum(c_a[:w_p])
        w_ws = sum(c_a[j] * (j + 1) for j in range(w_p))
        wma200[w_p - 1] = w_ws / w_den
        for j in range(w_p, n):
            w_ws = w_ws - w_s + c_a[j] * w_p
            w_s = w_s - c_a[j - w_p] + c_a[j]
            wma200[j] = w_ws / w_den

    def _wma_ok(idx: int, is_long: bool) -> bool:
        if tf == "1w":
            return True
        w = wma200[idx]
        return math.isfinite(w) and ((c_a[idx] > w) if is_long else (c_a[idx] < w))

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

    def _run_exits(
        ei: int, ep: float, is_long: bool, sl: float, max_hold: int = 120, be_at_r: float | None = None, immediate_trail: bool = False
    ) -> dict[str, list[float]] | None:
        pk = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "kumo_trail", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        p2 = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "2stage_near_4r", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        pn = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "kumo_near", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        pj = simulate_position(t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, "kijun_trail", max_hold_bars=max_hold, fee_pct_rt=fee, be_at_r=be_at_r, immediate_trail=immediate_trail)
        if not (pk and p2 and pn and pj):
            return None
        return {
            "kumo_trail": [round(pk["rNet"], 3), int(pk["exitTime"]), round(pk["exitPrice"], 5), round(pk["maeR"], 3)],
            "2stage_near_4r": [round(p2["rNet"], 3), int(p2["exitTime"]), round(p2["exitPrice"], 5), round(p2["maeR"], 3)],
            "kumo_near": [round(pn["rNet"], 3), int(pn["exitTime"]), round(pn["exitPrice"], 5), round(pn["maeR"], 3)],
            "kijun_trail": [round(pj["rNet"], 3), int(pj["exitTime"]), round(pj["exitPrice"], 5), round(pj["maeR"], 3)],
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

    # 1) Pruned dead setups (proj_tips, bermuda, combined) — see Exp 26 in docs/RESEARCH_JOURNAL.md
    # 2) Flats (SpanB Sniper, kept per user decision)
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
        if not _wma_ok(ref, is_long):
            continue
        ep = float(e["price"])
        sl = (ep - a) if is_long else (ep + a)
        ex = _run_exits(ei, ep, is_long, sl, max_hold=150)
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

        def _no_chop40(idx: int) -> bool:
            flips = 0
            pk_s = 0
            for jj in range(max(0, idx - 40), idx + 1):
                if math.isfinite(sa[jj]) and math.isfinite(sb[jj]):
                    cs = 1 if sa[jj] >= sb[jj] else -1
                    if pk_s != 0 and cs != pk_s:
                        flips += 1
                    pk_s = cs
            return flips <= 2

        # 4a) UNIVERSAL 24-ASSET WINNER: KumoBO MID Base [0.5, 1.2) ATR (SL=1.5 ATR + No-Chop40 + WMA200 15m-1d)
        if ksp != ks and 0.5 <= k_thick < 1.2 and ts_in > last_ex["kumobo_base"] and _no_chop40(i) and _wma_ok(i, is_long):
            ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["kumobo_base"] = ex["kumo_trail"][1]
                _push("kumobo_base", ts_in, is_long, ep, ex)

        # 4b) LOW-DD CRYPTO/COMBINED WINNER: KumoBO MID + FutKumo+ + SL=2.0 + BE@+1R + WMA200 (15m-1d)
        if ksp != ks and 0.5 <= k_thick < 1.2 and fut_al and ts_in > last_ex["kumobo_mid"] and _wma_ok(i, is_long):
            ex = _run_exits(i + 1, ep, is_long, sl20, max_hold=150, be_at_r=1.0)
            if ex:
                last_ex["kumobo_mid"] = ex["kumo_trail"][1]
                _push("kumobo_mid", ts_in, is_long, ep, ex)

        # 4c) Future Kumo Squeeze < 0.35 ATR + Sanyaku == 3 + No-Chop40 + WMA200 (15m-1d)
        if pfthick >= 0.35 and fthick < 0.35 and ts_in > last_ex["futsqueeze"] and _no_chop40(i) and _wma_ok(i, is_long):
            tk_al = (tk[i] > kj[i]) if is_long else (tk[i] < kj[i])
            ch_al = (c_a[i] > h_a[i - disp]) if is_long else (c_a[i] < l_a[i - disp])
            if tk_al and ch_al:
                ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
                if ex:
                    last_ex["futsqueeze"] = ex["kumo_trail"][1]
                    _push("futsqueeze", ts_in, is_long, ep, ex)

        # 4d) Future Kumo Twist + Price Outside Cloud + WMA200 (15m-1d, Exp 30!)
        tw_up = pfsa <= pfsb and fsa > fsb and ks == 1
        tw_dn = pfsa >= pfsb and fsa < fsb and ks == -1
        if (tw_up or tw_dn) and ts_in > last_ex["futtwist"] and _wma_ok(i, is_long):
            ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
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

        # 5a) Double-Layer Ichimoku (Exp 27: on 1d, block entries opposing closed 1w Kumo -> R/DD 13.6->24.6, 101% profit kept!)
        if math.isfinite(sb2_disp[i]) and math.isfinite(sb2_disp[i - 1]) and ts_in > last_raw["dbl_ichi"]:
            up = c_a[i - 1] <= sb2_disp[i - 1] and c_a[i] > sb2_disp[i] and ks == 1
            dn = c_a[i - 1] >= sb2_disp[i - 1] and c_a[i] < sb2_disp[i] and ks == -1
            if up or dn:
                htf_ok = _wma_ok(i, up)
                if htf_ok and tf == "1d" and h_ts and _htf_al(ts_in, up) == -1:
                    htf_ok = False
                if htf_ok:
                    sl_k = (lo_k - 0.1 * a) if up else (hi_k + 0.1 * a)
                    risk_k = abs(ep - sl_k)
                    if ((up and sl_k < ep) or (dn and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                        ex = _run_exits(i + 1, ep, up, sl_k, max_hold=200, immediate_trail=True)
                        if ex:
                            last_raw["dbl_ichi"] = ex["kumo_trail"][1]
                            _push("dbl_ichi", ts_in, up, ep, ex)

        # 5b) ALL-5 Alignment Ignition (21/24 on 1d, 20/24 on 1h!)
        l5 = (ks == 1 and tk[i] > kj[i] and c_a[i] > tk[i] and fsa > fsb and c_a[i] > h_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] > max(sa[i - disp], sb[i - disp]))
        s5 = (ks == -1 and tk[i] < kj[i] and c_a[i] < tk[i] and fsa < fsb and c_a[i] < l_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] < min(sa[i - disp], sb[i - disp]))
        c5 = 1 if l5 else (-1 if s5 else 0)
        if c5 != 0 and c5 != prev_all5 and ts_in > last_raw["all5_align"] and _wma_ok(i, c5 == 1):
            sl20 = (ep - 2.0 * a) if c5 == 1 else (ep + 2.0 * a)
            ex = _run_exits(i + 1, ep, c5 == 1, sl20, max_hold=200, be_at_r=1.0, immediate_trail=True)
            if ex:
                last_raw["all5_align"] = ex["kumo_trail"][1]
                _push("all5_align", ts_in, c5 == 1, ep, ex)
        prev_all5 = c5

        # 5c) Double Pinch (current + future cloud < 0.45 ATR + WMA200 15m-1d)
        if ksp != ks and k_th < 0.45 and f_th < 0.45 and ts_in > last_raw["double_pinch"] and _wma_ok(i, is_long):
            sl_k = (lo_k - 0.1 * a) if is_long else (hi_k + 0.1 * a)
            risk_k = abs(ep - sl_k)
            if ((is_long and sl_k < ep) or ((not is_long) and sl_k > ep)) and 0.3 * a <= risk_k <= 6.0 * a:
                ex = _run_exits(i + 1, ep, is_long, sl_k, max_hold=200, immediate_trail=True)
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
            "setups": ["dbl_ichi", "all5_align", "double_pinch", "kumobo_base", "kumobo_mid", "futsqueeze", "futtwist", "flats"],
            "exits": ["2stage_near_4r", "kumo_trail", "kumo_near", "kijun_trail"],
            "tfs": ["15m", "1h", "4h", "1d", "1w"],
            "feeNote": "Crypto 0.08% · Forex 0.01% · Cmd/Idx 0.02% · No-Chop40 (KumoBO/Squeeze), 1wNonOpp (1d DblIchi), WMA(200) macro filter (15m–1d) · SL=1.5 ATR (Exp 30)",
            "trades": tf_trades,
        }
        out = equity_report_path(tf)
        out.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        sz_kb = round(out.stat().st_size / 1024, 1)
        print(f"[equity:{tf:3s}] saved {len(tf_trades):6d} trades -> {out.name} ({sz_kb:7.1f} KB, {time.perf_counter()-t_tf:.1f}s)", flush=True)
        summary[tf] = {"trades": len(tf_trades), "sizeKb": sz_kb}

    con.close()
    print(f"[equity] ALL {len(tfs)} TFs done in {time.perf_counter()-t0:.1f}s")
    return summary


if __name__ == "__main__":
    run_equity_builder()
