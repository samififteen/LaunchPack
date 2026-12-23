from __future__ import annotations

import base64
import json

import pytest

from app.security import (
    URLValidationError,
    WebhookError,
    verify_admin,
    verify_webhook,
    validate_public_url,
)
from conftest import WEBHOOK_SECRET, sign_webhook


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not a url",
        "ftp://93.184.216.34/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost/",
        "http://localhost:8000/",
        "http://127.0.0.1/",
        "http://127.0.0.1:8000/",
        "http://10.0.0.5/",
        "http://172.16.0.1/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://0.0.0.0/",
        "http://printer.local/",
        "http://service.internal/",
        "http://metadata.google.internal/",
        "https://user:pass@93.184.216.34/",
        "https://93.184.216.34:8443/",
        "https://example.invalid/",
        "https://" + "a" * 300 + ".com/",
        "https://93.184.216.34/" + "a" * 2100,
        "https://93.184.216.34/\nhttp://127.0.0.1/",
    ],
)
def test_blocks_unsafe_or_invalid_urls(url):
    with pytest.raises(URLValidationError):
        validate_public_url(url)


def test_accepts_and_normalizes_public_https_url():
    assert validate_public_url("https://93.184.216.34") == "https://93.184.216.34/"
    assert validate_public_url("  HTTPS://93.184.216.34/path?x=1#frag  ") == "https://93.184.216.34/path?x=1"
    assert validate_public_url("http://93.184.216.34:80/") == "http://93.184.216.34/"
    assert validate_public_url("https://93.184.216.34:443/a") == "https://93.184.216.34/a"


def test_webhook_signature_verification():
    payload = {"type": "payment.succeeded", "data": {"payment_id": "pay_1"}}
    body, headers = sign_webhook(payload)
    event = verify_webhook(body, headers, WEBHOOK_SECRET)
    assert event["type"] == "payment.succeeded"


def test_webhook_accepts_any_matching_v1_signature():
    payload = {"type": "payment.succeeded"}
    body, headers = sign_webhook(payload)
    headers["webhook-signature"] = "v1,bm90LXZhbGlk " + headers["webhook-signature"]
    assert verify_webhook(body, headers, WEBHOOK_SECRET)["type"] == "payment.succeeded"


def test_webhook_rejects_bad_signature_tampering_and_replay():
    payload = {"type": "payment.succeeded", "data": {"payment_id": "pay_1"}}
    body, headers = sign_webhook(payload)

    with pytest.raises(WebhookError):
        verify_webhook(body + b" ", headers, WEBHOOK_SECRET)
    with pytest.raises(WebhookError):
        verify_webhook(body, headers, "whsec_" + base64.b64encode(b"another-secret-key-32-bytes!!!").decode())
    with pytest.raises(WebhookError):
        verify_webhook(body, headers, "")

    _, old_headers = sign_webhook(payload, timestamp=1_000_000)
    with pytest.raises(WebhookError):
        verify_webhook(body, old_headers, WEBHOOK_SECRET)

    for header in ("webhook-id", "webhook-timestamp", "webhook-signature"):
        broken = dict(headers)
        broken[header] = ""
        with pytest.raises(WebhookError):
            verify_webhook(body, broken, WEBHOOK_SECRET)


def test_webhook_rejects_non_json_body():
    body = b"not json"
    import hashlib
    import hmac
    import time

    ts = str(int(time.time()))
    message_id = "msg_non_json"
    key = base64.b64decode(WEBHOOK_SECRET[len("whsec_"):])
    sig = base64.b64encode(
        hmac.new(key, f"{message_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    ).decode()
    headers = {
        "webhook-id": message_id,
        "webhook-timestamp": ts,
        "webhook-signature": f"v1,{sig}",
    }
    with pytest.raises(WebhookError):
        verify_webhook(body, headers, WEBHOOK_SECRET)


def test_admin_basic_auth():
    good = "Basic " + base64.b64encode(b"admin:admin-secret").decode()
    bad = "Basic " + base64.b64encode(b"admin:wrong").decode()
    assert verify_admin(good, "admin-secret") is True
    assert verify_admin(bad, "admin-secret") is False
    assert verify_admin(good, "") is False
    assert verify_admin(None, "admin-secret") is False
    assert verify_admin("Bearer admin-secret", "admin-secret") is False


def test_signed_payload_is_valid_json_object():
    payload = {"type": "payment.succeeded", "data": {"payment_id": "pay_1"}}
    body, _ = sign_webhook(payload)
    assert json.loads(body)["data"]["payment_id"] == "pay_1"
