"""Strict Pydantic v2 request schemas (unknown fields forbidden)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
PROMO_RE = re.compile(r"^[A-Z0-9_-]{3,24}$")


def normalize_username(raw: str) -> str:
    cleaned = raw.strip().lstrip("@")
    if not USERNAME_RE.match(cleaned):
        raise ValueError("Укажите корректный @username (от 4 до 32 символов: латиница, цифры, _).")
    return cleaned


def normalize_promo(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip().upper()
    if not cleaned:
        return None
    if not PROMO_RE.match(cleaned):
        raise ValueError("Некорректный формат промокода.")
    return cleaned


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class QuoteRequest(StrictModel):
    kind: Literal["stars", "premium"]
    quantity: int
    promo_code: str | None = Field(default=None, max_length=24)

    @field_validator("promo_code")
    @classmethod
    def check_promo(cls, value: str | None) -> str | None:
        return normalize_promo(value)

    @model_validator(mode="after")
    def check_quantity(self) -> QuoteRequest:
        if self.kind == "stars" and not (50 <= self.quantity <= 50_000):
            raise ValueError("Количество Stars должно быть от 50 до 50 000.")
        if self.kind == "premium" and self.quantity not in {3, 6, 12}:
            raise ValueError("Доступные сроки Telegram Premium: 3, 6 или 12 месяцев.")
        return self


class CreateOrderRequest(QuoteRequest):
    recipient_username: str = Field(min_length=4, max_length=33)
    payment_method: Literal["balance", "cryptobot"] = "balance"

    @field_validator("recipient_username")
    @classmethod
    def check_username(cls, value: str) -> str:
        return normalize_username(value)


class TopupRequest(StrictModel):
    amount_usdt: Decimal = Field(ge=Decimal("1"), le=Decimal("5000"))


class PricingUpdateRequest(StrictModel):
    star_price_usdt: Decimal | None = Field(default=None, ge=Decimal("0.005"), le=Decimal("0.20"))
    premium_3m_usdt: Decimal | None = Field(default=None, ge=Decimal("1"), le=Decimal("200"))
    premium_6m_usdt: Decimal | None = Field(default=None, ge=Decimal("1"), le=Decimal("400"))
    premium_12m_usdt: Decimal | None = Field(default=None, ge=Decimal("1"), le=Decimal("800"))
    referral_percent: int | None = Field(default=None, ge=0, le=30)
    usd_rub_rate: Decimal | None = Field(default=None, ge=Decimal("10"), le=Decimal("500"))


class CreatePromoRequest(StrictModel):
    code: str = Field(min_length=3, max_length=24)
    discount_percent: int = Field(ge=1, le=50)
    max_uses: int = Field(ge=1, le=100_000)

    @field_validator("code")
    @classmethod
    def check_code(cls, value: str) -> str:
        norm = normalize_promo(value)
        if not norm:
            raise ValueError("Укажите код промокода.")
        return norm


class AdjustBalanceRequest(StrictModel):
    identifier: str = Field(min_length=2, max_length=64)
    amount_usdt: Decimal = Field(ge=Decimal("-50000"), le=Decimal("50000"))
    mode: Literal["delta", "set"] = "delta"

    @model_validator(mode="after")
    def check_non_negative_set(self) -> AdjustBalanceRequest:
        if self.mode == "set" and self.amount_usdt < 0:
            raise ValueError("Устанавливаемый баланс не может быть отрицательным.")
        if self.mode == "delta" and self.amount_usdt == 0:
            raise ValueError("Сумма изменения должна быть отлична от нуля.")
        return self
