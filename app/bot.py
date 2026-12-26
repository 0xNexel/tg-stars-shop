"""aiogram 3 bot for StarForge: /start referrals, Mini App launch, Stars payments, admin actions."""

from __future__ import annotations

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.filters.command import CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    PreCheckoutQuery,
    WebAppInfo,
)

from app.config import Settings
from app.services.shop import ShopError, ShopService


def _main_keyboard(settings: Settings) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if settings.webapp_url.startswith("https://"):
        rows.append([
            InlineKeyboardButton(
                text="Открыть магазин StarForge",
                web_app=WebAppInfo(url=settings.webapp_url),
            )
        ])
    rows.append([
        InlineKeyboardButton(text="Баланс", callback_data="sf_balance"),
        InlineKeyboardButton(text="Рефералка", callback_data="sf_ref"),
        InlineKeyboardButton(text="Заказы", callback_data="sf_orders"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_dispatcher(settings: Settings, shop: ShopService) -> Dispatcher:
    dp = Dispatcher()
    router = Router()

    @router.message(CommandStart())
    async def cmd_start(message: Message, command: CommandObject) -> None:
        if not message.from_user:
            return
        ref_id: int | None = None
        if command.args and command.args.startswith("ref_"):
            raw = command.args[4:]
            if raw.isdigit():
                ref_id = int(raw)

        user = await shop.upsert_user(
            tg_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name or "User",
            referrer_tg_id=ref_id,
        )
        pricing = await shop.get_pricing()
        text = (
            f"<b>StarForge</b> — магазин Telegram Stars и Premium\n\n"
            f"100 Stars: <b>${pricing['stars_100_usdt']}</b>\n"
            f"Premium 3 / 6 / 12 мес: "
            f"<b>${pricing['premium_3m_usdt']} / ${pricing['premium_6m_usdt']} / ${pricing['premium_12m_usdt']}</b>\n"
            f"Ваш баланс: <b>${user['balance_usdt']}</b>\n\n"
            f"Покупка с баланса, CryptoBot (USDT) или нативными Telegram Stars."
        )
        await message.answer(text, parse_mode="HTML", reply_markup=_main_keyboard(settings))

    @router.callback_query(F.data == "sf_balance")
    async def cb_balance(callback: CallbackQuery) -> None:
        if not callback.from_user:
            return
        user = await shop.upsert_user(
            callback.from_user.id,
            callback.from_user.username,
            callback.from_user.first_name or "User",
        )
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                f"Баланс: <b>${user['balance_usdt']}</b>\n"
                f"Реферальный баланс: <b>${user['referral_earnings_usdt']}</b>",
                parse_mode="HTML",
            )

    @router.callback_query(F.data == "sf_ref")
    async def cb_ref(callback: CallbackQuery) -> None:
        if not callback.from_user:
            return
        await shop.upsert_user(
            callback.from_user.id,
            callback.from_user.username,
            callback.from_user.first_name or "User",
        )
        ref = await shop.get_referral_summary(callback.from_user.id, settings.bot_username)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                f"<b>Реферальная программа ({ref['percent']}%)</b>\n"
                f"Приглашено: <b>{ref['invited_count']}</b>\n"
                f"Доступно к выводу: <b>${ref['earnings_usdt']}</b>\n\n"
                f"Ваша ссылка:\n<code>{ref['link']}</code>",
                parse_mode="HTML",
            )

    @router.callback_query(F.data == "sf_orders")
    async def cb_orders(callback: CallbackQuery) -> None:
        if not callback.from_user:
            return
        orders = await shop.list_user_orders(callback.from_user.id, limit=5)
        await callback.answer()
        if not callback.message:
            return
        if not orders:
            await callback.message.answer("У вас пока нет заказов.")
            return
        lines = ["<b>Последние заказы:</b>"]
        for o in orders:
            title = f"{o['quantity']} Stars" if o["kind"] == "stars" else f"Premium {o['quantity']} мес."
            lines.append(f"• {title} → @{o['recipient_username']} · ${o['total_usdt']} · <i>{o['status']}</i>")
        await callback.message.answer("\n".join(lines), parse_mode="HTML")

    @router.pre_checkout_query()
    async def on_pre_checkout(query: PreCheckoutQuery) -> None:
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def on_successful_payment(message: Message) -> None:
        if not message.from_user or not message.successful_payment:
            return
        payment = message.successful_payment
        if payment.currency != "XTR":
            return
        await shop.upsert_user(
            message.from_user.id,
            message.from_user.username,
            message.from_user.first_name or "User",
        )
        credited = await shop.credit_telegram_stars_payment(
            charge_id=payment.telegram_payment_charge_id,
            user_tg_id=message.from_user.id,
            stars_amount=payment.total_amount,
        )
        if credited:
            await message.answer(f"Оплата {payment.total_amount} Stars подтверждена и зачислена на баланс.")

    @router.callback_query(F.data.startswith("adm_done:"))
    async def cb_admin_done(callback: CallbackQuery) -> None:
        if not callback.from_user or callback.from_user.id not in settings.admin_ids:
            await callback.answer("Недостаточно прав.", show_alert=True)
            return
        order_id = callback.data.split(":", 1)[1]
        try:
            await shop.admin_fulfill_order(order_id)
        except ShopError as exc:
            await callback.answer(exc.message, show_alert=True)
            return
        await callback.answer("Заказ отмечен как выполненный.")

    @router.callback_query(F.data.startswith("adm_cancel:"))
    async def cb_admin_cancel(callback: CallbackQuery) -> None:
        if not callback.from_user or callback.from_user.id not in settings.admin_ids:
            await callback.answer("Недостаточно прав.", show_alert=True)
            return
        order_id = callback.data.split(":", 1)[1]
        try:
            order = await shop.admin_cancel_and_refund_order(order_id)
        except ShopError as exc:
            await callback.answer(exc.message, show_alert=True)
            return
        await callback.answer(f"Отменено. Возврат: ${order['refunded_usdt']}.")

    dp.include_router(router)
    return dp


async def start_bot_polling(settings: Settings, shop: ShopService) -> tuple[Bot, asyncio.Task]:  # type: ignore[name-defined]
    import asyncio

    bot = Bot(token=settings.bot_token)
    dp = build_dispatcher(settings, shop)
    task = asyncio.create_task(dp.start_polling(bot))
    return bot, task
