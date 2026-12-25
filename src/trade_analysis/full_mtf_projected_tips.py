"""Full Multi-Timeframe (15m, 1h, 4h, 1d, 1w) Projected Cloud Tips + Combined Portfolio Study.

Strictly:
  - Single-use (FIRST touch only — discarded permanently after touch!).
  - 100% causal bar-close (confirm_i = c_e - 26; order placed at confirm_i + 2;
    must be UNTOUCHED between tip formation and order_i!).
  - Conservative simulation: SL checked BEFORE TP; trailing SL updated AFTER bar close.
  - 0.08% round-trip maker+taker fee subtracted from EVERY trade in R units.
  - Tested across ALL 7 coins: BTC, ETH, XRP, DOGE, TRX, DASH, ZEC.
"""

from __future__ import annotations

import bisect
import ctypes
import gc
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from trade_analysis.bermuda_study import ALL_ASSETS, _compute_kumo_closed
from trade_analysis.ichimoku_exits import _compute_ichimoku_and_atr, simulate_position
from trade_ichimoku.engine import resolve_barriers_1m_batch
from trade_web.config import DATA_DIR, PARQUET_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
ALL_TFS = ("15m", "1h", "4h", "1d", "1w")
TF_MAX_BARS = {"15m": 150000, "1h": 150000, "4h": 100000, "1d": 20000, "1w": 5000}
SPLIT_2022 = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())


def _stats(rows: list[dict[str, Any]], key: str = "kumoN", label: str = "") -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"label": label, "n": 0, "slPct": 0.0, "avgN": 0.0, "cap10": 0.0, "modN": 0, "modAvgN": 0.0, "modCap10": 0.0, "coinsPos": "0/0"}
    sl_pct = 100.0 * sum(1 for r in rows if r["fixOut"] == "loss") / n
    vals = [r[key] for r in rows]
    avg_n = sum(vals) / n
    c10 = sum(min(10.0, max(-1.5, v)) for v in vals) / n
    mod = [r for r in rows if r["ts"] >= SPLIT_2022]
    m_avg = sum(r[key] for r in mod) / len(mod) if mod else 0.0
    m_c10 = sum(min(10.0, max(-1.5, r[key])) for r in mod) / len(mod) if mod else 0.0
    by_c: dict[str, list[float]] = {}
    for r in rows:
        by_c.setdefault(r["sym"], []).append(min(10.0, max(-1.5, r[key])))
    cp = sum(1 for cr in by_c.values() if len(cr) >= 3 and sum(cr) / len(cr) > 0)
    ct = sum(1 for cr in by_c.values() if len(cr) >= 3)
    return {
        "label": label, "n": n, "slPct": round(sl_pct, 1),
        "avgN": round(avg_n, 3), "cap10": round(c10, 3),
        "modN": len(mod), "modAvgN": round(m_avg, 3), "modCap10": round(m_c10, 3),
        "coinsPos": f"{cp}/{ct}",
    }


