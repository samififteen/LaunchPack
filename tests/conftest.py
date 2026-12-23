from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.context_client import ContextDevError, ScrapeResult  # noqa: E402
from app.db import MemoryStore  # noqa: E402
from app.dodo import DodoClient  # noqa: E402
from app.llm import RulesProvider  # noqa: E402
from app.main import create_app  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-screenshot-bytes"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"test-webhook-signing-key-32-bytes!!").decode()
TEST_URL = "https://93.184.216.34/"
SAMPLE_MARKDOWN = """# Acme Notes

Acme Notes keeps launch notes and tasks in one calm place.

## Features
- Capture launch notes in one place
- Track tasks for launch day

Built for indie founders. Start free at https://acme.example/.
"""
BRAND_RESPONSE = {
    "name": "Acme Notes",
    "slogan": "Notes for makers",
    "logo": {
        "light": {"url": "https://93.184.216.34/logo.png", "width": 120, "height": 32},
        "dark": {"url": "https://93.184.216.34/logo-dark.png", "width": 120, "height": 32},
    },
    "icon": {
        "light": {"url": "https://93.184.216.34/icon.png", "width": 32, "height": 32},
        "dark": None,
    },
    "favicon": {"url": "https://93.184.216.34/favicon.ico", "width": 16, "height": 16},
    "colors": {
        "primary": "#0ea5e9",
        "background": "#ffffff",
        "text": "#0f172a",
        "palette": [{"hex": "#0ea5e9", "name": "Sky", "source": "site"}],
    },
}


class FakeContextDev:
    def __init__(self) -> None:
        self.markdown_calls = 0
        self.screenshot_calls = 0
        self.brand_calls = 0
        self.fail_markdown = False
        self.fail_screenshot = False
        self.fail_brand = False
        self.markdown = SAMPLE_MARKDOWN
        self.title = "Acme Notes | Notes for makers"
        self.description = "Acme Notes keeps launch notes and tasks in one place."
        self.screenshot_bytes = PNG_BYTES

    async def scrape(self, url: str, include_screenshot: bool = False) -> ScrapeResult:
        if include_screenshot:
            self.screenshot_calls += 1
            if self.fail_screenshot:
                raise ContextDevError("The screenshot could not be captured.")
            return ScrapeResult(
                url=url,
                screenshot_bytes=self.screenshot_bytes,
                screenshot_content_type="image/png",
            )
        self.markdown_calls += 1
        if self.fail_markdown:
            raise ContextDevError("Could not read that page. Check that the URL is public.")
        return ScrapeResult(
            url=url,
            markdown=self.markdown,
            title=self.title,
            description=self.description,
        )

    async def brand(self, domain: str) -> dict:
        self.brand_calls += 1
        if self.fail_brand:
            raise ContextDevError("The brand lookup failed.")
        return json.loads(json.dumps(BRAND_RESPONSE))


