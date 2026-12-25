"""Bitstamp REST API v2 pure-OHLC client with retry, backoff, and chunked range fetching."""

from __future__ import annotations

import time
from typing import Iterator
import requests

BASE_URL = "https://www.bitstamp.net/api/v2/ohlc"
MAX_LIMIT = 1000
DEFAULT_TIMEOUT = 20


class BitstampClient:
    def __init__(self, rate_delay: float = 0.2, max_retries: int = 5):
        self.rate_delay = rate_delay
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "trade-data-collector/0.2"})

    def fetch_ohlc(
        self,
        pair: str = "btcusd",
        step: int = 60,
        start: int | None = None,
        end: int | None = None,
        limit: int = MAX_LIMIT,
    ) -> list[tuple[int, float, float, float, float]]:
        """Fetch up to 1000 pure OHLC candles: (epoch_sec, open, high, low, close)."""
        url = f"{BASE_URL}/{pair.lower()}/"
        params: dict[str, int] = {"step": step, "limit": min(limit, MAX_LIMIT)}
        if start is not None:
            params["start"] = int(start)
        if end is not None:
            params["end"] = int(end)

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, params=params, timeout=DEFAULT_TIMEOUT)
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(min(30.0, 1.5 ** attempt))
                    continue
                resp.raise_for_status()
                payload = resp.json()
                raw_rows = payload.get("data", {}).get("ohlc", [])
                return [
                    (
                        int(r["timestamp"]),
                        float(r["open"]),
                        float(r["high"]),
                        float(r["low"]),
                        float(r["close"]),
                    )
                    for r in raw_rows
                ]
            except (requests.RequestException, ValueError, KeyError) as exc:
                last_err = exc
                time.sleep(min(30.0, 1.5 ** attempt))

        raise RuntimeError(f"Bitstamp request failed after {self.max_retries} retries: {last_err}")

    def iter_range(
        self,
        start_ts: int,
        end_ts: int,
        pair: str = "btcusd",
        step: int = 60,
    ) -> Iterator[list[tuple[int, float, float, float, float]]]:
        """Yield chunks of candles covering [start_ts, end_ts] cleanly without gaps."""
        chunk_span = step * MAX_LIMIT
        cursor = int(start_ts)
        end_ts = int(end_ts)

        while cursor <= end_ts:
            chunk_end = min(cursor + chunk_span - step, end_ts)
            rows = self.fetch_ohlc(pair=pair, step=step, start=cursor, end=chunk_end, limit=MAX_LIMIT)
            filtered = [r for r in rows if cursor <= r[0] <= end_ts]
            if filtered:
                yield filtered
            cursor = cursor + chunk_span
            if self.rate_delay > 0 and cursor <= end_ts:
                time.sleep(self.rate_delay)
