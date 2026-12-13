"""FastAPI backend: JSON over the SQLite file + the static review UI."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT, load_config
from .db import connect, get_meta
from .store import Store

cfg = load_config()
conn = connect(cfg.db_path)
store = Store(cfg.db_path)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.warm()  # load the column store in the background so the first page doesn't wait for it
    yield


app = FastAPI(title="tradescope", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=2000, compresslevel=5)

_USER = os.environ.get("APP_USER", "")
_PASS = os.environ.get("APP_PASSWORD", "")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if _USER and _PASS:
        header = request.headers.get("authorization", "")
        ok = False
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, _USER) and secrets.compare_digest(pw, _PASS)
            except Exception:
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="tradescope"'})
    return await call_next(request)


def _symbols() -> dict[str, str]:
    return {r[0]: (r[1] or r[0][:6]) for r in conn.execute("SELECT mint, symbol FROM tokens")}


@app.get("/api/summary")
def summary():
    return {"summary": get_meta(conn, "summary", {}), "labels": get_meta(conn, "labels_default", cfg.section("labels")),
            "features": cfg.section("features")}


def _page(offset: int, limit: int) -> tuple[int, int]:
    return max(0, offset), max(1, min(limit, 2000))


@app.get("/api/overview")
def overview():
    """KPIs, histograms and label stats computed over every position and trade on the server."""
    return JSONResponse(store.get().overview())


@app.get("/api/tokens")
def tokens(q: str = "", tape: str = "", sort: str = "first_ts", dir: int = -1, offset: int = 0, limit: int = 200):
    offset, limit = _page(offset, limit)
    return JSONResponse(store.get().tokens_page(q, tape, sort, dir < 0, offset, limit))


@app.get("/api/trades")
def trades(side: str = "", label: str = "", q: str = "", min: float = 0.0, tape: str = "", sort: str = "ts",
           dir: int = -1, offset: int = 0, limit: int = 200):
    offset, limit = _page(offset, limit)
    return JSONResponse(store.get().trades_page(side, label, q, min, tape, sort, dir < 0, offset, limit))


@app.get("/api/strategy")
def strategy(request: Request, cap: int = 40000):
    """Entries and exit triggers with their indicators, columnar, sampled to `cap` rows each."""
    cap = max(1000, min(cap, 200000))
    d = store.get()
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(d.strategy_gzip(cap), media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(d.strategy_bytes(cap), media_type="application/json")


@app.get("/api/event")
def event(kind: str = "entry", group: str = "all", labels: str = ""):
    """Event study (-120s..+120s) aggregated on the server; `labels` = JSON thresholds for group=label."""
    d = store.get()
    L = dict(d.labels_default or cfg.section("labels"))
    if labels:
        try:
            L.update({k: float(v) for k, v in json.loads(labels).items()})
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(400, "bad labels")
    return JSONResponse(d.event("exit" if kind == "exit" else "entry", group, L))


@app.get("/api/token/{mint}")
def token(mint: str):
    row = conn.execute("SELECT * FROM tokens WHERE mint=?", (mint,)).fetchone()
    if not row:
        raise HTTPException(404, "unknown token")
    feats = [json.loads(r[0]) for r in conn.execute("SELECT data FROM features WHERE mint=? ORDER BY ts", (mint,))]
    pos = [json.loads(r[0]) for r in conn.execute("SELECT data FROM positions WHERE mint=? ORDER BY open_ts", (mint,))]
    t = dict(row)
    t["windows"] = json.loads(t["windows"] or "[]")
    return {"token": t, "trades": feats, "positions": pos}


@app.get("/api/token/{mint}/tape")
def tape(mint: str):
    rows = conn.execute(
        "SELECT sig, slot, tx_idx, ts, owner, side, token_amt, sol, usd, price_sol, spot_sol, source, is_trader, venue "
        "FROM trades WHERE mint=? AND side IN ('buy','sell') ORDER BY slot, COALESCE(tx_idx,0), sig", (mint,)).fetchall()
    owners: dict[str, int] = {}
    cols: dict[str, list] = {k: [] for k in ("sig", "slot", "ts", "o", "side", "tok", "sol", "usd", "px", "exec", "tr", "venue")}
    for r in rows:
        px = r["spot_sol"] or r["price_sol"]
        if not r["spot_sol"] and (r["sol"] or 0) < 0.01:
            px = None
        cols["sig"].append(r["sig"])
        cols["slot"].append(r["slot"])
        cols["ts"].append(r["ts"])
        cols["o"].append(owners.setdefault(r["owner"], len(owners)))
        cols["side"].append(1 if r["side"] == "buy" else -1)
        cols["tok"].append(round(r["token_amt"] or 0, 2))
        cols["sol"].append(round(r["sol"] or 0, 6))
        cols["usd"].append(round(r["usd"] or 0, 2))
        cols["px"].append(px)
        cols["exec"].append(r["price_sol"])
        cols["tr"].append(r["is_trader"])
        cols["venue"].append(r["venue"])
    cols["owners"] = list(owners)
    return JSONResponse(cols)


def _csv(rows: list[dict], name: str) -> StreamingResponse:
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    return _csv_stream(iter(rows), keys, name)


def _csv_stream(rows, keys: list[str], name: str) -> StreamingResponse:
    """Write CSV in chunks so a few hundred thousand rows never sit in memory as one string."""
    def gen():
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(rows, 1):
            w.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
            if i % 2000 == 0:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()
    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


def _json_rows(sql: str, extra=None):
    """Stream JSON documents from their own connection (the response outlives the request thread)."""
    c = connect(cfg.db_path)
    try:
        for row in c.execute(sql):
            d = json.loads(row[-1])
            if extra:
                d = extra(row, d)
            yield d
    finally:
        c.close()


def _keys(sql: str, first: list[str]) -> list[str]:
    keys = list(first)
    for (data,) in conn.execute(sql):
        for k in json.loads(data):
            if k not in keys:
                keys.append(k)
    return keys


@app.get("/api/export/{name}.csv")
def export(name: str, mint: str | None = None):
    if name == "trader_trades":
        syms = _symbols()
        keys = _keys("SELECT data FROM features WHERE data NOT LIKE '%\"no_tape\"%' LIMIT 300", ["mint", "symbol"])
        keys += [k for k in _keys("SELECT data FROM features LIMIT 300", []) if k not in keys]
        rows = _json_rows("SELECT mint, data FROM features ORDER BY ts",
                          lambda row, d: {"mint": row[0], "symbol": syms.get(row[0]), **d})
        return _csv_stream(rows, keys, name)
    if name == "positions":
        keys = _keys("SELECT data FROM positions LIMIT 300", [])
        return _csv_stream(_json_rows("SELECT data FROM positions ORDER BY open_ts"), keys, name)
    if name == "tokens":
        return _csv(get_meta(conn, "tokens_summary", []), name)
    if name == "tape" and mint:
        rows = [dict(r) for r in conn.execute("SELECT * FROM trades WHERE mint=? ORDER BY slot, COALESCE(tx_idx,0), sig", (mint,))]
        return _csv(rows, f"tape_{mint}")
    raise HTTPException(404, "unknown export")


WEB = ROOT / "web"
app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")