def make_settings(tmp_path: Path, **overrides) -> Settings:
    directories = tmp_path / "directories.json"
    if not directories.exists():
        directories.write_text(
            json.dumps(
                {
                    "directories": [
                        {
                            "name": "",
                            "url": "",
                            "submit_url": "",
                            "category": "",
                            "notes": "",
                            "steps": [],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
    values = dict(
        environment="test",
        app_base_url="http://testserver",
        contact_email="support@example.com",
        admin_password="admin-secret",
        trust_proxy_headers=False,
        price_display="$8",
        price_amount_minor=800,
        price_currency="USD",
        context_dev_api_key="ctx_test",
        context_dev_base_url="https://api.context.dev/v1",
        dodo_payments_api_key="dodo_test_key",
        dodo_payments_webhook_key=WEBHOOK_SECRET,
        dodo_payments_product_id="pdt_test_123",
        dodo_payments_environment="test_mode",
        dodo_payments_base_url="https://test.dodopayments.com",
        mongodb_uri="",
        mongodb_db="launchpack_test",
        store_backend="memory",
        preview_rate_limit=3,
        preview_rate_window_seconds=3600,
        llm_provider="rules",
        llm_api_key="",
        llm_base_url="",
        llm_model="",
        directories_path=str(directories),
        max_source_chars=16000,
    )
    values.update(overrides)
    return Settings(**values)


def make_dodo(api_key: str = "dodo_test_key", handler=None):
    captured: list[httpx.Request] = []

    async def default_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if handler is not None:
            return await handler(request)
        return httpx.Response(
            200,
            json={
                "checkout_url": "https://test.checkout.dodopayments.com/session/cks_test123",
                "session_id": "cks_test123",
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(default_handler))
    client = DodoClient(api_key=api_key, environment="test_mode", http_client=http_client)
    return client, captured


@contextmanager
def launch_client(
    tmp_path: Path,
    fake_context: FakeContextDev | None = None,
    dodo_client=None,
    **overrides,
):
    settings = make_settings(tmp_path, **overrides)
    store = MemoryStore()
    fake = fake_context if fake_context is not None else FakeContextDev()
    if dodo_client is None:
        dodo_client, calls = make_dodo(api_key=settings.dodo_payments_api_key)
    else:
        calls = []
    app = create_app(
        settings=settings,
        store=store,
        context_client=fake,
        llm_provider=RulesProvider(),
        dodo_client=dodo_client,
    )
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            settings=settings,
            store=store,
            context=fake,
            dodo_calls=calls,
        )


def request_json(request: httpx.Request) -> dict:
    return json.loads(request.content.decode("utf-8"))


def create_preview(bundle, url: str = TEST_URL) -> str:
    response = bundle.client.post("/preview", data={"url": url}, follow_redirects=False)
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    return location.rsplit("/", 1)[-1]


def payment_payload(
    order_id: str | None,
    payment_id: str = "pay_test_123",
    amount: int = 800,
    currency: str = "USD",
    status: str = "succeeded",
    event_type: str = "payment.succeeded",
    preview_id: str | None = None,
    include_metadata: bool = True,
) -> dict:
    data = {
        "payload_type": "Payment",
        "payment_id": payment_id,
        "status": status,
        "total_amount": amount,
        "currency": currency,
        "created_at": "2026-12-23T10:00:00Z",
        "customer": {"customer_id": "cus_test_1", "email": "buyer@example.com", "name": "Buyer"},
    }
    if include_metadata:
        data["metadata"] = {}
        if order_id:
            data["metadata"]["order_id"] = order_id
        if preview_id:
            data["metadata"]["preview_id"] = preview_id
    return {
        "business_id": "bus_test",
        "type": event_type,
        "timestamp": "2026-12-23T10:00:00Z",
        "data": data,
    }


def sign_webhook(
    payload: dict,
    secret: str = WEBHOOK_SECRET,
    webhook_id: str | None = None,
    timestamp: float | None = None,
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    message_id = webhook_id or "msg_" + uuid.uuid4().hex
    ts = str(int(timestamp if timestamp is not None else time.time()))
    key = base64.b64decode(secret[len("whsec_"):])
    signature = base64.b64encode(
        hmac.new(key, f"{message_id}.{ts}.".encode("utf-8") + body, hashlib.sha256).digest()
    ).decode("ascii")
    headers = {
        "webhook-id": message_id,
        "webhook-timestamp": ts,
        "webhook-signature": f"v1,{signature}",
        "content-type": "application/json",
    }
    return body, headers


def send_webhook(client: TestClient, payload: dict, secret: str = WEBHOOK_SECRET, **kwargs):
    body, headers = sign_webhook(payload, secret, **kwargs)
    return client.post("/webhooks/dodo", content=body, headers=headers, follow_redirects=False)


def buy_pack(bundle) -> dict:
    preview_id = create_preview(bundle)
    checkout = bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
    assert checkout.status_code == 303, checkout.text
    order = bundle.store.get_order_by_preview(preview_id)
    response = send_webhook(
        bundle.client,
        payment_payload(order["id"], preview_id=preview_id),
    )
    assert response.status_code == 200, response.text
    return {"preview_id": preview_id, "order_id": order["id"], "token": order["pack_token"]}
