from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from app.config import Settings
from app.context_client import ContextDevClient, ContextDevError
from app.dodo import DodoClient, DodoError, format_amount, parse_payment_event
from app.llm import (
    LLMError,
    OpenAICompatibleProvider,
    RulesProvider,
    build_llm_provider,
    extract_json_object,
    finalize_pack,
)
from app.pack import extract_facts
from conftest import BRAND_RESPONSE, PNG_BYTES, SAMPLE_MARKDOWN, TEST_URL


def test_rules_provider_respects_limits_and_grounding():
    facts = extract_facts(TEST_URL, SAMPLE_MARKDOWN, "Acme Notes | Notes for makers", "Acme Notes keeps launch notes and tasks in one place.", "93.184.216.34")
    raw = {
        "taglines": ["x" * 60, "Valid short tagline", "Valid short tagline", "Built for indie founders"],
        "descriptions": {
            "short_50": "A" * 51,
            "medium_150": "ok",
            "long_500": "ok",
        },
        "categories": ["AI", "Productivity"],
        "tags": ["#AI", "notes", "bad<script>", "notes"],
        "first_comment": "We have 99,999 users and raised $5M.",
    }
    content = finalize_pack(raw, facts, SAMPLE_MARKDOWN)
    assert len(content["taglines"]) == 5
    assert all(len(t) < 60 for t in content["taglines"])
    assert len(set(t.casefold() for t in content["taglines"])) == 5
    assert "Valid short tagline" in content["taglines"]
    assert "x" * 60 not in content["taglines"]
    assert 0 < len(content["descriptions"]["short_50"]) <= 50
    assert 0 < len(content["descriptions"]["medium_150"]) <= 150
    assert 0 < len(content["descriptions"]["long_500"]) <= 500
    assert content["categories"]
    assert "ai" in content["tags"]
    assert "bad<script>" not in content["tags"]
    assert "99,999" not in content["first_comment"]
    assert "$5M" not in content["first_comment"]
    assert "Acme Notes" in content["first_comment"]

    fallback = finalize_pack(None, facts, SAMPLE_MARKDOWN)
    assert len(fallback["taglines"]) == 5
    assert all(len(t) < 60 for t in fallback["taglines"])
    assert "Productivity" in fallback["categories"] or fallback["categories"]
    assert fallback["tags"]
    assert "99,999" not in json.dumps(fallback)


def test_finalize_pack_keeps_grounded_numbers():
    facts = extract_facts(TEST_URL, "Acme Notes serves 10,000 indie founders.", "Acme Notes", "", "93.184.216.34")
    raw = {
        "taglines": ["Used by 10,000 indie founders", "Used by 50,000 indie founders", "Meet Acme Notes"],
        "descriptions": {
            "short_50": "Notes for 10,000 founders.",
            "medium_150": "Acme Notes serves 10,000 indie founders.",
            "long_500": "Acme Notes serves 10,000 indie founders and keeps launch notes in one place.",
        },
        "categories": ["Productivity"],
        "tags": ["notes", "founders"],
        "first_comment": "Hi, we serve 10,000 indie founders.",
    }
    content = finalize_pack(raw, facts, "Acme Notes serves 10,000 indie founders.")
    assert len(content["taglines"]) == 5
    assert all(len(t) < 60 for t in content["taglines"])
    assert "Used by 50,000 indie founders" not in content["taglines"]
    assert "10,000" in content["descriptions"]["short_50"]
    assert "50,000" not in content["descriptions"]["long_500"]
    assert "10,000" in content["first_comment"]


def test_unbacked_marketing_claims_are_rejected():
    facts = extract_facts(TEST_URL, "Acme Notes keeps launch notes in one place.", "Acme Notes", "", "93.184.216.34")
    raw = {
        "taglines": ["Trusted by teams at Google", "Loved by thousands of users", "Meet Acme Notes"],
        "descriptions": {
            "short_50": "Keep notes in one place.",
            "medium_150": "Acme Notes keeps launch notes in one place.",
            "long_500": "Acme Notes is trusted by teams at Google and loved by thousands of users.",
        },
        "categories": ["Productivity"],
        "tags": ["notes"],
        "first_comment": "We are trusted by teams at Google.",
    }
    content = finalize_pack(raw, facts, "Acme Notes keeps launch notes in one place.")
    joined = json.dumps(content).lower()
    assert "google" not in joined
    assert "trusted by" not in joined
    assert "loved by" not in joined
    assert "thousands of" not in joined
    assert len(content["taglines"]) == 5


