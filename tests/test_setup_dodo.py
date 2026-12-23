from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from scripts.setup_dodo_test import (
    SetupError,
    create_test_product,
    create_test_webhook,
    get_webhook_secret,
    main,
    read_env_file,
    update_env_file,
    verify_test_key,
)


REAL_HTTPX_CLIENT = httpx.Client


def _mock_client(handler):
    return REAL_HTTPX_CLIENT(transport=httpx.MockTransport(handler))


def test_dodo_setup_creates_product_webhook_and_secret_via_test_host():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers.get("authorization") == "Bearer dodo_test_key_123"
        if request.method == "GET" and request.url.path == "/me":
            return httpx.Response(200, json={"mode": "test_mode", "business_id": "bus_1"})
        if request.method == "POST" and request.url.path == "/products":
            body = json.loads(request.content.decode())
            assert body == {
                "name": "LaunchPack — Full Launch Pack",
                "price": {"currency": "USD", "price": 800, "type": "one_time_price"},
                "tax_category": "digital_products",
            }
            return httpx.Response(200, json={"product_id": "pdt_test_abc"})
        if request.method == "POST" and request.url.path == "/webhooks":
            body = json.loads(request.content.decode())
            assert body == {
                "url": "https://launchpack-test.trycloudflare.com/webhooks/dodo",
                "description": "LaunchPack test webhook",
                "filter_types": ["payment.succeeded", "payment.failed"],
            }
            return httpx.Response(200, json={"id": "whk_test_1", "url": body["url"]})
        if request.method == "GET" and request.url.path == "/webhooks/whk_test_1/secret":
            return httpx.Response(200, json={"secret": "whsec_test_secret"})
        return httpx.Response(404, json={"code": "NOT_FOUND", "message": "missing"})

    with _mock_client(handler) as client:
        info = verify_test_key(client, "dodo_test_key_123")
        assert info["mode"] == "test_mode"
        product_id = create_test_product(client, "dodo_test_key_123")
        assert product_id == "pdt_test_abc"
        webhook_id, secret = create_test_webhook(
            client, "dodo_test_key_123", "https://launchpack-test.trycloudflare.com/webhooks/dodo"
        )
        assert webhook_id == "whk_test_1"
        assert secret == "whsec_test_secret"

    urls = [str(call.url) for call in calls]
    assert urls == [
        "https://test.dodopayments.com/me",
        "https://test.dodopayments.com/products",
        "https://test.dodopayments.com/webhooks",
        "https://test.dodopayments.com/webhooks/whk_test_1/secret",
    ]
    assert all(not url.startswith("https://live.") for url in urls)


def test_dodo_setup_refuses_live_keys_and_insecure_webhook_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "whk_1"})

    with _mock_client(handler) as client:
        with pytest.raises(SetupError):
            verify_test_key(client, "dodo_live_key_123")
        with pytest.raises(SetupError):
            create_test_webhook(client, "dodo_test_key_123", "http://localhost:8011/webhooks/dodo")


def test_dodo_setup_reports_api_error_code():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"code": "INVALID_PRICE", "message": "Bad price"})

    with _mock_client(handler) as client:
        with pytest.raises(SetupError) as error:
            create_test_product(client, "dodo_test_key_123")
        assert "INVALID_PRICE" in str(error.value)
        with pytest.raises(SetupError):
            get_webhook_secret(client, "dodo_test_key_123", "whk_missing")