def _extract_projected_tips_and_berms(
    con: duckdb.DuckDBPyConnection,
    src: str,
    sym: str,
    tf: str,
    htf_kumo: tuple[list[int], list[int]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tf_dir, tf_sec = TIMEFRAMES[tf]
    pq = f"{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
    try:
        rows = con.execute(
            f"SELECT epoch(ts)::BIGINT, high, low, close FROM ("
            f"SELECT ts, high, low, close FROM read_parquet('{pq}') ORDER BY ts DESC LIMIT {TF_MAX_BARS[tf]}"
            f") ORDER BY ts ASC"
        ).fetchall()
    except Exception:
        return [], []
    if len(rows) < 80:
        return [], []

    t_a = [int(r[0]) for r in rows]
    h_a = [float(r[1]) for r in rows]
    l_a = [float(r[2]) for r in rows]
    c_a = [float(r[3]) for r in rows]
    del rows
    n = len(t_a)
    disp = 26
    m = n + disp
    ind = _compute_ichimoku_and_atr(h_a, l_a, c_a)
    tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]

    # Projected cloud (+26 forward, strictly causally available from bar i!)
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

    h_ts, h_st = htf_kumo if htf_kumo else ([], [])
    tip_recs: list[dict[str, Any]] = []
    berm_recs: list[dict[str, Any]] = []
    prev_be = -10**9

    for c_s, c_e in clouds:
        if c_e - c_s < 2:
            continue
        confirm_i = c_e - disp
        order_i = confirm_i + 2  # strictly AFTER flip bar closes
        if confirm_i < 28 or order_i >= n - 5:
            continue

        # --- PROJECTED CLOUD TIPS (single-use, live-window <= c_e!) ---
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

        for tip_i, tip_v, tip_l in ((mx_i, mx_v, mx_l), (mn_i, mn_v, mn_l)):
            if not (c_s < tip_i < c_e):
                continue
            # Strictly UNTOUCHED before order_i! (Single-use!)
            if tip_i < order_i:
                if any(l_a[k] <= tip_v <= h_a[k] for k in range(tip_i + 1, order_i)):
                    continue
            # Scan FIRST touch: check live window [order_i..c_e] vs after c_e
            touch_i = -1
            for k in range(max(tip_i + 1, order_i), min(n, c_e + 1)):
                if l_a[k] <= tip_v <= h_a[k]:
                    touch_i = k
                    break
            in_live_window = True
            if touch_i == -1:
                continue  # order expired cleanly at c_e — never trade late!
            if touch_i + 20 >= n:
                continue
            ref = touch_i - 1
            a = atr[ref]
            if not math.isfinite(a) or a <= 0:
                continue
            is_long = c_a[ref] >= tip_v
            tk_al = math.isfinite(tk[ref]) and math.isfinite(kj[ref]) and ((tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref]))
            kumo_al = math.isfinite(sa[ref]) and math.isfinite(sb[ref]) and ((c_a[ref] > max(sa[ref], sb[ref])) if is_long else (c_a[ref] < min(sa[ref], sb[ref])))
            chikou_al = (c_a[ref] > h_a[ref - 26]) if is_long else (c_a[ref] < l_a[ref - 26])
            san = int(tk_al) + int(kumo_al) + int(chikou_al)
            htf_al = 0
            if h_ts:
                hi = bisect.bisect_right(h_ts, int(t_a[touch_i])) - 1
                if hi >= 0:
                    s = h_st[hi]
                    htf_al = 1 if ((is_long and s == 1) or (not is_long and s == -1)) else (-1 if ((is_long and s == -1) or (not is_long and s == 1)) else 0)
            vel3 = ((-1 if is_long else 1) * (c_a[ref] - c_a[ref - 3]) / a) if ref >= 3 else 0.0
            is_wknd = datetime.fromtimestamp(t_a[touch_i], tz=timezone.utc).weekday() >= 5

            sl1 = (tip_v - a) if is_long else (tip_v + a)
            sl075 = (tip_v - 0.75 * a) if is_long else (tip_v + 0.75 * a)
            sl15 = (tip_v - 1.5 * a) if is_long else (tip_v + 1.5 * a)
            p_fix = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl1, "fixed_1_2", max_hold_bars=120)
            p_kum = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl1, "kumo_trail", max_hold_bars=120)
            p_kij = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl1, "kijun_trail", max_hold_bars=120)
            p_ten = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl1, "tenkan_trail", max_hold_bars=120)
            p_k075 = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl075, "kumo_trail", max_hold_bars=120)
            p_k15 = simulate_position(t_a, h_a, l_a, c_a, ind, touch_i, tip_v, is_long, sl15, "kumo_trail", max_hold_bars=120)
            if not (p_fix and p_kum and p_kij and p_ten and p_k075 and p_k15):
                continue

            tip_recs.append({
                "sym": sym, "tf": tf, "kind": "proj_tip", "line": tip_l,
                "ts": int(t_a[touch_i]), "exitTs": int(p_kum["exitTime"]),
                "price": float(tip_v), "atr": float(a), "isLong": is_long,
                "san": san, "tkAl": tk_al, "kumoAl": kumo_al, "chikouAl": chikou_al,
                "htfAl": htf_al, "vel3": vel3, "isWknd": is_wknd,
                "inLive": in_live_window, "fixOut": p_fix["outcome"],
                "fixN": p_fix["rNet"], "kumoN": p_kum["rNet"], "kijunN": p_kij["rNet"],
                "tenkanN": p_ten["rNet"], "k075N": p_k075["rNet"], "k15N": p_k15["rNet"],
                "horizonEndTs": int(t_a[min(n - 1, touch_i + 120)]),
            })

        # --- BERMUDA (single-use, strictly after c_e!) ---
        if c_e < n - 5 and math.isfinite(c_lo) and math.isfinite(c_hi):
            touched_form = any(h_a[k] >= c_lo and l_a[k] <= c_hi for k in range(c_s, c_e + 1))
            if not touched_form:
                is_bull = sa_f[c_s] >= sb_f[c_s]
                gap = c_s - prev_be
                is_b2b = gap <= 5
                prev_be = c_e
                atr_e = atr[c_e] if (math.isfinite(atr[c_e]) and atr[c_e] > 0) else c_hi * 0.01
                avg_thick = (area_raw / atr_e) / max(1, c_e - c_s + 1)
                zh_atr = (c_hi - c_lo) / atr_e
                touch_b = -1
                for k in range(c_e + 1, n):
                    if h_a[k] >= c_lo and l_a[k] <= c_hi:
                        touch_b = k
                        break
                if touch_b != -1 and touch_b + 20 < n:
                    ref = touch_b - 1
                    a = atr[ref]
                    if math.isfinite(a) and a > 0:
                        is_long = c_a[ref] >= 0.5 * (c_lo + c_hi)
                        ep = c_hi if is_long else c_lo
                        is_anom = (is_long and is_bull) or ((not is_long) and (not is_bull))
                        vel3 = ((-1 if is_long else 1) * (c_a[ref] - c_a[ref - 3]) / a) if ref >= 3 else 0.0
                        tk_al = math.isfinite(tk[ref]) and math.isfinite(kj[ref]) and ((tk[ref] > kj[ref]) if is_long else (tk[ref] < kj[ref]))
                        kumo_al = math.isfinite(sa[ref]) and math.isfinite(sb[ref]) and ((c_a[ref] > max(sa[ref], sb[ref])) if is_long else (c_a[ref] < min(sa[ref], sb[ref])))
                        chikou_al = (c_a[ref] > h_a[ref - 26]) if is_long else (c_a[ref] < l_a[ref - 26])
                        san = int(tk_al) + int(kumo_al) + int(chikou_al)
                        sl1 = (ep - a) if is_long else (ep + a)
                        pf = simulate_position(t_a, h_a, l_a, c_a, ind, touch_b, ep, is_long, sl1, "fixed_1_2", max_hold_bars=120)
                        pk = simulate_position(t_a, h_a, l_a, c_a, ind, touch_b, ep, is_long, sl1, "kumo_trail", max_hold_bars=120)
                        if pf and pk and avg_thick < 1.5 and zh_atr < 4.0 and vel3 < 1.8 and (is_anom or is_b2b) and san >= 2:
                            berm_recs.append({
                                "sym": sym, "tf": tf, "kind": "bermuda_sniper", "line": "bermuda",
                                "ts": int(t_a[touch_b]), "exitTs": int(pk["exitTime"]),
                                "price": float(ep), "atr": float(a), "isLong": is_long,
                                "san": san, "fixOut": pf["outcome"], "fixN": pf["rNet"], "kumoN": pk["rNet"],
                                "horizonEndTs": int(t_a[min(n - 1, touch_b + 120)]),
                            })
    return tip_recs, berm_recs


