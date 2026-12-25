"""Create the LaunchPack $8 one-time product and live webhook in Dodo Payments.

Docs used:
- POST /products: https://docs.dodopayments.com/api-reference/products/post-products
- POST /webhooks: https://docs.dodopayments.com/api-reference/webhooks/create-webhook
- GET /webhooks/{id}/secret: https://docs.dodopayments.com/api-reference/webhooks/get-webhook-signing-key
- GET /me: https://docs.dodopayments.com/api-reference/me/get-me

The live API key needs Write access to Checkout sessions, Products and Webhooks.
Put the key in `.env` as DODO_PAYMENTS_API_KEY (or set the env var), then run:

    .venv/Scripts/python.exe scripts/setup_dodo_live.py \
        --webhook-url https://launchpack.creepers.lol/webhooks/dodo

The script uses only the Dodo live host (https://live.dodopayments.com) and
refuses test keys. It writes the live product ID, webhook secret and live
environment values to .env and never prints the API key or webhook secret.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

import httpx

BASE_DIR = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = BASE_DIR / ".env.example"
DEFAULT_ENV_FILE = BASE_DIR / ".env"
LIVE_BASE_URL = "https://live.dodopayments.com"
PRODUCT_NAME = "LaunchPack — Full Launch Pack"
PRODUCT_PRICE_MINOR = 800
PRODUCT_CURRENCY = "USD"
WEBHOOK_EVENTS = ["payment.succeeded", "payment.failed"]


class SetupError(RuntimeError):
    """Raised when Dodo Payments rejects a setup step."""


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _response_json(response: httpx.Response, action: str) -> dict[str, Any]:
    if response.status_code >= 400:
        code = ""
        message = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                code = str(body.get("code") or "")
                message = str(body.get("message") or "")
        except Exception:
            message = (response.text or "").strip()[:200]
        detail = f"HTTP {response.status_code}"
        if code:
            detail += f", {code}"
        if message:
            detail += f": {message}"
        raise SetupError(f"{action} failed ({detail}).")
    try:
        data = response.json()
    except ValueError as exc:
        raise SetupError(f"{action} returned invalid JSON.") from exc
    if not isinstance(data, dict):
        raise SetupError(f"{action} returned an unexpected response.")
    return data


def verify_live_key(client: httpx.Client, api_key: str) -> dict[str, Any]:
    if not api_key or api_key.startswith("dodo_test_"):
        raise SetupError("Use a Dodo live-mode API key (dodo_live_...), not a test key.")
    response = client.get(f"{LIVE_BASE_URL}/me", headers=_auth_headers(api_key))
    data = _response_json(response, "Dodo live key check")
    mode = str(data.get("mode") or data.get("environment") or "").lower()
    if mode in ("test", "test_mode"):
        raise SetupError("The key is in test mode, not live mode.")
    if not mode and not api_key.startswith("dodo_live_"):
        raise SetupError("Dodo did not confirm that this key is a live-mode key.")
    return data


def create_live_product(client: httpx.Client, api_key: str) -> str:
    payload = {
        "name": PRODUCT_NAME,
        "price": {
            "currency": PRODUCT_CURRENCY,
            "price": PRODUCT_PRICE_MINOR,
            "type": "one_time_price",
        },
        "tax_category": "digital_products",
    }
    response = client.post(
        f"{LIVE_BASE_URL}/products", headers=_auth_headers(api_key), json=payload
    )
    data = _response_json(response, "Live product creation")
    product_id = data.get("product_id")
    if not isinstance(product_id, str) or not product_id:
        raise SetupError("Dodo did not return a product_id.")
    return product_id


def create_live_webhook(client: httpx.Client, api_key: str, webhook_url: str) -> tuple[str, str]:
    if not webhook_url.startswith("https://"):
        raise SetupError("Dodo webhook URLs must use https://.")
    payload = {
        "url": webhook_url,
        "description": "LaunchPack live webhook",
        "filter_types": WEBHOOK_EVENTS,
    }
    response = client.post(
        f"{LIVE_BASE_URL}/webhooks", headers=_auth_headers(api_key), json=payload
    )
    data = _response_json(response, "Live webhook creation")
    webhook_id = data.get("id")
    if not isinstance(webhook_id, str) or not webhook_id:
        raise SetupError("Dodo did not return a webhook id.")
    return webhook_id, get_webhook_secret(client, api_key, webhook_id)


def get_webhook_secret(client: httpx.Client, api_key: str, webhook_id: str) -> str:
    response = client.get(
        f"{LIVE_BASE_URL}/webhooks/{webhook_id}/secret", headers=_auth_headers(api_key)
    )
    data = _response_json(response, "Webhook secret lookup")
    secret = data.get("secret")
    if not isinstance(secret, str) or not secret:
        raise SetupError("Dodo did not return a webhook secret.")
    return secret


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2).strip()
    return values


def update_env_file(path: Path, updates: dict[str, str], template: Path | None = ENV_EXAMPLE) -> None:
    if not path.exists() and template and template.exists():
        path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    pending = dict(updates)
    lines: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if match and match.group(1) in pending:
            key = match.group(1)
            lines.append(f"{key}={pending.pop(key)}")
        else:
            lines.append(line)
    for key, value in pending.items():
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def mask(value: str) -> str:
    if len(value) <= 8:
        return "****"
    return "****" + value[-4:]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional live API key. Prefer DODO_PAYMENTS_API_KEY in .env or the env var.",
    )
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("DODO_WEBHOOK_URL", ""),
        help="Public https URL that points to /webhooks/dodo.",
    )
    parser.add_argument("--product-id", default="", help="Reuse an existing live product ID.")
    parser.add_argument("--webhook-id", default="", help="Reuse an existing live webhook ID.")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to the .env file to update.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    env_file = Path(args.env_file)
    current = read_env_file(env_file)
    api_key = (
        args.api_key or os.getenv("DODO_PAYMENTS_API_KEY") or current.get("DODO_PAYMENTS_API_KEY") or ""
    ).strip()
    webhook_url = (args.webhook_url or "").strip()

    updates: dict[str, str] = {
        "DODO_PAYMENTS_ENVIRONMENT": "live_mode",
        "DODO_PAYMENTS_BASE_URL": "",
    }

    if not api_key:
        raise SystemExit("ERROR: Set DODO_PAYMENTS_API_KEY in .env to a live key, then run again.")
    if not args.webhook_id and not webhook_url:
        raise SystemExit("ERROR: Pass --webhook-url https://<your-domain>/webhooks/dodo or --webhook-id.")

    try:
        with httpx.Client(timeout=30.0) as client:
            key_info = verify_live_key(client, api_key)
            mode = key_info.get("mode") or key_info.get("environment") or "live"
            print(f"Dodo live key check passed. Mode: {mode}. Key: {mask(api_key)}")
            updates["DODO_PAYMENTS_API_KEY"] = api_key

            if args.product_id:
                product_id = args.product_id
                print(f"Using existing live product ID: {product_id}")
            else:
                product_id = create_live_product(client, api_key)
                print(f"Created live product: {product_id} ($8.00 USD, one-time)")
            updates["DODO_PAYMENTS_PRODUCT_ID"] = product_id

            if args.webhook_id:
                webhook_id = args.webhook_id
                secret = get_webhook_secret(client, api_key, webhook_id)
                print(f"Using existing live webhook: {webhook_id}")
                updates["DODO_PAYMENTS_WEBHOOK_KEY"] = secret
            else:
                webhook_id, secret = create_live_webhook(client, api_key, webhook_url)
                print(f"Created live webhook: {webhook_id} -> {webhook_url}")
                updates["DODO_PAYMENTS_WEBHOOK_KEY"] = secret
    except SetupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"ERROR: Could not reach Dodo Payments: {exc}", file=sys.stderr)
        return 1

    update_env_file(env_file, updates)
    print(f"Wrote live settings to {env_file}")
    print("Stored DODO_PAYMENTS_API_KEY, DODO_PAYMENTS_PRODUCT_ID and DODO_PAYMENTS_WEBHOOK_KEY.")
    print("Next: update the same values on Render and deploy, then test a live checkout.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
