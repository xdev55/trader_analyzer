"""FastAPI backend: JSON over the SQLite file + the static review UI."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import secrets

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT, load_config
from .db import connect, get_meta

cfg = load_config()
conn = connect(cfg.db_path)
app = FastAPI(title="tradescope")
app.add_middleware(GZipMiddleware, minimum_size=2000)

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


@app.get("/api/tokens")
def tokens():
    return get_meta(conn, "tokens_summary", [])


@app.get("/api/trades")
def trades():
    syms = _symbols()
    out = []
    for mint, data in conn.execute("SELECT mint, data FROM features ORDER BY ts"):
        d = json.loads(data)
        d["mint"] = mint
        d["symbol"] = syms.get(mint, mint[:6])
        out.append(d)
    return JSONResponse(out)


@app.get("/api/positions")
def positions():
    return JSONResponse([json.loads(r[0]) for r in conn.execute("SELECT data FROM positions ORDER BY open_ts")])


@app.get("/api/paths")
def paths():
    """Event-study paths (-120s..+120s) around every position entry and exit trigger."""
    out = []
    for tid, kind, label, win, data, mint in conn.execute(
            "SELECT p.trade_id, p.kind, p.label, p.win, p.data, f.mint FROM paths p JOIN features f ON f.trade_id=p.trade_id"):
        d = json.loads(data)
        out.append({"id": tid, "kind": kind, "label": label, "win": win, "mint": mint, **d})
    return JSONResponse({"span": 120, "step": 5, "rows": out})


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
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@app.get("/api/export/{name}.csv")
def export(name: str, mint: str | None = None):
    if name == "trader_trades":
        syms = _symbols()
        rows = []
        for m, data in conn.execute("SELECT mint, data FROM features ORDER BY ts"):
            d = json.loads(data)
            rows.append({"mint": m, "symbol": syms.get(m), **d})
        return _csv(rows, name)
    if name == "positions":
        return _csv([json.loads(r[0]) for r in conn.execute("SELECT data FROM positions ORDER BY open_ts")], name)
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
