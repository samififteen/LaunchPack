"""Application settings, loaded from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    environment: str = "development"
    app_base_url: str = "http://127.0.0.1:8000"
    contact_email: str = ""
    admin_password: str = ""
    trust_proxy_headers: bool = False

    price_display: str = "$8"
    price_amount_minor: int = 800
    price_currency: str = "USD"

    context_dev_api_key: str = ""
    context_dev_base_url: str = "https://api.context.dev/v1"
    context_dev_timeout_seconds: float = 90.0

    dodo_payments_api_key: str = ""
    dodo_payments_webhook_key: str = ""
    dodo_payments_product_id: str = ""
    dodo_payments_environment: str = "test_mode"
    dodo_payments_base_url: str = ""
    dodo_timeout_seconds: float = 30.0

    mongodb_uri: str = ""
    mongodb_db: str = "launchpack"
    store_backend: str = ""

    preview_rate_limit: int = 5
    preview_rate_window_seconds: int = 3600

    llm_provider: str = "groq"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 60.0

    directories_path: str = str(BASE_DIR / "directories.json")
    max_source_chars: int = 16000


def load_settings() -> Settings:
    provider = _env("LLM_PROVIDER", "groq").lower()
    llm_api_key = _env("LLM_API_KEY")
    llm_base_url = _env("LLM_BASE_URL")
    llm_model = _env("LLM_MODEL")

    if provider == "groq":
        llm_api_key = _env("GROQ_API_KEY") or llm_api_key
        llm_base_url = llm_base_url or "https://api.groq.com/openai/v1"
        llm_model = llm_model or _env("GROQ_MODEL") or "openai/gpt-oss-120b"
    elif provider == "openai":
        llm_api_key = _env("OPENAI_API_KEY") or llm_api_key
        llm_base_url = llm_base_url or "https://api.openai.com/v1"
        llm_model = llm_model or "gpt-4o-mini"

    return Settings(
        environment=_env("ENVIRONMENT", "development"),
        app_base_url=_env("APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
        contact_email=_env("CONTACT_EMAIL"),
        admin_password=_env("ADMIN_PASSWORD"),
        trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
        price_display=_env("PRICE_DISPLAY", "$8"),
        price_amount_minor=_env_int("PRICE_AMOUNT_MINOR", 800),
        price_currency=_env("PRICE_CURRENCY", "USD").upper(),
        context_dev_api_key=_env("CONTEXT_DEV_API_KEY"),
        context_dev_base_url=_env("CONTEXT_DEV_BASE_URL", "https://api.context.dev/v1"),
        context_dev_timeout_seconds=_env_float("CONTEXT_DEV_TIMEOUT_SECONDS", 90.0),
        dodo_payments_api_key=_env("DODO_PAYMENTS_API_KEY"),
        dodo_payments_webhook_key=_env("DODO_PAYMENTS_WEBHOOK_KEY"),
        dodo_payments_product_id=_env("DODO_PAYMENTS_PRODUCT_ID"),
        dodo_payments_environment=_env("DODO_PAYMENTS_ENVIRONMENT", "test_mode"),
        dodo_payments_base_url=_env("DODO_PAYMENTS_BASE_URL"),
        dodo_timeout_seconds=_env_float("DODO_TIMEOUT_SECONDS", 30.0),
        mongodb_uri=_env("MONGODB_URI"),
        mongodb_db=_env("MONGODB_DB", "launchpack"),
        store_backend=_env("STORE_BACKEND"),
        preview_rate_limit=_env_int("PREVIEW_RATE_LIMIT", 5),
        preview_rate_window_seconds=_env_int("PREVIEW_RATE_WINDOW_SECONDS", 3600),
        llm_provider=provider,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", 60.0),
        directories_path=_env("DIRECTORIES_PATH") or str(BASE_DIR / "directories.json"),
        max_source_chars=_env_int("MAX_SOURCE_CHARS", 16000),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
