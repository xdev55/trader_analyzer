"""Turn one full Solana transaction into swaps, DEX-agnostic.

A swap is read from balance changes: for each trading owner (a signer, or the
`user` of a Pump TradeEvent) every non-quote mint whose balance changed is a base
token, and the opposite-signed change in a quote asset is the price paid/received.

SOL flow is measured as: native lamports + lamports of the owner's base/WSOL token
accounts + the network fee when the owner paid it. This cancels ATA rent and
wrap/unwrap so the number is the SOL that actually crossed the pool (plus any tip).
When a Pump bonding-curve TradeEvent is present for a SOL curve, its exact
sol_amount and reserves are used instead.
"""

from __future__ import annotations

import base64
import struct
from typing import Any

WSOL = "So11111111111111111111111111111111111111112"

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
VENUES = {
    PUMP: "pump",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "pumpswap",
    "LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj": "launchlab",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "raydium",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "raydium_cpmm",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "raydium_clmm",
    "dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN": "meteora_dbc",
    "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG": "meteora_damm",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "meteora_dlmm",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "orca",
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "jupiter",
}

TRADE_EVENT = bytes.fromhex("bddb7fd34ee661ee")
EVENT_IX_TAG = bytes.fromhex("e445a52e51cb9a1d")
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_IDX = {c: i for i, c in enumerate(_B58)}


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        n = n * 58 + _B58_IDX[ch]
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + raw


def parse_trade_event(data: bytes) -> dict[str, Any] | None:
    """Pump bonding-curve TradeEvent (data starts with the 8-byte discriminator)."""
    if len(data) < 129 or data[:8] != TRADE_EVENT:
        return None
    o = 8
    mint = b58encode(data[o : o + 32]); o += 32
    sol, tok = struct.unpack_from("<QQ", data, o); o += 16
    is_buy = data[o] == 1; o += 1
    user = b58encode(data[o : o + 32]); o += 32
    ts, = struct.unpack_from("<q", data, o); o += 8
    vsol, vtok, rsol, rtok = struct.unpack_from("<QQQQ", data, o)
    return {
        "mint": mint, "sol": sol, "tok": tok, "is_buy": is_buy, "user": user, "ts": ts,
        "vsol": vsol, "vtok": vtok, "rsol": rsol, "rtok": rtok,
    }


def account_keys(tx: dict[str, Any]) -> list[str]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = [k if isinstance(k, str) else k.get("pubkey", "") for k in msg.get("accountKeys", [])]
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    return keys + list(loaded.get("writable") or []) + list(loaded.get("readonly") or [])


def pump_events(tx: dict[str, Any], keys: list[str]) -> list[dict[str, Any]]:
    meta = tx.get("meta") or {}
    found: dict[tuple, dict[str, Any]] = {}
    for line in meta.get("logMessages") or []:
        if line.startswith("Program data: "):
            try:
                data = base64.b64decode(line[14:])
            except Exception:
                continue
            ev = parse_trade_event(data)
            if ev:
                found[(ev["mint"], ev["user"], ev["sol"], ev["tok"], ev["is_buy"])] = ev
    for group in meta.get("innerInstructions") or []:
        for ix in group.get("instructions") or []:
            pid = ix.get("programIdIndex")
            if pid is None or pid >= len(keys) or keys[pid] != PUMP:
                continue
            raw = ix.get("data") or ""
            if len(raw) < 100:
                continue
            try:
                data = b58decode(raw)
            except KeyError:
                continue
            if data[:8] == EVENT_IX_TAG:
                ev = parse_trade_event(data[8:])
                if ev:
                    found[(ev["mint"], ev["user"], ev["sol"], ev["tok"], ev["is_buy"])] = ev
    return list(found.values())


