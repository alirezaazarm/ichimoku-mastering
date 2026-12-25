"""Ichimoku strategy object endpoints powered by the C++ engine."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from trade_analysis.equity_curve import equity_report_path
from trade_analysis.ichimoku_exits import compute_chart_positions, exits_report_path
from trade_ichimoku import extract_bermudas, extract_flats, extract_tips

from ..config import TIMEFRAMES
from ..market_repo import fetch_high_low_series, fetch_ohlc_series

router = APIRouter(prefix="/api/ichimoku", tags=["ichimoku"])

_ALLOWED_LINES = {"span_a", "span_b", "tenkan", "kijun", "green", "yellow", "blue", "red"}


def _parse_lines(raw: str) -> tuple[str, ...]:
    selected = tuple(s.strip().lower() for s in raw.split(",") if s.strip().lower() in _ALLOWED_LINES)
    return selected or ("span_b",)


@router.get("/flats")
def get_ichimoku_flats(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    market: str = Query("crypto", min_length=1, max_length=32),
    source: str = Query("bitstamp", min_length=1, max_length=32),
    tf: str = Query("1h"),
    lines: str = Query("span_b", description="Comma-separated: span_b,tenkan,kijun"),
    min_len: int = Query(25, ge=2, le=500),
    pen_pct: float = Query(1.0, ge=0.0, le=100.0),
    min_r: float = Query(0.0, ge=0.0, le=1000.0),
    tol_atr: float = Query(0.0, ge=0.0, le=5.0),
    max_bars: int = Query(150000, ge=500, le=500000),
) -> dict[str, Any]:
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    _, tf_sec = TIMEFRAMES[tf]
    t0 = time.perf_counter()
    try:
        if tol_atr > 0.0:
            times, _o, highs, lows, closes = fetch_ohlc_series(market, source, symbol, tf, max_bars=max_bars)
        else:
            times, highs, lows = fetch_high_low_series(market, source, symbol, tf, max_bars=max_bars)
            closes = None
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    selected = _parse_lines(lines)
    t_cpp = time.perf_counter()
    flats = extract_flats(
        times, highs, lows, tf_sec, closes=closes,
        lines=selected, min_len=min_len, tol_rel=0.0, tol_atr=tol_atr, max_pen_pct=pen_pct, min_r=min_r,
    )
    return {
        "symbol": symbol,
        "market": market,
        "source": source,
        "tf": tf,
        "lines": list(selected),
        "minLen": min_len,
        "penPct": pen_pct,
        "minR": min_r,
        "tolAtr": tol_atr,
        "barsScanned": len(times),
        "count": len(flats),
        "cppMs": round((time.perf_counter() - t_cpp) * 1000.0, 2),
        "computeMs": round((time.perf_counter() - t0) * 1000.0, 2),
        "flats": flats,
    }


@router.get("/tips")
def get_ichimoku_tips(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    market: str = Query("crypto", min_length=1, max_length=32),
    source: str = Query("bitstamp", min_length=1, max_length=32),
    tf: str = Query("1h"),
    lines: str = Query("span_b", description="Comma-separated: span_b,span_a,tenkan,kijun"),
    pen_pct: float = Query(1.0, ge=0.0, le=100.0),
    min_r: float = Query(0.0, ge=0.0, le=1000.0),
    tol_atr: float = Query(0.0, ge=0.0, le=5.0),
    max_bars: int = Query(150000, ge=500, le=500000),
) -> dict[str, Any]:
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    _, tf_sec = TIMEFRAMES[tf]
    t0 = time.perf_counter()
    try:
        if tol_atr > 0.0:
            times, _o, highs, lows, closes = fetch_ohlc_series(market, source, symbol, tf, max_bars=max_bars)
        else:
            times, highs, lows = fetch_high_low_series(market, source, symbol, tf, max_bars=max_bars)
            closes = None
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    selected = _parse_lines(lines)
    t_cpp = time.perf_counter()
    tips = extract_tips(
        times, highs, lows, tf_sec, closes=closes,
        lines=selected, tol_atr=tol_atr, max_pen_pct=pen_pct, min_r=min_r,
    )
    return {
        "symbol": symbol,
        "market": market,
        "source": source,
        "tf": tf,
        "lines": list(selected),
        "penPct": pen_pct,
        "minR": min_r,
        "tolAtr": tol_atr,
        "barsScanned": len(times),
        "count": len(tips),
        "cppMs": round((time.perf_counter() - t_cpp) * 1000.0, 2),
        "computeMs": round((time.perf_counter() - t0) * 1000.0, 2),
        "tips": tips,
    }


@router.get("/bermudas")
def get_ichimoku_bermudas(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    market: str = Query("crypto", min_length=1, max_length=32),
    source: str = Query("bitstamp", min_length=1, max_length=32),
    tf: str = Query("1h"),
    include_touched: bool = Query(False, description="False: untouched only, True: all incl. later-touched"),
    tol_atr: float = Query(0.0, ge=0.0, le=5.0),
    max_bars: int = Query(150000, ge=500, le=500000),
) -> dict[str, Any]:
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    _, tf_sec = TIMEFRAMES[tf]
    t0 = time.perf_counter()
    try:
        if tol_atr > 0.0:
            times, _o, highs, lows, closes = fetch_ohlc_series(market, source, symbol, tf, max_bars=max_bars)
        else:
            times, highs, lows = fetch_high_low_series(market, source, symbol, tf, max_bars=max_bars)
            closes = None
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    t_cpp = time.perf_counter()
    bermudas = extract_bermudas(times, highs, lows, tf_sec, closes=closes, include_touched=include_touched, tol_atr=tol_atr)
    return {
        "symbol": symbol,
        "market": market,
        "source": source,
        "tf": tf,
        "includeTouched": include_touched,
        "tolAtr": tol_atr,
        "barsScanned": len(times),
        "count": len(bermudas),
        "cppMs": round((time.perf_counter() - t_cpp) * 1000.0, 2),
        "computeMs": round((time.perf_counter() - t0) * 1000.0, 2),
        "bermudas": bermudas,
    }


@router.get("/positions")
def get_simulated_positions(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    market: str = Query("crypto", min_length=1, max_length=32),
    source: str = Query("bitstamp", min_length=1, max_length=32),
    tf: str = Query("4h"),
    exit_mode: str = Query("kumo_trail"),
    obj_filter: str = Query("all"),
    sniper_only: bool = Query(False),
    min_len: int = Query(10, ge=2, le=500),
    tol_atr: float = Query(0.0, ge=0.0, le=5.0),
    max_positions: int = Query(250, ge=5, le=500),
    max_bars: int = Query(100000, ge=500, le=100000),
) -> dict[str, Any]:
    """Return live simulated positions (Entry / SL / TP / trailing SL path) for chart overlay."""
    if tf not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    _, tf_sec = TIMEFRAMES[tf]
    t0 = time.perf_counter()
    try:
        times, _o, highs, lows, closes = fetch_ohlc_series(market, source, symbol, tf, max_bars=max_bars)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    htf_kumo = None
    htf_map = {"15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}
    htf = htf_map.get(tf)
    if htf and htf in TIMEFRAMES:
        try:
            ht, _ho, hh, hl, hc = fetch_ohlc_series(market, source, symbol, htf, max_bars=50000)
            if ht:
                from trade_analysis.bermuda_study import _compute_kumo_closed
                htf_kumo = _compute_kumo_closed(ht, hh, hl, hc, TIMEFRAMES[htf][1])
        except Exception:
            htf_kumo = None

    res = compute_chart_positions(
        times, highs, lows, closes, tf_sec,
        opens=_o, exit_mode=exit_mode, obj_filter=obj_filter, sniper_only=sniper_only, min_flat_len=min_len,
        tol_atr=tol_atr, max_positions=max_positions, htf_kumo=htf_kumo,
    )
    return {
        "symbol": symbol,
        "tf": tf,
        "exitMode": exit_mode,
        "objFilter": obj_filter,
        "sniperOnly": sniper_only,
        "computeMs": round((time.perf_counter() - t0) * 1000.0, 1),
        **res,
    }


@router.get("/exits-report")
def get_exits_report() -> dict[str, Any]:
    """Return cached multi-asset Ichimoku dynamic exit comparison report."""
    path = exits_report_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="Exits report not found.")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/equity")
def get_equity_curves(tf: str = Query("4h")) -> dict[str, Any]:
    """Return compact zero-leak trade-by-trade equity curve dataset for requested native timeframe."""
    if tf not in ("15m", "1h", "4h", "1d", "1w"):
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe '{tf}'")
    path = equity_report_path(tf)
    if not path.exists():
        path = equity_report_path("default")
    if not path.exists():
        raise HTTPException(status_code=404, detail="Equity curves not found.")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/tf-combos")
def get_tf_combos_summary() -> dict[str, Any]:
    """Return precomputed 31 TF-subset x 10 setups x 3 exits (930 combos) summary with Floating DD & IS/OOS splits."""
    path = equity_report_path("4h").parent / "tf_combos_summary.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="TF combos summary not found. Run trade_analysis.compare_tf_combos.")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/mtf-sweep")
def get_mtf_sweep_report() -> dict[str, Any]:
    """Return precomputed exhaustive HTF Signal -> LTF Trigger sweep with TRUE Mark-to-Market Floating Equity DD."""
    path = equity_report_path("4h").parent / "mtf_sweep_report.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="MTF sweep report not found. Run trade_analysis.mtf_sweep.")
    return json.loads(path.read_text(encoding="utf-8"))


_MTF_EQ_CACHE: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}


@router.get("/mtf-equity")
def get_mtf_equity(
    htf: str = Query("4h"),
    ltf: str = Query("1h"),
    sig: str = Query("kumobo_base"),
    trig: str = Query("all5"),
    exit_mode: str = Query("kumo_cloud"),
) -> dict[str, Any]:
    """Return exact trade-by-trade equity curve payload for a single HTF->LTF strategy (cached in memory)."""
    key = (htf, ltf, sig, trig, exit_mode)
    if key in _MTF_EQ_CACHE:
        return _MTF_EQ_CACHE[key]
    from trade_analysis.mtf_sweep import compute_mtf_trades_payload

    try:
        payload = compute_mtf_trades_payload(htf, ltf, sig, trig, exit_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if len(_MTF_EQ_CACHE) >= 16:
        _MTF_EQ_CACHE.pop(next(iter(_MTF_EQ_CACHE)))
    _MTF_EQ_CACHE[key] = payload
    return payload


@router.get("/positions-equity")
def get_positions_from_equity(
    symbol: str = Query("BTCUSD", min_length=1, max_length=32),
    mode: str = Query("portfolio"),
    market_filter: str = Query("ALL"),
    asset_filter: str = Query("ALL"),
    tfs: str = Query("4h,1w"),
    setup: str = Query("kumobo_base"),
    exit_mode: str = Query("kumo_trail"),
    overlap: str = Query("per_symbol"),
    htf: str = Query("4h"),
    ltf: str = Query("1h"),
    sig: str = Query("kumobo_base"),
    trig: str = Query("all5"),
    year: str = Query("ALL"),
    month: str = Query("ALL"),
) -> dict[str, Any]:
    """Return exact active Equity setup positions for `symbol` so Chart draws them across ALL timeframes."""
    sym_u = symbol.upper()
    if asset_filter != "ALL" and sym_u != asset_filter.upper():
        return {"symbol": sym_u, "count": 0, "stats": None, "positions": []}

    raw_trades: list[dict[str, Any]] = []
    if mode == "mtf":
        key = (htf, ltf, sig, trig, exit_mode)
        if key not in _MTF_EQ_CACHE:
            from trade_analysis.mtf_sweep import compute_mtf_trades_payload

            try:
                _MTF_EQ_CACHE[key] = compute_mtf_trades_payload(htf, ltf, sig, trig, exit_mode)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if len(_MTF_EQ_CACHE) > 16:
                _MTF_EQ_CACHE.pop(next(iter(_MTF_EQ_CACHE)))
        payload = _MTF_EQ_CACHE[key]
        for tr in payload.get("trades", []):
            if tr["s"].upper() != sym_u:
                continue
            if market_filter != "ALL" and tr.get("m", "crypto") != market_filter:
                continue
            ex = tr.get("e", {}).get(exit_mode)
            if ex:
                raw_trades.append({
                    "t": int(tr["t"]), "exT": int(ex[1]), "ep": float(tr["ep"]), "exP": float(ex[2]),
                    "r": float(ex[0]), "isLong": tr["d"] == 1, "tf": f"{htf}→{ltf}", "kind": f"{sig}→{trig}",
                })
    else:
        tf_list = [t.strip() for t in tfs.split(",") if t.strip() in ("15m", "1h", "4h", "1d", "1w")]
        if not tf_list:
            tf_list = ["4h"]
        for tf in tf_list:
            p = equity_report_path(tf)
            if not p.exists():
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            for tr in d.get("trades", []):
                if tr["s"].upper() != sym_u:
                    continue
                if market_filter != "ALL" and tr.get("m", "crypto") != market_filter:
                    continue
                if setup == "combined":
                    if tr["k"] not in ("kumobo_base", "proj_tips", "bermuda"):
                        continue
                elif tr["k"] != setup:
                    continue
                ex = tr.get("e", {}).get(exit_mode)
                if ex:
                    raw_trades.append({
                        "t": int(tr["t"]), "exT": int(ex[1]), "ep": float(tr["ep"]), "exP": float(ex[2]),
                        "r": float(ex[0]), "isLong": tr["d"] == 1, "tf": tf, "kind": tr["k"],
                    })

    # Enforce exact same non-overlapping rule as Equity tab
    raw_trades.sort(key=lambda x: x["t"])
    last_ex: dict[str, int] = {}
    kept: list[dict[str, Any]] = []
    for tr in raw_trades:
        k = sym_u if (overlap == "per_symbol" or mode == "mtf") else f"{sym_u}|{tr['tf']}"
        if tr["t"] <= last_ex.get(k, -1):
            continue
        last_ex[k] = tr["exT"]
        kept.append(tr)

    # Filter strictly by selected Year / Month (UTC entry time) — exact parity with Equity tab!
    if year != "ALL" or month != "ALL":
        yr_i = int(year) if year != "ALL" and year.isdigit() else None
        mo_i = int(month) if month != "ALL" and month.isdigit() else None
        filtered_kept = []
        for tr in kept:
            dt = datetime.fromtimestamp(tr["t"], tz=timezone.utc)
            if yr_i is not None and dt.year != yr_i:
                continue
            if mo_i is not None and dt.month != mo_i:
                continue
            filtered_kept.append(tr)
        kept = filtered_kept

    positions: list[dict[str, Any]] = []
    wins = 0
    r_sum = 0.0
    best_r = -999.0
    for tr in kept:
        ep = tr["ep"]
        ex_p = tr["exP"]
        r_net = tr["r"]
        is_l = tr["isLong"]
        if r_net > 0:
            wins += 1
        r_sum += r_net
        if r_net > best_r:
            best_r = r_net
        # Reconstruct approximate initial SL price for visual risk box sizing
        move = abs(ex_p - ep)
        if abs(r_net) >= 0.15 and move > 0:
            risk_est = min(ep * 0.18, max(ep * 0.001, move / abs(r_net)))
        else:
            risk_est = ep * 0.015
        sl_p = (ep - risk_est) if is_l else (ep + risk_est)
        positions.append({
            "entryTime": tr["t"],
            "exitTime": tr["exT"],
            "entryPrice": ep,
            "exitPrice": ex_p,
            "initSlPrice": sl_p,
            "tpPrice": None,
            "isLong": is_l,
            "rGross": round(r_net, 3),
            "rNet": round(r_net, 3),
            "tfLabel": tr["tf"],
            "kind": tr["kind"],
            "trail": None,
        })

    n = len(positions)
    stats = {
        "closed": n,
        "winRate": round(100.0 * wins / n, 1) if n else 0.0,
        "avgRGross": round(r_sum / n, 3) if n else 0.0,
        "bestR": round(best_r, 2) if n else 0.0,
        "totalR": round(r_sum, 1) if n else 0.0,
    } if n else None
    return {"symbol": sym_u, "mode": mode, "count": n, "stats": stats, "positions": positions}
