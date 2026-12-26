"""Generate compact, zero-leak trade-by-trade Equity Curve dataset (CLEAN 2020-2026).

Auto-discovers ALL 24 assets in `data/parquet/market=*/source=*/symbol=*`:
  - crypto    (7): BTCUSD, ETHUSD, XRPUSD, DOGEUSDT, TRXUSD, DASHUSD, ZECUSD (0.08% fee)
  - forex     (7): AUDUSD, EURUSD, GBPUSD, NZDUSD, USDCAD, USDCHF, USDJPY  (0.01% fee)
  - commodity (5): NATGAS, UKOIL, USOIL, XAGUSD, XAUUSD                    (0.02% fee)
  - index     (5): DE40, NDX100, SPX500, UK100, US30                       (0.02% fee)

Lean 6 Champion Setups (Exp 31 — 32,029-config clean 2020-2026 sweep; pruned flats/double_pinch/kumobo_mid):
  - `tk_cross_kumo`: Sanyaku Kouten (TK cross outside cloud + Chikou aligned) + No-Chop40 + HTF non-opposing, SL=1.5 ATR
  - `futsqueeze`   : Future +26 Kumo Squeeze < 0.35 ATR + Sanyaku==3 + WMA(200) + No-Chop40, SL=Kumo edge
  - `futtwist`     : Future +26 Kumo Twist + Price Outside Cloud + WMA(200) + HTF non-opposing, SL=1.5 ATR
  - `all5_align`   : Unanimous 5-element ignition + WMA(200) + HTF non-opposing, SL=Kumo edge
  - `dbl_ichi`     : Double-Layer Ichimoku (cross displaced SpanB2) + WMA(200) + No-Chop40 + HTF non-opposing, SL=Kumo edge
  - `kumobo_base`  : KumoBO MID [0.5, 1.2) ATR + WMA(200) + HTF non-opposing, SL=1.5 ATR

Lean 4 Exits (pruned kijun_trail):
  - `wma100_trail`, `2stage_near_4r`, `kumo_trail`, `kumo_near`

Strictly causal, >= 2020-01-01, with gap/jump/positive-price guards inside simulation.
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

from trade_analysis.ichimoku_exits import (
    _compute_ichimoku_and_atr,
    _compute_kumo_closed,
    _compute_wma_series,
    simulate_position,
)
from trade_web.config import DATA_DIR, TIMEFRAMES

EVENTS_DIR = DATA_DIR / "events"
NATIVE_TFS: tuple[str, ...] = ("15m", "1h", "4h", "1d", "1w")
DATA_START_SQL = "2020-01-01 00:00:00"
MAX_GAP_SEC: dict[str, int] = {
    "15m": 7 * 86400,
    "1h": 7 * 86400,
    "4h": 7 * 86400,
    "1d": 14 * 86400,
    "1w": 35 * 86400,
}
MAX_BARS_BY_TF: dict[str, int] = {
    "15m": 250000,
    "1h": 140000,
    "4h": 60000,
    "1d": 20000,
    "1w": 5000,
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
SETUPS: tuple[str, ...] = ("tk_cross_kumo", "futsqueeze", "futtwist", "all5_align", "dbl_ichi", "kumobo_base")
EXITS: tuple[str, ...] = ("wma100_trail", "2stage_near_4r", "kumo_trail", "kumo_near")


def equity_report_path(tf: str = "4h") -> Path:
    if tf in NATIVE_TFS:
        return EVENTS_DIR / f"equity_curves_{tf}.json"
    return EVENTS_DIR / "equity_curves.json"


def _discover_assets() -> list[tuple[str, str, str]]:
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


def _is_clean_bar(
    market: str,
    tf: str,
    t_a: list[int],
    o_a: list[float],
    h_a: list[float],
    l_a: list[float],
    c_a: list[float],
    atr: list[float],
    idx: int,
    max_gap: int,
) -> bool:
    if idx < 80 or idx >= len(t_a) - 3:
        return False
    if (t_a[idx + 1] - t_a[idx]) > max_gap:
        return False
    a = atr[idx]
    if not (math.isfinite(a) and a > 0 and c_a[idx] > 0 and o_a[idx + 1] > 0 and l_a[idx] > 0):
        return False
    if a / c_a[idx] < MIN_ATR_PCT_BY_MARKET.get(market, 0.0005):
        return False
    if tf in ("15m", "1h", "4h") and market != "crypto" and c_a[idx - 1] > 0:
        if abs(c_a[idx] / c_a[idx - 1] - 1.0) > 0.12:
            return False
    if sum(1 for j in range(idx - 19, idx + 1) if h_a[j] <= l_a[j] or c_a[j] <= 0 or l_a[j] <= 0) >= 2:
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
    tf_dir, _ = TIMEFRAMES[tf]
    lim = MAX_BARS_BY_TF.get(tf, 60000)
    max_gap = MAX_GAP_SEC[tf]
    jump_guard = 0.15 if (tf in ("15m", "1h", "4h") and market != "crypto") else None
    pq = f"{DATA_DIR}/parquet/market={market}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
    try:
        rows = con.execute(
            f"SELECT epoch(ts)::BIGINT, open, high, low, close FROM ("
            f"SELECT ts, open, high, low, close FROM read_parquet('{pq}') "
            f"WHERE ts >= TIMESTAMP '{DATA_START_SQL}' "
            f"ORDER BY ts DESC LIMIT {lim}"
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
    fee = FEE_BY_MARKET.get(market, 0.08)
    ind = _compute_ichimoku_and_atr(h_a, l_a, c_a)
    ind["wma100"] = _compute_wma_series(c_a, 100)
    tk, kj, sa, sb, atr = ind["tenkan"], ind["kijun"], ind["span_a"], ind["span_b"], ind["atr"]
    wma200 = _compute_wma_series(c_a, 200) if tf != "1w" else [math.nan] * n

    # Precompute cumulative cloud flips for O(1) No-Chop40
    flip_pref = [0] * (n + 1)
    pk_s = 0
    for j in range(n):
        f_inc = 0
        if math.isfinite(sa[j]) and math.isfinite(sb[j]):
            cs = 1 if sa[j] >= sb[j] else -1
            if pk_s != 0 and cs != pk_s:
                f_inc = 1
            pk_s = cs
        flip_pref[j + 1] = flip_pref[j] + f_inc

    def _no_chop40(idx: int) -> bool:
        return (flip_pref[idx + 1] - flip_pref[max(0, idx - 40)]) <= 2

    def _wma_ok(idx: int, is_long: bool) -> bool:
        if tf == "1w":
            return True
        w = wma200[idx]
        return math.isfinite(w) and ((c_a[idx] > w) if is_long else (c_a[idx] < w))

    h_ts, h_st = htf_kumo if htf_kumo else ([], [])

    def _htf_non_opp(ts_val: int, is_long: bool) -> bool:
        if not h_ts:
            return True
        hi = bisect.bisect_right(h_ts, int(ts_val)) - 1
        if hi < 0:
            return True
        s = h_st[hi]
        return not ((is_long and s == -1) or ((not is_long) and s == 1))

    def _kstate(idx: int) -> int:
        if not (math.isfinite(sa[idx]) and math.isfinite(sb[idx])):
            return 0
        if c_a[idx] > max(sa[idx], sb[idx]):
            return 1
        if c_a[idx] < min(sa[idx], sb[idx]):
            return -1
        return 0

    def _run_exits(
        ei: int, ep: float, is_long: bool, sl: float, max_hold: int = 150, immediate_trail: bool = False
    ) -> dict[str, list[float]] | None:
        out: dict[str, list[float]] = {}
        for em in EXITS:
            p = simulate_position(
                t_a, h_a, l_a, c_a, ind, ei, ep, is_long, sl, em,
                max_hold_bars=max_hold, fee_pct_rt=fee, immediate_trail=immediate_trail,
                max_gap_sec=max_gap, jump_guard_pct=jump_guard,
            )
            if not p:
                return None
            out[em] = [round(p["rNet"], 3), int(p["exitTime"]), round(p["exitPrice"], 5), round(p["maeR"], 3)]
        return out

    trades: list[dict[str, Any]] = []

    def _push(kind: str, ts_in: int, is_long: bool, ep: float, ex: dict[str, list[float]]) -> None:
        trades.append({
            "m": market, "s": sym, "tf": tf, "k": kind,
            "t": int(ts_in), "d": 1 if is_long else 0,
            "ep": round(float(ep), 5), "e": ex,
        })

    # Precompute Layer-2 SpanB2 displaced for dbl_ichi
    h2 = [
        max(tk[j], kj[j], sa[j], sb[j]) if all(math.isfinite(x) for x in (tk[j], kj[j], sa[j], sb[j])) else math.nan
        for j in range(n)
    ]
    l2 = [
        min(tk[j], kj[j], sa[j], sb[j]) if all(math.isfinite(x) for x in (tk[j], kj[j], sa[j], sb[j])) else math.nan
        for j in range(n)
    ]
    sb2_disp = [math.nan] * n
    first_ok = next((j for j in range(n) if math.isfinite(h2[j])), -1)
    if first_ok != -1 and n - first_ok > 80:
        dq_mx: deque[int] = deque()
        dq_mn: deque[int] = deque()
        sb2_raw = [math.nan] * n
        for j in range(first_ok, n):
            while dq_mx and h2[dq_mx[-1]] <= h2[j]:
                dq_mx.pop()
            dq_mx.append(j)
            if dq_mx[0] <= j - 52:
                dq_mx.popleft()
            while dq_mn and l2[dq_mn[-1]] >= l2[j]:
                dq_mn.pop()
            dq_mn.append(j)
            if dq_mn[0] <= j - 52:
                dq_mn.popleft()
            if j >= first_ok + 51:
                sb2_raw[j] = 0.5 * (h2[dq_mx[0]] + l2[dq_mn[0]])
        for j in range(disp, n):
            sb2_disp[j] = sb2_raw[j - disp]

    last_ex = {k: -1 for k in SETUPS}
    prev_all5 = 0

    for i in range(80, n - 5):
        if not _is_clean_bar(market, tf, t_a, o_a, h_a, l_a, c_a, atr, i, max_gap):
            continue
        if not all(math.isfinite(x) for x in (sa[i], sb[i], sa[i - 1], sb[i - 1], tk[i], kj[i], tk[i - 1], kj[i - 1])):
            continue
        ks = _kstate(i)
        if ks == 0:
            prev_all5 = 0
            continue
        ksp = _kstate(i - 1)
        a = atr[i]
        hi_k = max(sa[i], sb[i])
        lo_k = min(sa[i], sb[i])
        k_thick = (hi_k - lo_k) / a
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
        sl_k = (lo_k - 0.1 * a) if is_long else (hi_k + 0.1 * a)
        risk_k = abs(ep - sl_k)
        sl_k_ok = ((is_long and sl_k < ep) or ((not is_long) and sl_k > ep)) and (0.25 * a <= risk_k <= 8.0 * a)

        w_ok = _wma_ok(i, is_long)
        nc_ok = _no_chop40(i)
        htf_ok = _htf_non_opp(ts_in, is_long)

        # 1) tk_cross_kumo (Sanyaku Kouten): No-Chop40 + HTF non-opposing, SL=1.5 ATR
        tk_up = tk[i - 1] <= kj[i - 1] and tk[i] > kj[i] and ks == 1 and c_a[i] > h_a[i - disp]
        tk_dn = tk[i - 1] >= kj[i - 1] and tk[i] < kj[i] and ks == -1 and c_a[i] < l_a[i - disp]
        if (tk_up or tk_dn) and nc_ok and htf_ok and ts_in > last_ex["tk_cross_kumo"]:
            ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["tk_cross_kumo"] = ex["kumo_trail"][1]
                _push("tk_cross_kumo", ts_in, is_long, ep, ex)

        # 2) futsqueeze: Future squeeze < 0.35 + Sanyaku==3 + WMA200 + No-Chop40, SL=Kumo edge
        if pfthick >= 0.35 and fthick < 0.35 and w_ok and nc_ok and sl_k_ok and ts_in > last_ex["futsqueeze"]:
            tk_al = (tk[i] > kj[i]) if is_long else (tk[i] < kj[i])
            ch_al = (c_a[i] > h_a[i - disp]) if is_long else (c_a[i] < l_a[i - disp])
            if tk_al and ch_al:
                ex = _run_exits(i + 1, ep, is_long, sl_k, max_hold=150)
                if ex:
                    last_ex["futsqueeze"] = ex["kumo_trail"][1]
                    _push("futsqueeze", ts_in, is_long, ep, ex)

        # 3) futtwist: Future Twist + Price Outside Cloud + WMA200 + HTF non-opposing, SL=1.5 ATR
        tw_up = pfsa <= pfsb and fsa > fsb and ks == 1
        tw_dn = pfsa >= pfsb and fsa < fsb and ks == -1
        if (tw_up or tw_dn) and w_ok and htf_ok and ts_in > last_ex["futtwist"]:
            ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["futtwist"] = ex["kumo_trail"][1]
                _push("futtwist", ts_in, is_long, ep, ex)

        # 4) all5_align: Unanimous 5-element ignition + WMA200 + HTF non-opposing, SL=Kumo edge
        l5 = (ks == 1 and tk[i] > kj[i] and c_a[i] > tk[i] and fsa > fsb and c_a[i] > h_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] > max(sa[i - disp], sb[i - disp]))
        s5 = (ks == -1 and tk[i] < kj[i] and c_a[i] < tk[i] and fsa < fsb and c_a[i] < l_a[i - disp] and math.isfinite(sa[i - disp]) and math.isfinite(sb[i - disp]) and c_a[i] < min(sa[i - disp], sb[i - disp]))
        c5 = 1 if l5 else (-1 if s5 else 0)
        if c5 != 0 and c5 != prev_all5 and w_ok and htf_ok and sl_k_ok and ts_in > last_ex["all5_align"]:
            ex = _run_exits(i + 1, ep, c5 == 1, sl_k, max_hold=200, immediate_trail=True)
            if ex:
                last_ex["all5_align"] = ex["kumo_trail"][1]
                _push("all5_align", ts_in, c5 == 1, ep, ex)
        prev_all5 = c5

        # 5) dbl_ichi: Layer-2 SpanB2 cross + ALL3 (WMA200 + No-Chop40 + HTF non-opposing), SL=Kumo edge
        if i >= 110 and math.isfinite(sb2_disp[i]) and math.isfinite(sb2_disp[i - 1]) and ts_in > last_ex["dbl_ichi"]:
            up = c_a[i - 1] <= sb2_disp[i - 1] and c_a[i] > sb2_disp[i] and ks == 1
            dn = c_a[i - 1] >= sb2_disp[i - 1] and c_a[i] < sb2_disp[i] and ks == -1
            if (up or dn) and w_ok and nc_ok and htf_ok and sl_k_ok:
                ex = _run_exits(i + 1, ep, up, sl_k, max_hold=200, immediate_trail=True)
                if ex:
                    last_ex["dbl_ichi"] = ex["kumo_trail"][1]
                    _push("dbl_ichi", ts_in, up, ep, ex)

        # 6) kumobo_base: KumoBO MID [0.5, 1.2) ATR + WMA200 + HTF non-opposing, SL=1.5 ATR
        if ksp != ks and 0.5 <= k_thick < 1.2 and w_ok and htf_ok and ts_in > last_ex["kumobo_base"]:
            ex = _run_exits(i + 1, ep, is_long, sl15, max_hold=150)
            if ex:
                last_ex["kumobo_base"] = ex["kumo_trail"][1]
                _push("kumobo_base", ts_in, is_long, ep, ex)

    return trades


def run_equity_builder(tfs: tuple[str, ...] = NATIVE_TFS) -> dict[str, Any]:
    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit = '512MB'")

    assets = _discover_assets()
    asset_markets: dict[str, str] = {sym: mkt for mkt, _, sym in assets}
    kumo_cache: dict[tuple[str, str], tuple[list[int], list[int]]] = {}
    for mkt, src, sym in assets:
        for htf in ("1h", "4h", "1d", "1w"):
            tf_dir, tf_sec = TIMEFRAMES[htf]
            pq = f"{DATA_DIR}/parquet/market={mkt}/source={src}/symbol={sym}/timeframe={tf_dir}/**/*.parquet"
            try:
                rows = con.execute(
                    f"SELECT epoch(ts)::BIGINT, high, low, close FROM read_parquet('{pq}') "
                    f"WHERE ts >= TIMESTAMP '{DATA_START_SQL}' ORDER BY ts ASC"
                ).fetchall()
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
            "setups": list(SETUPS),
            "exits": list(EXITS),
            "tfs": list(NATIVE_TFS),
            "feeNote": "Clean 2020-2026 (gap/jump guarded) · Crypto 0.08% · FX 0.01% · Cmd/Idx 0.02% · 6 lean champs & 4 exits (Exp 31)",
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