def test_rules_provider_is_swappable_default_without_keys():
    provider = build_llm_provider(Settings(llm_provider="groq"))
    assert isinstance(provider, RulesProvider)
    provider = build_llm_provider(
        Settings(
            llm_provider="groq",
            llm_api_key="gsk_test",
            llm_base_url="https://api.groq.com/openai/v1",
            llm_model="test-model",
        )
    )
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.name == "groq"


def test_openai_compatible_provider_parses_json_and_sends_request():
    captured = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = json.loads(request.content.decode())
        if "tagline" in body["messages"][0]["content"].lower() and body["max_tokens"] == 120:
            content = '```json\n{"tagline": "Notes that ship with your launch"}\n```'
        else:
            content = json.dumps(
                {
                    "taglines": ["Notes that ship with your launch"],
                    "descriptions": {"short_50": "Launch notes.", "medium_150": "Launch notes.", "long_500": "Launch notes."},
                    "categories": ["Productivity"],
                    "tags": ["notes"],
                    "first_comment": "Hi, I'm the maker.",
                }
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    provider = OpenAICompatibleProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        provider_name="groq",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    facts = extract_facts(TEST_URL, SAMPLE_MARKDOWN, "Acme Notes", "", "93.184.216.34")

    tagline = asyncio.run(provider.preview_tagline(facts, SAMPLE_MARKDOWN))
    assert tagline == "Notes that ship with your launch"
    pack = asyncio.run(provider.generate_pack(facts, SAMPLE_MARKDOWN))
    assert pack["taglines"] == ["Notes that ship with your launch"]

    assert len(captured) == 2
    request = captured[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers.get("authorization") == "Bearer gsk_test"
    body = json.loads(request.content.decode())
    assert body["model"] == "openai/gpt-oss-120b"
    assert "SOURCE TEXT" in body["messages"][1]["content"]
    assert "Never invent" in body["messages"][0]["content"]


def test_extract_json_object_errors():
    with pytest.raises(LLMError):
        extract_json_object("no json here")
    with pytest.raises(LLMError):
        extract_json_object("[1, 2, 3]")
    assert extract_json_object('{"a": 1}') == {"a": 1}
    assert extract_json_object('Here: {"a": {"b": 2}} done') == {"a": {"b": 2}}


def test_context_client_requests_and_screenshot_decode():
    captured = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = json.loads(request.content.decode())
        if request.url.path.endswith("/web/scrape"):
            if "screenshot" in body.get("formats", {}):
                data_url = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()
                return httpx.Response(
                    200,
                    json={
                        "url": "https://example.com/",
                        "screenshot": {"requested": True, "success": True, "data": data_url},
                        "metadata": {"title": "Example"},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "url": "https://example.com/",
                    "markdown": {"requested": True, "success": True, "data": "# Example\n\nHello."},
                    "metadata": {"title": "Example Domain", "description": "An example page."},
                    "request_id": "req_1",
                },
            )
        if request.url.path.endswith("/brand"):
            return httpx.Response(200, json={"partial": False, "brand": BRAND_RESPONSE})
        return httpx.Response(404, json={})

    client = ContextDevClient(
        api_key="ctx_key",
        base_url="https://api.context.dev/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    async def run():
        preview = await client.scrape("https://example.com")
        shot = await client.scrape("https://example.com", include_screenshot=True)
        brand = await client.brand("example.com")
        return preview, shot, brand

    preview, shot, brand = asyncio.run(run())
    assert preview.markdown == "# Example\n\nHello."
    assert preview.title == "Example Domain"
    assert preview.description == "An example page."
    assert shot.screenshot_bytes == PNG_BYTES
    assert shot.screenshot_content_type == "image/png"
    assert brand["name"] == "Acme Notes"

    assert len(captured) == 3
    scrape_request, screenshot_request, brand_request = captured
    assert str(scrape_request.url) == "https://api.context.dev/v1/web/scrape"
    assert scrape_request.headers.get("authorization") == "Bearer ctx_key"
    scrape_body = json.loads(scrape_request.content.decode())
    assert scrape_body["url"] == "https://example.com"
    assert scrape_body["formats"] == {"markdown": True}
    assert scrape_body["sharedParams"] == {"mainContentOnly": True}

    screenshot_body = json.loads(screenshot_request.content.decode())
    assert screenshot_body["formats"] == {"screenshot": True}
    assert screenshot_body["screenshotParams"] == {"area": "viewport", "format": "png"}

    assert str(brand_request.url) == "https://api.context.dev/v1/brand"
    assert json.loads(brand_request.content.decode()) == {"type": "by_domain", "domain": "example.com"}


def test_context_client_keyless_scrape_and_errors():
    captured = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = json.loads(request.content.decode())
        if request.url.path.endswith("/brand"):
            return httpx.Response(401, json={"code": "UNAUTHORIZED"})
        if "formats" in body and body["formats"].get("markdown"):
            return httpx.Response(
                200,
                json={
                    "markdown": {"requested": True, "success": True, "data": "Hello"},
                    "metadata": {},
                },
            )
        if "formats" in body and body["formats"].get("screenshot"):
            return httpx.Response(
                200,
                json={"screenshot": {"requested": True, "success": False, "error_code": "NAVIGATION_FAILED"}},
            )
        return httpx.Response(500, text="boom")

    client = ContextDevClient(
        api_key="",
        base_url="https://api.context.dev/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    async def run():
        result = await client.scrape("https://example.com")
        try:
            await client.brand("example.com")
            brand_error = None
        except ContextDevError as exc:
            brand_error = str(exc)
        try:
            await client.scrape("https://example.com", include_screenshot=True)
            shot_error = None
        except ContextDevError as exc:
            shot_error = str(exc)
        return result, brand_error, shot_error

    result, brand_error, shot_error = asyncio.run(run())
    assert result.markdown == "Hello"
    assert "authorization" not in captured[0].headers
    assert brand_error and "CONTEXT_DEV_API_KEY" in brand_error
    assert shot_error and "NAVIGATION_FAILED" in shot_error


def test_context_client_reports_failed_markdown_output():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"markdown": {"requested": True, "success": False, "error_code": "BLOCKED"}},
        )

    client = ContextDevClient(
        api_key="k",
        base_url="https://api.context.dev/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ContextDevError) as error:
        asyncio.run(client.scrape("https://example.com"))
    assert "BLOCKED" in str(error.value)


def test_dodo_client_test_and_live_endpoints_and_payload():
    captured = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"checkout_url": "https://test.checkout.dodopayments.com/session/cks_1", "session_id": "cks_1"},
        )

    async def run():
        client = DodoClient(
            api_key="dodo_test_key",
            environment="test_mode",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        result = await client.create_checkout(
            product_id="pdt_123",
            order_id="ord_abc",
            preview_id="prev_xyz",
            return_url="https://app.example/checkout/success?order_id=ord_abc",
        )
        live = DodoClient(api_key="dodo_live_key", environment="live_mode")
        return result, live

    result, live = asyncio.run(run())
    assert result == {
        "checkout_url": "https://test.checkout.dodopayments.com/session/cks_1",
        "session_id": "cks_1",
    }
    assert live.base_url == "https://live.dodopayments.com"
    request = captured[0]
    assert str(request.url) == "https://test.dodopayments.com/checkouts"
    assert request.headers.get("authorization") == "Bearer dodo_test_key"
    body = json.loads(request.content.decode())
    assert body == {
        "product_cart": [{"product_id": "pdt_123", "quantity": 1}],
        "metadata": {"order_id": "ord_abc", "preview_id": "prev_xyz"},
        "return_url": "https://app.example/checkout/success?order_id=ord_abc",
    }


def test_dodo_client_errors():
    async def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"code": "INVALID_PRODUCT", "message": "Bad product"})

    async def run():
        client = DodoClient(
            api_key="dodo_test_key",
            environment="test_mode",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)),
        )
        with pytest.raises(DodoError) as error:
            await client.create_checkout("pdt_bad", "ord_1", "prev_1", "https://app.example/return")
        no_key = DodoClient(api_key="", environment="test_mode")
        with pytest.raises(DodoError):
            await no_key.create_checkout("pdt_1", "ord_1", "prev_1", "https://app.example/return")
        return str(error.value)

    message = asyncio.run(run())
    assert "INVALID_PRODUCT" in message


def test_dodo_payment_event_parsing_and_amount_format():
    fields = parse_payment_event(
        {
            "payment_id": "pay_123",
            "status": "succeeded",
            "total_amount": 800,
            "currency": "usd",
            "created_at": "2026-12-23T10:00:00Z",
            "metadata": {"order_id": "ord_abc"},
        }
    )
    assert fields == {
        "order_id": "ord_abc",
        "payment_id": "pay_123",
        "amount_minor": 800,
        "currency": "USD",
        "date": "2026-12-23T10:00:00Z",
        "status": "succeeded",
    }
    assert format_amount(800) == "8.00"
    assert format_amount(999) == "9.99"
    assert parse_payment_event({})["order_id"] == ""
    assert parse_payment_event({})["amount_minor"] == 0
