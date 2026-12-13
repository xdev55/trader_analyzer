"""Credit-free smoke test: fill the DB from the public Solana RPC with a small real sample.

Takes the wallet's most recent N transactions, then the full market tape (every tx)
for the top K tokens in a short window around those trades. Slow (public RPC is
rate limited) and small, but uses the exact same decode/enrich/analyze code as the
Helius pipeline.

    python scripts/sample_public_rpc.py --wallet-txs 120 --tokens 3 --max-token-txs 600
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradescope.analyze import analyze  # noqa: E402
from tradescope.config import load_config  # noqa: E402
from tradescope.db import connect, insert_trades, set_meta  # noqa: E402
from tradescope.decode import decode_swaps  # noqa: E402
from tradescope.fetch import enrich, log  # noqa: E402
from tradescope.prices import PriceBook, fetch_prices  # noqa: E402

RPC = "https://api.mainnet-beta.solana.com"


class Rpc:
    def __init__(self, url: str, rps: float):
        self.url, self.gap, self.last = url, 1.0 / rps, 0.0
        self.c = httpx.Client(timeout=60)

    def call(self, method: str, params: list) -> object:
        for attempt in range(8):
            wait = self.last + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            try:
                r = self.c.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                if r.status_code == 429:
                    time.sleep(2 + attempt * 2)
                    continue
                body = r.json()
                if "error" in body:
                    time.sleep(2)
                    continue
                return body.get("result")
            except (httpx.HTTPError, ValueError):
                time.sleep(2)
        return None

    def tx(self, sig: str) -> dict | None:
        res = self.call("getTransaction", [sig, {"encoding": "json", "maxSupportedTransactionVersion": 0}])
        return res if isinstance(res, dict) else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wallet-txs", type=int, default=120)
    ap.add_argument("--tokens", type=int, default=3)
    ap.add_argument("--max-token-txs", type=int, default=600)
    ap.add_argument("--pre", type=int, default=180)
    ap.add_argument("--post", type=int, default=90)
    ap.add_argument("--rps", type=float, default=4)
    ap.add_argument("--rpc", default=RPC)
    args = ap.parse_args()

    cfg = load_config()
    conn = connect(cfg.db_path)
    rpc = Rpc(args.rpc, args.rps)
    wallet = cfg.wallet

    sigs = rpc.call("getSignaturesForAddress", [wallet, {"limit": args.wallet_txs}]) or []
    sigs = [s for s in sigs if s.get("err") is None]
    if not sigs:
        sys.exit("no signatures from public RPC")
    start, end = min(s["blockTime"] for s in sigs) - args.pre, max(s["blockTime"] for s in sigs) + args.post
    set_meta(conn, "window", {"wallet": wallet, "start": start, "end": end, "sample": True})
    conn.commit()
    p = cfg.section("prices")
    fetch_prices(conn, start, end, list(p.get("sources") or []))
    book = PriceBook(conn, cfg.quotes, {"SOL": p.get("fallback_sol_usd", 140), "BTC": p.get("fallback_btc_usd", 95000)})

    log(f"wallet: fetching {len(sigs)} txs")
    mints: Counter[str] = Counter()
    times: dict[str, list[int]] = {}
    for i, s in enumerate(sigs, 1):
        tx = rpc.tx(s["signature"])
        if not tx:
            continue
        swaps = enrich(decode_swaps(tx, cfg.quotes, owner_filter=wallet), book, wallet)
        insert_trades(conn, swaps)
        for sw in swaps:
            mints[sw["mint"]] += 1
            times.setdefault(sw["mint"], []).append(sw["ts"])
        if i % 25 == 0:
            conn.commit()
            log(f"  {i}/{len(sigs)}")
    conn.commit()
    log(f"wallet swaps per token: {mints.most_common(10)}")

    for mint, _n in mints.most_common(args.tokens):
        a, b = min(times[mint]) - args.pre, max(times[mint]) + args.post
        conn.execute("INSERT OR IGNORE INTO tokens(mint) VALUES (?)", (mint,))
        conn.execute("UPDATE tokens SET decimals=6, supply=1e9, symbol=COALESCE(symbol, ?), windows=? WHERE mint=?",
                     (mint[:6], json.dumps([[a, b]]), mint))
        token_sigs: list[str] = []
        before = None
        while len(token_sigs) < args.max_token_txs:
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            page = rpc.call("getSignaturesForAddress", [mint, opts]) or []
            if not page:
                break
            for s in page:
                if s.get("err") is None and s.get("blockTime") and a <= s["blockTime"] <= b:
                    token_sigs.append(s["signature"])
            before = page[-1]["signature"]
            if page[-1].get("blockTime", 0) < a:
                break
        token_sigs = token_sigs[: args.max_token_txs]
        log(f"token {mint}: {len(token_sigs)} txs in window")
        for i, sig in enumerate(token_sigs, 1):
            tx = rpc.tx(sig)
            if tx:
                insert_trades(conn, enrich(decode_swaps(tx, cfg.quotes, mint_filter=mint), book, wallet))
            if i % 50 == 0:
                conn.commit()
                log(f"  {i}/{len(token_sigs)}")
        conn.execute("UPDATE tokens SET fetch_done=1, truncated=? WHERE mint=?",
                     (1 if len(token_sigs) >= args.max_token_txs else 0, mint))
        conn.commit()
    # tokens without a tape still get a row so the UI lists them
    for mint in mints:
        conn.execute("INSERT OR IGNORE INTO tokens(mint, symbol, decimals, supply) VALUES (?,?,6,1e9)", (mint, mint[:6]))
    conn.commit()
    analyze(conn, cfg)


if __name__ == "__main__":
    main()
