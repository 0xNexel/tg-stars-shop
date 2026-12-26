"""Core atomic shop service: pricing, orders, promos, referrals, invoices, and admin ops."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import aiosqlite

from app.database import MICRO
from app.services.cryptobot import CryptoPayClient, CryptoPayError


class ShopError(Exception):
    """Domain error mapped to clean HTTP status codes."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def usdt_to_micro(value: Decimal | str | int) -> int:
    dec = Decimal(str(value))
    return int((dec * MICRO).to_integral_value(rounding=ROUND_HALF_UP))


def micro_to_str(micro: int, places: int = 2) -> str:
    quant = Decimal("1").scaleb(-places)
    return str((Decimal(micro) / Decimal(MICRO)).quantize(quant, rounding=ROUND_HALF_UP))


def micro_to_float(micro: int) -> float:
    return float((Decimal(micro) / Decimal(MICRO)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


class ShopService:
    def __init__(self, conn: aiosqlite.Connection, cryptobot: CryptoPayClient | None = None) -> None:
        self._conn = conn
        self._cryptobot = cryptobot
        self._tx_lock = asyncio.Lock()

    async def _begin(self) -> None:
        await self._conn.execute("BEGIN IMMEDIATE")

    async def _commit(self) -> None:
        await self._conn.execute("COMMIT")

    async def _rollback(self) -> None:
        try:
            await self._conn.execute("ROLLBACK")
        except Exception:
            pass

    async def _fetch_settings_unlocked(self) -> dict[str, Any]:
        cursor = await self._conn.execute("SELECT key, value FROM shop_settings")
        rows = await cursor.fetchall()
        raw = {row["key"]: row["value"] for row in rows}
        return {
            "star_price_micro": int(raw.get("star_price_micro", "19500")),
            "premium_3m_micro": int(raw.get("premium_3m_micro", "13500000")),
            "premium_6m_micro": int(raw.get("premium_6m_micro", "18900000")),
            "premium_12m_micro": int(raw.get("premium_12m_micro", "31900000")),
            "referral_percent": int(raw.get("referral_percent", "5")),
            "usd_rub_rate": float(raw.get("usd_rub_rate", "95.0")),
        }

    async def get_pricing(self) -> dict[str, Any]:
        s = await self._fetch_settings_unlocked()
        return {
            "star_price_micro": s["star_price_micro"],
            "star_price_usdt": micro_to_str(s["star_price_micro"], 4),
            "stars_100_usdt": micro_to_str(s["star_price_micro"] * 100, 2),
            "premium_3m_micro": s["premium_3m_micro"],
            "premium_6m_micro": s["premium_6m_micro"],
            "premium_12m_micro": s["premium_12m_micro"],
            "premium_3m_usdt": micro_to_str(s["premium_3m_micro"], 2),
            "premium_6m_usdt": micro_to_str(s["premium_6m_micro"], 2),
            "premium_12m_usdt": micro_to_str(s["premium_12m_micro"], 2),
            "referral_percent": s["referral_percent"],
            "usd_rub_rate": s["usd_rub_rate"],
            "cryptobot_configured": bool(self._cryptobot and self._cryptobot.configured),
        }

    def _serialize_user(self, row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "tg_id": int(row["tg_id"]),
            "username": row["username"],
            "first_name": row["first_name"],
            "balance_micro": int(row["balance_micro"]),
            "balance_usdt": micro_to_str(int(row["balance_micro"]), 2),
            "referrer_tg_id": row["referrer_tg_id"],
            "referral_earnings_micro": int(row["referral_earnings_micro"]),
            "referral_earnings_usdt": micro_to_str(int(row["referral_earnings_micro"]), 2),
            "created_at": row["created_at"],
        }

    def _serialize_order(self, row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "user_tg_id": int(row["user_tg_id"]),
            "kind": row["kind"],
            "quantity": int(row["quantity"]),
            "recipient_username": row["recipient_username"],
            "gross_micro": int(row["gross_micro"]),
            "gross_usdt": micro_to_str(int(row["gross_micro"]), 2),
            "discount_micro": int(row["discount_micro"]),
            "discount_usdt": micro_to_str(int(row["discount_micro"]), 2),
            "total_micro": int(row["total_micro"]),
            "total_usdt": micro_to_str(int(row["total_micro"]), 2),
            "promo_code": row["promo_code"],
            "payment_method": row["payment_method"],
            "status": row["status"],
            "external_invoice_id": row["external_invoice_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    async def upsert_user(
        self,
        tg_id: int,
        username: str | None,
        first_name: str,
        referrer_tg_id: int | None = None,
    ) -> dict[str, Any]:
        async with self._tx_lock:
            await self._begin()
            try:
                cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
                existing = await cur.fetchone()
                if existing is None:
                    valid_ref: int | None = None
                    if referrer_tg_id and referrer_tg_id != tg_id:
                        rc = await self._conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (referrer_tg_id,))
                        if await rc.fetchone():
                            valid_ref = referrer_tg_id
                    await self._conn.execute(
                        """
                        INSERT INTO users (tg_id, username, first_name, balance_micro, referrer_tg_id, referral_earnings_micro, created_at)
                        VALUES (?, ?, ?, 0, ?, 0, ?)
                        """,
                        (tg_id, username, (first_name or "User")[:100], valid_ref, _now_iso()),
                    )
                else:
                    await self._conn.execute(
                        "UPDATE users SET username = ?, first_name = ? WHERE tg_id = ?",
                        (username, (first_name or existing["first_name"])[:100], tg_id),
                    )
                cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
                row = await cur.fetchone()
                await self._commit()
                return self._serialize_user(row)
            except Exception:
                await self._rollback()
                raise

    async def get_user(self, tg_id: int) -> dict[str, Any] | None:
        cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
        row = await cur.fetchone()
        return self._serialize_user(row) if row else None

    async def _compute_quote_unlocked(
        self,
        kind: str,
        quantity: int,
        promo_code: str | None,
        user_tg_id: int | None,
    ) -> dict[str, Any]:
        s = await self._fetch_settings_unlocked()
        if kind == "stars":
            if not (50 <= quantity <= 50_000):
                raise ShopError("Количество Stars должно быть от 50 до 50 000.", 400)
            gross_micro = s["star_price_micro"] * quantity
        elif kind == "premium":
            price_map = {
                3: s["premium_3m_micro"],
                6: s["premium_6m_micro"],
                12: s["premium_12m_micro"],
            }
            if quantity not in price_map:
                raise ShopError("Доступные сроки Telegram Premium: 3, 6 или 12 месяцев.", 400)
            gross_micro = price_map[quantity]
        else:
            raise ShopError("Неизвестный тип товара.", 400)

        discount_micro = 0
        discount_percent = 0
        applied_promo: str | None = None
        if promo_code:
            code = promo_code.strip().upper()
            cur = await self._conn.execute("SELECT * FROM promo_codes WHERE code = ?", (code,))
            promo = await cur.fetchone()
            if not promo or not promo["is_active"]:
                raise ShopError("Промокод не найден или отключён.", 400)
            if int(promo["uses_count"]) >= int(promo["max_uses"]):
                raise ShopError("Лимит использований промокода исчерпан.", 400)
            if user_tg_id is not None:
                rc = await self._conn.execute(
                    "SELECT 1 FROM promo_redemptions WHERE user_tg_id = ? AND promo_code = ?",
                    (user_tg_id, code),
                )
                if await rc.fetchone():
                    raise ShopError("Вы уже использовали этот промокод.", 400)
            discount_percent = int(promo["discount_percent"])
            discount_micro = (gross_micro * discount_percent) // 100
            applied_promo = code

        total_micro = max(0, gross_micro - discount_micro)
        rub_estimate = round((total_micro / MICRO) * s["usd_rub_rate"])
        return {
            "kind": kind,
            "quantity": quantity,
            "gross_micro": gross_micro,
            "gross_usdt": micro_to_str(gross_micro, 2),
            "discount_micro": discount_micro,
            "discount_usdt": micro_to_str(discount_micro, 2),
            "discount_percent": discount_percent,
            "total_micro": total_micro,
            "total_usdt": micro_to_str(total_micro, 2),
            "total_rub": rub_estimate,
            "promo_code": applied_promo,
        }

    async def quote_order(
        self,
        kind: str,
        quantity: int,
        promo_code: str | None = None,
        user_tg_id: int | None = None,
    ) -> dict[str, Any]:
        return await self._compute_quote_unlocked(kind, quantity, promo_code, user_tg_id)

    async def _reserve_promo_unlocked(self, user_tg_id: int, promo_code: str, order_id: str) -> None:
        cur = await self._conn.execute(
            """
            UPDATE promo_codes
            SET uses_count = uses_count + 1
            WHERE code = ? AND is_active = 1 AND uses_count < max_uses
            """,
            (promo_code,),
        )
        if cur.rowcount != 1:
            raise ShopError("Лимит использований промокода исчерпан.", 409)
        try:
            await self._conn.execute(
                """
                INSERT INTO promo_redemptions (user_tg_id, promo_code, order_id, redeemed_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_tg_id, promo_code, order_id, _now_iso()),
            )
        except aiosqlite.IntegrityError as exc:
            raise ShopError("Вы уже использовали этот промокод.", 409) from exc

    async def _credit_referral_unlocked(self, buyer_tg_id: int, order_id: str, total_micro: int) -> None:
        s = await self._fetch_settings_unlocked()
        pct = int(s["referral_percent"])
        if pct <= 0 or total_micro <= 0:
            return
        cur = await self._conn.execute("SELECT referrer_tg_id FROM users WHERE tg_id = ?", (buyer_tg_id,))
        row = await cur.fetchone()
        if not row or not row["referrer_tg_id"]:
            return
        referrer_id = int(row["referrer_tg_id"])
        if referrer_id == buyer_tg_id:
            return
        bonus_micro = (total_micro * pct) // 100
        if bonus_micro <= 0:
            return
        try:
            await self._conn.execute(
                """
                INSERT INTO referral_payouts (id, referrer_tg_id, buyer_tg_id, order_id, bonus_micro, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, referrer_id, buyer_tg_id, order_id, bonus_micro, _now_iso()),
            )
        except aiosqlite.IntegrityError:
            return
        await self._conn.execute(
            "UPDATE users SET referral_earnings_micro = referral_earnings_micro + ? WHERE tg_id = ?",
            (bonus_micro, referrer_id),
        )

    async def create_balance_order(
        self,
        *,
        user_tg_id: int,
        kind: str,
        quantity: int,
        recipient_username: str,
        promo_code: str | None = None,
    ) -> dict[str, Any]:
        async with self._tx_lock:
            await self._begin()
            try:
                quote = await self._compute_quote_unlocked(kind, quantity, promo_code, user_tg_id)
                order_id = uuid.uuid4().hex
                now = _now_iso()

                if quote["promo_code"]:
                    await self._reserve_promo_unlocked(user_tg_id, quote["promo_code"], order_id)

                debit = await self._conn.execute(
                    """
                    UPDATE users
                    SET balance_micro = balance_micro - ?
                    WHERE tg_id = ? AND balance_micro >= ?
                    """,
                    (quote["total_micro"], user_tg_id, quote["total_micro"]),
                )
                if debit.rowcount != 1:
                    raise ShopError("Недостаточно средств на балансе. Пополните счёт через CryptoBot.", 402)

                await self._conn.execute(
                    """
                    INSERT INTO orders (
                        id, user_tg_id, kind, quantity, recipient_username,
                        gross_micro, discount_micro, total_micro, promo_code,
                        payment_method, status, external_invoice_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'balance', 'paid', NULL, ?, ?)
                    """,
                    (
                        order_id,
                        user_tg_id,
                        kind,
                        quantity,
                        recipient_username,
                        quote["gross_micro"],
                        quote["discount_micro"],
                        quote["total_micro"],
                        quote["promo_code"],
                        now,
                        now,
                    ),
                )
                await self._credit_referral_unlocked(user_tg_id, order_id, quote["total_micro"])
                cur = await self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
                order_row = await cur.fetchone()
                await self._commit()
                return self._serialize_order(order_row)
            except Exception:
                await self._rollback()
                raise

    async def create_cryptobot_order(
        self,
        *,
        user_tg_id: int,
        kind: str,
        quantity: int,
        recipient_username: str,
        promo_code: str | None = None,
    ) -> dict[str, Any]:
        if not self._cryptobot or not self._cryptobot.configured:
            raise ShopError("CryptoBot временно не подключён. Оплатите с баланса или задайте CRYPTO_PAY_TOKEN.", 503)

        quote = await self._compute_quote_unlocked(kind, quantity, promo_code, user_tg_id)
        order_id = uuid.uuid4().hex
        amount_dec = (Decimal(quote["total_micro"]) / Decimal(MICRO)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if amount_dec < Decimal("0.01"):
            amount_dec = Decimal("0.01")
        label = f"{quantity} Stars" if kind == "stars" else f"Telegram Premium {quantity} мес."
        try:
            inv = await self._cryptobot.create_invoice(
                amount_usdt=amount_dec,
                description=f"StarForge: {label} для @{recipient_username}",
                payload=f"order:{order_id}",
            )
        except CryptoPayError as exc:
            raise ShopError(str(exc), 502) from exc

        invoice_id = str(inv["invoice_id"])
        pay_url = str(inv.get("pay_url") or inv.get("bot_invoice_url") or "")
        now = _now_iso()

        async with self._tx_lock:
            await self._begin()
            try:
                if quote["promo_code"]:
                    await self._reserve_promo_unlocked(user_tg_id, quote["promo_code"], order_id)
                await self._conn.execute(
                    """
                    INSERT INTO orders (
                        id, user_tg_id, kind, quantity, recipient_username,
                        gross_micro, discount_micro, total_micro, promo_code,
                        payment_method, status, external_invoice_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'cryptobot', 'pending_payment', ?, ?, ?)
                    """,
                    (
                        order_id,
                        user_tg_id,
                        kind,
                        quantity,
                        recipient_username,
                        quote["gross_micro"],
                        quote["discount_micro"],
                        quote["total_micro"],
                        quote["promo_code"],
                        invoice_id,
                        now,
                        now,
                    ),
                )
                await self._conn.execute(
                    """
                    INSERT INTO invoices (invoice_id, user_tg_id, amount_micro, asset, pay_url, status, order_id, created_at)
                    VALUES (?, ?, ?, 'USDT', ?, 'active', ?, ?)
                    """,
                    (invoice_id, user_tg_id, usdt_to_micro(amount_dec), pay_url, order_id, now),
                )
                cur = await self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
                order_row = await cur.fetchone()
                await self._commit()
                result = self._serialize_order(order_row)
                result["pay_url"] = pay_url
                return result
            except Exception:
                await self._rollback()
                raise

    async def create_topup_invoice(self, *, user_tg_id: int, amount_usdt: Decimal) -> dict[str, Any]:
        if not self._cryptobot or not self._cryptobot.configured:
            raise ShopError("Пополнение через CryptoBot недоступно: не задан CRYPTO_PAY_TOKEN.", 503)
        amount_q = amount_usdt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        try:
            inv = await self._cryptobot.create_invoice(
                amount_usdt=amount_q,
                description=f"Пополнение баланса StarForge (ID {user_tg_id})",
                payload=f"topup:{user_tg_id}",
            )
        except CryptoPayError as exc:
            raise ShopError(str(exc), 502) from exc

        invoice_id = str(inv["invoice_id"])
        pay_url = str(inv.get("pay_url") or inv.get("bot_invoice_url") or "")
        amount_micro = usdt_to_micro(amount_q)
        now = _now_iso()

        async with self._tx_lock:
            await self._begin()
            try:
                await self._conn.execute(
                    """
                    INSERT INTO invoices (invoice_id, user_tg_id, amount_micro, asset, pay_url, status, order_id, created_at)
                    VALUES (?, ?, ?, 'USDT', ?, 'active', NULL, ?)
                    """,
                    (invoice_id, user_tg_id, amount_micro, pay_url, now),
                )
                await self._commit()
            except Exception:
                await self._rollback()
                raise

        return {
            "invoice_id": invoice_id,
            "amount_micro": amount_micro,
            "amount_usdt": micro_to_str(amount_micro, 2),
            "pay_url": pay_url,
            "status": "active",
        }

    async def register_invoice_for_test(
        self,
        *,
        invoice_id: str,
        user_tg_id: int,
        amount_micro: int,
        pay_url: str = "https://t.me/CryptoBot",
        order_id: str | None = None,
    ) -> None:
        async with self._tx_lock:
            await self._conn.execute(
                """
                INSERT INTO invoices (invoice_id, user_tg_id, amount_micro, asset, pay_url, status, order_id, created_at)
                VALUES (?, ?, ?, 'USDT', ?, 'active', ?, ?)
                """,
                (invoice_id, user_tg_id, amount_micro, pay_url, order_id, _now_iso()),
            )
            await self._conn.commit()

    async def mark_invoice_paid(self, invoice_id: str) -> dict[str, Any]:
        """Idempotently settle an active CryptoBot invoice exactly once."""
        async with self._tx_lock:
            await self._begin()
            try:
                cur = await self._conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (str(invoice_id),))
                inv = await cur.fetchone()
                if not inv:
                    await self._rollback()
                    return {"settled": False, "reason": "unknown_invoice"}

                now = _now_iso()
                upd = await self._conn.execute(
                    """
                    UPDATE invoices
                    SET status = 'paid', paid_at = ?
                    WHERE invoice_id = ? AND status = 'active'
                    """,
                    (now, str(invoice_id)),
                )
                if upd.rowcount != 1:
                    await self._rollback()
                    return {"settled": False, "reason": "already_processed"}

                user_tg_id = int(inv["user_tg_id"])
                if inv["order_id"]:
                    order_id = str(inv["order_id"])
                    o_upd = await self._conn.execute(
                        """
                        UPDATE orders
                        SET status = 'paid', updated_at = ?
                        WHERE id = ? AND status = 'pending_payment'
                        """,
                        (now, order_id),
                    )
                    if o_upd.rowcount == 1:
                        oc = await self._conn.execute("SELECT total_micro FROM orders WHERE id = ?", (order_id,))
                        o_row = await oc.fetchone()
                        if o_row:
                            await self._credit_referral_unlocked(user_tg_id, order_id, int(o_row["total_micro"]))
                    await self._commit()
                    return {"settled": True, "type": "order", "order_id": order_id}

                await self._conn.execute(
                    "UPDATE users SET balance_micro = balance_micro + ? WHERE tg_id = ?",
                    (int(inv["amount_micro"]), user_tg_id),
                )
                await self._commit()
                return {
                    "settled": True,
                    "type": "topup",
                    "user_tg_id": user_tg_id,
                    "amount_micro": int(inv["amount_micro"]),
                }
            except Exception:
                await self._rollback()
                raise

    async def credit_telegram_stars_payment(self, *, charge_id: str, user_tg_id: int, stars_amount: int) -> bool:
        """Idempotently credit a native Telegram Stars payment as balance top-up."""
        if not charge_id or stars_amount <= 0:
            return False
        async with self._tx_lock:
            await self._begin()
            try:
                try:
                    await self._conn.execute(
                        """
                        INSERT INTO processed_star_charges (charge_id, user_tg_id, stars_amount, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (charge_id, user_tg_id, stars_amount, _now_iso()),
                    )
                except aiosqlite.IntegrityError:
                    await self._rollback()
                    return False

                s = await self._fetch_settings_unlocked()
                credit_micro = stars_amount * s["star_price_micro"]
                await self._conn.execute(
                    "UPDATE users SET balance_micro = balance_micro + ? WHERE tg_id = ?",
                    (credit_micro, user_tg_id),
                )
                await self._commit()
                return True
            except Exception:
                await self._rollback()
                raise

    async def list_user_orders(self, user_tg_id: int, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        cur = await self._conn.execute(
            "SELECT * FROM orders WHERE user_tg_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (user_tg_id, safe_limit),
        )
        rows = await cur.fetchall()
        return [self._serialize_order(r) for r in rows]

    async def get_user_order(self, order_id: str, user_tg_id: int) -> dict[str, Any] | None:
        cur = await self._conn.execute(
            "SELECT * FROM orders WHERE id = ? AND user_tg_id = ?",
            (order_id, user_tg_id),
        )
        row = await cur.fetchone()
        return self._serialize_order(row) if row else None

    async def get_referral_summary(self, user_tg_id: int, bot_username: str) -> dict[str, Any]:
        user = await self.get_user(user_tg_id)
        if not user:
            raise ShopError("Пользователь не найден.", 404)
        s = await self._fetch_settings_unlocked()
        ic = await self._conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE referrer_tg_id = ?", (user_tg_id,))
        invited_count = int((await ic.fetchone())["cnt"])

        pc = await self._conn.execute(
            """
            SELECT rp.id, rp.buyer_tg_id, u.username AS buyer_username, rp.order_id, rp.bonus_micro, rp.created_at
            FROM referral_payouts rp
            LEFT JOIN users u ON u.tg_id = rp.buyer_tg_id
            WHERE rp.referrer_tg_id = ?
            ORDER BY rp.created_at DESC, rp.rowid DESC
            LIMIT 20
            """,
            (user_tg_id,),
        )
        payouts = [
            {
                "id": r["id"],
                "buyer_username": r["buyer_username"] or f"ID {r['buyer_tg_id']}",
                "order_id": r["order_id"],
                "bonus_micro": int(r["bonus_micro"]),
                "bonus_usdt": micro_to_str(int(r["bonus_micro"]), 2),
                "created_at": r["created_at"],
            }
            for r in await pc.fetchall()
        ]
        return {
            "percent": int(s["referral_percent"]),
            "link": f"https://t.me/{bot_username}?start=ref_{user_tg_id}",
            "invited_count": invited_count,
            "earnings_micro": user["referral_earnings_micro"],
            "earnings_usdt": user["referral_earnings_usdt"],
            "payouts": payouts,
        }

    async def withdraw_referral_earnings(self, user_tg_id: int) -> dict[str, Any]:
        async with self._tx_lock:
            await self._begin()
            try:
                cur = await self._conn.execute(
                    "SELECT referral_earnings_micro FROM users WHERE tg_id = ?",
                    (user_tg_id,),
                )
                row = await cur.fetchone()
                if not row:
                    raise ShopError("Пользователь не найден.", 404)
                amount = int(row["referral_earnings_micro"])
                if amount <= 0:
                    raise ShopError("Нет доступных реферальных бонусов для вывода.", 400)

                upd = await self._conn.execute(
                    """
                    UPDATE users
                    SET balance_micro = balance_micro + referral_earnings_micro,
                        referral_earnings_micro = 0
                    WHERE tg_id = ? AND referral_earnings_micro = ?
                    """,
                    (user_tg_id, amount),
                )
                if upd.rowcount != 1:
                    raise ShopError("Не удалось перевести бонусы, повторите попытку.", 409)
                cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (user_tg_id,))
                user = self._serialize_user(await cur.fetchone())
                await self._commit()
                return {
                    "withdrawn_micro": amount,
                    "withdrawn_usdt": micro_to_str(amount, 2),
                    "user": user,
                }
            except Exception:
                await self._rollback()
                raise

    # ---------- Admin Operations ----------

    async def admin_overview(self) -> dict[str, Any]:
        u_cnt = int((await (await self._conn.execute("SELECT COUNT(*) AS c FROM users")).fetchone())["c"])
        o_stats = await (
            await self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_orders,
                    COALESCE(SUM(CASE WHEN status IN ('paid', 'processing', 'fulfilled') THEN total_micro ELSE 0 END), 0) AS revenue_micro,
                    COALESCE(SUM(CASE WHEN status IN ('paid', 'processing') THEN 1 ELSE 0 END), 0) AS pending_count,
                    COALESCE(SUM(CASE WHEN status = 'fulfilled' THEN 1 ELSE 0 END), 0) AS fulfilled_count
                FROM orders
                """
            )
        ).fetchone()

        oc = await self._conn.execute(
            """
            SELECT o.*, u.username AS buyer_username
            FROM orders o
            LEFT JOIN users u ON u.tg_id = o.user_tg_id
            ORDER BY o.created_at DESC, o.rowid DESC
            LIMIT 40
            """
        )
        orders = []
        for r in await oc.fetchall():
            item = self._serialize_order(r)
            item["buyer_username"] = r["buyer_username"] or f"ID {r['user_tg_id']}"
            orders.append(item)

        pc = await self._conn.execute("SELECT * FROM promo_codes ORDER BY created_at DESC")
        promos = [
            {
                "code": r["code"],
                "discount_percent": int(r["discount_percent"]),
                "max_uses": int(r["max_uses"]),
                "uses_count": int(r["uses_count"]),
                "is_active": bool(r["is_active"]),
                "created_at": r["created_at"],
            }
            for r in await pc.fetchall()
        ]

        uc = await self._conn.execute(
            "SELECT tg_id, username, first_name, balance_micro, referral_earnings_micro FROM users ORDER BY balance_micro DESC LIMIT 20"
        )
        users = [
            {
                "tg_id": int(r["tg_id"]),
                "username": r["username"] or f"ID {r['tg_id']}",
                "first_name": r["first_name"],
                "balance_usdt": micro_to_str(int(r["balance_micro"]), 2),
                "referral_earnings_usdt": micro_to_str(int(r["referral_earnings_micro"]), 2),
            }
            for r in await uc.fetchall()
        ]

        return {
            "stats": {
                "users_count": u_cnt,
                "total_orders": int(o_stats["total_orders"]),
                "revenue_micro": int(o_stats["revenue_micro"]),
                "revenue_usdt": micro_to_str(int(o_stats["revenue_micro"]), 2),
                "pending_count": int(o_stats["pending_count"]),
                "fulfilled_count": int(o_stats["fulfilled_count"]),
            },
            "pricing": await self.get_pricing(),
            "orders": orders,
            "promos": promos,
            "users": users,
        }

    async def admin_fulfill_order(self, order_id: str) -> dict[str, Any]:
        async with self._tx_lock:
            await self._begin()
            try:
                upd = await self._conn.execute(
                    """
                    UPDATE orders
                    SET status = 'fulfilled', updated_at = ?
                    WHERE id = ? AND status IN ('paid', 'processing')
                    """,
                    (_now_iso(), order_id),
                )
                if upd.rowcount != 1:
                    cur = await self._conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,))
                    row = await cur.fetchone()
                    if not row:
                        raise ShopError("Заказ не найден.", 404)
                    raise ShopError("Этот заказ нельзя отметить выполненным в текущем статусе.", 409)
                cur = await self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
                order = self._serialize_order(await cur.fetchone())
                await self._commit()
                return order
            except Exception:
                await self._rollback()
                raise

    async def admin_cancel_and_refund_order(self, order_id: str) -> dict[str, Any]:
        async with self._tx_lock:
            await self._begin()
            try:
                cur = await self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
                existing = await cur.fetchone()
                if not existing:
                    raise ShopError("Заказ не найден.", 404)
                upd = await self._conn.execute(
                    """
                    UPDATE orders
                    SET status = 'canceled', updated_at = ?
                    WHERE id = ? AND status IN ('paid', 'processing', 'pending_payment')
                    """,
                    (_now_iso(), order_id),
                )
                if upd.rowcount != 1:
                    raise ShopError("Заказ уже завершён или отменён.", 409)

                refunded_micro = 0
                if existing["status"] in {"paid", "processing"}:
                    refunded_micro = int(existing["total_micro"])
                    await self._conn.execute(
                        "UPDATE users SET balance_micro = balance_micro + ? WHERE tg_id = ?",
                        (refunded_micro, int(existing["user_tg_id"])),
                    )
                cur = await self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
                order = self._serialize_order(await cur.fetchone())
                await self._commit()
                order["refunded_micro"] = refunded_micro
                order["refunded_usdt"] = micro_to_str(refunded_micro, 2)
                return order
            except Exception:
                await self._rollback()
                raise

    async def admin_update_pricing(self, updates: dict[str, Any]) -> dict[str, Any]:
        mapping: dict[str, str] = {}
        if updates.get("star_price_usdt") is not None:
            mapping["star_price_micro"] = str(usdt_to_micro(updates["star_price_usdt"]))
        if updates.get("premium_3m_usdt") is not None:
            mapping["premium_3m_micro"] = str(usdt_to_micro(updates["premium_3m_usdt"]))
        if updates.get("premium_6m_usdt") is not None:
            mapping["premium_6m_micro"] = str(usdt_to_micro(updates["premium_6m_usdt"]))
        if updates.get("premium_12m_usdt") is not None:
            mapping["premium_12m_micro"] = str(usdt_to_micro(updates["premium_12m_usdt"]))
        if updates.get("referral_percent") is not None:
            mapping["referral_percent"] = str(int(updates["referral_percent"]))
        if updates.get("usd_rub_rate") is not None:
            mapping["usd_rub_rate"] = f"{float(updates['usd_rub_rate']):.2f}"

        if not mapping:
            raise ShopError("Не передано ни одного поля для обновления.", 400)

        async with self._tx_lock:
            await self._begin()
            try:
                for key, val in mapping.items():
                    await self._conn.execute(
                        "INSERT INTO shop_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, val),
                    )
                await self._commit()
            except Exception:
                await self._rollback()
                raise
        return await self.get_pricing()

    async def admin_create_promo(self, *, code: str, discount_percent: int, max_uses: int) -> dict[str, Any]:
        norm = code.strip().upper()
        now = _now_iso()
        async with self._tx_lock:
            await self._begin()
            try:
                try:
                    await self._conn.execute(
                        """
                        INSERT INTO promo_codes (code, discount_percent, max_uses, uses_count, is_active, created_at)
                        VALUES (?, ?, ?, 0, 1, ?)
                        """,
                        (norm, discount_percent, max_uses, now),
                    )
                except aiosqlite.IntegrityError as exc:
                    raise ShopError(f"Промокод {norm} уже существует.", 409) from exc
                await self._commit()
            except Exception:
                await self._rollback()
                raise
        return {
            "code": norm,
            "discount_percent": discount_percent,
            "max_uses": max_uses,
            "uses_count": 0,
            "is_active": True,
            "created_at": now,
        }

    async def admin_adjust_balance(self, *, identifier: str, amount_usdt: Decimal, mode: str) -> dict[str, Any]:
        raw = identifier.strip()
        delta_micro = usdt_to_micro(amount_usdt)
        async with self._tx_lock:
            await self._begin()
            try:
                if raw.isdigit():
                    cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (int(raw),))
                else:
                    uname = raw.lstrip("@").lower()
                    cur = await self._conn.execute("SELECT * FROM users WHERE LOWER(username) = ?", (uname,))
                user = await cur.fetchone()
                if not user:
                    raise ShopError("Пользователь не найден по указанному ID или @username.", 404)

                tg_id = int(user["tg_id"])
                if mode == "set":
                    if delta_micro < 0:
                        raise ShopError("Баланс не может быть отрицательным.", 400)
                    await self._conn.execute(
                        "UPDATE users SET balance_micro = ? WHERE tg_id = ?",
                        (delta_micro, tg_id),
                    )
                else:
                    upd = await self._conn.execute(
                        """
                        UPDATE users
                        SET balance_micro = balance_micro + ?
                        WHERE tg_id = ? AND balance_micro + ? >= 0
                        """,
                        (delta_micro, tg_id, delta_micro),
                    )
                    if upd.rowcount != 1:
                        raise ShopError("Недостаточно средств на балансе для списания.", 400)

                cur = await self._conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
                updated = self._serialize_user(await cur.fetchone())
                await self._commit()
                return updated
            except Exception:
                await self._rollback()
                raise

    async def seed_demo_data(self, demo_admin_id: int) -> None:
        """Populate clean sample records ONLY when ALLOW_DEMO_MODE=1."""
        cur = await self._conn.execute("SELECT COUNT(*) AS c FROM users")
        if int((await cur.fetchone())["c"]) > 0:
            return

        now = _now_iso()
        async with self._tx_lock:
            await self._begin()
            try:
                users = [
                    (demo_admin_id, "cerber_dev", "Roman", 42_800_000, None, 6_450_000, now),
                    (200001, "artem_ton", "Артём", 18_500_000, demo_admin_id, 0, now),
                    (200002, "mila_studio", "Мила", 5_200_000, demo_admin_id, 0, now),
                    (200003, "max_digital", "Максим", 74_000_000, demo_admin_id, 1_900_000, now),
                ]
                await self._conn.executemany(
                    """
                    INSERT INTO users (tg_id, username, first_name, balance_micro, referrer_tg_id, referral_earnings_micro, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    users,
                )
                promos = [
                    ("START10", 10, 500, 148, 1, now),
                    ("VIP15", 15, 50, 19, 1, now),
                ]
                await self._conn.executemany(
                    """
                    INSERT INTO promo_codes (code, discount_percent, max_uses, uses_count, is_active, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    promos,
                )
                orders = [
                    ("sf_ord_1004", demo_admin_id, "stars", 1000, "cerber_dev", 19_500_000, 1_950_000, 17_550_000, "START10", "balance", "paid", None, now, now),
                    ("sf_ord_1003", 200001, "premium", 12, "artem_ton", 31_900_000, 0, 31_900_000, None, "cryptobot", "fulfilled", "cb_90412", now, now),
                    ("sf_ord_1002", 200002, "stars", 2500, "mila_studio", 48_750_000, 0, 48_750_000, None, "balance", "fulfilled", None, now, now),
                    ("sf_ord_1001", 200003, "premium", 6, "max_digital", 18_900_000, 2_835_000, 16_065_000, "VIP15", "cryptobot", "paid", "cb_90388", now, now),
                ]
                await self._conn.executemany(
                    """
                    INSERT INTO orders (
                        id, user_tg_id, kind, quantity, recipient_username,
                        gross_micro, discount_micro, total_micro, promo_code,
                        payment_method, status, external_invoice_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    orders,
                )
                payouts = [
                    ("rp_001", demo_admin_id, 200001, "sf_ord_1003", 1_595_000, now),
                    ("rp_002", demo_admin_id, 200002, "sf_ord_1002", 2_437_500, now),
                    ("rp_003", demo_admin_id, 200003, "sf_ord_1001", 2_417_500, now),
                ]
                await self._conn.executemany(
                    """
                    INSERT INTO referral_payouts (id, referrer_tg_id, buyer_tg_id, order_id, bonus_micro, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    payouts,
                )
                await self._commit()
            except Exception:
                await self._rollback()
                raise
