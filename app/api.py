"""FastAPI application for StarForge Mini App, REST API, and CryptoBot webhooks."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings
from app.database import init_db, open_db
from app.schemas import (
    AdjustBalanceRequest,
    CreateOrderRequest,
    CreatePromoRequest,
    PricingUpdateRequest,
    QuoteRequest,
    TopupRequest,
)
from app.security import InitDataError, verify_cryptobot_signature, verify_telegram_init_data
from app.services.cryptobot import CryptoPayClient
from app.services.shop import ShopError, ShopService

logger = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


def _parse_start_referrer(start_param: str | None) -> int | None:
    if not start_param:
        return None
    if start_param.startswith("ref_"):
        raw = start_param[4:]
        if raw.isdigit():
            return int(raw)
    return None


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = await open_db(cfg.db_path)
        await init_db(conn)
        cryptobot = CryptoPayClient(cfg.crypto_pay_token, testnet=cfg.crypto_pay_testnet)
        shop = ShopService(conn, cryptobot=cryptobot)
        if cfg.allow_demo_mode:
            await shop.seed_demo_data(cfg.demo_admin_id)
        app.state.settings = cfg
        app.state.db = conn
        app.state.shop = shop
        try:
            yield
        finally:
            await conn.close()

    app = FastAPI(title="StarForge Shop API", version="1.0.0", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' https://telegram.org; "
            "style-src 'self' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors https://web.telegram.org https://*.telegram.org 'self';"
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(ShopError)
    async def handle_shop_error(_request: Request, exc: ShopError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    def get_shop(request: Request) -> ShopService:
        return request.app.state.shop

    def get_settings(request: Request) -> Settings:
        return request.app.state.settings

    async def get_current_user(
        request: Request,
        shop: ShopService = Depends(get_shop),
        cfg_dep: Settings = Depends(get_settings),
    ) -> dict[str, Any]:
        init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
        if init_data:
            try:
                parsed = verify_telegram_init_data(
                    init_data,
                    cfg_dep.bot_token,
                    max_age_seconds=cfg_dep.init_data_max_age_seconds,
                )
            except InitDataError as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from exc
            ref_id = _parse_start_referrer(parsed["start_param"])
            return await shop.upsert_user(
                tg_id=parsed["tg_id"],
                username=parsed["username"],
                first_name=parsed["first_name"],
                referrer_tg_id=ref_id,
            )

        if cfg_dep.allow_demo_mode:
            return await shop.upsert_user(
                tg_id=cfg_dep.demo_admin_id,
                username="cerber_dev",
                first_name="Roman",
            )

        raise HTTPException(status_code=401, detail="Требуется авторизация через Telegram Mini App.")

    def is_admin_user(user: dict[str, Any], cfg_dep: Settings) -> bool:
        tg_id = int(user["tg_id"])
        if tg_id in cfg_dep.admin_ids:
            return True
        return cfg_dep.allow_demo_mode and tg_id == cfg_dep.demo_admin_id

    async def require_admin(
        user: dict[str, Any] = Depends(get_current_user),
        cfg_dep: Settings = Depends(get_settings),
    ) -> dict[str, Any]:
        if not is_admin_user(user, cfg_dep):
            raise HTTPException(status_code=403, detail="Доступ разрешён только администраторам.")
        return user

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "starforge"}

    @app.get("/")
    async def index():
        index_file = FRONTEND_DIR / "index.html"
        if not index_file.exists():
            return JSONResponse({"service": "starforge", "ui": "missing"})
        return FileResponse(str(index_file), media_type="text/html; charset=utf-8")

    @app.get("/api/bootstrap")
    async def bootstrap(
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
        cfg_dep: Settings = Depends(get_settings),
    ):
        admin = is_admin_user(user, cfg_dep)
        pricing = await shop.get_pricing()
        orders = await shop.list_user_orders(user["tg_id"], limit=30)
        referrals = await shop.get_referral_summary(user["tg_id"], cfg_dep.bot_username)
        payload: dict[str, Any] = {
            "user": user,
            "is_admin": admin,
            "demo_mode": cfg_dep.allow_demo_mode,
            "pricing": pricing,
            "orders": orders,
            "referrals": referrals,
        }
        if admin:
            payload["admin"] = await shop.admin_overview()
        return payload

    @app.post("/api/quote")
    async def quote(
        body: QuoteRequest,
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
    ):
        return await shop.quote_order(body.kind, body.quantity, body.promo_code, user["tg_id"])

    @app.post("/api/orders", status_code=201)
    async def create_order(
        body: CreateOrderRequest,
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
    ):
        if body.payment_method == "balance":
            order = await shop.create_balance_order(
                user_tg_id=user["tg_id"],
                kind=body.kind,
                quantity=body.quantity,
                recipient_username=body.recipient_username,
                promo_code=body.promo_code,
            )
            return {"order": order, "user": await shop.get_user(user["tg_id"])}

        order = await shop.create_cryptobot_order(
            user_tg_id=user["tg_id"],
            kind=body.kind,
            quantity=body.quantity,
            recipient_username=body.recipient_username,
            promo_code=body.promo_code,
        )
        return {"order": order, "user": await shop.get_user(user["tg_id"])}

    @app.get("/api/orders/{order_id}")
    async def get_order(
        order_id: str,
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
    ):
        order = await shop.get_user_order(order_id, user["tg_id"])
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден.")
        return {"order": order}

    @app.post("/api/wallet/topup", status_code=201)
    async def wallet_topup(
        body: TopupRequest,
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
    ):
        return await shop.create_topup_invoice(user_tg_id=user["tg_id"], amount_usdt=body.amount_usdt)

    @app.post("/api/referrals/withdraw")
    async def withdraw_referrals(
        user: dict[str, Any] = Depends(get_current_user),
        shop: ShopService = Depends(get_shop),
    ):
        return await shop.withdraw_referral_earnings(user["tg_id"])

    @app.post("/api/webhooks/cryptobot")
    async def cryptobot_webhook(
        request: Request,
        shop: ShopService = Depends(get_shop),
        cfg_dep: Settings = Depends(get_settings),
    ):
        raw_body = await request.body()
        sig = request.headers.get("crypto-pay-api-signature")
        if not verify_cryptobot_signature(raw_body, sig, cfg_dep.crypto_pay_token):
            raise HTTPException(status_code=401, detail="Invalid webhook signature.")
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Malformed webhook JSON.") from exc

        if event.get("update_type") != "invoice_paid":
            return {"ok": True, "ignored": True}
        payload = event.get("payload") or {}
        invoice_id = str(payload.get("invoice_id") or "")
        if not invoice_id:
            return {"ok": True, "ignored": True}
        result = await shop.mark_invoice_paid(invoice_id)
        return {"ok": True, **result}

    @app.get("/api/admin/overview")
    async def admin_overview(
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        return await shop.admin_overview()

    @app.post("/api/admin/orders/{order_id}/fulfill")
    async def admin_fulfill(
        order_id: str,
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        order = await shop.admin_fulfill_order(order_id)
        return {"order": order, "admin": await shop.admin_overview()}

    @app.post("/api/admin/orders/{order_id}/cancel")
    async def admin_cancel(
        order_id: str,
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        order = await shop.admin_cancel_and_refund_order(order_id)
        return {"order": order, "admin": await shop.admin_overview()}

    @app.post("/api/admin/pricing")
    async def admin_pricing(
        body: PricingUpdateRequest,
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        pricing = await shop.admin_update_pricing(body.model_dump(exclude_none=True))
        return {"pricing": pricing, "admin": await shop.admin_overview()}

    @app.post("/api/admin/promos", status_code=201)
    async def admin_create_promo(
        body: CreatePromoRequest,
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        promo = await shop.admin_create_promo(
            code=body.code,
            discount_percent=body.discount_percent,
            max_uses=body.max_uses,
        )
        return {"promo": promo, "admin": await shop.admin_overview()}

    @app.post("/api/admin/balance")
    async def admin_adjust_balance(
        body: AdjustBalanceRequest,
        _admin: dict[str, Any] = Depends(require_admin),
        shop: ShopService = Depends(get_shop),
    ):
        updated = await shop.admin_adjust_balance(
            identifier=body.identifier,
            amount_usdt=body.amount_usdt,
            mode=body.mode,
        )
        return {"user": updated, "admin": await shop.admin_overview()}

    return app
