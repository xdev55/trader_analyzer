"""SQLite storage. One file; safe to resume."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY,
  sig TEXT NOT NULL, slot INTEGER, tx_idx INTEGER, ts INTEGER,
  mint TEXT NOT NULL, owner TEXT NOT NULL, side TEXT NOT NULL,
  token_amt REAL, quote_mint TEXT, quote_amt REAL,
  sol REAL, usd REAL, price_sol REAL, spot_sol REAL,
  venue TEXT, source TEXT, fee_sol REAL, is_trader INTEGER DEFAULT 0,
  UNIQUE(sig, owner, mint)
);
CREATE INDEX IF NOT EXISTS ix_trades_mint_order ON trades(mint, slot, tx_idx);
CREATE INDEX IF NOT EXISTS ix_trades_trader ON trades(is_trader, mint, ts);

CREATE TABLE IF NOT EXISTS tokens (
  mint TEXT PRIMARY KEY, symbol TEXT, name TEXT, decimals INTEGER, supply REAL,
  image TEXT, created_ts INTEGER, creator TEXT,
  windows TEXT, fetch_done INTEGER DEFAULT 0, truncated INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fetch_state (
  scope TEXT NOT NULL, slice_start INTEGER NOT NULL, slice_end INTEGER NOT NULL,
  cursor TEXT, pages INTEGER DEFAULT 0, txs INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
  truncated INTEGER DEFAULT 0,
  PRIMARY KEY (scope, slice_start)
);

CREATE TABLE IF NOT EXISTS prices (sym TEXT NOT NULL, minute INTEGER NOT NULL, close REAL,
  PRIMARY KEY (sym, minute));

CREATE TABLE IF NOT EXISTS features (
  trade_id INTEGER PRIMARY KEY, mint TEXT, ts INTEGER, side TEXT, position_id INTEGER,
  label TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS ix_features_mint ON features(mint, ts);

CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY, mint TEXT, open_ts INTEGER, close_ts INTEGER,
  entry_label TEXT, exit_label TEXT, pnl_sol REAL, data TEXT
);
CREATE INDEX IF NOT EXISTS ix_positions_mint ON positions(mint);

CREATE TABLE IF NOT EXISTS paths (
  trade_id INTEGER PRIMARY KEY, kind TEXT, label TEXT, win INTEGER, data TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, json.dumps(value)))


TRADE_COLS = ("sig", "slot", "tx_idx", "ts", "mint", "owner", "side", "token_amt", "quote_mint",
              "quote_amt", "sol", "usd", "price_sol", "spot_sol", "venue", "source", "fee_sol", "is_trader")


def insert_trades(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    sql = f"INSERT OR IGNORE INTO trades ({','.join(TRADE_COLS)}) VALUES ({','.join('?' * len(TRADE_COLS))})"
    before = conn.total_changes
    conn.executemany(sql, [tuple(r.get(c) for c in TRADE_COLS) for r in rows])
    return conn.total_changes - before
