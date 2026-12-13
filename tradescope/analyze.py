"""Positions, per-trade market context (before/after) and entry/exit labels."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter
from typing import Any

import numpy as np

from .config import Config
from .db import get_meta, set_meta
from .fetch import log


def _r(x: Any, nd: int = 6) -> Any:
    if x is None:
        return None
    try:
        xf = float(x)
    except (TypeError, ValueError):
        return x
    if math.isnan(xf) or math.isinf(xf):
        return None
    return round(xf, nd)


def _clean(obj: Any) -> Any:
    """JSON-safe copy: NaN/inf -> None (browsers reject NaN in JSON)."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, np.generic):
        return _clean(obj.item())
    return obj


def _dumps(obj: Any) -> str:
    return json.dumps(_clean(obj))


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or not b or math.isnan(a) or math.isnan(b):
        return None
    return a / b - 1


# ----------------------------------------------------------------------------- labels

def entry_label(f: dict[str, Any], L: dict[str, Any]) -> str:
    w = int(L.get("window", 60))
    age = f.get("age_s")
    if age is not None and age <= float(L.get("snipe_age", 20)):
        return "snipe"
    last, hi = f.get("px_before"), f.get(f"hi_{w}")
    chg = f.get(f"chg_{w}") or 0.0
    depth = f.get(f"depth_{w}") or 0.0
    reb = f.get(f"rebound_{w}") or 0.0
    if last and hi and last >= hi * float(L.get("near_high", 0.97)):
        if chg >= float(L.get("breakout_change", 0.15)):
            return "breakout"
        if chg >= float(L.get("momentum_change", 0.05)):
            return "momentum"
    if depth <= -float(L.get("dip_depth", 0.12)):
        return "dip_bounce" if reb >= float(L.get("bounce_min", 0.05)) else "dip"
    if reb >= float(L.get("bounce_min", 0.05)):
        return "bounce"
    return "flat"


def exit_label(f: dict[str, Any], L: dict[str, Any]) -> str:
    pnl = f.get("pnl_at_sell")
    ddp = f.get("dd_from_peak")
    peak_gain = f.get("peak_gain")
    pw = int(L.get("pressure_window", 5))
    ratio = float(L.get("pressure_ratio", 2.0))
    bs, ss = f.get(f"buy_sol_{pw}") or 0.0, f.get(f"sell_sol_{pw}") or 0.0
    if pnl is not None and pnl <= -float(L.get("stop_loss", 0.10)):
        return "stop_loss"
    trail = float(L.get("trail_from_peak", 0.10))
    if ddp is not None and ddp <= -trail and (peak_gain or 0) >= trail:
        return "trailing"
    if pnl is not None and pnl >= float(L.get("take_profit", 0.10)):
        return "take_profit"
    if ss > 0 and ss >= ratio * bs:
        return "sell_pressure"
    if bs > 0 and bs >= ratio * ss:
        return "into_strength"
    return "time"


# ----------------------------------------------------------------------------- per token

