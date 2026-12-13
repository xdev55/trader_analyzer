"""Resumable fetch: wallet history -> traded tokens -> full market tape around each trade."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .config import Config
from .db import get_meta, insert_trades, set_meta
from .decode import account_keys, decode_swaps
from .helius import Helius
from .prices import PriceBook, fetch_prices


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def resolve_window(conn: sqlite3.Connection, cfg: Config) -> tuple[int, int]:
    """The study window, frozen on first use so resumes cover the same period."""
    win = get_meta(conn, "window")
    if win and win.get("wallet") == cfg.wallet:
        return int(win["start"]), int(win["end"])
    end_text = str(cfg.raw.get("end") or "").strip()
    end = int(datetime.fromisoformat(end_text.replace("Z", "+00:00")).timestamp()) if end_text else int(time.time())
    start = end - int(float(cfg.raw.get("days", 7)) * 86400)
    set_meta(conn, "window", {"wallet": cfg.wallet, "start": start, "end": end})
    conn.commit()
    return start, end


def load_prices(conn: sqlite3.Connection, cfg: Config) -> PriceBook:
    start, end = resolve_window(conn, cfg)
    p = cfg.section("prices")
    counts = fetch_prices(conn, start, end, list(p.get("sources") or ["https://api.binance.com"]))
    if not all(counts.values()):
        log(f"WARNING: price download incomplete {counts}; missing symbols use the fallback constant")
    quotes = dict(cfg.quotes)
    for mint, q in (get_meta(conn, "auto_quotes") or {}).items():
        quotes.setdefault(mint, q)
    return PriceBook(conn, quotes, {"SOL": float(p.get("fallback_sol_usd", 140)),
                                        "BTC": float(p.get("fallback_btc_usd", 95000))})


def enrich(swaps: list[dict[str, Any]], book: PriceBook, wallet: str) -> list[dict[str, Any]]:
    for s in swaps:
        sol, usd = book.to_sol_usd(s["quote_mint"], s["quote_amt"] or 0.0, int(s["ts"] or 0))
        s["sol"], s["usd"] = sol, usd
        s["price_sol"] = sol / s["token_amt"] if (s["token_amt"] and sol) else None
        s["is_trader"] = 1 if s["owner"] == wallet else 0
    return swaps


def _slices(start: int, end: int, step: int) -> list[tuple[int, int]]:
    out, t = [], start
    while t < end:
        out.append((t, min(end, t + step)))
        t += step
    return out


async def run_slices(
    hel: Helius,
    conn: sqlite3.Connection,
    scope: str,
    address: str,
    slices: list[tuple[int, int]],
    handle: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    *,
    page_size: int,
    max_pages: int,
    progress: dict[str, int],
) -> bool:
    """Page every slice to the end (resuming saved cursors). Returns True if any slice truncated."""
    for a, b in slices:
        conn.execute("INSERT OR IGNORE INTO fetch_state(scope, slice_start, slice_end) VALUES (?,?,?)", (scope, a, b))
    conn.commit()
    state = {r["slice_start"]: dict(r) for r in conn.execute("SELECT * FROM fetch_state WHERE scope=?", (scope,))}

    async def one(a: int, b: int) -> bool:
        st = state[a]
        if st["done"]:
            return bool(st["truncated"])
        cursor, pages, txs = st["cursor"], st["pages"], st["txs"]
        while True:
            rows, nxt = await hel.transactions_for_address(address, start=a, end=b, limit=page_size, token=cursor)
            swaps = handle(rows)
            insert_trades(conn, swaps)
            pages += 1
            txs += len(rows)
            progress["pages"] += 1
            progress["txs"] += len(rows)
            progress["swaps"] += len(swaps)
            done = not nxt or not rows
            truncated = (not done) and pages >= max_pages
            conn.execute(
                "UPDATE fetch_state SET cursor=?, pages=?, txs=?, done=?, truncated=? WHERE scope=? AND slice_start=?",
                (nxt, pages, txs, 1 if (done or truncated) else 0, 1 if truncated else 0, scope, a))
            conn.commit()
            if done or truncated:
                return truncated
            cursor = nxt

    results = await asyncio.gather(*(one(a, b) for a, b in slices))
    return any(results)


async def _reporter(progress: dict[str, int], hel: Helius, label: str, stop: asyncio.Event) -> None:
    t0 = time.monotonic()
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass
        el = time.monotonic() - t0
        log(f"{label}: {progress['pages']} pages, {progress['txs']} txs, {progress['swaps']} swaps, "
            f"{hel.calls} calls ({hel.retries} retries), {el:.0f}s")


def _helius(cfg: Config) -> Helius:
    h = cfg.section("helius")
    return Helius(cfg.helius_api_key, cfg.helius_rpc_url,
                  concurrency=int(h.get("concurrency", 8)), max_rps=float(h.get("max_rps", 15)))


async def fetch_wallet(conn: sqlite3.Connection, cfg: Config) -> None:
    start, end = resolve_window(conn, cfg)
    book = load_prices(conn, cfg)
    h = cfg.section("helius")
    hel = _helius(cfg)
    wallet = cfg.wallet
    progress = {"pages": 0, "txs": 0, "swaps": 0}
    log(f"wallet {wallet}: {datetime.fromtimestamp(start, timezone.utc):%Y-%m-%d %H:%M} -> "
        f"{datetime.fromtimestamp(end, timezone.utc):%Y-%m-%d %H:%M} UTC")

    def handle(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for tx in rows:
            out.extend(decode_swaps(tx, cfg.quotes, owner_filter=wallet))
        return enrich(out, book, wallet)

    stop = asyncio.Event()
    rep = asyncio.create_task(_reporter(progress, hel, "wallet", stop))
    try:
        await run_slices(hel, conn, "wallet", wallet,
                         _slices(start, end, int(h.get("wallet_slice_minutes", 180)) * 60), handle,
                         page_size=int(h.get("page_size", 100)), max_pages=10**9, progress=progress)
    finally:
        stop.set()
        await rep
        await hel.aclose()
    n = conn.execute("SELECT COUNT(*), COUNT(DISTINCT mint) FROM trades WHERE is_trader=1").fetchone()
    log(f"wallet done: {n[0]} trader swaps across {n[1]} tokens")


async def fetch_meta(conn: sqlite3.Connection, cfg: Config) -> None:
    mints = [r[0] for r in conn.execute("SELECT DISTINCT mint FROM trades WHERE is_trader=1")]
    for m in mints:
        conn.execute("INSERT OR IGNORE INTO tokens(mint) VALUES (?)", (m,))
    conn.commit()
    hel = _helius(cfg)
    try:
        need = [r[0] for r in conn.execute("SELECT mint FROM tokens WHERE symbol IS NULL")]
        for i in range(0, len(need), 100):
            chunk = need[i:i + 100]
            try:
                assets = await hel.asset_batch(chunk)
            except Exception as exc:  # metadata is cosmetic; never block the run on it
                log(f"getAssetBatch failed ({exc}); names left blank")
                break
            for a in assets:
                content = a.get("content") or {}
                md = content.get("metadata") or {}
                ti = a.get("token_info") or {}
                dec = ti.get("decimals")
                supply = ti.get("supply")
                links = content.get("links") or {}
                conn.execute(
                    "UPDATE tokens SET symbol=?, name=?, decimals=?, supply=?, image=? WHERE mint=?",
                    (md.get("symbol") or "", md.get("name") or "", dec,
                     (supply / 10 ** dec) if (supply is not None and dec is not None) else None,
                     links.get("image"), a.get("id")))
            conn.commit()
        await price_unknown_quotes(conn, cfg, hel)
        need = [r[0] for r in conn.execute("SELECT mint FROM tokens WHERE created_ts IS NULL")]
        log(f"creation lookups: {len(need)} tokens")

        async def created(mint: str) -> None:
            try:
                rows, _ = await hel.transactions_for_address(mint, sort="asc", limit=1)
            except Exception as exc:
                log(f"creation lookup failed for {mint}: {exc}")
                return
            if rows:
                keys = account_keys(rows[0])
                conn.execute("UPDATE tokens SET created_ts=?, creator=? WHERE mint=?",
                             (rows[0].get("blockTime"), keys[0] if keys else None, mint))
                conn.commit()

        await asyncio.gather(*(created(m) for m in need))
    finally:
        await hel.aclose()


async def price_unknown_quotes(conn: sqlite3.Connection, cfg: Config, hel: Helius) -> None:
    """Some Pump curves are quoted in other tokens. Price those with Helius price_info (current USD
    price, held fixed over the window) unless config.yaml already lists them."""
    unknown = [r[0] for r in conn.execute(
        "SELECT DISTINCT quote_mint FROM trades WHERE sol IS NULL AND side IN ('buy','sell')") if r[0] not in cfg.quotes]
    if not unknown:
        return
    auto = get_meta(conn, "auto_quotes") or {}
    try:
        assets = await hel.asset_batch(unknown[:1000])
    except Exception as exc:
        log(f"could not price quote tokens {unknown}: {exc}")
        assets = []
    for a in assets:
        ti = a.get("token_info") or {}
        price = (ti.get("price_info") or {}).get("price_per_token")
        if price:
            auto[a["id"]] = {"symbol": ti.get("symbol") or a["id"][:6], "decimals": ti.get("decimals"),
                             "ref": "FIXED_USD", "usd": float(price), "auto": True}
    set_meta(conn, "auto_quotes", auto)
    conn.commit()
    book = load_prices(conn, cfg)
    for row in conn.execute("SELECT id, quote_mint, quote_amt, token_amt, ts FROM trades WHERE sol IS NULL").fetchall():
        sol, usd = book.to_sol_usd(row["quote_mint"], row["quote_amt"] or 0, row["ts"])
        if sol is not None:
            conn.execute("UPDATE trades SET sol=?, usd=?, price_sol=? WHERE id=?",
                         (sol, usd, sol / row["token_amt"] if row["token_amt"] else None, row["id"]))
    conn.commit()
    for m, q in auto.items():
        log(f"quote token {m} ({q['symbol']}) priced at ${q['usd']:.6g} (current price, held fixed)")
    left = [m for m in unknown if m not in auto]
    if left:
        log(f"UNPRICED quote tokens (add to config.yaml quotes with ref: FIXED_USD, usd: <price>): {left}")


def plan_windows(conn: sqlite3.Connection, cfg: Config) -> dict[str, list[tuple[int, int]]]:
    m = cfg.section("market")
    pre, post = int(m.get("pre_seconds", 600)), int(m.get("post_seconds", 600))
    young = int(m.get("from_creation_if_younger_than", 3600))
    gap = int(m.get("session_gap_seconds", 1800))
    created = {r[0]: r[1] for r in conn.execute("SELECT mint, created_ts FROM tokens")}
    times: dict[str, list[int]] = {}
    for mint, ts in conn.execute("SELECT mint, ts FROM trades WHERE is_trader=1 ORDER BY mint, ts"):
        times.setdefault(mint, []).append(int(ts))
    plans: dict[str, list[tuple[int, int]]] = {}
    for mint, ts_list in times.items():
        sessions: list[list[int]] = [[ts_list[0], ts_list[0]]]
        for t in ts_list[1:]:
            if t - sessions[-1][1] > gap:
                sessions.append([t, t])
            else:
                sessions[-1][1] = t
        wins: list[tuple[int, int]] = []
        for first, last in sessions:
            a = first - pre
            c = created.get(mint)
            if c and 0 <= first - c <= young:
                a = min(a, int(c))
            b = last + post
            if wins and a <= wins[-1][1]:
                wins[-1] = (wins[-1][0], max(wins[-1][1], b))
            else:
                wins.append((a, b))
        plans[mint] = wins
        conn.execute("UPDATE tokens SET windows=? WHERE mint=?", (json.dumps(wins), mint))
    conn.commit()
    return plans


async def fetch_markets(conn: sqlite3.Connection, cfg: Config, only: list[str] | None = None) -> None:
    book = load_prices(conn, cfg)
    plans = plan_windows(conn, cfg)
    if only:
        plans = {k: v for k, v in plans.items() if k in only}
    h = cfg.section("helius")
    step = int(h.get("token_slice_minutes", 10)) * 60
    hel = _helius(cfg)
    progress = {"pages": 0, "txs": 0, "swaps": 0}
    total_sec = sum(b - a for w in plans.values() for a, b in w)
    log(f"market tape: {len(plans)} tokens, {total_sec / 3600:.1f} token-hours of windows")
    pending = [m for m, in conn.execute("SELECT mint FROM tokens WHERE fetch_done=0")]
    pending = [m for m in pending if m in plans]

    async def token(mint: str) -> None:
        def handle(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for tx in rows:
                out.extend(decode_swaps(tx, cfg.quotes, mint_filter=mint))
            return enrich(out, book, cfg.wallet)

        slices = [s for a, b in plans[mint] for s in _slices(a, b, step)]
        try:
            trunc = await run_slices(hel, conn, f"token:{mint}", mint, slices, handle,
                                     page_size=int(h.get("page_size", 100)),
                                     max_pages=int(h.get("max_pages_per_slice", 300)), progress=progress)
        except Exception as exc:
            log(f"token {mint} failed, will retry next run: {exc}")
            return
        conn.execute("UPDATE tokens SET fetch_done=1, truncated=? WHERE mint=?", (1 if trunc else 0, mint))
        conn.commit()

    stop = asyncio.Event()
    rep = asyncio.create_task(_reporter(progress, hel, f"market ({len(pending)} tokens)", stop))
    try:
        # The client semaphore bounds concurrency; queue tokens in modest batches to keep memory flat.
        batch = max(4, int(h.get("concurrency", 8)))
        for i in range(0, len(pending), batch):
            await asyncio.gather(*(token(m) for m in pending[i:i + batch]))
    finally:
        stop.set()
        await rep
        await hel.aclose()
    left = conn.execute("SELECT COUNT(*) FROM tokens WHERE fetch_done=0").fetchone()[0]
    log(f"market tape done ({left} tokens still pending)")


async def probe(conn: sqlite3.Connection, cfg: Config) -> None:
    """Cheap estimate of the wallet's activity before a full run."""
    hel = _helius(cfg)
    try:
        now = int(time.time())
        rows, _ = await hel.transactions_for_address(cfg.wallet, start=now - 3600, end=now, sort="desc", limit=100)
        if not rows:
            log("no wallet transactions in the last hour")
            return
        span = max(1, (rows[0].get("blockTime") or now) - (rows[-1].get("blockTime") or now))
        rate = len(rows) / span
        swaps = sum(len(decode_swaps(t, cfg.quotes, owner_filter=cfg.wallet)) for t in rows)
        days = float(cfg.raw.get("days", 7))
        est = rate * 86400 * days
        log(f"last {len(rows)} wallet txs span {span}s -> ~{rate * 3600:.0f} tx/h, {swaps}/{len(rows)} are swaps")
        log(f"estimated wallet txs over {days:g} days: ~{est:,.0f} (~{est / 100:,.0f} gTFA pages)")
    finally:
        await hel.aclose()
