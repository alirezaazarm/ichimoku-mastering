"""Binance Vision historical monthly ZIP archive + live data-api.binance.vision client."""

from __future__ import annotations

import csv
import datetime as dt
import io
import time
import zipfile
from typing import Iterator
import requests

ARCHIVE_BASE = "https://data.binance.vision/data/spot/monthly/klines"
LIVE_API_BASE = "https://data-api.binance.vision/api/v3/klines"
MAX_LIMIT = 1000
DEFAULT_TIMEOUT = 25


def _norm_ts_to_sec(raw_ts: str | int) -> int:
    """Binance switched spot archives from ms (13 digits) to us (16 digits) in 2025."""
    val = int(raw_ts)
    if val >= 10**15:  # microseconds
        return val // 1_000_000
    if val >= 10**12:  # milliseconds
        return val // 1_000
    return val


class BinanceVisionClient:
    def __init__(self, rate_delay: float = 0.2, max_retries: int = 5):
        self.rate_delay = rate_delay
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "trade-data-collector/0.3"})

    def download_monthly_1m(
        self, symbol: str, year: int, month: int
    ) -> list[tuple[int, float, float, float, float]]:
        """Download and parse a single monthly 1m klines ZIP into pure OHLC tuples."""
        url = f"{ARCHIVE_BASE}/{symbol}/1m/{symbol}-1m-{year}-{month:02d}.zip"
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, timeout=DEFAULT_TIMEOUT)
                if resp.status_code == 404:
                    return []
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(min(30.0, 2.0 * attempt))
                    continue
                resp.raise_for_status()
                out: list[tuple[int, float, float, float, float]] = []
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    name = zf.namelist()[0]
                    with zf.open(name) as f:
                        reader = csv.reader(io.TextIOWrapper(f, encoding="utf-8"))
                        for row in reader:
                            if not row or not row[0][0].isdigit():
                                continue
                            out.append(
                                (
                                    _norm_ts_to_sec(row[0]),
                                    float(row[1]),
                                    float(row[2]),
                                    float(row[3]),
                                    float(row[4]),
                                )
                            )
                return out
            except (requests.RequestException, zipfile.BadZipFile, ValueError):
                time.sleep(min(30.0, 2.0 * attempt))
        return []

    def iter_monthly_archives(
        self, symbol: str, start_year: int, start_month: int
    ) -> Iterator[tuple[int, int, list[tuple[int, float, float, float, float]]]]:
        """Yield (year, month, candles) from (start_year, start_month) through previous full month."""
        now = dt.datetime.now(dt.timezone.utc)
        y, m = start_year, start_month
        while (y, m) < (now.year, now.month):
            rows = self.download_monthly_1m(symbol, y, m)
            if rows:
                yield y, m, rows
            if m == 12:
                y, m = y + 1, 1
            else:
                m += 1
            if self.rate_delay > 0:
                time.sleep(self.rate_delay)

    def fetch_live_1m(
        self,
        symbol: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = MAX_LIMIT,
    ) -> list[tuple[int, float, float, float, float]]:
        params: dict[str, str | int] = {"symbol": symbol, "interval": "1m", "limit": min(limit, MAX_LIMIT)}
        if start_ms is not None:
            params["startTime"] = int(start_ms)
        if end_ms is not None:
            params["endTime"] = int(end_ms)

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(LIVE_API_BASE, params=params, timeout=DEFAULT_TIMEOUT)
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(min(30.0, 2.0 * attempt))
                    continue
                resp.raise_for_status()
                raw = resp.json()
                return [
                    (
                        _norm_ts_to_sec(k[0]),
                        float(k[1]),
                        float(k[2]),
                        float(k[3]),
                        float(k[4]),
                    )
                    for k in raw
                ]
            except (requests.RequestException, ValueError, IndexError) as exc:
                last_err = exc
                time.sleep(min(30.0, 2.0 * attempt))
        raise RuntimeError(f"Binance live API failed for {symbol}: {last_err}")

    def iter_live_range(
        self, symbol: str, start_ts: int, end_ts: int
    ) -> Iterator[list[tuple[int, float, float, float, float]]]:
        cursor_ms = int(start_ts) * 1000
        end_ms = int(end_ts) * 1000
        while cursor_ms <= end_ms:
            rows = self.fetch_live_1m(symbol=symbol, start_ms=cursor_ms, end_ms=end_ms, limit=MAX_LIMIT)
            if not rows:
                break
            yield rows
            last_sec = rows[-1][0]
            next_ms = (last_sec + 60) * 1000
            if next_ms <= cursor_ms:
                break
            cursor_ms = next_ms
            if len(rows) < MAX_LIMIT:
                break
            if self.rate_delay > 0:
                time.sleep(self.rate_delay)