class Tape:
    """Numpy view of one token's market tape in execution order."""

    def __init__(self, rows: list[sqlite3.Row], wallet: str):
        rows = [r for r in rows if r["side"] in ("buy", "sell")]
        self.rows = rows
        n = len(rows)
        self.n = n
        self.ts = np.array([r["ts"] for r in rows], dtype=np.int64)
        self.slot = np.array([r["slot"] or 0 for r in rows], dtype=np.int64)
        self.sol = np.array([r["sol"] or 0.0 for r in rows], dtype=np.float64)
        self.side = np.array([1 if r["side"] == "buy" else -1 for r in rows], dtype=np.int8)
        self.trader = np.array([1 if r["owner"] == wallet else 0 for r in rows], dtype=bool)
        owners: dict[str, int] = {}
        self.owner = np.array([owners.setdefault(r["owner"], len(owners)) for r in rows], dtype=np.int64)
        px = []
        for r in rows:
            p = r["spot_sol"] if r["spot_sol"] else r["price_sol"]
            # tips distort the exec price of tiny delta-priced trades; keep them out of the price line
            if p is None or (not r["spot_sol"] and (r["sol"] or 0) < 0.01):
                p = math.nan
            px.append(p)
        self.px = np.array(px, dtype=np.float64)
        ff = self.px.copy()
        last = math.nan
        for i in range(n):
            if math.isnan(ff[i]):
                ff[i] = last
            else:
                last = ff[i]
        # back-fill the head so the first trades have a price
        first = next((v for v in ff if not math.isnan(v)), math.nan)
        ff[np.isnan(ff)] = first
        self.ff = ff
        self.cummax = np.fmax.accumulate(np.where(np.isnan(self.px), -np.inf, self.px)) if n else self.px
        other = ~self.trader
        z = np.zeros(1)
        self.c_buy_sol = np.concatenate([z, np.cumsum(np.where(other & (self.side > 0), self.sol, 0))])
        self.c_sell_sol = np.concatenate([z, np.cumsum(np.where(other & (self.side < 0), self.sol, 0))])
        self.c_buy_n = np.concatenate([z, np.cumsum(other & (self.side > 0))])
        self.c_sell_n = np.concatenate([z, np.cumsum(other & (self.side < 0))])
        self.other_idx = np.nonzero(other)[0]

    def lookback(self, j: int, W: int, f: dict[str, Any]) -> None:
        t = self.ts[j]
        lo = int(np.searchsorted(self.ts, t - W, "left"))
        lo = min(lo, j)
        bs = self.c_buy_sol[j] - self.c_buy_sol[lo]
        ss = self.c_sell_sol[j] - self.c_sell_sol[lo]
        bn = self.c_buy_n[j] - self.c_buy_n[lo]
        sn = self.c_sell_n[j] - self.c_sell_n[lo]
        f[f"buy_sol_{W}"] = _r(bs, 4)
        f[f"sell_sol_{W}"] = _r(ss, 4)
        f[f"net_sol_{W}"] = _r(bs - ss, 4)
        f[f"buys_{W}"] = int(bn)
        f[f"sells_{W}"] = int(sn)
        f[f"tps_{W}"] = _r((bn + sn) / W, 3)
        f[f"buy_ratio_{W}"] = _r(bs / (bs + ss), 3) if bs + ss > 0 else None
        f[f"avg_buy_{W}"] = _r(bs / bn, 4) if bn else None
        seg = slice(lo, j)
        mask = (~self.trader[seg]) & (self.side[seg] > 0)
        f[f"uniq_buyers_{W}"] = int(np.unique(self.owner[seg][mask]).size)
        mask_s = (~self.trader[seg]) & (self.side[seg] < 0)
        f[f"uniq_sellers_{W}"] = int(np.unique(self.owner[seg][mask_s]).size)
        last = self.ff[j - 1] if j > 0 else self.ff[j]
        start = self.ff[lo - 1] if lo > 0 else self.ff[0]
        f[f"chg_{W}"] = _r(_pct(last, start), 4)
        p = self.px[seg]
        p = p[~np.isnan(p)]
        if p.size:
            hi = float(p.max())
            hi_i = int(p.argmax())
            low_after = float(p[hi_i:].min())
            low_before = float(p[: hi_i + 1].min())
            f[f"hi_{W}"] = hi
            f[f"lo_{W}"] = float(p.min())
            f[f"dd_hi_{W}"] = _r(_pct(last, hi), 4)
            f[f"up_lo_{W}"] = _r(_pct(last, float(p.min())), 4)
            f[f"depth_{W}"] = _r(_pct(low_after, hi), 4)
            f[f"rebound_{W}"] = _r(_pct(last, low_after), 4)
            f[f"runup_{W}"] = _r(_pct(hi, low_before), 4)
            rng = hi - float(p.min())
            f[f"range_pos_{W}"] = _r((last - float(p.min())) / rng, 3) if rng > 0 else None
        else:
            for k in ("hi", "lo", "dd_hi", "up_lo", "depth", "rebound", "runup", "range_pos"):
                f[f"{k}_{W}"] = None

    def forward(self, j: int, W: int, ref: float | None, f: dict[str, Any]) -> None:
        t = self.ts[j]
        hi_i = int(np.searchsorted(self.ts, t + W, "right"))
        seg = slice(j + 1, max(j + 1, hi_i))
        p = self.px[seg]
        p = p[~np.isnan(p)]
        end_px = self.ff[hi_i - 1] if hi_i - 1 > j else None
        f[f"f_chg_{W}"] = _r(_pct(end_px, ref), 4) if end_px is not None else None
        f[f"f_max_{W}"] = _r(_pct(float(p.max()), ref), 4) if p.size and ref else None
        f[f"f_min_{W}"] = _r(_pct(float(p.min()), ref), 4) if p.size and ref else None
        bs = self.c_buy_sol[max(j + 1, hi_i)] - self.c_buy_sol[j + 1]
        ss = self.c_sell_sol[max(j + 1, hi_i)] - self.c_sell_sol[j + 1]
        f[f"f_buy_sol_{W}"] = _r(bs, 4)
        f[f"f_sell_sol_{W}"] = _r(ss, 4)
        f[f"f_complete_{W}"] = bool(self.n and self.ts[-1] >= t + W)

    def path(self, j: int, ref: float | None, span: int = 120, step: int = 5) -> dict[str, list] | None:
        """Event study around trade j: price vs ref and others' buy/sell SOL per bucket."""
        if not ref or not self.n:
            return None
        t = int(self.ts[j])
        px, bs, ss, n = [], [], [], []
        for o in range(-span, span + 1, step):
            k = int(np.searchsorted(self.ts, t + o, "right")) - 1
            if o <= 0:
                k = min(k, j - 1)
            px.append(_r(self.ff[k] / ref - 1, 4) if k >= 0 and (o <= 0 or self.ts[-1] >= t + o) else None)
            if o < span:
                a = int(np.searchsorted(self.ts, t + o, "left"))
                b = int(np.searchsorted(self.ts, t + o + step, "left"))
                if o < 0:
                    b = min(b, j)
                    a = min(a, b)
                elif o == 0:
                    a = max(a, j + 1)
                    b = max(a, b)
                bs.append(_r(self.c_buy_sol[b] - self.c_buy_sol[a], 3))
                ss.append(_r(self.c_sell_sol[b] - self.c_sell_sol[a], 3))
                n.append(int(self.c_buy_n[b] - self.c_buy_n[a] + self.c_sell_n[b] - self.c_sell_n[a]))
        return {"px": px, "buy": bs, "sell": ss, "n": n}

    def trigger(self, j: int, big: float, f: dict[str, Any]) -> None:
        k_pos = int(np.searchsorted(self.other_idx, j, "left")) - 1
        if k_pos < 0:
            return
        k = int(self.other_idx[k_pos])
        f["prev_side"] = "buy" if self.side[k] > 0 else "sell"
        f["prev_sol"] = _r(self.sol[k], 4)
        f["prev_gap_s"] = int(self.ts[j] - self.ts[k])
        f["prev_slot_gap"] = int(self.slot[j] - self.slot[k])
        same = self.other_idx[(self.other_idx < j) & (self.slot[self.other_idx] == self.slot[j])]
        f["same_slot_before"] = int(same.size)
        # streak of same-side trades by others right before
        streak = 0
        s0 = self.side[k]
        for q in range(k_pos, max(-1, k_pos - 200), -1):
            if self.side[self.other_idx[q]] != s0:
                break
            streak += 1
        f["prev_streak"] = streak * (1 if s0 > 0 else -1)
        lo = int(np.searchsorted(self.ts, self.ts[j] - 5, "left"))
        seg = slice(lo, j)
        o = ~self.trader[seg]
        b = self.sol[seg][o & (self.side[seg] > 0)]
        s = self.sol[seg][o & (self.side[seg] < 0)]
        f["max_buy_5"] = _r(b.max(), 4) if b.size else 0.0
        f["max_sell_5"] = _r(s.max(), 4) if s.size else 0.0
        f["big_buy_5"] = bool(b.size and b.max() >= big)
        f["big_sell_5"] = bool(s.size and s.max() >= big)