def venue_of(tx: dict[str, Any], keys: list[str]) -> str:
    msg = (tx.get("transaction") or {}).get("message") or {}
    ids = [ix.get("programIdIndex") for ix in msg.get("instructions") or []]
    for group in (tx.get("meta") or {}).get("innerInstructions") or []:
        ids.extend(ix.get("programIdIndex") for ix in group.get("instructions") or [])
    seen = [keys[i] for i in ids if isinstance(i, int) and i < len(keys)]
    for name_key in ("pump", "pumpswap", "launchlab", "meteora_dbc", "raydium", "raydium_cpmm",
                     "raydium_clmm", "meteora_damm", "meteora_dlmm", "orca"):
        for pid in seen:
            if VENUES.get(pid) == name_key:
                return name_key
    return "jupiter" if any(VENUES.get(p) == "jupiter" for p in seen) else "other"


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def decode_swaps(
    tx: dict[str, Any],
    quotes: dict[str, dict[str, Any]],
    *,
    mint_filter: str | None = None,
    owner_filter: str | None = None,
) -> list[dict[str, Any]]:
    """All swaps in one transaction. Amounts are UI units; quote amounts in the quote asset."""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return []
    keys = account_keys(tx)
    msg = (tx.get("transaction") or {}).get("message") or {}
    nsig = int((msg.get("header") or {}).get("numRequiredSignatures") or 1)
    signers = set(keys[:nsig])
    payer = keys[0] if keys else ""
    fee = int(meta.get("fee") or 0)
    pre_l = meta.get("preBalances") or []
    post_l = meta.get("postBalances") or []

    def lam_delta(i: int) -> int:
        a = pre_l[i] if i < len(pre_l) else 0
        b = post_l[i] if i < len(post_l) else 0
        return int(b) - int(a)

    # (owner, mint) -> [delta_raw, decimals, {account indexes}]
    deltas: dict[tuple[str, str], list[Any]] = {}
    for side, rows in ((-1, meta.get("preTokenBalances") or []), (1, meta.get("postTokenBalances") or [])):
        for b in rows:
            owner = b.get("owner") or ""
            mint = b.get("mint") or ""
            amt = b.get("uiTokenAmount") or {}
            raw = int(amt.get("amount") or 0)
            entry = deltas.setdefault((owner, mint), [0, int(amt.get("decimals") or 0), set()])
            entry[0] += side * raw
            entry[2].add(int(b.get("accountIndex", -1)))

    events = pump_events(tx, keys)
    ev_by: dict[tuple[str, str], dict[str, Any]] = {}
    for ev in events:
        k = (ev["user"], ev["mint"])
        if k in ev_by:  # several fills of the same user/mint in one tx: sum them
            agg = ev_by[k]
            signed = (ev["tok"] if ev["is_buy"] else -ev["tok"])
            agg["net_tok"] += signed
            agg["sol"] += ev["sol"]
            agg.update({"vsol": ev["vsol"], "vtok": ev["vtok"]})
        else:
            ev_by[k] = dict(ev, net_tok=(ev["tok"] if ev["is_buy"] else -ev["tok"]))

    owners = signers | {u for (u, _m) in ev_by}
    if owner_filter:
        owners &= {owner_filter}
    venue = None
    out: list[dict[str, Any]] = []
    slot = tx.get("slot")
    ts = tx.get("blockTime")
    sig = tx["transaction"]["signatures"][0]
    tx_idx = tx.get("transactionIndex", tx.get("index"))

    for owner in owners:
        # A Pump TradeEvent names the base mint. If this owner has events, any other
        # non-quote mint that moved is the curve's quote token (e.g. a token-quoted curve).
        ev_mints = {m for (u, m) in ev_by if u == owner}
        moved = {mint for (o, mint), d in deltas.items() if o == owner and d[0] != 0 and mint not in quotes}
        base_set = (moved & ev_mints) if (moved & ev_mints) else moved
        bases = [
            (mint, deltas[(owner, mint)]) for mint in base_set
            if mint_filter is None or mint == mint_filter
        ]
        for mint, (d_raw, dec, accts) in bases:
            tokens = abs(d_raw) / (10 ** dec)
            if tokens <= 0:
                continue
            want = -_sign(d_raw)  # quote must move the other way
            quote_mint, quote_amt, source = WSOL, 0.0, "delta"
            # 1) a non-SOL quote asset moving the opposite way
            best = None
            for (o, qm), (q_raw, q_dec, _a) in deltas.items():
                if o != owner or qm == WSOL or qm not in quotes or q_raw == 0:
                    continue
                if _sign(q_raw) == want:
                    amt = abs(q_raw) / (10 ** q_dec)
                    if best is None or amt > best[1]:
                        best = (qm, amt)
            if best is None and ev_mints and mint in ev_mints:
                # token-quoted curve: the other moved, non-base mint is the quote (priced later if configured)
                for (o, qm), (q_raw, q_dec, _a) in deltas.items():
                    if o == owner and qm != mint and qm not in base_set and qm != WSOL and q_raw and _sign(q_raw) == want:
                        best = (qm, abs(q_raw) / (10 ** q_dec))
                        break
            if best:
                quote_mint, quote_amt = best
            else:
                # 2) SOL flow: native + base/WSOL token-account lamports + fee if payer
                idx = keys.index(owner) if owner in keys else -1
                flow = lam_delta(idx) if idx >= 0 else 0
                touched = set(accts)
                wsol = deltas.get((owner, WSOL))
                if wsol:
                    touched |= wsol[2]
                for i in touched:
                    if 0 <= i < len(keys) and i != idx:
                        flow += lam_delta(i)
                if owner == payer:
                    flow += fee
                if _sign(flow) == want:
                    quote_amt = abs(flow) / 1e9
            ev = ev_by.get((owner, mint))
            spot = None
            if ev and ev["vsol"] > 0 and ev["vtok"] > 0:
                spot = (ev["vsol"] / 1e9) / (ev["vtok"] / (10 ** dec))
                if quote_mint == WSOL and ev["sol"] > 0:
                    quote_amt = ev["sol"] / 1e9
                    source = "pump_event"
            if venue is None:
                venue = venue_of(tx, keys)
            side = ("buy" if d_raw > 0 else "sell") if quote_amt > 0 else ("in" if d_raw > 0 else "out")
            out.append({
                "sig": sig, "slot": slot, "tx_idx": tx_idx, "ts": ts, "mint": mint, "owner": owner,
                "side": side, "token_amt": tokens, "quote_mint": quote_mint, "quote_amt": quote_amt,
                "spot_sol": spot, "venue": venue, "source": source,
                "fee_sol": fee / 1e9 if owner == payer else 0.0, "decimals": dec,
            })
    return out
