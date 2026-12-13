"""Decoder checks against real mainnet transactions of the target wallet (public chain data)."""

import json
from pathlib import Path

import yaml

from tradescope.decode import decode_swaps

ROOT = Path(__file__).resolve().parent.parent
QUOTES = yaml.safe_load((ROOT / "config.yaml").read_text())["quotes"]
TXS = json.loads((ROOT / "tests" / "fixtures" / "sample_txs.json").read_text())
W = "haqq6qnVBCZt97amh9VUFZRFCkD6NJxoYifacCuqqqq"


def test_wbtc_quoted_sell():
    (s,) = decode_swaps(TXS[0], QUOTES, owner_filter=W)
    assert s["side"] == "sell" and s["mint"].startswith("BCsPia")
    assert s["quote_mint"].startswith("3NZ9JM")  # WBTC
    assert abs(s["quote_amt"] - 0.00021404) < 1e-9
    assert s["venue"] == "pump"


def test_sol_sell_uses_pump_event():
    (s,) = decode_swaps(TXS[1], QUOTES, owner_filter=W)
    assert s["side"] == "sell" and s["source"] == "pump_event"
    assert abs(s["quote_amt"] - 0.184436593) < 1e-12
    assert s["spot_sol"] and s["spot_sol"] > 0


def test_sol_buy():
    (s,) = decode_swaps(TXS[2], QUOTES, owner_filter=W)
    assert s["side"] == "buy" and abs(s["token_amt"] - 6223944.585518) < 1e-6
    assert abs(s["quote_amt"] - 0.251851851) < 1e-12


def test_mint_filter_and_all_owners():
    mint = "FJ3QDZhPjMB5uop7ak1GbRozTEZmjihALuVHin4dnLoU"
    rows = decode_swaps(TXS[2], QUOTES, mint_filter=mint)
    assert rows and all(r["mint"] == mint for r in rows)
    # pool / curve accounts are not signers, so only the trader appears
    assert {r["owner"] for r in rows} == {W}
