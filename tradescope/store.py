"""In-memory column store for the API.

The tables hold one JSON document per trade/position. At hundreds of thousands of rows the browser cannot take
them whole, so the API loads the few columns each view needs into numpy arrays once (rebuilt when `analyze`
runs again) and serves pages, aggregates and samples from them.
"""

from __future__ import annotations

import gzip
import json
from array import array
import math
import sqlite3
import threading
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .db import connect

ENTRY_LABELS = ["snipe", "breakout", "momentum", "dip", "dip_bounce", "bounce", "flat"]
EXIT_LABELS = ["take_profit", "trailing", "stop_loss", "sell_pressure", "into_strength", "time"]
LABELS = ENTRY_LABELS + EXIT_LABELS
LABEL_CODE = {l: i for i, l in enumerate(LABELS)}

WINDOWS = [5, 15, 30, 60, 120, 300]
PRESSURE_WINDOWS = [5, 15, 30, 60]

# columns of the Trades table
TRADE_NUM = ["sol", "mcap_usd", "age_s", "chg_15", "chg_60", "dd_hi_60", "rebound_60", "buy_ratio_15", "tps_15",
             "prev_sol", "prev_slot_gap", "pnl_at_sell", "f_chg_30", "since_entry_s"]

# indicators shown on the Strategy page (keep in step with FEATURES in web/strategy.js)
FEATURE_KEYS = [
    "chg_5", "chg_15", "chg_30", "chg_60", "chg_120", "chg_300", "dd_hi_15", "dd_hi_60", "dd_hi_300",
    "depth_60", "rebound_15", "rebound_60", "runup_60", "range_pos_60", "dd_ath",
    "buy_sol_5", "sell_sol_5", "net_sol_15", "net_sol_60", "buy_ratio_5", "buy_ratio_15", "buy_ratio_60",
    "tps_5", "tps_15", "tps_60", "uniq_buyers_15", "uniq_buyers_60",
    "prev_sol", "prev_slot_gap", "prev_streak", "max_buy_5", "max_sell_5", "age_s", "mcap_usd", "sol",
    "f_chg_5", "f_chg_30", "f_max_60", "f_min_60", "pnl_at_sell", "peak_gain", "dd_from_peak", "since_entry_s",
]
ENTRY_INPUTS = [f"{k}_{w}" for w in WINDOWS for k in ("chg", "depth", "rebound", "hi_ratio")] + ["age_s"]
EXIT_INPUTS = [f"{k}_{w}" for w in PRESSURE_WINDOWS for k in ("buy_sol", "sell_sol")] + \
    ["pnl_at_sell", "dd_from_peak", "peak_gain"]
ENTRY_KEYS = list(dict.fromkeys(FEATURE_KEYS + ENTRY_INPUTS))
EXIT_KEYS = list(dict.fromkeys(FEATURE_KEYS + EXIT_INPUTS))

POS_NUM = ["open_ts", "close_ts", "pnl_sol", "pnl_pct", "hold_s", "first_sell_after_s", "buys", "sells",
           "sell_span_s", "entry_mcap_usd", "entry_age_s", "exit_efficiency", "sol_in"]

# histogram edges (labels for the custom ones live in web/app.js)
HOLD_EDGES = [0, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1800, 3600, 1e12]
PNL_EDGES = [-1, -0.5, -0.3, -0.2, -0.1, -0.05, 0, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 1e9]
BUY_EDGES = [0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 1e9]
AGE_EDGES = [0, 5, 10, 20, 30, 60, 120, 300, 600, 1800, 3600, 21600, 86400, 1e12]
EFF_EDGES = [-10, -1, -0.5, 0, 0.25, 0.5, 0.75, 0.9, 1.01]
COUNT_EDGES = [1, 2, 3, 4, 5, 6, 8, 11, 16, 1e9]


def _log_edges(lo: float, hi: float, per_decade: int) -> list[float]:
    out, v = [0.0], lo
    while v < hi:
        out.append(v)
        v *= 10 ** (1 / per_decade)
    out.append(1e15)
    return out


MCAP_EDGES = _log_edges(1000, 1e8, 3)


def _f(v: Any) -> float:
    if v is None or isinstance(v, (str, dict, list)):
        return math.nan
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def _py(v: Any) -> Any:
    """numpy scalar -> JSON-safe python value."""
    if isinstance(v, (np.floating, float)):
        v = float(v)
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.bool_):
        return bool(v)
    return v