def analyze(conn: sqlite3.Connection, cfg: Config) -> None:
    feats_cfg = cfg.section("features")
    L = cfg.section("labels")
    lookbacks = [int(x) for x in feats_cfg.get("lookbacks", [5, 15, 30, 60, 120, 300])]
    forwards = [int(x) for x in feats_cfg.get("forwards", [5, 15, 30, 60, 120, 300])]
    need = sorted(set(lookbacks) | {int(L.get("window", 60)), int(L.get("pressure_window", 5))})
    big = float(feats_cfg.get("big_trade_sol", 1.0))
    wallet = cfg.wallet
    tokens = {r["mint"]: dict(r) for r in conn.execute("SELECT * FROM tokens")}
    window = get_meta(conn, "window") or {}
    conn.execute("DELETE FROM features")
    conn.execute("DELETE FROM positions")
    conn.execute("DELETE FROM paths")
    pos_id = 0
    token_rows: list[dict[str, Any]] = []
    mints = [r[0] for r in conn.execute("SELECT DISTINCT mint FROM trades WHERE is_trader=1")]
    log(f"analyzing {len(mints)} tokens")
    for n_tok, mint in enumerate(mints, 1):
        tok = tokens.get(mint) or {}
        supply = tok.get("supply") or 1e9
        created = tok.get("created_ts")
        rows = conn.execute(
            "SELECT * FROM trades WHERE mint=? ORDER BY slot, COALESCE(tx_idx, 0), sig", (mint,)).fetchall()
        # only a complete market tape gives market context; otherwise the "tape" would be the trader's own
        # trades and every lookback/label would be computed from them alone
        has_tape = bool(tok.get("fetch_done"))
        tape = Tape(rows if has_tape else [], wallet)
        wins = json.loads(tok.get("windows") or "[]")
        from_creation = bool(created and wins and wins[0][0] <= created)
        # trader trades include transfers (in/out); the tape holds only buys/sells
        trader_all = [r for r in rows if r["owner"] == wallet]
        tape_index = {(r["sig"], r["owner"]): i for i, r in enumerate(tape.rows)}

        holding, cost, max_hold = 0.0, 0.0, 0.0
        pos: dict[str, Any] | None = None
        positions: list[dict[str, Any]] = []
        pending_paths: list[tuple] = []

        def close(p: dict[str, Any]) -> None:
            positions.append(p)

        for r in trader_all:
            j = tape_index.get((r["sig"], r["owner"]))
            f: dict[str, Any] = {
                "id": r["id"], "sig": r["sig"], "ts": r["ts"], "slot": r["slot"], "side": r["side"],
                "tokens": _r(r["token_amt"], 2), "sol": _r(r["sol"], 6), "usd": _r(r["usd"], 2),
                "price": r["price_sol"], "mcap_sol": _r((r["price_sol"] or 0) * supply, 2),
                "venue": r["venue"], "quote": r["quote_mint"], "fee_sol": _r(r["fee_sol"], 6),
                "age_s": int(r["ts"] - created) if created else None,
            }
            if f["mcap_sol"] is not None and r["sol"]:
                f["mcap_usd"] = _r(f["mcap_sol"] * (r["usd"] / r["sol"]), 0)
            if not has_tape:
                f["no_tape"] = True
            if j is not None:
                f["px_before"] = float(tape.ff[j - 1]) if j > 0 else float(tape.ff[j])
                ath = float(tape.cummax[j - 1]) if j > 0 else math.nan
                f["ath_before"] = None if (math.isinf(ath) or math.isnan(ath)) else ath
                f["dd_ath"] = _r(_pct(f["px_before"], f["ath_before"]), 4)
                f["ath_true"] = from_creation
                f["trades_before"] = int(j)
                for W in need:
                    tape.lookback(j, W, f)
                ref = r["price_sol"] or f["px_before"]
                for W in forwards:
                    tape.forward(j, W, ref, f)
                tape.trigger(j, big, f)

            side = r["side"]
            if side in ("buy", "sell") and r["sol"] is None:
                f["unpriced"] = True
            # ---------------- positions
            if side in ("buy", "in"):
                if pos is None:
                    pos_id += 1
                    pos = {"id": pos_id, "mint": mint, "open_ts": r["ts"], "buys": 0, "sells": 0,
                           "sol_in": 0.0, "sol_out": 0.0, "usd_in": 0.0, "usd_out": 0.0,
                           "tok_in": 0.0, "tok_out": 0.0, "fees": 0.0, "transfers": 0,
                           "partial": False, "first_buy": None, "first_sell_ts": None,
                           "last_buy_ts": None, "sell_times": [], "buy_times": [], "entry_px": None,
                           "entry_feat": None, "exit_feat": None}
                holding += r["token_amt"] or 0
                max_hold = max(max_hold, holding)
                if side == "buy":
                    pos["buys"] += 1
                    pos["sol_in"] += r["sol"] or 0
                    pos["usd_in"] += r["usd"] or 0
                    pos["tok_in"] += r["token_amt"] or 0
                    cost += r["sol"] or 0
                    pos["buy_times"].append(r["ts"])
                    pos["last_buy_ts"] = r["ts"]
                    if pos["first_buy"] is None:
                        pos["first_buy"] = r["ts"]
                        pos["entry_px"] = r["price_sol"]
                        pos["entry_feat"] = f
                        f["entry_label"] = entry_label(f, L) if has_tape else None
                        if j is not None:
                            pending_paths.append((r["id"], "entry", f, pos["id"], tape.path(j, f.get("px_before"))))
                    f["scale_in"] = pos["buys"] > 1
                    if pos["buys"] > 1 and has_tape:
                        f["entry_label"] = entry_label(f, L)
                else:
                    pos["transfers"] += 1
                f["position_id"] = pos["id"]
                f["holding_after"] = _r(holding, 2)
                if f.get("unpriced"):
                    pos["unpriced"] = True
            elif side in ("sell", "out"):
                if pos is None:  # sold tokens bought before the window
                    pos_id += 1
                    pos = {"id": pos_id, "mint": mint, "open_ts": r["ts"], "buys": 0, "sells": 0,
                           "sol_in": 0.0, "sol_out": 0.0, "usd_in": 0.0, "usd_out": 0.0,
                           "tok_in": 0.0, "tok_out": 0.0, "fees": 0.0, "transfers": 0,
                           "partial": True, "first_buy": None, "first_sell_ts": None,
                           "last_buy_ts": None, "sell_times": [], "buy_times": [], "entry_px": None,
                           "entry_feat": None, "exit_feat": None}
                amt = r["token_amt"] or 0
                frac = min(1.0, amt / holding) if holding > 0 else 1.0
                avg_cost = cost / holding if holding > 0 else None
                if side == "sell":
                    pos["sells"] += 1
                    pos["sol_out"] += r["sol"] or 0
                    pos["usd_out"] += r["usd"] or 0
                    pos["tok_out"] += amt
                    pos["sell_times"].append(r["ts"])
                    if pos["first_sell_ts"] is None:
                        pos["first_sell_ts"] = r["ts"]
                    f["pnl_at_sell"] = _r(_pct(r["price_sol"], avg_cost), 4) if avg_cost else None
                    f["frac_sold"] = _r(frac, 3)
                    if pos["first_buy"] is not None and j is not None:
                        a = int(np.searchsorted(tape.ts, pos["first_buy"], "left"))
                        seg = tape.px[a:j]
                        seg = seg[~np.isnan(seg)]
                        if seg.size and pos["entry_px"]:
                            peak = float(seg.max())
                            f["peak_since_entry"] = peak
                            f["peak_gain"] = _r(_pct(peak, pos["entry_px"]), 4)
                            f["dd_from_peak"] = _r(_pct(f.get("px_before"), peak), 4)
                        f["since_entry_s"] = int(r["ts"] - pos["first_buy"])
                    f["exit_label"] = exit_label(f, L) if has_tape else None
                    if pos["exit_feat"] is None:
                        pos["exit_feat"] = f
                        if j is not None:
                            pending_paths.append((r["id"], "exit", f, pos["id"], tape.path(j, f.get("px_before"))))
                else:
                    pos["transfers"] += 1
                if f.get("unpriced"):
                    pos["unpriced"] = True
                cost -= cost * frac
                holding = max(0.0, holding - amt)
                f["position_id"] = pos["id"]
                f["holding_after"] = _r(holding, 2)
            if pos is not None:
                pos["fees"] += r["fee_sol"] or 0
            label = f.get("entry_label") or f.get("exit_label")
            conn.execute("INSERT OR REPLACE INTO features(trade_id, mint, ts, side, position_id, label, data) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (r["id"], mint, r["ts"], side, f.get("position_id"), label, _dumps(f)))
            if pos is not None and holding <= 1e-6 * max_hold:
                pos["close_ts"] = r["ts"]
                close(pos)
                pos, holding, cost, max_hold = None, 0.0, 0.0, 0.0
        if pos is not None:
            pos["close_ts"] = None
            close(pos)

        # ---------------- position metrics
        for p in positions:
            end_ts = p["close_ts"] or (int(tape.ts[-1]) if tape.n else p["open_ts"])
            p["closed"] = p["close_ts"] is not None
            p["hold_s"] = (p["close_ts"] - p["first_buy"]) if (p["close_ts"] and p["first_buy"]) else None
            ok = p["closed"] and not p["partial"] and not p.get("unpriced")
            p["pnl_sol"] = p["sol_out"] - p["sol_in"] if ok else None
            p["pnl_usd"] = p["usd_out"] - p["usd_in"] if ok else None
            p["pnl_pct"] = (p["sol_out"] / p["sol_in"] - 1) if (p["pnl_sol"] is not None and p["sol_in"]) else None
            p["avg_entry"] = p["sol_in"] / p["tok_in"] if p["tok_in"] else None
            p["avg_exit"] = p["sol_out"] / p["tok_out"] if p["tok_out"] else None
            p["first_sell_after_s"] = (p["first_sell_ts"] - p["first_buy"]) if (p["first_sell_ts"] and p["first_buy"]) else None
            p["buy_span_s"] = (max(p["buy_times"]) - min(p["buy_times"])) if p["buy_times"] else None
            p["sell_span_s"] = (max(p["sell_times"]) - min(p["sell_times"])) if p["sell_times"] else None
            if tape.n and p["first_buy"] and p["avg_entry"]:
                a = int(np.searchsorted(tape.ts, p["first_buy"], "left"))
                b = int(np.searchsorted(tape.ts, end_ts, "right"))
                seg = tape.px[a:b]
                seg = seg[~np.isnan(seg)]
                if seg.size:
                    peak, trough = float(seg.max()), float(seg.min())
                    p["max_gain"] = _pct(peak, p["avg_entry"])
                    p["max_dd"] = _pct(trough, p["avg_entry"])
                    if p["avg_exit"] and peak > p["avg_entry"]:
                        p["exit_efficiency"] = (p["avg_exit"] - p["avg_entry"]) / (peak - p["avg_entry"])
            ef, xf = p.pop("entry_feat"), p.pop("exit_feat")
            p["entry_label"] = ef.get("entry_label") if ef else None
            p["exit_label"] = xf.get("exit_label") if xf else None
            p["entry_mcap_sol"] = ef.get("mcap_sol") if ef else None
            p["entry_mcap_usd"] = ef.get("mcap_usd") if ef else None
            p["entry_age_s"] = ef.get("age_s") if ef else None
            p["symbol"] = tok.get("symbol")
            p.pop("buy_times")
            p.pop("sell_times")
            p = {k: _r(v, 6) if isinstance(v, float) else v for k, v in p.items()}
            conn.execute("INSERT INTO positions(id, mint, open_ts, close_ts, entry_label, exit_label, pnl_sol, data) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (p["id"], mint, p["open_ts"], p["close_ts"], p["entry_label"], p["exit_label"],
                          p["pnl_sol"], _dumps(p)))

        pnl_by = {p["id"]: p.get("pnl_sol") for p in positions}
        for tid, kind, f, pid, path in pending_paths:
            if path is None:
                continue
            pnl = pnl_by.get(pid)
            label = f.get("entry_label") if kind == "entry" else f.get("exit_label")
            conn.execute("INSERT OR REPLACE INTO paths(trade_id, kind, label, win, data) VALUES (?,?,?,?,?)",
                         (tid, kind, label, None if pnl is None else int(pnl > 0), _dumps(path)))

        tb = [r for r in trader_all if r["side"] == "buy"]
        ts_ = [r for r in trader_all if r["side"] == "sell"]
        closed = [p for p in positions if p.get("pnl_sol") is not None]
        token_rows.append({
            "mint": mint, "symbol": tok.get("symbol"), "name": tok.get("name"), "image": tok.get("image"),
            "created_ts": created, "positions": len(positions), "buys": len(tb), "sells": len(ts_),
            "sol_in": _r(sum(r["sol"] or 0 for r in tb), 4), "sol_out": _r(sum(r["sol"] or 0 for r in ts_), 4),
            "usd_in": _r(sum(r["usd"] or 0 for r in tb), 2), "usd_out": _r(sum(r["usd"] or 0 for r in ts_), 2),
            "pnl_sol": _r(sum((p["sol_out"] - p["sol_in"]) for p in closed), 4),
            "first_ts": trader_all[0]["ts"] if trader_all else None,
            "last_ts": trader_all[-1]["ts"] if trader_all else None,
            "first_age_s": (trader_all[0]["ts"] - created) if (trader_all and created) else None,
            "market_trades": max(0, tape.n - len(tb) - len(ts_)), "truncated": bool(tok.get("truncated")),
            "fetched": has_tape,
            "venues": dict(Counter(r["venue"] for r in trader_all)),
            "entry_labels": dict(Counter(p.get("entry_label") for p in positions if p.get("entry_label"))),
        })
        if n_tok % 50 == 0:
            conn.commit()
            log(f"  {n_tok}/{len(mints)} tokens")
    set_meta(conn, "tokens_summary", _clean(token_rows))
    set_meta(conn, "labels_default", L)
    _summary(conn, cfg, window)
    conn.commit()
    log("analysis done")


