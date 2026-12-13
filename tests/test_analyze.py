"""Analysis on a synthetic tape: a scripted dip + bounce entry and a take-profit exit."""

import json

from tradescope.analyze import analyze
from tradescope.config import load_config
from tradescope.db import connect, get_meta, insert_trades

W = "haqq6qnVBCZt97amh9VUFZRFCkD6NJxoYifacCuqqqq"
MINT = "TestMint1111111111111111111111111111111111"


def _trade(i, ts, owner, side, price, sol):
    return {"sig": f"sig{i}", "slot": 1000 + i, "tx_idx": 0, "ts": ts, "mint": MINT, "owner": owner,
            "side": side, "token_amt": sol / price, "quote_mint": "So11111111111111111111111111111111111111112",
            "quote_amt": sol, "sol": sol, "usd": sol * 150, "price_sol": price, "spot_sol": price,
            "venue": "pump", "source": "pump_event", "fee_sol": 0.0, "is_trader": int(owner == W)}


def test_dip_bounce_entry_and_take_profit(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADESCOPE_DB", str(tmp_path / "t.sqlite"))
    cfg = load_config()
    conn = connect(cfg.db_path)
    t0 = 1_800_000_000
    # price path: 1.0 -> 1.3 (pump) -> 1.0 (dip -23%) -> 1.1 (bounce +10%) | trader buys | -> 1.5 | trader sells
    path = [1.0, 1.1, 1.2, 1.3, 1.25, 1.15, 1.05, 1.0, 1.05, 1.1]
    rows, i = [], 0
    for k, p in enumerate(path):
        side = "buy" if k == 0 or p >= path[k - 1] else "sell"
        rows.append(_trade(i, t0 + k * 4, f"other{k}", side, p, 0.5)); i += 1
    buy_ts = t0 + len(path) * 4
    rows.append(_trade(i, buy_ts, W, "buy", 1.1, 1.0)); i += 1
    for k, p in enumerate([1.2, 1.3, 1.4, 1.5]):
        rows.append(_trade(i, buy_ts + 3 + k * 3, f"late{k}", "buy", p, 0.8)); i += 1
    sell_ts = buy_ts + 16
    tokens = 1.0 / 1.1
    sell = _trade(i, sell_ts, W, "sell", 1.5, 1.5 * tokens)
    sell["token_amt"] = tokens
    rows.append(sell)
    insert_trades(conn, rows)
    conn.execute("INSERT INTO tokens(mint, symbol, supply, decimals, created_ts, windows, fetch_done) VALUES (?,?,?,?,?,?,1)",
                 (MINT, "TEST", 1e9, 6, t0 - 600, json.dumps([[t0 - 60, sell_ts + 60]])))
    conn.commit()

    analyze(conn, cfg)

    feats = {r["side"]: json.loads(r["data"]) for r in conn.execute("SELECT side, data FROM features")}
    buy, sel = feats["buy"], feats["sell"]
    assert buy["entry_label"] == "dip_bounce"
    assert buy["depth_60"] < -0.2 and buy["rebound_60"] > 0.05
    assert buy["prev_side"] == "buy" and buy["sells_60"] >= 4
    assert buy["f_max_30"] > 0.3
    assert sel["exit_label"] == "take_profit"
    assert abs(sel["pnl_at_sell"] - (1.5 / 1.1 - 1)) < 1e-3
    (pos,) = [json.loads(r[0]) for r in conn.execute("SELECT data FROM positions")]
    assert pos["closed"] and pos["buys"] == 1 and pos["sells"] == 1
    assert abs(pos["pnl_sol"] - (1.5 / 1.1 - 1.0)) < 1e-3
    assert pos["hold_s"] == 16
    s = get_meta(conn, "summary")
    assert s["win_rate"] == 1.0
    paths = conn.execute("SELECT kind FROM paths").fetchall()
    assert {p[0] for p in paths} == {"entry", "exit"}