def _sig(a: np.ndarray, digits: int = 5) -> list:
    """Float column -> list rounded to `digits` significant digits, NaN -> None (keeps the JSON small)."""
    out = []
    for v in a.tolist():
        if v != v or v in (math.inf, -math.inf):
            out.append(None)
        elif v == int(v) and abs(v) < 1e15:
            out.append(int(v))
        else:
            out.append(float(f"{v:.{digits}g}"))
    return out


def hist(values: np.ndarray, edges: list[float]) -> list[int]:
    """Counts per bin; same rule as the old client-side binCounts (last bin is closed on the right)."""
    v = values[np.isfinite(values)]
    idx = np.searchsorted(np.asarray(edges, dtype=np.float64), v, "right") - 1
    idx = idx[idx >= 0]
    idx = np.minimum(idx, len(edges) - 2)
    return np.bincount(idx, minlength=len(edges) - 1).astype(int).tolist()


def _nanq(m: np.ndarray, q: float) -> list:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        r = np.nanquantile(m, q, axis=0) if m.shape[0] else np.full(m.shape[1], np.nan)
    return _sig(r, 4)


def _nanmean0(m: np.ndarray) -> list:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        r = np.nanmean(m, axis=0) if m.shape[0] else np.zeros(m.shape[1])
    return _sig(np.nan_to_num(r, nan=0.0), 4)


def _median(a: np.ndarray) -> float | None:
    a = a[np.isfinite(a)]
    return float(np.median(a)) if a.size else None


def _quantile(a: np.ndarray, q: float) -> float | None:
    a = a[np.isfinite(a)]
    return float(np.quantile(a, q)) if a.size else None


# ----------------------------------------------------------------------------- vectorised labels

def entry_labels(c: dict[str, np.ndarray], L: dict[str, Any], n: int) -> np.ndarray:
    """Vector version of analyze.entry_label over feature columns (NaN = missing)."""
    nan = np.full(n, np.nan)
    w = int(L.get("window", 60))
    age = c.get("age_s", nan)
    hr = c.get(f"hi_ratio_{w}", nan)
    chg = np.nan_to_num(c.get(f"chg_{w}", nan), nan=0.0)
    depth = np.nan_to_num(c.get(f"depth_{w}", nan), nan=0.0)
    reb = np.nan_to_num(c.get(f"rebound_{w}", nan), nan=0.0)
    with np.errstate(invalid="ignore"):
        at_hi = hr >= float(L.get("near_high", 0.97))
        dip = depth <= -float(L.get("dip_depth", 0.12))
        bounced = reb >= float(L.get("bounce_min", 0.05))
        conds = [age <= float(L.get("snipe_age", 20)),
                 at_hi & (chg >= float(L.get("breakout_change", 0.15))),
                 at_hi & (chg >= float(L.get("momentum_change", 0.05))),
                 dip & bounced, dip, bounced]
    return np.select(conds, ["snipe", "breakout", "momentum", "dip_bounce", "dip", "bounce"], "flat").astype(object)


def exit_labels(c: dict[str, np.ndarray], L: dict[str, Any], n: int) -> np.ndarray:
    nan = np.full(n, np.nan)
    pw = int(L.get("pressure_window", 5))
    ratio = float(L.get("pressure_ratio", 2.0))
    trail = float(L.get("trail_from_peak", 0.10))
    pnl, ddp = c.get("pnl_at_sell", nan), c.get("dd_from_peak", nan)
    pg = np.nan_to_num(c.get("peak_gain", nan), nan=0.0)
    bs = np.nan_to_num(c.get(f"buy_sol_{pw}", nan), nan=0.0)
    ss = np.nan_to_num(c.get(f"sell_sol_{pw}", nan), nan=0.0)
    with np.errstate(invalid="ignore"):
        conds = [pnl <= -float(L.get("stop_loss", 0.10)),
                 (ddp <= -trail) & (pg >= trail),
                 pnl >= float(L.get("take_profit", 0.10)),
                 (ss > 0) & (ss >= ratio * bs),
                 (bs > 0) & (bs >= ratio * ss)]
    return np.select(conds, ["stop_loss", "trailing", "take_profit", "sell_pressure", "into_strength"],
                     "time").astype(object)


