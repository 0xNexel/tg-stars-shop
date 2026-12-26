"""Application configuration loaded strictly from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        if cleaned.isdigit():
            ids.add(int(cleaned))
    return ids


def _parse_bool(raw: str | None) -> bool:
    return (raw or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class Settings:
    bot_token: str = ""
    bot_username: str = "starforge_shop_bot"
    webapp_url: str = ""
    admin_ids: set[int] = field(default_factory=set)
    crypto_pay_token: str = ""
    crypto_pay_testnet: bool = False
    db_path: str = "starforge.db"
    host: str = "0.0.0.0"
    port: int = 8088
    allow_demo_mode: bool = False
    demo_admin_id: int = 100001
    init_data_max_age_seconds: int = 86400

    @classmethod
    def from_env(cls) -> Settings:
        port_raw = os.getenv("PORT", "8088").strip()
        port = int(port_raw) if port_raw.isdigit() else 8088
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            bot_username=os.getenv("BOT_USERNAME", "starforge_shop_bot").strip().lstrip("@"),
            webapp_url=os.getenv("WEBAPP_URL", "").strip(),
            admin_ids=_parse_admin_ids(os.getenv("ADMIN_IDS", "")),
            crypto_pay_token=os.getenv("CRYPTO_PAY_TOKEN", "").strip(),
            crypto_pay_testnet=_parse_bool(os.getenv("CRYPTO_PAY_TESTNET")),
            db_path=os.getenv("DB_PATH", "starforge.db").strip() or "starforge.db",
            host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=port,
            allow_demo_mode=_parse_bool(os.getenv("ALLOW_DEMO_MODE")),
        )
