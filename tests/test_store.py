"""Server-side views: paging, aggregates, strategy columns, event study, and the no-tape rule."""

import importlib
import json

import numpy as np
from fastapi.testclient import TestClient

from tradescope.analyze import analyze, entry_label, exit_label
from tradescope.config import load_config
from tradescope.db import connect, insert_trades
from tradescope.store import Data, entry_labels, exit_labels

from test_analyze import MINT, W, _trade

MINT2 = "NoTapeMint111111111111111111111111111111111"


def _build(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADESCOPE_DB", str(tmp_path / "t.sqlite"))
    cfg = load_config()
    conn = connect(cfg.db_path)
    t0 = 1_800_000_000
    path = [1.0, 1.1, 1.2, 1.3, 1.25, 1.15, 1.05, 1.0, 1.05, 1.1]
    rows, i = [], 0
    for k, p in enumerate(path):
        rows.append(_trade(i, t0 + k * 4, f"other{k}", "buy" if k == 0 or p >= path[k - 1] else "sell", p, 0.5)); i += 1
    buy_ts = t0 + len(path) * 4
    rows.append(_trade(i, buy_ts, W, "buy", 1.1, 1.0)); i += 1
    for k, p in enumerate([1.2, 1.3, 1.4, 1.5]):
        rows.append(_trade(i, buy_ts + 3 + k * 3, f"late{k}", "buy", p, 0.8)); i += 1
    sell = _trade(i, buy_ts + 16, W, "sell", 1.5, 1.5 / 1.1); i += 1
    sell["token_amt"] = 1.0 / 1.1
    rows.append(sell)
    # a second token whose market tape was never fetched: one losing round trip by the trader
    for side, ts, px, sol in (("buy", t0 + 100, 2.0, 0.4), ("sell", t0 + 110, 1.0, 0.2)):
        r = _trade(i, ts, W, side, px, sol); i += 1
        r["mint"] = MINT2
        r["token_amt"] = 0.2
        rows.append(r)
    insert_trades(conn, rows)
    conn.execute("INSERT INTO tokens(mint, symbol, supply, decimals, created_ts, windows, fetch_done) VALUES (?,?,?,?,?,?,1)",
                 (MINT, "TEST", 1e9, 6, t0 - 600, json.dumps([[t0 - 60, buy_ts + 76]])))
    conn.execute("INSERT INTO tokens(mint, symbol, supply, decimals, created_ts, windows, fetch_done) VALUES (?,?,?,?,?,?,0)",
                 (MINT2, "NOTAPE", 1e9, 6, t0 - 600, "[]"))
    conn.commit()
    analyze(conn, cfg)
    return cfg, conn


def test_no_tape_token_has_no_market_labels(tmp_path, monkeypatch):
    _, conn = _build(tmp_path, monkeypatch)
    feats = [json.loads(r[0]) for r in conn.execute("SELECT data FROM features WHERE mint=?", (MINT2,))]
    assert len(feats) == 2
    assert all(f.get("no_tape") for f in feats)
    assert all(f.get("entry_label") is None and f.get("exit_label") is None for f in feats)
    assert all("chg_60" not in f for f in feats)
    (pos,) = [json.loads(r[0]) for r in conn.execute("SELECT data FROM positions WHERE mint=?", (MINT2,))]
    assert abs(pos["pnl_sol"] - (-0.2)) < 1e-9  # PnL still counts without a tape
    assert pos["entry_label"] is None


def test_views(tmp_path, monkeypatch):
    _, conn = _build(tmp_path, monkeypatch)
    stamp = conn.execute("SELECT value FROM meta WHERE key='summary'").fetchone()[0]
    d = Data(conn, stamp)

    o = d.overview()
    assert o["closed"] == 2 and o["wins"] == 1
    assert o["positions_with_tape"] == 1
    assert {r["label"]: r["n"] for r in o["entry_labels"]}["dip_bounce"] == 1
    assert sum(o["hist"]["hold"]["counts"]) == 2
    assert sum(o["hour_buys"]) == 2 and sum(o["hour_sells"]) == 2

    p = d.trades_page("", "", "", 0.0, "", "sol", True, 0, 10)
    assert p["total"] == 4
    sols = [r["sol"] for r in p["rows"]]
    assert sols == sorted(sols, reverse=True)
    assert d.trades_page("first", "", "", 0.0, "", "ts", True, 0, 10)["total"] == 1
    assert d.trades_page("", "", "notape", 0.0, "", "ts", True, 0, 10)["total"] == 2
    assert d.trades_page("", "", "", 0.0, "0", "ts", True, 0, 10)["total"] == 2
    assert d.trades_page("", "", "", 0.0, "", "ts", True, 1, 2)["rows"][0]["ts"] < \
        d.trades_page("", "", "", 0.0, "", "ts", True, 0, 1)["rows"][0]["ts"]

    t = d.tokens_page("", "", "pnl_sol", True, 0, 10)
    assert [r["symbol"] for r in t["rows"]] == ["TEST", "NOTAPE"]
    assert d.tokens_page("", "1", "first_ts", True, 0, 10)["total"] == 1

    s = json.loads(d.strategy_bytes(1000))
    assert s["entries"]["total"] == 1 and s["exits"]["total"] == 1
    assert s["entries"]["cols"]["label"] == ["dip_bounce"]
    assert s["entries"]["cols"]["win"] == [1]
    assert s["entries"]["cols"]["hi_ratio_60"][0] < 0.9  # bought below the 60s high
    assert s["symbols"] == ["TEST"]

    e = d.event("entry", "all", d.labels_default)
    assert e["total"] == 1 and len(e["series"][0]["med"]) == 49
    assert e["series"][0]["med"][24] == 0  # price vs the last price before the trade, at t=0
    e = d.event("exit", "label", d.labels_default)
    assert e["series"][0]["name"] == "take_profit"


def test_vector_labels_match_scalar():
    rng = np.random.default_rng(1)
    L = {"window": 60, "snipe_age": 20, "near_high": 0.97, "breakout_change": 0.15, "momentum_change": 0.05,
         "dip_depth": 0.12, "bounce_min": 0.05, "take_profit": 0.10, "stop_loss": 0.10, "trail_from_peak": 0.10,
         "pressure_window": 5, "pressure_ratio": 2.0}
    n = 3000

    def col(lo, hi, holes=0.1):
        v = rng.uniform(lo, hi, n)
        v[rng.random(n) < holes] = np.nan
        return v

    c = {"age_s": col(0, 200), "chg_60": col(-0.5, 0.5), "depth_60": col(-0.5, 0), "rebound_60": col(0, 0.3),
         "pnl_at_sell": col(-0.4, 0.4), "dd_from_peak": col(-0.4, 0), "peak_gain": col(0, 0.5),
         "buy_sol_5": col(0, 5), "sell_sol_5": col(0, 5)}
    hi = col(1, 2)
    px = hi * rng.uniform(0.9, 1.0, n)
    c["hi_ratio_60"] = px / hi
    ev, xv = entry_labels(c, L, n), exit_labels(c, L, n)
    for i in range(n):
        f = {k: (None if np.isnan(v[i]) else float(v[i])) for k, v in c.items()}
        f["px_before"], f["hi_60"] = (None, None) if np.isnan(hi[i]) else (float(px[i]), float(hi[i]))
        assert ev[i] == entry_label(f, L), (i, f)
        assert xv[i] == exit_label(f, L), (i, f)


def test_api_endpoints(tmp_path, monkeypatch):
    _build(tmp_path, monkeypatch)
    monkeypatch.delenv("APP_USER", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    import tradescope.api as api
    api = importlib.reload(api)
    with TestClient(api.app) as c:
        assert c.get("/api/overview").json()["closed"] == 2
        assert c.get("/api/tokens?sort=symbol&dir=1").json()["rows"][0]["symbol"] == "NOTAPE"
        assert c.get("/api/trades?side=sell&limit=1").json()["total"] == 2
        assert c.get("/api/strategy").json()["entries"]["n"] == 1
        r = c.get("/api/event", params={"kind": "entry", "group": "label", "labels": json.dumps({"dip_depth": 0.5})})
        assert r.json()["series"][0]["name"] != "dip_bounce"  # a 50% dip threshold relabels the entry
        csv_text = c.get("/api/export/trader_trades.csv").text
        assert csv_text.count("\n") == 5 and "chg_60" in csv_text.splitlines()[0]
        assert c.get("/api/export/positions.csv").text.count("\n") == 3
