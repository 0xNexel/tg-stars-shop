"""Security, idempotency, business logic, and API tests for StarForge."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.database import MICRO
from app.security import InitDataError, verify_cryptobot_signature, verify_telegram_init_data

BOT_TOKEN = "123456:TEST_BOT_TOKEN_FOR_UNIT_TESTS"
CRYPTO_TOKEN = "CRYPTO_TEST_TOKEN_SECRET"
ADMIN_ID = 777001
USER_A = 888001
USER_B = 888002


def make_init_data(
    tg_id: int,
    username: str,
    first_name: str = "Test",
    *,
    bot_token: str = BOT_TOKEN,
    auth_date: int | None = None,
    start_param: str | None = None,
) -> str:
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps({"id": tg_id, "username": username, "first_name": first_name}, separators=(",", ":")),
    }
    if start_param:
        fields["start_param"] = start_param
    check_str = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
    fields["hash"] = sig
    return urlencode(fields)


def sign_cryptobot(raw_body: bytes, token: str = CRYPTO_TOKEN) -> str:
    secret = hashlib.sha256(token.encode("utf-8")).digest()
    return hmac.new(secret, raw_body, hashlib.sha256).hexdigest()


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        bot_token=BOT_TOKEN,
        bot_username="starforge_test_bot",
        admin_ids={ADMIN_ID},
        crypto_pay_token=CRYPTO_TOKEN,
        db_path=str(tmp_path / "test_starforge.db"),
        allow_demo_mode=False,
    )
    app = create_app(settings)
    with TestClient(app) as tc:
        yield tc


def _hdr(tg_id: int, username: str, start_param: str | None = None) -> dict[str, str]:
    return {"X-Telegram-Init-Data": make_init_data(tg_id, username, start_param=start_param)}


def test_init_data_verification_valid_and_failures():
    valid = make_init_data(USER_A, "alice_dev")
    parsed = verify_telegram_init_data(valid, BOT_TOKEN)
    assert parsed["tg_id"] == USER_A
    assert parsed["username"] == "alice_dev"

    with pytest.raises(InitDataError):
        verify_telegram_init_data(valid, "999999:WRONG_TOKEN")
    with pytest.raises(InitDataError):
        verify_telegram_init_data(valid + "&extra=tampered", BOT_TOKEN)
    expired = make_init_data(USER_A, "alice_dev", auth_date=int(time.time()) - 90_000)
    with pytest.raises(InitDataError):
        verify_telegram_init_data(expired, BOT_TOKEN)
    with pytest.raises(InitDataError):
        verify_telegram_init_data("", BOT_TOKEN)
    with pytest.raises(InitDataError):
        verify_telegram_init_data(valid, "")


def test_cryptobot_signature_verification():
    body = b'{"update_type":"invoice_paid","payload":{"invoice_id":42}}'
    sig = sign_cryptobot(body)
    assert verify_cryptobot_signature(body, sig, CRYPTO_TOKEN) is True
    assert verify_cryptobot_signature(body, "bad_sig", CRYPTO_TOKEN) is False
    assert verify_cryptobot_signature(body + b" ", sig, CRYPTO_TOKEN) is False
    assert verify_cryptobot_signature(body, sig, "") is False


def test_unauthenticated_requests_fail_closed_and_headers(client: TestClient):
    r = client.get("/api/bootstrap")
    assert r.status_code == 401
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert "content-security-policy" in r.headers

    r_bad = client.get("/api/bootstrap", headers={"X-Telegram-Init-Data": "hash=deadbeef&auth_date=1"})
    assert r_bad.status_code == 401

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"


def test_balance_order_promo_referral_and_idor(client: TestClient):
    # Register admin (referrer) and two buyers.
    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    assert client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev", start_param=f"ref_{ADMIN_ID}")).status_code == 200
    assert client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev", start_param=f"ref_{USER_B}")).status_code == 200

    # Self-referral must be ignored.
    bob_boot = client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev")).json()
    assert bob_boot["user"]["referrer_tg_id"] is None

    # Non-admin cannot access admin endpoints.
    assert client.get("/api/admin/overview", headers=_hdr(USER_A, "alice_dev")).status_code == 403
    assert client.post("/api/admin/balance", headers=_hdr(USER_A, "alice_dev"), json={"identifier": "alice_dev", "amount_usdt": "100", "mode": "set"}).status_code == 403

    # Admin credits Alice $50 and creates single-use promo.
    top = client.post(
        "/api/admin/balance",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"identifier": "@alice_dev", "amount_usdt": "50.00", "mode": "set"},
    )
    assert top.status_code == 200
    assert top.json()["user"]["balance_usdt"] == "50.00"

    promo = client.post(
        "/api/admin/promos",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"code": "SAVE10", "discount_percent": 10, "max_uses": 1},
    )
    assert promo.status_code == 201

    # Alice buys 1000 Stars ($19.50 - 10% = $17.55).
    buy = client.post(
        "/api/orders",
        headers=_hdr(USER_A, "alice_dev"),
        json={"kind": "stars", "quantity": 1000, "recipient_username": "@alice_dev", "promo_code": "save10", "payment_method": "balance"},
    )
    assert buy.status_code == 201
    order = buy.json()["order"]
    assert order["total_usdt"] == "17.55"
    assert order["discount_usdt"] == "1.95"
    assert order["status"] == "paid"
    assert buy.json()["user"]["balance_usdt"] == "32.45"

    # Second attempt with exhausted promo fails.
    again = client.post(
        "/api/orders",
        headers=_hdr(USER_A, "alice_dev"),
        json={"kind": "stars", "quantity": 100, "recipient_username": "alice_dev", "promo_code": "SAVE10", "payment_method": "balance"},
    )
    assert again.status_code == 400

    # IDOR: Bob cannot inspect Alice's order (must return 404, not 403).
    assert client.get(f"/api/orders/{order['id']}", headers=_hdr(USER_B, "bob_dev")).status_code == 404
    assert client.get(f"/api/orders/{order['id']}", headers=_hdr(USER_A, "alice_dev")).status_code == 200

    # Admin received 5% referral bonus ($17.55 * 5% = $0.8775 -> $0.88 display).
    adm_boot = client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).json()
    assert adm_boot["referrals"]["invited_count"] == 1
    assert adm_boot["referrals"]["earnings_micro"] == (17_550_000 * 5) // 100

    # Withdraw referral bonus atomically; second withdrawal fails cleanly.
    wd = client.post("/api/referrals/withdraw", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert wd.status_code == 200
    assert wd.json()["withdrawn_micro"] == (17_550_000 * 5) // 100
    wd2 = client.post("/api/referrals/withdraw", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert wd2.status_code == 400

    # Double cancel cannot double-refund.
    c1 = client.post(f"/api/admin/orders/{order['id']}/cancel", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert c1.status_code == 200
    assert c1.json()["order"]["refunded_usdt"] == "17.55"
    c2 = client.post(f"/api/admin/orders/{order['id']}/cancel", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert c2.status_code == 409
    alice_after = client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).json()
    assert alice_after["user"]["balance_usdt"] == "50.00"


def test_cryptobot_webhook_signature_and_idempotency(client: TestClient):
    import asyncio

    assert client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev")).status_code == 200
    shop = client.app.state.shop
    asyncio.run(shop.register_invoice_for_test(invoice_id="900555", user_tg_id=USER_B, amount_micro=15 * MICRO))

    raw = json.dumps({"update_type": "invoice_paid", "payload": {"invoice_id": 900555}}).encode("utf-8")

    # Missing / invalid signature rejected with 401.
    assert client.post("/api/webhooks/cryptobot", content=raw, headers={"Content-Type": "application/json"}).status_code == 401
    assert client.post(
        "/api/webhooks/cryptobot",
        content=raw,
        headers={"Content-Type": "application/json", "crypto-pay-api-signature": "invalid"},
    ).status_code == 401

    sig = sign_cryptobot(raw)
    r1 = client.post(
        "/api/webhooks/cryptobot",
        content=raw,
        headers={"Content-Type": "application/json", "crypto-pay-api-signature": sig},
    )
    assert r1.status_code == 200
    assert r1.json()["settled"] is True

    # Replay of the exact same webhook must NOT double-credit.
    r2 = client.post(
        "/api/webhooks/cryptobot",
        content=raw,
        headers={"Content-Type": "application/json", "crypto-pay-api-signature": sig},
    )
    assert r2.status_code == 200
    assert r2.json()["settled"] is False
    assert r2.json()["reason"] == "already_processed"

    bob_boot = client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev")).json()
    assert bob_boot["user"]["balance_usdt"] == "15.00"


def test_insufficient_balance_and_extra_fields_rejected(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev")).status_code == 200

    # Extra unknown field forbidden (mass assignment protection).
    extra = client.post(
        "/api/orders",
        headers=_hdr(USER_B, "bob_dev"),
        json={"kind": "stars", "quantity": 500, "recipient_username": "bob_dev", "total_micro": 0},
    )
    assert extra.status_code == 422

    # Insufficient balance returns 402.
    low = client.post(
        "/api/orders",
        headers=_hdr(USER_B, "bob_dev"),
        json={"kind": "premium", "quantity": 3, "recipient_username": "bob_dev", "payment_method": "balance"},
    )
    assert low.status_code == 402


def test_admin_pricing_update_and_fulfill(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    upd = client.post(
        "/api/admin/pricing",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"star_price_usdt": "0.0210", "premium_12m_usdt": "29.90", "referral_percent": 7},
    )
    assert upd.status_code == 200
    assert upd.json()["pricing"]["stars_100_usdt"] == "2.10"
    assert upd.json()["pricing"]["premium_12m_usdt"] == "29.90"
    assert upd.json()["pricing"]["referral_percent"] == 7

    # Fund admin and place Premium 12m order, then fulfill.
    client.post(
        "/api/admin/balance",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"identifier": str(ADMIN_ID), "amount_usdt": "50", "mode": "set"},
    )
    ord_res = client.post(
        "/api/orders",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"kind": "premium", "quantity": 12, "recipient_username": "owner_boss", "payment_method": "balance"},
    )
    assert ord_res.status_code == 201
    oid = ord_res.json()["order"]["id"]
    assert ord_res.json()["order"]["total_usdt"] == "29.90"

    ful = client.post(f"/api/admin/orders/{oid}/fulfill", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert ful.status_code == 200
    assert ful.json()["order"]["status"] == "fulfilled"

    # Fulfilled order cannot be canceled/refunded.
    can = client.post(f"/api/admin/orders/{oid}/cancel", headers=_hdr(ADMIN_ID, "owner_boss"))
    assert can.status_code == 409


def test_admin_balance_rejects_negative_delta_below_zero(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).status_code == 200
    r = client.post(
        "/api/admin/balance",
        headers=_hdr(ADMIN_ID, "owner_boss"),
        json={"identifier": "alice_dev", "amount_usdt": "-10", "mode": "delta"},
    )
    assert r.status_code == 400
    assert r.json()["detail"]


def test_order_validation_rejects_bad_quantities_and_usernames(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).status_code == 200
    assert client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 49, "recipient_username": "alice_dev"}).status_code == 422
    assert client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 50001, "recipient_username": "alice_dev"}).status_code == 422
    assert client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "premium", "quantity": 4, "recipient_username": "alice_dev"}).status_code == 422
    assert client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 100, "recipient_username": "bad!name"}).status_code == 422
    assert client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 100, "recipient_username": "ab"}).status_code == 422


def test_promo_is_single_use_per_user_even_with_higher_max_uses(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    assert client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).status_code == 200
    assert client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev")).status_code == 200
    client.post("/api/admin/balance", headers=_hdr(ADMIN_ID, "owner_boss"), json={"identifier": "alice_dev", "amount_usdt": "50", "mode": "set"})
    client.post("/api/admin/balance", headers=_hdr(ADMIN_ID, "owner_boss"), json={"identifier": "bob_dev", "amount_usdt": "50", "mode": "set"})
    client.post("/api/admin/promos", headers=_hdr(ADMIN_ID, "owner_boss"), json={"code": "ONCE15", "discount_percent": 15, "max_uses": 10})

    first = client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 100, "recipient_username": "alice_dev", "promo_code": "ONCE15"})
    assert first.status_code == 201
    second_same = client.post("/api/orders", headers=_hdr(USER_A, "alice_dev"), json={"kind": "stars", "quantity": 100, "recipient_username": "alice_dev", "promo_code": "ONCE15"})
    assert second_same.status_code == 400
    bob_ok = client.post("/api/orders", headers=_hdr(USER_B, "bob_dev"), json={"kind": "stars", "quantity": 100, "recipient_username": "bob_dev", "promo_code": "ONCE15"})
    assert bob_ok.status_code == 201


def test_telegram_stars_payment_is_idempotent(client: TestClient):
    import asyncio

    assert client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).status_code == 200
    shop = client.app.state.shop
    assert asyncio.run(shop.credit_telegram_stars_payment(charge_id="xtr_chg_1", user_tg_id=USER_A, stars_amount=100)) is True
    assert asyncio.run(shop.credit_telegram_stars_payment(charge_id="xtr_chg_1", user_tg_id=USER_A, stars_amount=100)) is False
    boot = client.get("/api/bootstrap", headers=_hdr(USER_A, "alice_dev")).json()
    assert boot["user"]["balance_usdt"] == "1.95"


def test_cryptobot_order_settlement_marks_paid_and_credits_referral(client: TestClient):
    import asyncio
    from app.services.shop import _now_iso

    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    assert client.get("/api/bootstrap", headers=_hdr(USER_B, "bob_dev", start_param=f"ref_{ADMIN_ID}")).status_code == 200

    async def setup_pending_order():
        now = _now_iso()
        await client.app.state.db.execute(
            """
            INSERT INTO orders (
                id, user_tg_id, kind, quantity, recipient_username,
                gross_micro, discount_micro, total_micro, promo_code,
                payment_method, status, external_invoice_id, created_at, updated_at
            ) VALUES ('ord_cb_1', ?, 'stars', 1000, 'bob_dev', 19500000, 0, 19500000, NULL, 'cryptobot', 'pending_payment', 'inv_cb_1', ?, ?)
            """,
            (USER_B, now, now),
        )
        await client.app.state.shop.register_invoice_for_test(
            invoice_id="inv_cb_1",
            user_tg_id=USER_B,
            amount_micro=19_500_000,
            order_id="ord_cb_1",
        )

    asyncio.run(setup_pending_order())
    raw = json.dumps({"update_type": "invoice_paid", "payload": {"invoice_id": "inv_cb_1"}}).encode("utf-8")
    sig = sign_cryptobot(raw)
    r = client.post("/api/webhooks/cryptobot", content=raw, headers={"Content-Type": "application/json", "crypto-pay-api-signature": sig})
    assert r.status_code == 200
    assert r.json()["settled"] is True
    assert r.json()["type"] == "order"

    # Replay must not double-credit referral.
    r2 = client.post("/api/webhooks/cryptobot", content=raw, headers={"Content-Type": "application/json", "crypto-pay-api-signature": sig})
    assert r2.json()["settled"] is False

    ord_view = client.get("/api/orders/ord_cb_1", headers=_hdr(USER_B, "bob_dev")).json()
    assert ord_view["order"]["status"] == "paid"
    adm_ref = client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).json()["referrals"]
    assert adm_ref["earnings_micro"] == (19_500_000 * 5) // 100


def test_quote_endpoint_and_duplicate_promo_rejected(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    assert client.post("/api/admin/promos", headers=_hdr(ADMIN_ID, "owner_boss"), json={"code": "DUP10", "discount_percent": 10, "max_uses": 5}).status_code == 201
    assert client.post("/api/admin/promos", headers=_hdr(ADMIN_ID, "owner_boss"), json={"code": "DUP10", "discount_percent": 20, "max_uses": 5}).status_code == 409

    q = client.post("/api/quote", headers=_hdr(ADMIN_ID, "owner_boss"), json={"kind": "premium", "quantity": 6, "promo_code": "dup10"})
    assert q.status_code == 200
    assert q.json()["gross_usdt"] == "18.90"
    assert q.json()["discount_usdt"] == "1.89"
    assert q.json()["total_usdt"] == "17.01"


def test_bot_dispatcher_builds_cleanly(client: TestClient):
    from app.bot import build_dispatcher

    dp = build_dispatcher(client.app.state.settings, client.app.state.shop)
    assert dp is not None


def test_static_frontend_and_csp_no_unsafe_inline(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert "StarForge" in r.text
    assert "'unsafe-inline'" not in r.headers["content-security-policy"]
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_admin_endpoints_reject_unknown_orders_and_users(client: TestClient):
    assert client.get("/api/bootstrap", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 200
    assert client.post("/api/admin/orders/nonexistent/fulfill", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 404
    assert client.post("/api/admin/orders/nonexistent/cancel", headers=_hdr(ADMIN_ID, "owner_boss")).status_code == 404
    assert client.post("/api/admin/balance", headers=_hdr(ADMIN_ID, "owner_boss"), json={"identifier": "@nobody_here", "amount_usdt": "10", "mode": "delta"}).status_code == 404
