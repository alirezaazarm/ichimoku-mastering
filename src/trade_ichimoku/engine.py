"""Python ctypes wrapper for the compiled C++ Ichimoku strategy engine."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any

_SO_PATH = Path(__file__).resolve().parent / "libichimoku.so"

LINE_TYPE_NAMES: dict[int, str] = {
    0: "tenkan",
    1: "kijun",
    2: "span_b",
    3: "span_a",
    4: "bermuda_edge",
}

OBJ_KIND_NAMES: dict[int, str] = {
    0: "flat",
    1: "tip",
    2: "bermuda",
}

_LINE_BITS: dict[str, int] = {
    "tenkan": 1,
    "blue": 1,
    "kijun": 2,
    "red": 2,
    "span_b": 4,
    "yellow": 4,
    "span_a": 8,
    "green": 8,
}


class LevelRecord(ctypes.Structure):
    _fields_ = [
        ("line_type", ctypes.c_int32),
        ("start_idx", ctypes.c_int32),
        ("end_idx", ctypes.c_int32),
        ("touch_idx", ctypes.c_int32),
        ("peak_idx", ctypes.c_int32),
        ("run_len", ctypes.c_int32),
        ("mitigated", ctypes.c_int32),
        ("is_long", ctypes.c_int32),
        ("price", ctypes.c_double),
        ("pen_pct", ctypes.c_double),
        ("max_r", ctypes.c_double),
        ("sl_price", ctypes.c_double),
        ("tp_price", ctypes.c_double),
    ]


class BermudaRecord(ctypes.Structure):
    _fields_ = [
        ("start_idx", ctypes.c_int32),
        ("end_idx", ctypes.c_int32),
        ("touch_idx", ctypes.c_int32),
        ("mitigated", ctypes.c_int32),
        ("is_bullish", ctypes.c_int32),
        ("cloud_len", ctypes.c_int32),
        ("low_price", ctypes.c_double),
        ("high_price", ctypes.c_double),
    ]


class EventRecord(ctypes.Structure):
    _fields_ = [
        ("obj_kind", ctypes.c_int32),
        ("line_type", ctypes.c_int32),
        ("start_idx", ctypes.c_int32),
        ("end_idx", ctypes.c_int32),
        ("approach_idx", ctypes.c_int32),
        ("exact_touch_idx", ctypes.c_int32),
        ("run_len", ctypes.c_int32),
        ("flat_ord_in_cloud", ctypes.c_int32),
        ("cloud_bullish", ctypes.c_int32),
        ("approached", ctypes.c_int32),
        ("exact_touched", ctypes.c_int32),
        ("is_long", ctypes.c_int32),
        ("is_censored", ctypes.c_int32),
        ("kumo_state", ctypes.c_int32),
        ("age_bars", ctypes.c_int32),
        ("horizon_end_idx", ctypes.c_int32),
        ("price", ctypes.c_double),
        ("zone_other_edge", ctypes.c_double),
        ("atr_ref", ctypes.c_double),
        ("atr_pct", ctypes.c_double),
        ("atr_regime_pct", ctypes.c_double),
        ("cloud_area_atr", ctypes.c_double),
        ("cloud_signed_atr", ctypes.c_double),
        ("dist_to_kumo_atr", ctypes.c_double),
        ("max_dist_before_atr", ctypes.c_double),
        ("approach_vel_3_atr", ctypes.c_double),
        ("approach_vel_10_atr", ctypes.c_double),
        ("mae_touch_bar_atr", ctypes.c_double),
        ("mae_atr", ctypes.c_double),
        ("mfe_atr", ctypes.c_double),
        ("mfe_short_atr", ctypes.c_double),
        ("pen_pct", ctypes.c_double),
        ("barrier_hit_1atr", ctypes.c_double),
        ("barrier_hit_15atr", ctypes.c_double),
    ]


_lib: ctypes.CDLL | None = None


def _get_lib() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        if not _SO_PATH.exists():
            raise RuntimeError(f"Compiled engine not found at {_SO_PATH}. Run `make build`.")
        lib = ctypes.CDLL(str(_SO_PATH))
        lib.compute_ichimoku_flats.argtypes = [
            ctypes.POINTER(ctypes.c_double),  # high
            ctypes.POINTER(ctypes.c_double),  # low
            ctypes.c_int32,                   # n
            ctypes.c_int32,                   # tenkan_p
            ctypes.c_int32,                   # kijun_p
            ctypes.c_int32,                   # span_b_p
            ctypes.c_int32,                   # displacement
            ctypes.c_int32,                   # line_mask
            ctypes.c_int32,                   # min_len
            ctypes.c_double,                  # tol_rel
            ctypes.c_double,                  # max_pen_pct
            ctypes.c_double,                  # min_r
            ctypes.POINTER(LevelRecord),      # out_buf
            ctypes.c_int32,                   # max_out
        ]
        lib.compute_ichimoku_flats.restype = ctypes.c_int32

        lib.compute_ichimoku_tips.argtypes = [
            ctypes.POINTER(ctypes.c_double),  # high
            ctypes.POINTER(ctypes.c_double),  # low
            ctypes.c_int32,                   # n
            ctypes.c_int32,                   # tenkan_p
            ctypes.c_int32,                   # kijun_p
            ctypes.c_int32,                   # span_b_p
            ctypes.c_int32,                   # displacement
            ctypes.c_int32,                   # line_mask
            ctypes.c_double,                  # max_pen_pct
            ctypes.c_double,                  # min_r
            ctypes.POINTER(LevelRecord),      # out_buf
            ctypes.c_int32,                   # max_out
        ]
        lib.compute_ichimoku_tips.restype = ctypes.c_int32

        lib.compute_ichimoku_bermudas.argtypes = [
            ctypes.POINTER(ctypes.c_double),  # high
            ctypes.POINTER(ctypes.c_double),  # low
            ctypes.c_int32,                   # n
            ctypes.c_int32,                   # tenkan_p
            ctypes.c_int32,                   # kijun_p
            ctypes.c_int32,                   # span_b_p
            ctypes.c_int32,                   # displacement
            ctypes.c_int32,                   # include_touched
            ctypes.POINTER(BermudaRecord),    # out_buf
            ctypes.c_int32,                   # max_out
        ]
        lib.compute_ichimoku_bermudas.restype = ctypes.c_int32

        lib.compute_ichimoku_events.argtypes = [
            ctypes.POINTER(ctypes.c_double),  # high
            ctypes.POINTER(ctypes.c_double),  # low
            ctypes.POINTER(ctypes.c_double),  # close
            ctypes.c_int32,                   # n
            ctypes.c_int32,                   # tenkan_p
            ctypes.c_int32,                   # kijun_p
            ctypes.c_int32,                   # span_b_p
            ctypes.c_int32,                   # displacement
            ctypes.c_int32,                   # include_mask
            ctypes.c_int32,                   # line_mask
            ctypes.c_int32,                   # min_flat_len
            ctypes.c_int32,                   # atr_period
            ctypes.c_double,                  # tol_atr
            ctypes.c_int32,                   # horizon_bars
            ctypes.POINTER(EventRecord),      # out_buf
            ctypes.c_int32,                   # max_out
        ]
        lib.compute_ichimoku_events.restype = ctypes.c_int32

        lib.resolve_barriers_1m.argtypes = [
            ctypes.POINTER(ctypes.c_int64),   # ts_1m
            ctypes.POINTER(ctypes.c_double),  # high_1m
            ctypes.POINTER(ctypes.c_double),  # low_1m
            ctypes.c_int32,                   # n_1m
            ctypes.POINTER(ctypes.c_int64),   # ev_start_ts
            ctypes.POINTER(ctypes.c_int64),   # ev_end_ts
            ctypes.POINTER(ctypes.c_double),  # ev_entry
            ctypes.POINTER(ctypes.c_double),  # ev_atr
            ctypes.POINTER(ctypes.c_int32),   # ev_is_long
            ctypes.c_int32,                   # n_ev
            ctypes.POINTER(ctypes.c_int32),   # done1
            ctypes.POINTER(ctypes.c_double),  # res1
            ctypes.POINTER(ctypes.c_int32),   # done15
            ctypes.POINTER(ctypes.c_double),  # res15
            ctypes.POINTER(ctypes.c_double),  # mae_out
            ctypes.POINTER(ctypes.c_double),  # mfe_out
            ctypes.POINTER(ctypes.c_int32),   # touched_out
        ]
        lib.resolve_barriers_1m.restype = None

        lib.compute_ichimoku_flats_atr.argtypes = [
            ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_double,
            ctypes.c_double, ctypes.c_double, ctypes.POINTER(LevelRecord), ctypes.c_int32,
        ]
        lib.compute_ichimoku_flats_atr.restype = ctypes.c_int32

        lib.compute_ichimoku_tips_atr.argtypes = [
            ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            ctypes.c_int32, ctypes.c_int32, ctypes.c_double,
            ctypes.c_double, ctypes.c_double, ctypes.POINTER(LevelRecord), ctypes.c_int32,
        ]
        lib.compute_ichimoku_tips_atr.restype = ctypes.c_int32

        lib.compute_ichimoku_bermudas_atr.argtypes = [
            ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            ctypes.c_int32, ctypes.c_int32, ctypes.c_double,
            ctypes.POINTER(BermudaRecord), ctypes.c_int32,
        ]
        lib.compute_ichimoku_bermudas_atr.restype = ctypes.c_int32
        _lib = lib
    return _lib


def _build_line_mask(lines: tuple[str, ...]) -> int:
    mask = 0
    for name in lines:
        mask |= _LINE_BITS.get(name.strip().lower(), 0)
    return mask


def _serialize_records(
    buf: ctypes.Array[LevelRecord],
    count: int,
    times: list[int],
    tf_sec: int,
) -> list[dict[str, Any]]:
    n = len(times)
    last_ts = times[-1]

    def _idx_to_ts(idx: int) -> int:
        if idx < n:
            return int(times[idx])
        return int(last_ts + (idx - (n - 1)) * tf_sec)

    results: list[dict[str, Any]] = []
    for k in range(count):
        r = buf[k]
        mitigated = bool(r.mitigated)
        touch_ts = int(times[r.touch_idx]) if mitigated and 0 <= r.touch_idx < n else None
        peak_ts = int(times[r.peak_idx]) if mitigated and 0 <= r.peak_idx < n else touch_ts
        results.append(
            {
                "line": LINE_TYPE_NAMES.get(r.line_type, "span_b"),
                "startTime": _idx_to_ts(r.start_idx),
                "endTime": _idx_to_ts(r.end_idx),
                "touchTime": touch_ts,
                "peakTime": peak_ts,
                "runLen": int(r.run_len),
                "mitigated": mitigated,
                "isLong": bool(r.is_long),
                "price": float(r.price),
                "slPrice": float(r.sl_price),
                "tpPrice": float(r.tp_price),
                "penPct": round(float(r.pen_pct), 3),
                "maxR": round(float(r.max_r), 2),
            }
        )
    return results


def extract_flats(
    times: list[int],
    highs: list[float],
    lows: list[float],
    tf_sec: int,
    *,
    closes: list[float] | None = None,
    lines: tuple[str, ...] = ("span_b",),
    min_len: int = 25,
    tol_rel: float = 0.0,
    tol_atr: float = 0.0,
    atr_period: int = 14,
    max_pen_pct: float = 1.0,
    min_r: float = 0.0,
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    displacement: int = 26,
    max_out: int = 50000,
) -> list[dict[str, Any]]:
    """Compute Ichimoku constant-price flats and their post-touch Max-R in C++."""
    n = len(times)
    line_mask = _build_line_mask(lines)
    if n == 0 or line_mask == 0:
        return []

    high_arr = (ctypes.c_double * n)(*highs)
    low_arr = (ctypes.c_double * n)(*lows)
    out_buf = (LevelRecord * max_out)()

    if tol_atr > 0.0 and closes is not None and len(closes) == n:
        close_arr = (ctypes.c_double * n)(*closes)
        count = _get_lib().compute_ichimoku_flats_atr(
            high_arr, low_arr, close_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            line_mask, max(1, int(min_len)), max(1, int(atr_period)), float(tol_atr),
            float(max_pen_pct), max(0.0, float(min_r)),
            out_buf, max_out,
        )
    else:
        count = _get_lib().compute_ichimoku_flats(
            high_arr, low_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            line_mask, max(1, int(min_len)), max(0.0, float(tol_rel)),
            float(max_pen_pct), max(0.0, float(min_r)),
            out_buf, max_out,
        )
    return _serialize_records(out_buf, count, times, tf_sec)


def extract_tips(
    times: list[int],
    highs: list[float],
    lows: list[float],
    tf_sec: int,
    *,
    closes: list[float] | None = None,
    lines: tuple[str, ...] = ("span_b",),
    tol_atr: float = 0.0,
    atr_period: int = 14,
    max_pen_pct: float = 1.0,
    min_r: float = 0.0,
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    displacement: int = 26,
    max_out: int = 50000,
) -> list[dict[str, Any]]:
    """Compute absolute interior cloud-switch Ichimoku tips and their Max-R in C++."""
    n = len(times)
    line_mask = _build_line_mask(lines)
    if n == 0 or line_mask == 0:
        return []

    high_arr = (ctypes.c_double * n)(*highs)
    low_arr = (ctypes.c_double * n)(*lows)
    out_buf = (LevelRecord * max_out)()

    if tol_atr > 0.0 and closes is not None and len(closes) == n:
        close_arr = (ctypes.c_double * n)(*closes)
        count = _get_lib().compute_ichimoku_tips_atr(
            high_arr, low_arr, close_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            line_mask, max(1, int(atr_period)), float(tol_atr),
            float(max_pen_pct), max(0.0, float(min_r)),
            out_buf, max_out,
        )
    else:
        count = _get_lib().compute_ichimoku_tips(
            high_arr, low_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            line_mask, float(max_pen_pct), max(0.0, float(min_r)),
            out_buf, max_out,
        )
    return _serialize_records(out_buf, count, times, tf_sec)


def extract_bermudas(
    times: list[int],
    highs: list[float],
    lows: list[float],
    tf_sec: int,
    *,
    closes: list[float] | None = None,
    include_touched: bool = False,
    tol_atr: float = 0.0,
    atr_period: int = 14,
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    displacement: int = 26,
    max_out: int = 20000,
) -> list[dict[str, Any]]:
    """Compute untouched (or all formed & later-touched) Kumo cloud Bermudas in C++."""
    n = len(times)
    if n == 0:
        return []

    last_ts = times[-1]

    def _idx_to_ts(idx: int) -> int:
        if idx < n:
            return int(times[idx])
        return int(last_ts + (idx - (n - 1)) * tf_sec)

    high_arr = (ctypes.c_double * n)(*highs)
    low_arr = (ctypes.c_double * n)(*lows)
    out_buf = (BermudaRecord * max_out)()

    if tol_atr > 0.0 and closes is not None and len(closes) == n:
        close_arr = (ctypes.c_double * n)(*closes)
        count = _get_lib().compute_ichimoku_bermudas_atr(
            high_arr, low_arr, close_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            1 if include_touched else 0,
            max(1, int(atr_period)), float(tol_atr),
            out_buf, max_out,
        )
    else:
        count = _get_lib().compute_ichimoku_bermudas(
            high_arr, low_arr, n,
            tenkan_p, kijun_p, span_b_p, displacement,
            1 if include_touched else 0,
            out_buf, max_out,
        )

    results: list[dict[str, Any]] = []
    for k in range(count):
        r = out_buf[k]
        mitigated = bool(r.mitigated)
        touch_ts = int(times[r.touch_idx]) if mitigated and 0 <= r.touch_idx < n else None
        results.append(
            {
                "startTime": _idx_to_ts(r.start_idx),
                "endTime": _idx_to_ts(r.end_idx),
                "touchTime": touch_ts,
                "mitigated": mitigated,
                "isBullish": bool(r.is_bullish),
                "cloudLen": int(r.cloud_len),
                "lowPrice": float(r.low_price),
                "highPrice": float(r.high_price),
            }
        )
    return results


def extract_events(
    times: list[int],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    tf_sec: int,
    *,
    include: tuple[str, ...] = ("flat", "tip", "bermuda"),
    lines: tuple[str, ...] = ("tenkan", "kijun", "span_b", "span_a"),
    min_flat_len: int = 2,
    atr_period: int = 14,
    tol_atr: float = 0.35,
    horizon_bars: int = 100,
    tenkan_p: int = 9,
    kijun_p: int = 26,
    span_b_p: int = 52,
    displacement: int = 26,
    max_out: int = 200000,
) -> list[dict[str, Any]]:
    """Extract ATR-normalized Phase 1 events (Flats, Tips, Bermudas) with zero survivorship bias."""
    n = len(times)
    if n == 0:
        return []
    inc_mask = 0
    for k in include:
        kl = k.strip().lower()
        if kl.startswith("flat"):
            inc_mask |= 1
        elif kl.startswith("tip"):
            inc_mask |= 2
        elif kl.startswith("bermuda"):
            inc_mask |= 4
    line_mask = _build_line_mask(lines)
    if inc_mask == 0 or line_mask == 0:
        return []

    last_ts = times[-1]

    def _idx_to_ts(idx: int) -> int:
        if idx < 0:
            return int(times[0])
        if idx < n:
            return int(times[idx])
        return int(last_ts + (idx - (n - 1)) * tf_sec)

    high_arr = (ctypes.c_double * n)(*highs)
    low_arr = (ctypes.c_double * n)(*lows)
    close_arr = (ctypes.c_double * n)(*closes)
    out_buf = (EventRecord * max_out)()

    count = _get_lib().compute_ichimoku_events(
        high_arr, low_arr, close_arr, n,
        tenkan_p, kijun_p, span_b_p, displacement,
        inc_mask, line_mask, max(2, int(min_flat_len)),
        max(1, int(atr_period)), max(0.0, float(tol_atr)),
        max(1, int(horizon_bars)),
        out_buf, max_out,
    )

    results: list[dict[str, Any]] = []
    for k in range(count):
        r = out_buf[k]
        approached = bool(r.approached)
        results.append(
            {
                "objKind": OBJ_KIND_NAMES.get(r.obj_kind, "flat"),
                "line": LINE_TYPE_NAMES.get(r.line_type, "span_b"),
                "startIdx": int(r.start_idx),
                "endIdx": int(r.end_idx),
                "approachIdx": int(r.approach_idx) if approached else -1,
                "horizonEndIdx": int(r.horizon_end_idx),
                "startTime": _idx_to_ts(r.start_idx),
                "endTime": _idx_to_ts(r.end_idx),
                "approachTime": int(times[r.approach_idx]) if approached and 0 <= r.approach_idx < n else None,
                "exactTouchTime": int(times[r.exact_touch_idx]) if r.exact_touched and 0 <= r.exact_touch_idx < n else None,
                "horizonEndTime": int(times[r.horizon_end_idx]) if 0 <= r.horizon_end_idx < n else int(last_ts),
                "runLen": int(r.run_len),
                "flatOrdInCloud": int(r.flat_ord_in_cloud),
                "cloudBullish": bool(r.cloud_bullish),
                "approached": approached,
                "exactTouched": bool(r.exact_touched),
                "isNearMiss": bool(approached and not r.exact_touched),
                "isLong": bool(r.is_long),
                "isCensored": bool(r.is_censored),
                "kumoState": int(r.kumo_state),
                "ageBars": int(r.age_bars),
                "price": float(r.price),
                "zoneOtherEdge": float(r.zone_other_edge),
                "atrRef": float(r.atr_ref),
                "atrPct": round(float(r.atr_pct), 4),
                "atrRegimePct": round(float(r.atr_regime_pct), 4),
                "cloudAreaAtr": round(float(r.cloud_area_atr), 4),
                "cloudSignedAtr": round(float(r.cloud_signed_atr), 4),
                "distToKumoAtr": round(float(r.dist_to_kumo_atr), 4),
                "maxDistBeforeAtr": round(float(r.max_dist_before_atr), 4),
                "approachVel3Atr": round(float(r.approach_vel_3_atr), 4),
                "approachVel10Atr": round(float(r.approach_vel_10_atr), 4),
                "maeTouchBarAtr": round(float(r.mae_touch_bar_atr), 4),
                "maeAtr": round(float(r.mae_atr), 4),
                "mfeAtr": round(float(r.mfe_atr), 4),
                "mfeShortAtr": round(float(r.mfe_short_atr), 4),
                "penPct": round(float(r.pen_pct), 4),
                "barrierHit1Atr": float(r.barrier_hit_1atr),
                "barrierHit15Atr": float(r.barrier_hit_15atr),
            }
        )
    return results


def resolve_barriers_1m_batch(
    ts_1m: Any,
    high_1m: Any,
    low_1m: Any,
    n_1m: int,
    ev_start_ts: Any,
    ev_end_ts: Any,
    ev_entry: Any,
    ev_atr: Any,
    ev_is_long: Any,
    n_ev: int,
    done1: Any,
    res1: Any,
    done15: Any,
    res15: Any,
    mae_out: Any,
    mfe_out: Any,
    touched_out: Any,
) -> None:
    """Resolve 1m intra-candle barrier races & MAE/MFE in C++ over a sorted 1m slice."""
    _get_lib().resolve_barriers_1m(
        ts_1m, high_1m, low_1m, n_1m,
        ev_start_ts, ev_end_ts, ev_entry, ev_atr, ev_is_long, n_ev,
        done1, res1, done15, res15, mae_out, mfe_out, touched_out,
    )