# ----------------------------------------------------------------------------- the store

class Data:
    """One immutable snapshot of the analysed tables."""

    def __init__(self, conn: sqlite3.Connection, stamp: str):
        t0 = time.monotonic()
        self.stamp = stamp
        self.summary = json.loads(stamp) if stamp else {}
        self.mints: list[str] = []
        self.mint_idx: dict[str, int] = {}
        self.symbols: list[str] = []
        self.fetched: list[bool] = []
        for mint, sym, done in conn.execute("SELECT mint, symbol, fetch_done FROM tokens"):
            self.mint_idx[mint] = len(self.mints)
            self.mints.append(mint)
            self.symbols.append(sym or mint[:6])
            self.fetched.append(bool(done))
        row = conn.execute("SELECT value FROM meta WHERE key='tokens_summary'").fetchone()
        self.tokens: list[dict[str, Any]] = json.loads(row[0]) if row else []
        row = conn.execute("SELECT value FROM meta WHERE key='labels_default'").fetchone()
        self.labels_default = json.loads(row[0]) if row else {}
        self._load_positions(conn)
        self._load_features(conn)
        self._load_paths(conn)
        self._overview: dict[str, Any] | None = None
        self._strategy: dict[int, bytes] = {}
        self.load_seconds = round(time.monotonic() - t0, 1)

    def _mi(self, mint: str) -> int:
        i = self.mint_idx.get(mint)
        if i is None:
            i = self.mint_idx[mint] = len(self.mints)
            self.mints.append(mint)
            self.symbols.append(mint[:6])
            self.fetched.append(False)
        return i

    # ---- positions
    def _load_positions(self, conn: sqlite3.Connection) -> None:
        cols = {k: array("d") for k in POS_NUM}
        ids, mi, closed, partial, unpriced, el, xl = [], [], [], [], [], [], []
        for mint, data in conn.execute("SELECT mint, data FROM positions ORDER BY id"):
            p = json.loads(data)
            ids.append(p.get("id"))
            mi.append(self._mi(mint))
            closed.append(bool(p.get("closed")))
            partial.append(bool(p.get("partial")))
            unpriced.append(bool(p.get("unpriced")))
            el.append(p.get("entry_label"))
            xl.append(p.get("exit_label"))
            for k in POS_NUM:
                cols[k].append(_f(p.get(k)))
        self.pos = {k: np.frombuffer(v, dtype=np.float64) for k, v in cols.items()}
        self.pos["id"] = np.asarray(ids, dtype=np.int64)
        self.pos["mint"] = np.asarray(mi, dtype=np.int64)
        self.pos["closed"] = np.asarray(closed, dtype=bool)
        self.pos["partial"] = np.asarray(partial, dtype=bool)
        self.pos["unpriced"] = np.asarray(unpriced, dtype=bool)
        self.pos["entry_label"] = np.asarray(el, dtype=object)
        self.pos["exit_label"] = np.asarray(xl, dtype=object)
        self.pos_row = {int(pid): i for i, pid in enumerate(self.pos["id"].tolist())}

    # ---- trader trades (features table)
    def _load_features(self, conn: sqlite3.Connection) -> None:
        num = {k: array("f") for k in TRADE_NUM}
        ids, ts, mi, pid = array("q"), array("q"), array("q"), array("q")
        side, label, prev = array("b"), array("h"), array("b")
        scale, tape = array("b"), array("b")
        ent = {k: array("d") for k in ENTRY_KEYS}
        ext = {k: array("d") for k in EXIT_KEYS}
        ent_meta: list[tuple] = []
        ext_meta: list[tuple] = []
        seen_exit: set[int] = set()
        side_code = {"buy": 1, "sell": -1, "in": 2, "out": -2}
        for tid, mint, data in conn.execute("SELECT trade_id, mint, data FROM features ORDER BY ts, trade_id"):
            f = json.loads(data)
            m = self._mi(mint)
            s = f.get("side")
            lab = f.get("entry_label") or f.get("exit_label")
            p = f.get("position_id")
            ids.append(tid)
            ts.append(int(f.get("ts") or 0))
            mi.append(m)
            side.append(side_code.get(s, 0))
            label.append(LABEL_CODE.get(lab, -1))
            scale.append(1 if f.get("scale_in") else 0)
            prev.append({"buy": 1, "sell": -1}.get(f.get("prev_side"), 0))
            pid.append(-1 if p is None else int(p))
            tape.append(0 if f.get("no_tape") else 1)
            for k in TRADE_NUM:
                num[k].append(_f(f.get(k)))
            if f.get("no_tape"):
                continue
            # strategy rows: each position's first buy, and its first sell after a known entry
            if s == "buy" and f.get("entry_label") and not f.get("scale_in"):
                pb = f.get("px_before")
                for w in WINDOWS:
                    hi = f.get(f"hi_{w}")
                    f[f"hi_ratio_{w}"] = (pb / hi) if (pb and hi) else None
                for k in ENTRY_KEYS:
                    ent[k].append(_f(f.get(k)))
                ent_meta.append((tid, f.get("ts") or 0, m, -1 if p is None else p, f.get("entry_label")))
            elif s == "sell" and p is not None and f.get("since_entry_s") is not None and p not in seen_exit:
                seen_exit.add(p)
                for k in EXIT_KEYS:
                    ext[k].append(_f(f.get(k)))
                ext_meta.append((tid, f.get("ts") or 0, m, p, f.get("exit_label")))
        self.tr = {k: np.frombuffer(v, dtype=np.float32) for k, v in num.items()}
        self.tr["id"] = np.frombuffer(ids, dtype=np.int64)
        self.tr["ts"] = np.frombuffer(ts, dtype=np.int64)
        self.tr["mint"] = np.frombuffer(mi, dtype=np.int64)
        self.tr["side"] = np.frombuffer(side, dtype=np.int8)
        self.tr["label"] = np.frombuffer(label, dtype=np.int16)
        self.tr["scale_in"] = np.frombuffer(scale, dtype=np.int8).astype(bool)
        self.tr["prev_side"] = np.frombuffer(prev, dtype=np.int8)
        self.tr["position_id"] = np.frombuffer(pid, dtype=np.int64)
        self.tr["tape"] = np.frombuffer(tape, dtype=np.int8).astype(bool)
        self.entries = self._group(ent, ent_meta)
        self.exits = self._group(ext, ext_meta)

    def _group(self, cols: dict[str, array], meta: list[tuple]) -> dict[str, Any]:
        g: dict[str, Any] = {k: np.frombuffer(v, dtype=np.float64) for k, v in cols.items()}
        g["id"] = np.asarray([m[0] for m in meta], dtype=np.int64)
        g["ts"] = np.asarray([m[1] for m in meta], dtype=np.int64)
        g["mint"] = np.asarray([m[2] for m in meta], dtype=np.int64)
        g["position_id"] = np.asarray([m[3] for m in meta], dtype=np.int64)
        g["label"] = np.asarray([m[4] for m in meta], dtype=object)
        rows = [self.pos_row.get(int(p), -1) for p in g["position_id"].tolist()]
        r = np.asarray(rows, dtype=np.int64)
        ok = r >= 0
        for k in ("pnl_sol", "pnl_pct", "hold_s"):
            v = np.full(len(r), np.nan)
            v[ok] = self.pos[k][r[ok]]
            g[k] = v
        g["n"] = len(meta)
        g["row"] = {int(t): i for i, t in enumerate(g["id"].tolist())}
        return g

    # ---- event-study paths
    def _load_paths(self, conn: sqlite3.Connection) -> None:
        """Preallocated float32 matrices (one row per path) so ~100k paths cost tens of MB, not hundreds."""
        self.paths = {}
        row = conn.execute("SELECT data FROM paths LIMIT 1").fetchone()
        width = len(json.loads(row[0]).get("px") or []) if row else 49
        width = width or 49
        nan = math.nan
        for kind in ("entry", "exit"):
            n = conn.execute("SELECT COUNT(*) FROM paths WHERE kind=?", (kind,)).fetchone()[0]
            px = np.full((n, width), np.nan, dtype=np.float32)
            buy = np.full((n, width - 1), np.nan, dtype=np.float32)
            sell = np.full((n, width - 1), np.nan, dtype=np.float32)
            cnt = np.full((n, width - 1), np.nan, dtype=np.float32)
            ids = np.zeros(n, dtype=np.int64)
            win = np.full(n, -1, dtype=np.int8)
            labels: list[Any] = [None] * n
            i = 0
            for tid, label, w, data in conn.execute("SELECT trade_id, label, win, data FROM paths WHERE kind=?", (kind,)):
                if i >= n:
                    break
                d = json.loads(data)
                p = d.get("px") or []
                if len(p) != width:
                    continue
                px[i] = [nan if v is None else v for v in p]
                for key, m in (("buy", buy), ("sell", sell), ("n", cnt)):
                    v = d.get(key) or []
                    if len(v) == width - 1:
                        m[i] = [nan if x is None else x for x in v]
                ids[i] = tid
                win[i] = -1 if w is None else int(w)
                labels[i] = label
                i += 1
            self.paths[kind] = {"id": ids[:i], "label": np.asarray(labels[:i], dtype=object), "win": win[:i],
                                "px": px[:i], "buy": buy[:i], "sell": sell[:i], "n": cnt[:i]}
        self.path_width = width

    # ------------------------------------------------------------------------- views
    def overview(self) -> dict[str, Any]:
        if self._overview is not None:
            return self._overview
        P, T = self.pos, self.tr
        has = np.isfinite(P["pnl_sol"])
        wins = has & (P["pnl_sol"] > 0)
        buys = T["side"] == 1
        sells = T["side"] == -1
        # realized PnL per day (UTC, by close time)
        daily: dict[str, float] = {}
        for ts, v in zip(P["close_ts"][has].tolist(), P["pnl_sol"][has].tolist()):
            if ts == ts:
                d = datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d")
                daily[d] = daily.get(d, 0.0) + v
        hours = (T["ts"] % 86400) // 3600

        def label_stats(key: str, order: list[str]) -> list[dict[str, Any]]:
            out = []
            lab = P[key]
            for l in order:
                m = lab == l
                c = m & has
                n_c = int(c.sum())
                out.append({"label": l, "n": int(m.sum()), "closed": n_c,
                            "win_rate": float((c & wins).sum() / n_c) if n_c else None,
                            "pnl_sol": float(P["pnl_sol"][c].sum()) if n_c else 0.0,
                            "median_pnl_pct": _median(P["pnl_pct"][c])})
            return out

        multi_sell = P["sells"] > 1
        self._overview = {
            "summary": self.summary,
            "wins": int(wins.sum()), "closed": int(has.sum()),
            "median_first_sell_s": _median(P["first_sell_after_s"]),
            "median_buy_sol": _median(T["sol"][buys].astype(np.float64)),
            "p90_buy_sol": _quantile(T["sol"][buys].astype(np.float64), 0.9),
            "positions_with_tape": int(sum(1 for l in P["entry_label"].tolist() if l)),
            "daily_pnl": [{"day": d, "pnl_sol": daily[d]} for d in sorted(daily)],
            "hour_buys": np.bincount(hours[buys], minlength=24).astype(int).tolist(),
            "hour_sells": np.bincount(hours[sells], minlength=24).astype(int).tolist(),
            "entry_labels": label_stats("entry_label", ENTRY_LABELS),
            "exit_labels": label_stats("exit_label", EXIT_LABELS),
            "hist": {
                "hold": {"edges": HOLD_EDGES, "counts": hist(P["hold_s"][has], HOLD_EDGES)},
                "pnl": {"edges": PNL_EDGES, "counts": hist(P["pnl_pct"][has], PNL_EDGES)},
                "buy": {"edges": BUY_EDGES, "counts": hist(T["sol"][buys].astype(np.float64), BUY_EDGES)},
                "mcap": {"edges": MCAP_EDGES, "counts": hist(P["entry_mcap_usd"], MCAP_EDGES)},
                "age": {"edges": AGE_EDGES, "counts": hist(P["entry_age_s"], AGE_EDGES)},
                "eff": {"edges": EFF_EDGES, "counts": hist(P["exit_efficiency"][has], EFF_EDGES)},
                "nb": {"edges": COUNT_EDGES, "counts": hist(P["buys"], COUNT_EDGES)},
                "ns": {"edges": COUNT_EDGES, "counts": hist(P["sells"], COUNT_EDGES)},
                "span": {"edges": HOLD_EDGES, "counts": hist(P["sell_span_s"][multi_sell], HOLD_EDGES)},
            },
        }
        return self._overview

    def tokens_page(self, q: str, tape: str, sort: str, desc: bool, offset: int, limit: int) -> dict[str, Any]:
        q = q.lower().strip()
        rows = self.tokens
        if q:
            rows = [r for r in rows if q in (r.get("symbol") or "").lower() or q in r["mint"].lower()]
        if tape == "1":
            rows = [r for r in rows if r.get("fetched")]
        elif tape == "0":
            rows = [r for r in rows if not r.get("fetched")]

        def key(r: dict[str, Any]) -> Any:
            v = r.get(sort)
            if sort == "entry_labels":
                v = next(iter(v or {}), None)
            if isinstance(v, str):
                v = v.lower()
            return v

        present = [r for r in rows if key(r) is not None]
        missing = [r for r in rows if key(r) is None]
        try:
            present.sort(key=key, reverse=desc)
        except TypeError:
            present.sort(key=lambda r: str(key(r)), reverse=desc)
        rows = present + missing
        return {"total": len(rows), "rows": rows[offset:offset + limit]}

    def trades_page(self, side: str, label: str, q: str, min_sol: float, tape: str, sort: str, desc: bool,
                    offset: int, limit: int) -> dict[str, Any]:
        T = self.tr
        m = (T["side"] == 1) | (T["side"] == -1)
        lab = T["label"]
        if side == "buy":
            m &= T["side"] == 1
        elif side == "sell":
            m &= T["side"] == -1
        elif side == "first":
            m &= (T["side"] == 1) & (lab >= 0) & ~T["scale_in"]
        elif side == "exit":
            m &= (T["side"] == -1) & (lab >= 0) & np.isfinite(T["since_entry_s"])
        if label in LABEL_CODE:
            m &= lab == LABEL_CODE[label]
        if q.strip():
            ql = q.strip().lower()
            hit = [i for i, (mt, sy) in enumerate(zip(self.mints, self.symbols)) if ql in sy.lower() or ql in mt.lower()]
            m &= np.isin(T["mint"], np.asarray(hit, dtype=np.int64))
        if min_sol > 0:
            m &= np.nan_to_num(T["sol"], nan=0.0) >= min_sol
        if tape == "1":
            m &= T["tape"]
        elif tape == "0":
            m &= ~T["tape"]
        idx = np.nonzero(m)[0]
        if sort == "symbol":
            rank = {s: i for i, s in enumerate(sorted(set(self.symbols), key=str.lower))}
            sym_rank = np.asarray([rank[s] for s in self.symbols], dtype=np.float64)
            k = sym_rank[T["mint"][idx]]
        elif sort == "label":
            k = np.where(lab[idx] >= 0, lab[idx], np.nan).astype(np.float64)
        elif sort in ("side", "ts", "prev_side"):
            k = T[sort][idx].astype(np.float64)
        elif sort in T and sort in TRADE_NUM:
            k = T[sort][idx].astype(np.float64)
        else:
            k = T["ts"][idx].astype(np.float64)
        order = np.argsort(-k if desc else k, kind="stable")  # NaN sorts last either way
        sel = idx[order][offset:offset + limit]
        rows = []
        for i in sel.tolist():
            l = int(T["label"][i])
            l = LABELS[l] if l >= 0 else None
            s = int(T["side"][i])
            r = {"id": int(T["id"][i]), "ts": int(T["ts"][i]), "mint": self.mints[T["mint"][i]],
                 "symbol": self.symbols[T["mint"][i]], "side": "buy" if s == 1 else "sell",
                 "scale_in": bool(T["scale_in"][i]), "tape": bool(T["tape"][i]),
                 "entry_label": l if s == 1 else None, "exit_label": l if s == -1 else None,
                 "prev_side": {1: "buy", -1: "sell"}.get(int(T["prev_side"][i]))}
            for k2 in TRADE_NUM:
                r[k2] = _py(T[k2][i])
            rows.append(r)
        return {"total": int(idx.size), "rows": rows}

    def strategy_gzip(self, cap: int) -> bytes:
        """strategy_bytes, gzipped once and cached (compressing ~15 MB on every request takes seconds)."""
        key = -cap
        if key not in self._strategy:
            self._strategy[key] = gzip.compress(self.strategy_bytes(cap), compresslevel=5)
        return self._strategy[key]

    def strategy_bytes(self, cap: int) -> bytes:
        """Columnar entries and exit triggers (tokens with a market tape), sampled to `cap` rows each."""
        if cap in self._strategy:
            return self._strategy[cap]
        rng = np.random.default_rng(7)
        used: dict[int, int] = {}

        def pack(g: dict[str, Any], keys: list[str]) -> dict[str, Any]:
            n = g["n"]
            sel = np.arange(n)
            if n > cap:
                sel = np.sort(rng.choice(n, cap, replace=False))
            m_local = [used.setdefault(int(x), len(used)) for x in g["mint"][sel].tolist()]
            win = g["pnl_sol"][sel]
            cols = {k: _sig(g[k][sel]) for k in keys + ["pnl_sol", "pnl_pct", "hold_s"]}
            cols.update({
                "id": g["id"][sel].tolist(), "ts": g["ts"][sel].tolist(), "m": m_local,
                "position_id": g["position_id"][sel].tolist(), "label": g["label"][sel].tolist(),
                "win": [None if v != v else int(v > 0) for v in win.tolist()],
            })
            return {"total": n, "n": int(sel.size), "cols": cols}

        out = {"entries": pack(self.entries, ENTRY_KEYS), "exits": pack(self.exits, EXIT_KEYS)}
        inv = sorted(used.items(), key=lambda kv: kv[1])
        out["mints"] = [self.mints[k] for k, _ in inv]
        out["symbols"] = [self.symbols[k] for k, _ in inv]
        b = json.dumps(out, separators=(",", ":")).encode()
        self._strategy[cap] = b
        return b

    def event(self, kind: str, group: str, L: dict[str, Any], span: int = 120, step: int = 5) -> dict[str, Any]:
        P = self.paths.get(kind)
        g = self.entries if kind == "entry" else self.exits
        if P is None or not P["id"].size:
            return {"span": span, "step": step, "total": 0, "series": [], "flow": None}
        # relabel the path rows with the thresholds the page is showing
        labs = P["label"].copy()
        if group == "label" and g["n"]:
            fn = entry_labels if kind == "entry" else exit_labels
            new = fn(g, L, g["n"])
            rows = np.asarray([g["row"].get(int(t), -1) for t in P["id"].tolist()], dtype=np.int64)
            ok = rows >= 0
            labs[ok] = new[rows[ok]]
        if group == "outcome":
            groups = [("win", P["win"] == 1), ("loss", P["win"] == 0)]
        elif group == "label":
            names, counts = np.unique(np.asarray([str(x) for x in labs]), return_counts=True)
            top = [n for _, n in sorted(zip(counts.tolist(), names.tolist()), reverse=True) if n != "None"][:4]
            groups = [(n, labs == n) for n in top]
        else:
            groups = [("all entries" if kind == "entry" else "all exits", np.ones(P["id"].size, dtype=bool))]
        series = []
        for name, m in groups:
            px = P["px"][m].astype(np.float64)
            series.append({"name": name, "n": int(m.sum()), "med": _nanq(px, 0.5),
                           "lo": _nanq(px, 0.25), "hi": _nanq(px, 0.75)})
        base = groups[0][1] if groups else np.zeros(P["id"].size, dtype=bool)
        flow = {"buy": _nanmean0(P["buy"][base].astype(np.float64)),
                "sell": _nanmean0(P["sell"][base].astype(np.float64)),
                "n": _nanmean0(P["n"][base].astype(np.float64))}
        return {"span": span, "step": step, "total": int(P["id"].size), "series": series, "flow": flow}


class Store:
    """Lazily (re)builds `Data` when the analysis summary changes. Thread-safe."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._data: Data | None = None
        self._conn: sqlite3.Connection | None = None
        self._checked = 0.0

    def _stamp(self) -> str:
        if self._conn is None:
            self._conn = connect(self.db_path)
        row = self._conn.execute("SELECT value FROM meta WHERE key='summary'").fetchone()
        return row[0] if row else ""

    def get(self) -> Data:
        with self._lock:
            now = time.monotonic()
            if self._data is not None and now - self._checked < 5:
                return self._data
            stamp = self._stamp()
            self._checked = now
            if self._data is None or self._data.stamp != stamp:
                self._data = None  # free the old snapshot before building the new one
                self._data = Data(self._conn, stamp)
            return self._data

    def warm(self) -> None:
        threading.Thread(target=self._warm, daemon=True).start()

    def _warm(self) -> None:
        try:
            self.get()
        except Exception as exc:  # pragma: no cover - logged, the request path will raise it again
            print(f"store warm-up failed: {exc}", flush=True)
