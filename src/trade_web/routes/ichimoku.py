"""Ichimoku strategy object endpoints powered by the C++ engine."""

from __future__ import annotations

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
