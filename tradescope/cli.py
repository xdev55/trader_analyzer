"""Command line: probe, fetch, analyze, serve, export."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .config import ROOT, load_config
from .db import connect, get_meta


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="tradescope")
    ap.add_argument("--config", help="path to config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="estimate the wallet's activity (1 request)")
    sub.add_parser("wallet", help="fetch the wallet's swaps over the window")
    sub.add_parser("meta", help="token names, supply and creation time")
    m = sub.add_parser("market", help="fetch the full market tape around each trade")
    m.add_argument("--mint", action="append", help="limit to these mints")
    sub.add_parser("analyze", help="build positions, features and labels")
    sub.add_parser("run", help="wallet -> meta -> market -> analyze (resumable)")
    sub.add_parser("status", help="show fetch progress")
    s = sub.add_parser("serve", help="run the web UI")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    e = sub.add_parser("export", help="write CSVs to data/exports")
    e.add_argument("--out", default=str(ROOT / "data" / "exports"))
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import os
        import uvicorn
        if args.config:
            os.environ["TRADESCOPE_CONFIG"] = args.config
        uvicorn.run("tradescope.api:app", host=args.host, port=args.port, log_level="info")
        return

    cfg = load_config(args.config)
    conn = connect(cfg.db_path)
    from . import analyze as an
    from . import fetch as fe

    if args.cmd == "probe":
        asyncio.run(fe.probe(conn, cfg))
    elif args.cmd == "wallet":
        asyncio.run(fe.fetch_wallet(conn, cfg))
    elif args.cmd == "meta":
        asyncio.run(fe.fetch_meta(conn, cfg))
    elif args.cmd == "market":
        asyncio.run(fe.fetch_markets(conn, cfg, only=args.mint))
    elif args.cmd == "analyze":
        an.analyze(conn, cfg)
    elif args.cmd == "run":
        asyncio.run(fe.fetch_wallet(conn, cfg))
        asyncio.run(fe.fetch_meta(conn, cfg))
        asyncio.run(fe.fetch_markets(conn, cfg))
        an.analyze(conn, cfg)
    elif args.cmd == "status":
        print(json.dumps(get_meta(conn, "window"), indent=1))
        for scope, done, n, pages, txs, tr in conn.execute(
                "SELECT CASE WHEN scope='wallet' THEN 'wallet' ELSE 'tokens' END s, SUM(done), COUNT(*), SUM(pages), "
                "SUM(txs), SUM(truncated) FROM fetch_state GROUP BY s"):
            print(f"{scope:7s} slices {done}/{n} done, {pages} pages, {txs} txs, {tr} truncated")
        t = conn.execute("SELECT COUNT(*), SUM(fetch_done) FROM tokens").fetchone()
        print(f"tokens  {t[1] or 0}/{t[0]} market tapes complete")
        c = conn.execute("SELECT SUM(is_trader), COUNT(*) FROM trades").fetchone()
        print(f"trades  {c[0] or 0} trader, {c[1] or 0} total")
    elif args.cmd == "export":
        from fastapi.testclient import TestClient  # reuse the API's CSV writers
        from .api import app
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        client = TestClient(app)
        for name in ("trader_trades", "positions", "tokens"):
            (out / f"{name}.csv").write_bytes(client.get(f"/api/export/{name}.csv").content)
            print(f"wrote {out / (name + '.csv')}")
    else:
        sys.exit(f"unknown command {args.cmd}")


if __name__ == "__main__":
    main()
