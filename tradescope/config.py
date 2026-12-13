"""Config file + environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    raw: dict[str, Any]
    helius_api_key: str
    helius_rpc_url: str
    db_path: Path

    @property
    def wallet(self) -> str:
        return str(self.raw["wallet"]).strip()

    def section(self, name: str) -> dict[str, Any]:
        value = self.raw.get(name)
        return value if isinstance(value, dict) else {}

    @property
    def quotes(self) -> dict[str, dict[str, Any]]:
        return self.section("quotes")


def load_config(path: str | Path | None = None) -> Config:
    load_dotenv(ROOT / ".env")
    cfg_path = Path(path) if path else Path(os.environ.get("TRADESCOPE_CONFIG", ROOT / "config.yaml"))
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    db = Path(os.environ.get("TRADESCOPE_DB", "data/tradescope.sqlite"))
    if not db.is_absolute():
        db = ROOT / db
    db.parent.mkdir(parents=True, exist_ok=True)
    return Config(
        raw=raw,
        helius_api_key=os.environ.get("HELIUS_API_KEY", "").strip(),
        helius_rpc_url=os.environ.get("HELIUS_RPC_URL", "https://mainnet.helius-rpc.com").rstrip("/"),
        db_path=db,
    )
