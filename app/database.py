"""SQLite database initialization and default shop settings (integer micro-USDT)."""

from __future__ import annotations

import os
from pathlib import Path
import aiosqlite

MICRO = 1_000_000

DEFAULT_SETTINGS: dict[str, str] = {
    "star_price_micro": "19500",       # $0.0195 per Star ($1.95 per 100)
    "premium_3m_micro": "13500000",    # $13.50
    "premium_6m_micro": "18900000",    # $18.90
    "premium_12m_micro": "31900000",   # $31.90
    "referral_percent": "5",           # 5%
    "usd_rub_rate": "95.0",
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    tg_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT NOT NULL DEFAULT 'User',
    balance_micro INTEGER NOT NULL DEFAULT 0 CHECK (balance_micro >= 0),
    referrer_tg_id INTEGER,
    referral_earnings_micro INTEGER NOT NULL DEFAULT 0 CHECK (referral_earnings_micro >= 0),
    created_at TEXT NOT NULL,
    FOREIGN KEY (referrer_tg_id) REFERENCES users (tg_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS shop_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promo_codes (
    code TEXT PRIMARY KEY,
    discount_percent INTEGER NOT NULL CHECK (discount_percent BETWEEN 1 AND 50),
    max_uses INTEGER NOT NULL CHECK (max_uses >= 1),
    uses_count INTEGER NOT NULL DEFAULT 0 CHECK (uses_count >= 0),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promo_redemptions (
    user_tg_id INTEGER NOT NULL,
    promo_code TEXT NOT NULL,
    order_id TEXT NOT NULL,
    redeemed_at TEXT NOT NULL,
    PRIMARY KEY (user_tg_id, promo_code),
    FOREIGN KEY (user_tg_id) REFERENCES users (tg_id) ON DELETE CASCADE,
    FOREIGN KEY (promo_code) REFERENCES promo_codes (code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_tg_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('stars', 'premium')),
    quantity INTEGER NOT NULL CHECK (quantity >= 1),
    recipient_username TEXT NOT NULL,
    gross_micro INTEGER NOT NULL CHECK (gross_micro >= 0),
    discount_micro INTEGER NOT NULL CHECK (discount_micro >= 0),
    total_micro INTEGER NOT NULL CHECK (total_micro >= 0),
    promo_code TEXT,
    payment_method TEXT NOT NULL CHECK (payment_method IN ('balance', 'cryptobot', 'telegram_stars')),
    status TEXT NOT NULL CHECK (status IN ('pending_payment', 'paid', 'processing', 'fulfilled', 'canceled')),
    external_invoice_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id TEXT PRIMARY KEY,
    user_tg_id INTEGER NOT NULL,
    amount_micro INTEGER NOT NULL CHECK (amount_micro > 0),
    asset TEXT NOT NULL,
    pay_url TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'paid', 'expired')),
    order_id TEXT,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    FOREIGN KEY (user_tg_id) REFERENCES users (tg_id) ON DELETE CASCADE,
    FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS referral_payouts (
    id TEXT PRIMARY KEY,
    referrer_tg_id INTEGER NOT NULL,
    buyer_tg_id INTEGER NOT NULL,
    order_id TEXT NOT NULL UNIQUE,
    bonus_micro INTEGER NOT NULL CHECK (bonus_micro >= 0),
    created_at TEXT NOT NULL,
    FOREIGN KEY (referrer_tg_id) REFERENCES users (tg_id) ON DELETE CASCADE,
    FOREIGN KEY (buyer_tg_id) REFERENCES users (tg_id) ON DELETE CASCADE,
    FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS processed_star_charges (
    charge_id TEXT PRIMARY KEY,
    user_tg_id INTEGER NOT NULL,
    stars_amount INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders (user_tg_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_users_username_lower ON users (LOWER(username));
CREATE INDEX IF NOT EXISTS idx_users_referrer ON users (referrer_tg_id);
CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referral_payouts (referrer_tg_id, created_at DESC);
"""


async def open_db(db_path: str) -> aiosqlite.Connection:
    """Open SQLite connection with WAL mode, foreign keys, and busy timeout."""
    parent = Path(db_path).expanduser().resolve().parent
    os.makedirs(parent, exist_ok=True)
    conn = await aiosqlite.connect(db_path, isolation_level=None)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode = WAL;")
    await conn.execute("PRAGMA foreign_keys = ON;")
    await conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


async def init_db(conn: aiosqlite.Connection) -> None:
    """Create schema and ensure default settings exist."""
    await conn.executescript(SCHEMA_SQL)
    for key, value in DEFAULT_SETTINGS.items():
        await conn.execute(
            "INSERT OR IGNORE INTO shop_settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    await conn.commit()
