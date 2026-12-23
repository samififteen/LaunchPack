"""Dodo Payments client and webhook payload helpers.

Docs used:
- Create checkout session: POST {test|live}.dodopayments.com/checkouts
  (https://docs.dodopayments.com/api-reference/checkout-sessions/create)
- Webhooks follow Standard Webhooks (https://docs.dodopayments.com/developer-resources/webhooks)
"""
from __future__ import annotations

from typing import Any

import httpx

from .db import utcnow_iso


class DodoError(RuntimeError):
    """A Dodo Payments request failed."""


class DodoClient:
    def __init__(
        self,
        api_key: str = "",
        environment: str = "test_mode",
        base_url: str | None = None,
        timeout: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        env = (environment or "test_mode").strip().lower()
        if base_url:
            self.base_url = base_url.rstrip("/")
        elif env in ("live_mode", "live", "production"):
            self.base_url = "https://live.dodopayments.com"
        else:
            self.base_url = "https://test.dodopayments.com"
        self.timeout = timeout
        self._http = http_client

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def create_checkout(
        self,
        product_id: str,
        order_id: str,
        preview_id: str,
        return_url: str,
    ) -> dict[str, str]:
        if not self.api_key:
            raise DodoError("Payments are not configured. Set DODO_PAYMENTS_API_KEY.")
        if not product_id:
            raise DodoError("Payments are not configured. Set DODO_PAYMENTS_PRODUCT_ID.")

        payload: dict[str, Any] = {
            "product_cart": [{"product_id": product_id, "quantity": 1}],
            "metadata": {"order_id": order_id, "preview_id": preview_id},
            "return_url": return_url,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/checkouts"
        try:
            if self._http is not None:
                response = await self._http.post(url, json=payload, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise DodoError("Could not reach the payment provider. Try again.") from exc

        if response.status_code >= 400:
            code = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    code = str(body.get("code") or "")
            except Exception:
                code = ""
            if code:
                raise DodoError(f"The payment provider rejected the checkout ({code}). Try again.")
            raise DodoError("The payment provider rejected the checkout. Try again.")

        try:
            data = response.json()
        except ValueError as exc:
            raise DodoError("The payment provider returned an invalid response.") from exc
        checkout_url = data.get("checkout_url") if isinstance(data, dict) else None
        if not isinstance(checkout_url, str) or not checkout_url.startswith(("https://", "http://")):
            raise DodoError("The payment provider did not return a checkout link.")
        return {
            "checkout_url": checkout_url,
            "session_id": str(data.get("session_id") or ""),
        }


def parse_payment_event(data: dict[str, Any]) -> dict[str, Any]:
    """Read the fields we store from a Dodo payment webhook `data` object."""
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    order_id = metadata.get("order_id") if isinstance(metadata.get("order_id"), str) else ""
    payment_id = data.get("payment_id") or data.get("id") or ""
    if not isinstance(payment_id, str):
        payment_id = ""
    raw_amount = data.get("total_amount")
    try:
        amount_minor = int(raw_amount) if raw_amount is not None else 0
    except (TypeError, ValueError):
        amount_minor = 0
    currency = str(data.get("currency") or "").upper()
    date = data.get("created_at") or utcnow_iso()
    if not isinstance(date, str):
        date = utcnow_iso()
    return {
        "order_id": order_id,
        "payment_id": payment_id,
        "amount_minor": amount_minor,
        "currency": currency,
        "date": date,
        "status": str(data.get("status") or "").lower(),
    }


def format_amount(amount_minor: int) -> str:
    return f"{amount_minor / 100:.2f}"
