"""Create the LaunchPack $8 one-time product and test webhook in Dodo Payments.

Docs used:
- POST /products: https://docs.dodopayments.com/api-reference/products/post-products
- POST /webhooks: https://docs.dodopayments.com/api-reference/webhooks/create-webhook
- GET /webhooks/{id}/secret: https://docs.dodopayments.com/api-reference/webhooks/get-webhook-signing-key
- GET /me: https://docs.dodopayments.com/api-reference/me/get-me

Usage (from the launchpack folder):
    .venv/Scripts/python.exe scripts/setup_dodo_test.py \
        --api-key dodo_test_... \
        --webhook-url https://<public-host>/webhooks/dodo

The script uses only the Dodo test host (https://test.dodopayments.com) and
refuses keys that do not start with dodo_test_. It writes the result to
.env and never prints the API key or webhook secret.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any

import httpx

BASE_DIR = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = BASE_DIR / ".env.example"
DEFAULT_ENV_FILE = BASE_DIR / ".env"
TEST_BASE_URL = "https://test.dodopayments.com"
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


def verify_test_key(client: httpx.Client, api_key: str) -> dict[str, Any]:
    if not api_key or not api_key.startswith("dodo_test_"):
        raise SetupError("Use a Dodo test-mode API key that starts with dodo_test_.")
    response = client.get(f"{TEST_BASE_URL}/me", headers=_auth_headers(api_key))
    return _response_json(response, "Dodo key check")


def create_test_product(client: httpx.Client, api_key: str) -> str:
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
        f"{TEST_BASE_URL}/products", headers=_auth_headers(api_key), json=payload
    )
    data = _response_json(response, "Product creation")
    product_id = data.get("product_id")
    if not isinstance(product_id, str) or not product_id:
        raise SetupError("Dodo did not return a product_id.")
    return product_id


def create_test_webhook(client: httpx.Client, api_key: str, webhook_url: str) -> tuple[str, str]:
    if not webhook_url.startswith("https://"):
        raise SetupError("Dodo webhook URLs must use https://.")
    payload = {
        "url": webhook_url,
        "description": "LaunchPack test webhook",
        "filter_types": WEBHOOK_EVENTS,
    }
    response = client.post(
        f"{TEST_BASE_URL}/webhooks", headers=_auth_headers(api_key), json=payload
    )
    data = _response_json(response, "Webhook creation")
    webhook_id = data.get("id")
    if not isinstance(webhook_id, str) or not webhook_id:
        raise SetupError("Dodo did not return a webhook id.")
    return webhook_id, get_webhook_secret(client, api_key, webhook_id)


def get_webhook_secret(client: httpx.Client, api_key: str, webhook_id: str) -> str:
    response = client.get(
        f"{TEST_BASE_URL}/webhooks/{webhook_id}/secret", headers=_auth_headers(api_key)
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
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=", line)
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
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--api-key",
        default=os.getenv("DODO_PAYMENTS_API_KEY", ""),
        help="Dodo test-mode API key (dodo_test_...). Defaults to DODO_PAYMENTS_API_KEY.",
    )
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("DODO_WEBHOOK_URL", ""),
        help="Public https URL that points to /webhooks/dodo.",
    )
    parser.add_argument("--product-id", default="", help="Reuse an existing product ID instead of creating one.")
    parser.add_argument("--webhook-id", default="", help="Reuse an existing webhook ID instead of creating one.")
    parser.add_argument("--app-base-url", default="http://127.0.0.1:8011", help="Value for APP_BASE_URL in .env.")
    parser.add_argument(
        "--context-dev-key",
        default=os.getenv("CONTEXT_DEV_API_KEY", ""),
        help="Context.dev key for paid screenshot and brand lookup. Stored in .env.",
    )
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to the .env file to update.")
    parser.add_argument(
        "--groq-env",
        default="",
        help="Optional path to an env file with GROQ_API_KEY/GROQ_MODEL to copy for LLM copy writing.",
    )
    parser.add_argument(
        "--no-dodo",
        action="store_true",
        help="Write local non-Dodo settings only; make no Dodo API calls.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    api_key = (args.api_key or "").strip()
    env_file = Path(args.env_file)
    updates: dict[str, str] = {
        "DODO_PAYMENTS_ENVIRONMENT": "test_mode",
        "DODO_PAYMENTS_BASE_URL": "",
        "APP_BASE_URL": args.app_base_url.rstrip("/"),
    }
    context_dev_key = (args.context_dev_key or "").strip()
    if context_dev_key:
        updates["CONTEXT_DEV_API_KEY"] = context_dev_key
        print("Stored CONTEXT_DEV_API_KEY for the paid screenshot and brand lookup.")

    if args.groq_env:
        groq_values = read_env_file(Path(args.groq_env))
        if groq_values.get("GROQ_API_KEY"):
            updates["LLM_PROVIDER"] = "groq"
            updates["GROQ_API_KEY"] = groq_values["GROQ_API_KEY"]
            updates["GROQ_MODEL"] = groq_values.get("GROQ_MODEL") or "openai/gpt-oss-120b"
            print("Using GROQ_API_KEY and GROQ_MODEL from the given env file.")
        else:
            print("No GROQ_API_KEY found in the given env file; the app will use the rules provider.")

    current = read_env_file(env_file)
    if not current.get("ADMIN_PASSWORD") or current.get("ADMIN_PASSWORD") == "change-me-long-random-password":
        updates["ADMIN_PASSWORD"] = secrets.token_urlsafe(24)
    if not current.get("CONTACT_EMAIL") or current.get("CONTACT_EMAIL") == "support@yourdomain.com":
        updates["CONTACT_EMAIL"] = "support@launchpack.test"

    if args.no_dodo:
        update_env_file(env_file, updates)
        print(f"Wrote local settings to {env_file} (Dodo skipped).")
        return 0

    try:
        with httpx.Client(timeout=30.0) as client:
            if api_key:
                key_info = verify_test_key(client, api_key)
                mode = key_info.get("mode") or key_info.get("environment") or "test"
                print(f"Dodo key check passed. Mode: {mode}. Key: {mask(api_key)}")
                updates["DODO_PAYMENTS_API_KEY"] = api_key
            else:
                existing_key = current.get("DODO_PAYMENTS_API_KEY", "")
                if existing_key.startswith("dodo_test_"):
                    api_key = existing_key
                else:
                    raise SetupError("Pass --api-key dodo_test_... or set DODO_PAYMENTS_API_KEY.")

            if args.product_id:
                product_id = args.product_id
                print(f"Using existing product ID: {product_id}")
            else:
                product_id = create_test_product(client, api_key)
                print(f"Created test product: {product_id} ($8.00 USD, one-time)")
            updates["DODO_PAYMENTS_PRODUCT_ID"] = product_id

            webhook_id = ""
            if args.webhook_id:
                webhook_id = args.webhook_id
                secret = get_webhook_secret(client, api_key, webhook_id)
                print(f"Using existing webhook: {webhook_id}")
                updates["DODO_PAYMENTS_WEBHOOK_KEY"] = secret
            elif args.webhook_url:
                webhook_id, secret = create_test_webhook(client, api_key, args.webhook_url)
                print(f"Created test webhook: {webhook_id} -> {args.webhook_url}")
                updates["DODO_PAYMENTS_WEBHOOK_KEY"] = secret
            else:
                print("No --webhook-url given. Product created, webhook skipped.")
    except SetupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"ERROR: Could not reach Dodo Payments: {exc}", file=sys.stderr)
        return 1

    update_env_file(env_file, updates)
    print(f"Wrote settings to {env_file}")
    print("Stored DODO_PAYMENTS_API_KEY, DODO_PAYMENTS_PRODUCT_ID, and (when set) DODO_PAYMENTS_WEBHOOK_KEY.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