def _summary(conn: sqlite3.Connection, cfg: Config, window: dict[str, Any]) -> None:
    t = conn.execute("""SELECT
        SUM(side='buy'), SUM(side='sell'), SUM(CASE WHEN side='buy' THEN sol END), SUM(CASE WHEN side='sell' THEN sol END),
        SUM(CASE WHEN side='buy' THEN usd END), SUM(CASE WHEN side='sell' THEN usd END), COUNT(DISTINCT mint),
        SUM(fee_sol), MIN(ts), MAX(ts)
        FROM trades WHERE is_trader=1""").fetchone()
    pos = [json.loads(r[0]) for r in conn.execute("SELECT data FROM positions")]
    closed = [p for p in pos if p.get("pnl_sol") is not None]
    wins = [p for p in closed if p["pnl_sol"] > 0]
    holds = sorted(p["hold_s"] for p in closed if p.get("hold_s") is not None)
    market = conn.execute("SELECT COUNT(*) FROM trades WHERE is_trader=0").fetchone()[0]
    tok = conn.execute("SELECT COUNT(*), SUM(fetch_done), SUM(truncated) FROM tokens").fetchone()
    set_meta(conn, "summary", {
        "wallet": cfg.wallet, "window": window,
        "buys": t[0] or 0, "sells": t[1] or 0, "sol_bought": _r(t[2], 3), "sol_sold": _r(t[3], 3),
        "usd_bought": _r(t[4], 0), "usd_sold": _r(t[5], 0), "tokens": t[6] or 0, "fees_sol": _r(t[7], 4),
        "first_ts": t[8], "last_ts": t[9],
        "positions": len(pos), "closed_positions": len(closed), "open_positions": sum(1 for p in pos if not p.get("closed")),
        "partial_positions": sum(1 for p in pos if p.get("partial")),
        "win_rate": _r(len(wins) / len(closed), 4) if closed else None,
        "pnl_sol": _r(sum(p["pnl_sol"] for p in closed), 4),
        "pnl_usd": _r(sum(p.get("pnl_usd") or 0 for p in closed), 2),
        "median_hold_s": holds[len(holds) // 2] if holds else None,
        "unpriced_positions": sum(1 for p in pos if p.get("unpriced")),
        "market_trades": market, "tokens_fetched": tok[1] or 0, "tokens_truncated": tok[2] or 0,
        "analyzed_at": int(time.time()),
    })
