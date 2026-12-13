"""Minimal async Helius RPC client with a global rate limit and retries."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx


class HeliusError(Exception):
    pass


class Helius:
    def __init__(self, api_key: str, rpc_url: str, *, concurrency: int = 8, max_rps: float = 15) -> None:
        if not api_key:
            raise HeliusError("Set HELIUS_API_KEY in .env")
        self._url = f"{rpc_url}/?api-key={api_key}"
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=20))
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._interval = 1.0 / max(0.1, max_rps)
        self._next = 0.0
        self._lock = asyncio.Lock()
        self.calls = 0
        self.retries = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _pace(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._next - now
            self._next = max(now, self._next) + self._interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def rpc(self, method: str, params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        delay = 1.0
        last = "request failed"
        async with self._sem:
            for _ in range(12):
                await self._pace()
                self.calls += 1
                try:
                    resp = await self._client.post(self._url, json=payload)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last = type(exc).__name__
                    self.retries += 1
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    last = f"HTTP {resp.status_code}"
                    self.retries += 1
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)
                    continue
                try:
                    body = resp.json()
                except ValueError as exc:
                    raise HeliusError(f"{method}: non-JSON body (HTTP {resp.status_code})") from exc
                err = body.get("error") if isinstance(body, dict) else None
                if err:
                    msg = str(err.get("message") if isinstance(err, dict) else err)
                    code = err.get("code") if isinstance(err, dict) else None
                    if code in (-32005, 429, -32429) or "rate" in msg.lower() or "timeout" in msg.lower():
                        last = msg
                        self.retries += 1
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, 30)
                        continue
                    raise HeliusError(f"{method}: {msg}")
                return body.get("result")
        raise HeliusError(f"{method}: gave up after retries ({last})")

    async def transactions_for_address(
        self,
        address: str,
        *,
        start: int | None = None,
        end: int | None = None,
        sort: str = "asc",
        limit: int = 100,
        token: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One page of getTransactionsForAddress (full transactions). Returns (rows, next_token)."""
        filters: dict[str, Any] = {"status": "succeeded"}
        if start is not None or end is not None:
            bt: dict[str, int] = {}
            if start is not None:
                bt["gte"] = int(start)
            if end is not None:
                bt["lt"] = int(end)
            filters["blockTime"] = bt
        options: dict[str, Any] = {
            "transactionDetails": "full",
            "encoding": "json",
            "maxSupportedTransactionVersion": 0,
            "sortOrder": sort,
            "limit": limit,
            "filters": filters,
        }
        if token:
            options["paginationToken"] = token
        result = await self.rpc("getTransactionsForAddress", [address, options])
        if not isinstance(result, dict):
            raise HeliusError("getTransactionsForAddress: no result object")
        rows = [r for r in (result.get("data") or []) if isinstance(r, dict)]
        return rows, result.get("paginationToken")

    async def asset_batch(self, mints: list[str]) -> list[dict[str, Any]]:
        result = await self.rpc("getAssetBatch", {"ids": mints})
        return [r for r in (result or []) if isinstance(r, dict)]