def _verify_1m_fixed_2r(con: duckdb.DuckDBPyConnection, src: str, sym: str, tips: list[dict[str, Any]]) -> dict[str, Any]:
    """Exact 1m barrier check (SL=1 ATR vs TP=2 ATR, zero lookahead) on Projected Tips."""
    sub = [t for t in tips if t["sym"] == sym and t["tf"] in ("1h", "4h", "1d") and t["san"] >= 2]
    if not sub:
        return {}
    tf1m_dir = PARQUET_DIR / f"market=crypto/source={src}/symbol={sym}/timeframe=1m"
    if not tf1m_dir.is_dir():
        return {}
    n_all = len(sub)
    d1 = [0] * n_all; r1 = [0.0] * n_all
    d15 = [0] * n_all; r15 = [0.0] * n_all
    mae = [-1e9] * n_all; mfe = [0.0] * n_all; tch = [0] * n_all
    y_map: dict[int, list[int]] = {}
    for i, ev in enumerate(sub):
        y0 = datetime.fromtimestamp(ev["ts"], tz=timezone.utc).year
        y1 = datetime.fromtimestamp(ev["horizonEndTs"] + TIMEFRAMES[ev["tf"]][1], tz=timezone.utc).year
        for y in range(y0, y1 + 1):
            y_map.setdefault(y, []).append(i)
    for y in sorted(y_map.keys()):
        yd = tf1m_dir / f"year={y}"
        if not yd.is_dir():
            continue
        pqs = sorted(str(p) for p in yd.glob("*.parquet"))
        if not pqs:
            continue
        rows = con.execute("SELECT epoch(ts)::BIGINT, high, low FROM read_parquet(?) ORDER BY ts ASC", [pqs]).fetchall()
        if not rows:
            continue
        nm = len(rows)
        tc = (ctypes.c_int64 * nm)(*(int(r[0]) for r in rows))
        hc = (ctypes.c_double * nm)(*(float(r[1]) for r in rows))
        lc = (ctypes.c_double * nm)(*(float(r[2]) for r in rows))
        del rows
        idxs = y_map[y]; ne = len(idxs)
        es = (ctypes.c_int64 * ne)(*(int(sub[i]["ts"]) for i in idxs))
        ee = (ctypes.c_int64 * ne)(*(int(sub[i]["horizonEndTs"] + TIMEFRAMES[sub[i]["tf"]][1]) for i in idxs))
        ep = (ctypes.c_double * ne)(*(float(sub[i]["price"]) for i in idxs))
        ea = (ctypes.c_double * ne)(*(float(sub[i]["atr"]) for i in idxs))
        el = (ctypes.c_int32 * ne)(*(1 if sub[i]["isLong"] else 0 for i in idxs))
        bd1 = (ctypes.c_int32 * ne)(*(d1[i] for i in idxs))
        br1 = (ctypes.c_double * ne)(*(r1[i] for i in idxs))
        bd15 = (ctypes.c_int32 * ne)(*(d15[i] for i in idxs))
        br15 = (ctypes.c_double * ne)(*(r15[i] for i in idxs))
        bmae = (ctypes.c_double * ne)(*(mae[i] for i in idxs))
        bmfe = (ctypes.c_double * ne)(*(mfe[i] for i in idxs))
        btch = (ctypes.c_int32 * ne)(*(tch[i] for i in idxs))
        resolve_barriers_1m_batch(tc, hc, lc, nm, es, ee, ep, ea, el, ne, bd1, br1, bd15, br15, bmae, bmfe, btch)
        for k, i in enumerate(idxs):
            d1[i] = bd1[k]; r1[i] = br1[k]; d15[i] = bd15[k]; r15[i] = br15[k]
            mae[i] = bmae[k]; mfe[i] = bmfe[k]; tch[i] = btch[k]
        del tc, hc, lc
        gc.collect()

    dec = [(r1[i], sub[i]["ts"], sub[i]["atr"] / sub[i]["price"] * 100.0) for i in range(n_all) if tch[i] and r1[i] in (-1.0, 2.0)]
    if not dec:
        return {}
    wins = sum(1 for x in dec if x[0] >= 2.0)
    fee_avg = sum(min(1.5, 0.08 / max(x[2], 0.02)) for x in dec) / len(dec)
    ev_g = (wins * 2.0 - (len(dec) - wins)) / len(dec)
    mod = [x for x in dec if x[1] >= SPLIT_2022]
    mw = sum(1 for x in mod if x[0] >= 2.0)
    mfee = sum(min(1.5, 0.08 / max(x[2], 0.02)) for x in mod) / len(mod) if mod else 0.0
    mev_g = (mw * 2.0 - (len(mod) - mw)) / len(mod) if mod else 0.0
    return {
        "n": len(dec), "wr": round(100.0 * wins / len(dec), 1),
        "evGross": round(ev_g, 3), "evNet": round(ev_g - fee_avg, 3),
        "modN": len(mod), "modWr": round(100.0 * mw / len(mod), 1) if mod else 0.0,
        "modNet": round(mev_g - mfee, 3) if mod else 0.0,
    }