def test_update_env_file_replaces_values_and_preserves_other_lines(tmp_path):
    env_file = tmp_path / ".env"
    template = tmp_path / ".env.example"
    template.write_text(
        "# comment\nDODO_PAYMENTS_API_KEY=\nDODO_PAYMENTS_PRODUCT_ID=\nDODO_PAYMENTS_ENVIRONMENT=test_mode\nOTHER=keep\n",
        encoding="utf-8",
    )
    update_env_file(
        env_file,
        {
            "DODO_PAYMENTS_API_KEY": "dodo_test_secret_value",
            "DODO_PAYMENTS_PRODUCT_ID": "pdt_test_abc",
            "DODO_PAYMENTS_WEBHOOK_KEY": "whsec_test_secret",
        },
        template=template,
    )
    values = read_env_file(env_file)
    assert values["DODO_PAYMENTS_API_KEY"] == "dodo_test_secret_value"
    assert values["DODO_PAYMENTS_PRODUCT_ID"] == "pdt_test_abc"
    assert values["DODO_PAYMENTS_WEBHOOK_KEY"] == "whsec_test_secret"
    assert values["OTHER"] == "keep"
    text = env_file.read_text(encoding="utf-8")
    assert text.startswith("# comment\n")
    assert text.count("DODO_PAYMENTS_API_KEY=") == 1


def test_setup_main_writes_env_without_printing_secrets(tmp_path, capsys, monkeypatch):
    env_file = tmp_path / ".env"
    template = tmp_path / ".env.example"
    template.write_text(
        "LLM_PROVIDER=groq\nGROQ_API_KEY=\nADMIN_PASSWORD=change-me-long-random-password\nCONTACT_EMAIL=support@yourdomain.com\n"
        "DODO_PAYMENTS_API_KEY=\nDODO_PAYMENTS_PRODUCT_ID=\nDODO_PAYMENTS_WEBHOOK_KEY=\n"
        "DODO_PAYMENTS_ENVIRONMENT=test_mode\nDODO_PAYMENTS_BASE_URL=\nAPP_BASE_URL=http://127.0.0.1:8000\n",
        encoding="utf-8",
    )
    groq_env = tmp_path / "groq.env"
    groq_env.write_text("GROQ_API_KEY=gsk_from_parent\nGROQ_MODEL=openai/gpt-oss-120b\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/me":
            return httpx.Response(200, json={"mode": "test_mode"})
        if request.url.path == "/products":
            return httpx.Response(200, json={"product_id": "pdt_test_abc"})
        if request.url.path == "/webhooks":
            return httpx.Response(200, json={"id": "whk_test_1"})
        if request.url.path == "/webhooks/whk_test_1/secret":
            return httpx.Response(200, json={"secret": "whsec_test_secret_value"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(
        "scripts.setup_dodo_test.httpx.Client",
        lambda *args, **kwargs: _mock_client(handler),
    )
    exit_code = main(
        [
            "--api-key",
            "dodo_test_key_123",
            "--webhook-url",
            "https://launchpack-test.trycloudflare.com/webhooks/dodo",
            "--app-base-url",
            "http://127.0.0.1:8011",
            "--env-file",
            str(env_file),
            "--groq-env",
            str(groq_env),
            "--context-dev-key",
            "ctxt_test_key",
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "dodo_test_key_123" not in out
    assert "whsec_test_secret_value" not in out
    assert "pdt_test_abc" in out

    values = read_env_file(env_file)
    assert values["DODO_PAYMENTS_API_KEY"] == "dodo_test_key_123"
    assert values["DODO_PAYMENTS_PRODUCT_ID"] == "pdt_test_abc"
    assert values["DODO_PAYMENTS_WEBHOOK_KEY"] == "whsec_test_secret_value"
    assert values["DODO_PAYMENTS_ENVIRONMENT"] == "test_mode"
    assert values["DODO_PAYMENTS_BASE_URL"] == ""
    assert values["APP_BASE_URL"] == "http://127.0.0.1:8011"
    assert values["ADMIN_PASSWORD"] != "change-me-long-random-password"
    assert len(values["ADMIN_PASSWORD"]) >= 16
    assert values["CONTACT_EMAIL"] == "support@launchpack.test"
    assert values["GROQ_API_KEY"] == "gsk_from_parent"
    assert values["GROQ_MODEL"] == "openai/gpt-oss-120b"
    assert values["LLM_PROVIDER"] == "groq"
    assert values["CONTEXT_DEV_API_KEY"] == "ctxt_test_key"
