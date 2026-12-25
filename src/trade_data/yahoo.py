"""Yahoo Finance v8 public chart API client for Forex, Commodities, and Indices."""

from __future__ import annotations

import math
import time
import urllib.parse
import requests

BASE_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
DEFAULT_TIMEOUT = 20


class YahooClient:
    def __init__(self, rate_delay: float = 0.15, max_retries: int = 4):
        self.rate_delay = rate_delay
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; trade-data-collector/0.4)"})

    def fetch_chart(
        self,
        yf_symbol: str,
        interval: str,
        *,
        range_str: str | None = None,
        period1: int | None = None,
        period2: int | None = None,
    ) -> list[tuple[int, float, float, float, float]]:
        """Fetch pure OHLC tuples (epoch_sec, open, high, low, close) from Yahoo Finance."""
        enc = urllib.parse.quote(yf_symbol, safe="")
        url = f"{BASE_URL}/{enc}"
        params: dict[str, str | int] = {"interval": interval}
        if range_str is not None:
            params["range"] = range_str
        else:
            params["period1"] = int(period1 if period1 is not None else 0)
            params["period2"] = int(period2 if period2 is not None else time.time())

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, params=params, timeout=DEFAULT_TIMEOUT)
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(min(20.0, 2.0 * attempt))
                    continue
                resp.raise_for_status()
                payload = resp.json()
                results = payload.get("chart", {}).get("result")
                if not results:
                    return []
                res = results[0]
                ts_list = res.get("timestamp") or []
                quote = (res.get("indicators", {}).get("quote") or [{}])[0]
                opens = quote.get("open") or []
                highs = quote.get("high") or []
                lows = quote.get("low") or []
                closes = quote.get("close") or []

                out: list[tuple[int, float, float, float, float]] = []
                for ts, o, h, l, c in zip(ts_list, opens, highs, lows, closes):
                    if ts is None or o is None or h is None or l is None or c is None:
                        continue
                    fo, fh, fl, fc = float(o), float(h), float(l), float(c)
                    if not (math.isfinite(fo) and math.isfinite(fh) and math.isfinite(fl) and math.isfinite(fc)):
                        continue
                    if fh < fl:
                        fh, fl = fl, fh
                    out.append((int(ts), fo, fh, fl, fc))

                if self.rate_delay > 0:
                    time.sleep(self.rate_delay)
                return out
            except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
                last_err = exc
                time.sleep(min(15.0, 1.5 * attempt))

        raise RuntimeError(f"Yahoo request failed for {yf_symbol} ({interval}): {last_err}")


def aggregate_4h_from_1h(
    bars_1h: list[tuple[int, float, float, float, float]],
) -> list[tuple[int, float, float, float, float]]:
    """Roll up 1h pure-OHLC candles into UTC 4h buckets."""
    buckets: dict[int, list[tuple[int, float, float, float, float]]] = {}
    span = 4 * 3600
    for b in bars_1h:
        bt = (b[0] // span) * span
        buckets.setdefault(bt, []).append(b)
    out: list[tuple[int, float, float, float, float]] = []
    for bt in sorted(buckets.keys()):
        grp = sorted(buckets[bt], key=lambda x: x[0])
        out.append(
            (
                bt,
                grp[0][1],
                max(x[2] for x in grp),
                min(x[3] for x in grp),
                grp[-1][4],
            )
        )
    return out