def run() -> None:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '256MB'")

    all_tips: list[dict[str, Any]] = []
    all_berms: list[dict[str, Any]] = []
    for src, sym in ALL_ASSETS:
        kumo_by_tf: dict[str, tuple[list[int], list[int]]] = {}
        for tf in ALL_TFS:
            tf_dir, tf_sec = TIMEFRAMES[tf]
            pq = f"{DATA_DIR}/parquet/market=crypto/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
            try:
                rows = con.execute(f"SELECT epoch(ts)::BIGINT, high, low, close FROM (SELECT ts, high, low, close FROM read_parquet('{pq}') ORDER BY ts DESC LIMIT {TF_MAX_BARS[tf]}) ORDER BY ts ASC").fetchall()
            except Exception:
                continue
            if rows:
                kumo_by_tf[tf] = _compute_kumo_closed([int(r[0]) for r in rows], [float(r[1]) for r in rows], [float(r[2]) for r in rows], [float(r[3]) for r in rows], tf_sec)
        for i, tf in enumerate(ALL_TFS):
            htf = ALL_TFS[i + 1] if i + 1 < len(ALL_TFS) else None
            tips, berms = _extract_projected_tips_and_berms(con, src, sym, tf, kumo_by_tf.get(htf))
            all_tips.extend(tips)
            all_berms.extend(berms)
        del kumo_by_tf
        gc.collect()
        print(f"[all-tf] {sym:8s} cum_tips={len(all_tips)} cum_berm={len(all_berms)} ({time.perf_counter()-t0:.1f}s)", flush=True)

    print("\n=== PROJECTED TIPS (Sanyaku>=2) BY TIMEFRAME (ALL 7 COINS, 0.08% fee) ===")
    print(f"{'TF':5s} | {'n':>5s} | {'SL%':>5s} | {'FixN':>7s} {'KumoN':>7s} {'cap10':>7s} | {'mN':>4s} {'mKum':>7s} {'mC10':>7s} | {'C+'}")
    print("-" * 82)
    for tf in ALL_TFS:
        sub = [t for t in all_tips if t["tf"] == tf and t["san"] >= 2]
        s = _stats(sub, "kumoN", tf)
        sf = _stats(sub, "fixN", tf)
        print(f"{tf:5s} | {s['n']:5d} | {s['slPct']:4.1f}% | {sf['avgN']:+6.3f}R {s['avgN']:+6.3f}R {s['cap10']:+6.3f}R | {s['modN']:4d} {s['modAvgN']:+6.3f}R {s['modCap10']:+6.3f}R | {s['coinsPos']}")

    print("\n=== EXIT & SL GRID ON PROJECTED TIPS (Sanyaku>=2, 1h+4h+1d, 7 coins) ===")
    base_sub = [t for t in all_tips if t["tf"] in ("1h", "4h", "1d") and t["san"] >= 2]
    for lbl, col in [("Fixed 1:2 (SL=1.0)", "fixN"), ("Kumo Trail (SL=0.75)", "k075N"), ("Kumo Trail (SL=1.0)", "kumoN"), ("Kumo Trail (SL=1.5)", "k15N"), ("Kijun Trail (SL=1.0)", "kijunN"), ("Tenkan Trail (SL=1.0)", "tenkanN")]:
        s = _stats(base_sub, col, lbl)
        print(f"  {lbl:22s} | n={s['n']:4d} avgN={s['avgN']:+.3f}R cap10={s['cap10']:+.3f}R | mod={s['modAvgN']:+.3f}R mC10={s['modCap10']:+.3f}R | C+={s['coinsPos']}")

    print("\n=== FILTER COMBOS ON PROJECTED TIPS (1h+4h+1d, Kumo Trail) ===")
    for lbl, pred in [
        ("ALL (no filter)", lambda t: True),
        ("Sanyaku >= 2", lambda t: t["san"] >= 2),
        ("Sanyaku = 3", lambda t: t["san"] == 3),
        ("San>=2 + SpanB only", lambda t: t["san"] >= 2 and t["line"] == "span_b"),
        ("San>=2 + SpanA only", lambda t: t["san"] >= 2 and t["line"] == "span_a"),
        ("San>=2 + HTF Kumo+", lambda t: t["san"] >= 2 and t["htfAl"] == 1),
        ("San>=2 + Vel3 < 1.8", lambda t: t["san"] >= 2 and t["vel3"] < 1.8),
        ("San>=2 + Weekend", lambda t: t["san"] >= 2 and t["isWknd"]),
        ("San>=2 + HTF+ + Vel<1.8", lambda t: t["san"] >= 2 and t["htfAl"] == 1 and t["vel3"] < 1.8),
    ]:
        sub = [t for t in all_tips if t["tf"] in ("1h", "4h", "1d") and pred(t)]
        s = _stats(sub, "kumoN", lbl)
        print(f"  {lbl:24s} | n={s['n']:4d} SL={s['slPct']:4.1f}% avgN={s['avgN']:+.3f}R cap10={s['cap10']:+.3f}R | mN={s['modN']:4d} mKum={s['modAvgN']:+.3f}R mC10={s['modCap10']:+.3f}R | C+={s['coinsPos']}")

    print("\n=== COMBINED PORTFOLIO: PROJECTED TIPS (San>=2) + BERMUDA SNIPER (Non-overlapping per coin/TF!) ===")
    for tf_lbl, tfs in [("4h+1d", ("4h", "1d")), ("1h+4h+1d", ("1h", "4h", "1d")), ("ALL (15m..1w)", ALL_TFS)]:
        comb = [t for t in all_tips if t["tf"] in tfs and t["san"] >= 2] + [b for b in all_berms if b["tf"] in tfs]
        # Non-overlapping per (sym, tf)
        comb.sort(key=lambda x: (x["sym"], x["tf"], x["ts"], 0 if x["kind"] == "bermuda_sniper" else 1))
        kept = []
        last_ex: dict[tuple[str, str], int] = {}
        for x in comb:
            k = (x["sym"], x["tf"])
            if x["ts"] > last_ex.get(k, -1):
                kept.append(x)
                last_ex[k] = x["exitTs"]
        s = _stats(kept, "kumoN", tf_lbl)
        sf = _stats(kept, "fixN", tf_lbl)
        print(f"  {tf_lbl:14s} | n={s['n']:4d} SL={s['slPct']:4.1f}% Fix={sf['avgN']:+.3f}R Kumo={s['avgN']:+.3f}R cap10={s['cap10']:+.3f}R | mN={s['modN']:4d} mKum={s['modAvgN']:+.3f}R mC10={s['modCap10']:+.3f}R | C+={s['coinsPos']}")

    print("\n=== EXACT 1m VERIFICATION (BTC/ETH/XRP, 1h+4h+1d, Projected Tips San>=2, Fixed 1:2, 0.08% fee) ===")
    for src, sym in (("bitstamp", "BTCUSD"), ("bitfinex", "ETHUSD"), ("bitstamp", "XRPUSD")):
        v = _verify_1m_fixed_2r(con, src, sym, all_tips)
        print(f"  {sym:6s}: n={v['n']:4d} WR={v['wr']:4.1f}% gross={v['evGross']:+.3f}R net08={v['evNet']:+.3f}R | MOD>=2022: n={v['modN']:3d} WR={v['modWr']:4.1f}% net08={v['modNet']:+.3f}R")

    con.close()


if __name__ == "__main__":
    run()
