"""Async CryptoBot Pay API client."""

from __future__ import annotations

from decimal import Decimal
import httpx


class CryptoPayError(RuntimeError):
    """Raised when CryptoBot Pay API returns an error or is not configured."""


class CryptoPayClient:
    def __init__(self, token: str, testnet: bool = False) -> None:
        self._token = token.strip()
        self._base_url = "https://testnet-pay.crypt.bot/api" if testnet else "https://pay.crypt.bot/api"

    @property
    def configured(self) -> bool:
        return bool(self._token)

    async def create_invoice(
        self,
        *,
        amount_usdt: Decimal,
        description: str,
        payload: str,
        expires_in: int = 3600,
    ) -> dict:
        if not self.configured:
            raise CryptoPayError("Оплата через CryptoBot временно недоступна: не задан CRYPTO_PAY_TOKEN.")

        headers = {"Crypto-Pay-API-Token": self._token}
        body = {
            "asset": "USDT",
            "amount": f"{amount_usdt:.2f}",
            "description": description[:1024],
            "payload": payload[:4096],
            "expires_in": expires_in,
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(f"{self._base_url}/createInvoice", headers=headers, json=body)
        if resp.status_code != 200:
            raise CryptoPayError(f"CryptoBot API error (HTTP {resp.status_code}).")
        data = resp.json()
        if not data.get("ok") or not isinstance(data.get("result"), dict):
            raise CryptoPayError("CryptoBot API rejected invoice creation.")
        return data["result"]

    async def get_invoice(self, invoice_id: str) -> dict | None:
        if not self.configured:
            return None
        headers = {"Crypto-Pay-API-Token": self._token}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self._base_url}/getInvoices",
                headers=headers,
                params={"invoice_ids": invoice_id},
            )
        if resp.status_code != 200:
            return None
        data = resp.json()
        items = (data.get("result") or {}).get("items") or []
        return items[0] if items else None
