"""Bitfinex public REST API v2 pure-OHLC client (up to 10,000 candles/request)."""

from __future__ import annotations

import time
from typing import Iterator
import requests

BASE_URL = "https://api-pub.bitfinex.com/v2/candles"
MAX_LIMIT = 10000
DEFAULT_TIMEOUT = 25


class BitfinexClient:
    """Fetches pure OHLC candles from Bitfinex respecting public rate limits.

    Bitfinex candle array format: [MTS, OPEN, CLOSE, HIGH, LOW, VOLUME]
    Normalized output format:     (epoch_sec, open, high, low, close)
    """

    def __init__(self, rate_delay: float = 2.2, max_retries: int = 8):
        self.rate_delay = rate_delay
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "trade-data-collector/0.3"})

    def fetch_1m(
        self,
        bfx_symbol: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = MAX_LIMIT,
        sort: int = 1,
    ) -> list[tuple[int, float, float, float, float]]:
        url = f"{BASE_URL}/trade:1m:{bfx_symbol}/hist"
        params: dict[str, int] = {"limit": min(limit, MAX_LIMIT), "sort": sort}
        if start_ms is not None:
            params["start"] = int(start_ms)
        if end_ms is not None:
            params["end"] = int(end_ms)

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, params=params, timeout=DEFAULT_TIMEOUT)
                if resp.status_code == 429 or resp.status_code >= 500:
                    wait = min(65.0, 4.0 * attempt)
                    print(f"    [bitfinex rate/err {resp.status_code}] waiting {wait:.0f}s (attempt {attempt})...")
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                raw = resp.json()
                if not isinstance(raw, list):
                    raise ValueError(f"Unexpected Bitfinex response: {raw}")
                # [MTS, OPEN, CLOSE, HIGH, LOW, VOLUME] -> (epoch_sec, open, high, low, close)
                return [
                    (
                        int(r[0]) // 1000,
                        float(r[1]),
                        float(r[3]),
                        float(r[4]),
                        float(r[2]),
                    )
                    for r in raw
                ]
            except (requests.RequestException, ValueError, IndexError) as exc:
                last_err = exc
                time.sleep(min(60.0, 3.0 * attempt))

        raise RuntimeError(f"Bitfinex request failed for {bfx_symbol}: {last_err}")

    def iter_range(
        self,
        bfx_symbol: str,
        start_ts: int,
        end_ts: int,
    ) -> Iterator[list[tuple[int, float, float, float, float]]]:
        """Yield sorted chunks covering [start_ts, end_ts] advancing by actual last returned bar."""
        cursor_ms = int(start_ts) * 1000
        end_ms = int(end_ts) * 1000

        while cursor_ms <= end_ms:
            rows = self.fetch_1m(bfx_symbol=bfx_symbol, start_ms=cursor_ms, end_ms=end_ms, limit=MAX_LIMIT, sort=1)
            if not rows:
                break
            yield rows
            last_sec = rows[-1][0]
            next_ms = (last_sec + 60) * 1000
            if next_ms <= cursor_ms:
                break
            cursor_ms = next_ms
            if len(rows) < MAX_LIMIT:
                # Reached end of available data in [cursor_ms, end_ms]
                break
            if self.rate_delay > 0:
                time.sleep(self.rate_delay)
