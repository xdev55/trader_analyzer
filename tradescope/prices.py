"""1-minute SOL/USD and BTC/USD closes, used to put every quote asset in SOL and USD."""

from __future__ import annotations

import bisect
import sqlite3
from typing import Any

import httpx

SYMBOLS = {"SOL": "SOLUSDT", "BTC": "BTCUSDT"}


def fetch_prices(conn: sqlite3.Connection, start: int, end: int, sources: list[str]) -> dict[str, int]:
    """Download 1m closes for [start-1h, end+1h]. Skips minutes already stored."""
    counts: dict[str, int] = {}
    lo, hi = (start - 3600) // 60 * 60, (end + 3600) // 60 * 60
    with httpx.Client(timeout=30) as client:
        for sym, pair in SYMBOLS.items():
            have = conn.execute("SELECT MIN(minute), MAX(minute), COUNT(*) FROM prices WHERE sym=?", (sym,)).fetchone()
            if have[2] and have[0] <= lo and have[1] >= hi - 120:
                counts[sym] = have[2]
                continue
            rows: list[tuple[str, int, float]] = []
            for base in sources:
                rows = []
                cursor = lo * 1000
                try:
                    while cursor < hi * 1000:
                        r = client.get(f"{base}/api/v3/klines", params={
                            "symbol": pair, "interval": "1m", "startTime": cursor, "limit": 1000})
                        r.raise_for_status()
                        data = r.json()
                        if not data:
                            break
                        for k in data:
                            rows.append((sym, int(k[0]) // 1000, float(k[4])))
                        cursor = int(data[-1][0]) + 60_000
                    break
                except (httpx.HTTPError, ValueError, KeyError):
                    continue
            conn.executemany("INSERT OR REPLACE INTO prices(sym, minute, close) VALUES (?,?,?)", rows)
            conn.commit()
            counts[sym] = len(rows)
    return counts


class PriceBook:
    """Converts quote amounts to SOL and USD at a timestamp."""

    def __init__(self, conn: sqlite3.Connection, quotes: dict[str, dict[str, Any]], fallback: dict[str, float]):
        self.quotes = quotes
        self.series: dict[str, tuple[list[int], list[float]]] = {}
        self.fallback = fallback
        for sym in SYMBOLS:
            rows = conn.execute("SELECT minute, close FROM prices WHERE sym=? ORDER BY minute", (sym,)).fetchall()
            self.series[sym] = ([r[0] for r in rows], [r[1] for r in rows])

    def usd(self, sym: str, ts: int) -> float:
        mins, closes = self.series.get(sym, ([], []))
        if not mins:
            return self.fallback[sym]
        i = bisect.bisect_right(mins, ts) - 1
        return closes[max(0, min(i, len(closes) - 1))]

    def to_sol_usd(self, quote_mint: str, amount: float, ts: int) -> tuple[float | None, float | None]:
        q = self.quotes.get(quote_mint)
        if q is None:
            return None, None  # unknown quote token: add it to config.yaml quotes to price it
        ref = q.get("ref", "SOL")
        sol_usd = self.usd("SOL", ts)
        if ref == "FIXED_USD":
            usd = amount * float(q.get("usd", 0))
            return usd / sol_usd, usd
        if ref == "SOL":
            return amount, amount * sol_usd
        if ref == "USD":
            return amount / sol_usd, amount
        if ref == "BTC":
            usd = amount * self.usd("BTC", ts)
            return usd / sol_usd, usd
        return 0.0, 0.0
