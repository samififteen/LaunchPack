from __future__ import annotations

import json
import time

from app.context_client import ContextDevError
from conftest import (
    PNG_BYTES,
    TEST_URL,
    WEBHOOK_SECRET,
    buy_pack,
    create_preview,
    launch_client,
    payment_payload,
    request_json,
    send_webhook,
    sign_webhook,
)


def test_checkout_opens_dodo_test_mode_hosted_checkout(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        response = bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("https://test.checkout.dodopayments.com/session/")

        assert len(bundle.dodo_calls) == 1
        request = bundle.dodo_calls[0]
        assert request.method == "POST"
        assert str(request.url) == "https://test.dodopayments.com/checkouts"
        assert request.headers.get("authorization") == "Bearer dodo_test_key"
        body = request_json(request)
        assert body["product_cart"] == [{"product_id": "pdt_test_123", "quantity": 1}]

        order = bundle.store.get_order_by_preview(preview_id)
        assert order["status"] == "pending"
        assert order["amount"] is None
        assert order["currency"] is None
        assert len(order["pack_token"]) >= 32
        assert body["metadata"] == {"order_id": order["id"], "preview_id": preview_id}
        assert body["return_url"] == f"http://testserver/checkout/success?order_id={order['id']}"

        # Brand API and screenshot are not called before payment.
        assert bundle.context.brand_calls == 0
        assert bundle.context.screenshot_calls == 0

        # The private link exists but shows the awaiting-payment state.
        pack_page = bundle.client.get(f"/pack/{order['pack_token']}")
        assert pack_page.status_code == 200
        assert "Waiting for payment confirmation" in pack_page.text
        assert "#0ea5e9" not in pack_page.text


def test_repeated_checkout_click_reuses_pending_order(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)

        assert len(bundle.dodo_calls) == 2
        first = request_json(bundle.dodo_calls[0])["metadata"]["order_id"]
        second = request_json(bundle.dodo_calls[1])["metadata"]["order_id"]
        assert first == second
        assert len(bundle.store.list_orders()) == 1


def test_checkout_returns_503_when_payments_not_configured(tmp_path):
    with launch_client(tmp_path, dodo_payments_api_key="") as bundle:
        preview_id = create_preview(bundle)
        response = bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        assert response.status_code == 503
        assert "Payments are not configured" in response.text
        assert bundle.store.get_order_by_preview(preview_id) is None


def test_checkout_success_page_polls_until_paid(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        order = bundle.store.get_order_by_preview(preview_id)

        page = bundle.client.get(f"/checkout/success?order_id={order['id']}")
        assert page.status_code == 200
        assert "Confirming your payment" in page.text
        assert order["id"] in page.text

        status = bundle.client.get(f"/api/checkout/{order['id']}")
        assert status.status_code == 200
        assert status.json()["status"] == "pending"
        assert status.json()["pack_url"] is None

        paid = send_webhook(bundle.client, payment_payload(order["id"], preview_id=preview_id))
        assert paid.status_code == 200

        redirect = bundle.client.get(
            f"/checkout/success?order_id={order['id']}", follow_redirects=False
        )
        assert redirect.status_code == 303
        assert redirect.headers["location"] == f"/pack/{order['pack_token']}"

        status = bundle.client.get(f"/api/checkout/{order['id']}")
        assert status.json()["status"] == "paid"
        assert status.json()["pack_url"] == f"/pack/{order['pack_token']}"


def test_invalid_webhook_signature_is_rejected(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        order = bundle.store.get_order_by_preview(preview_id)

        bad_secret = "whsec_" + "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
        response = send_webhook(
            bundle.client,
            payment_payload(order["id"], preview_id=preview_id),
            secret=bad_secret,
        )
        assert response.status_code == 401
        assert bundle.store.get_order(order["id"])["status"] == "pending"
        assert bundle.context.brand_calls == 0
        assert bundle.context.screenshot_calls == 0


def test_signed_webhook_records_order_and_generates_pack_once(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        order = bundle.store.get_order_by_preview(preview_id)

        payload = payment_payload(order["id"], preview_id=preview_id)
        response = send_webhook(bundle.client, payload, webhook_id="msg_fixed_1")
        assert response.status_code == 200
        assert response.json() == {"received": True}

        paid = bundle.store.get_order(order["id"])
        assert paid["status"] == "paid"
        assert paid["amount"] == "8.00"
        assert paid["amount_minor"] == 800
        assert paid["currency"] == "USD"
        assert paid["payment_id"] == "pay_test_123"
        assert paid["date"] == "2026-12-23T10:00:00Z"
        assert paid["pack_status"] == "ready"

        # Paid-only Context.dev calls happened once each.
        assert bundle.context.brand_calls == 1
        assert bundle.context.screenshot_calls == 1

        pack = bundle.store.get_pack(order["pack_token"])
        assert pack is not None
        assert pack["product_name"] == "Acme Notes"
        content = pack["content"]
        assert len(content["taglines"]) == 5
        assert all(0 < len(t) < 60 for t in content["taglines"])
        assert len(content["descriptions"]["short_50"]) <= 50
        assert len(content["descriptions"]["medium_150"]) <= 150
        assert len(content["descriptions"]["long_500"]) <= 500
        assert content["descriptions"]["short_50"]
        assert content["categories"]
        assert content["tags"]
        assert content["first_comment"]
        assert pack["brand"]["colors"]["primary"] == "#0ea5e9"
        assert pack["brand"]["logo_light"]["url"] == "https://93.184.216.34/logo.png"
        assert pack["checklist"]["configured"] is False
        assert bundle.store.get_screenshot(order["id"]) == (PNG_BYTES, "image/png")

        # Same webhook ID: duplicate acknowledgement, no new work.
        duplicate = send_webhook(bundle.client, payload, webhook_id="msg_fixed_1")
        assert duplicate.status_code == 200
        assert duplicate.json() == {"received": True, "duplicate": True}

        # Different webhook ID, same payment: still no second order or generation.
        retry = send_webhook(bundle.client, payload, webhook_id="msg_fixed_2")
        assert retry.status_code == 200
        assert bundle.context.brand_calls == 1
        assert bundle.context.screenshot_calls == 1
        assert len(bundle.store.list_orders()) == 1
        assert len([o for o in bundle.store.list_orders() if o["status"] == "paid"]) == 1

        # A second distinct payment for the same paid order is ignored too.
        second_payment = send_webhook(
            bundle.client,
            payment_payload(order["id"], payment_id="pay_test_999", preview_id=preview_id),
            webhook_id="msg_fixed_3",
        )
        assert second_payment.status_code == 200
        assert bundle.context.brand_calls == 1
        assert bundle.context.screenshot_calls == 1
        assert len(bundle.store.list_orders()) == 1


def test_webhook_without_matching_order_is_acknowledged(tmp_path):
    with launch_client(tmp_path) as bundle:
        response = send_webhook(
            bundle.client,
            payment_payload(None, payment_id="pay_unknown", include_metadata=False),
        )
        assert response.status_code == 200
        assert response.json()["received"] is True
        assert bundle.store.list_orders() == []
        assert bundle.context.brand_calls == 0


def test_generation_failure_allows_free_retry_without_new_order(tmp_path):
    with launch_client(tmp_path) as bundle:
        bundle.context.fail_brand = True
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        order = bundle.store.get_order_by_preview(preview_id)

        response = send_webhook(bundle.client, payment_payload(order["id"], preview_id=preview_id))
        assert response.status_code == 200

        failed = bundle.store.get_order(order["id"])
        assert failed["status"] == "paid"
        assert failed["pack_status"] == "failed"
        assert failed["error"]
        assert bundle.store.get_pack(order["pack_token"]) is None
        assert bundle.context.brand_calls == 1
        assert bundle.context.screenshot_calls == 1

        page = bundle.client.get(f"/pack/{order['pack_token']}")
        assert page.status_code == 200
        assert "Try again" in page.text
        assert f'action="/pack/{order["pack_token"]}/retry"' in page.text
        assert "#0ea5e9" not in page.text

        # Buyer retries at no cost (no new checkout, no new order).
        bundle.context.fail_brand = False
        retry = bundle.client.post(f"/pack/{order['pack_token']}/retry", follow_redirects=False)
        assert retry.status_code == 303
        assert retry.headers["location"] == f"/pack/{order['pack_token']}"

        ready = bundle.store.get_order(order["id"])
        assert ready["status"] == "paid"
        assert ready["pack_status"] == "ready"
        assert ready["amount"] == "8.00"
        assert bundle.store.get_pack(order["pack_token"]) is not None
        assert bundle.context.brand_calls == 2
        assert bundle.context.screenshot_calls == 2
        assert len(bundle.store.list_orders()) == 1
        assert len(bundle.dodo_calls) == 1

        # Retry on a ready pack does not regenerate.
        again = bundle.client.post(f"/pack/{order['pack_token']}/retry", follow_redirects=False)
        assert again.status_code == 303
        assert bundle.context.brand_calls == 2
        assert bundle.context.screenshot_calls == 2


def test_failed_payment_webhook_marks_pending_order(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        bundle.client.post(f"/preview/{preview_id}/checkout", follow_redirects=False)
        order = bundle.store.get_order_by_preview(preview_id)

        failed = send_webhook(
            bundle.client,
            payment_payload(
                order["id"],
                payment_id="pay_failed_1",
                status="failed",
                event_type="payment.failed",
                preview_id=preview_id,
            ),
        )
        assert failed.status_code == 200
        stored = bundle.store.get_order(order["id"])
        assert stored["status"] == "failed"
        assert stored["pack_status"] == "pending"
        assert bundle.context.brand_calls == 0

        page = bundle.client.get(f"/pack/{order['pack_token']}")
        assert page.status_code == 200
        assert "Payment did not complete" in page.text


def test_webhook_replay_after_restart_is_still_idempotent(tmp_path):
    """A duplicate payment webhook must not generate twice, even with a fresh webhook id."""
    with launch_client(tmp_path) as bundle:
        info = buy_pack(bundle)
        assert bundle.context.brand_calls == 1

        # Simulate Dodo replaying the same payment event with a different message id.
        response = send_webhook(
            bundle.client,
            payment_payload(info["order_id"], payment_id="pay_test_123", preview_id=info["preview_id"]),
            webhook_id="msg_replay_" + str(int(time.time())),
        )
        assert response.status_code == 200
        assert bundle.context.brand_calls == 1
        assert len(bundle.store.list_orders()) == 1


def test_screenshot_failure_also_retries_free(tmp_path):
    with launch_client(tmp_path) as bundle:
        bundle.context.fail_screenshot = True
        info = buy_pack(bundle)
        order = bundle.store.get_order(info["order_id"])
        assert order["status"] == "paid"
        assert order["pack_status"] == "failed"
        assert bundle.context.brand_calls == 0  # brand is not called if screenshot fails first

        bundle.context.fail_screenshot = False
        bundle.client.post(f"/pack/{info['token']}/retry", follow_redirects=False)
        ready = bundle.store.get_order(info["order_id"])
        assert ready["pack_status"] == "ready"
        assert bundle.context.brand_calls == 1
        assert len(bundle.store.list_orders()) == 1
