"""Cryptographic verification helpers for Telegram WebApp and CryptoBot webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


class InitDataError(ValueError):
    """Raised when Telegram WebApp initData cannot be verified."""


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 86400,
    now: int | None = None,
) -> dict:
    """Validate Telegram Mini App initData using HMAC-SHA256.

    Fails closed when bot_token or init_data is empty, hash is missing or mismatched,
    auth_date is missing/invalid/expired, or user JSON is missing an integer id.
    """
    if not bot_token or not init_data:
        raise InitDataError("Missing authentication credentials.")

    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    data = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash:
        raise InitDataError("Missing initData signature.")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash.lower()):
        raise InitDataError("Invalid initData signature.")

    auth_date_raw = data.get("auth_date", "")
    if not auth_date_raw.isdigit():
        raise InitDataError("Invalid auth_date.")

    auth_date = int(auth_date_raw)
    current_time = int(time.time()) if now is None else now
    if auth_date > current_time + 60 or (current_time - auth_date) > max_age_seconds:
        raise InitDataError("Authentication data has expired.")

    user_raw = data.get("user")
    if not user_raw:
        raise InitDataError("Missing user payload.")

    try:
        user = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise InitDataError("Malformed user payload.") from exc

    if not isinstance(user, dict) or not isinstance(user.get("id"), int) or isinstance(user.get("id"), bool):
        raise InitDataError("Invalid user identifier.")

    start_param = data.get("start_param") or None
    return {
        "tg_id": int(user["id"]),
        "username": str(user.get("username") or "").lstrip("@")[:64] or None,
        "first_name": str(user.get("first_name") or "User")[:100],
        "start_param": str(start_param)[:128] if start_param else None,
        "auth_date": auth_date,
    }


def verify_cryptobot_signature(
    raw_body: bytes,
    signature_header: str | None,
    crypto_pay_token: str,
) -> bool:
    """Verify CryptoBot Pay webhook HMAC-SHA256 signature against exact raw body bytes.

    Spec: secret = SHA256(token), signature = HMAC_SHA256(secret, raw_body).hex().
    """
    if not crypto_pay_token or not signature_header:
        return False

    secret = hashlib.sha256(crypto_pay_token.encode("utf-8")).digest()
    expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip().lower())
