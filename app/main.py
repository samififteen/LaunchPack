"""LaunchPack FastAPI application."""
from __future__ import annotations

import csv
import io
import json
import logging
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import BackgroundTasks, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .config import Settings, get_settings
from .context_client import ContextDevClient, ContextDevError
from .db import MemoryStore, MongoStore, utcnow_iso
from .dodo import DodoClient, DodoError, format_amount, parse_payment_event
from .llm import build_llm_provider
from .pack import (
    build_checklist,
    checklist_to_markdown,
    extract_facts,
    generate_pack_content,
    generate_preview_tagline,
    load_directories,
    normalize_brand,
    pack_to_markdown,
    pack_to_public_json,
    readme_text,
    slugify,
)
from .security import (
    URLValidationError,
    WebhookError,
    client_ip,
    generate_token,
    hash_ip,
    validate_public_url,
    verify_admin,
    verify_webhook,
)

logger = logging.getLogger("launchpack")

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"

IMAGE_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/svg+xml": "svg",
    "image/x-icon": "ico",
    "image/vnd.microsoft.icon": "ico",
}


def build_store(settings: Settings) -> Any:
    backend = (settings.store_backend or "").strip().lower()
    if backend == "memory":
        return MemoryStore()
    if settings.mongodb_uri:
        return MongoStore(settings.mongodb_uri, settings.mongodb_db)
    if backend == "mongo":
        raise RuntimeError("MONGODB_URI is required when STORE_BACKEND=mongo.")
    logger.warning("MONGODB_URI is not set. Using the in-memory store; data is lost on restart.")
    return MemoryStore()


async def fetch_logo_asset(url: str | None) -> tuple[bytes, str] | None:
    """Download the brand logo for the ZIP. Returns (bytes, filename) or None."""
    if not url:
        return None
    try:
        safe_url = validate_public_url(url)
    except URLValidationError:
        return None
    try:
        chunks: list[bytes] = []
        total = 0
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            async with client.stream(
                "GET",
                safe_url,
                headers={"User-Agent": "LaunchPack/1.0", "Accept": "image/*"},
            ) as response:
                if response.status_code != 200:
                    return None
                content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                if not content_type.startswith("image/"):
                    return None
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > 2_000_000:
                        return None
                    chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            return None
        ext = IMAGE_EXTENSIONS.get(content_type, "png")
        return data, f"logo.{ext}"
    except Exception:
        return None


def build_zip_bytes(
    pack: dict[str, Any],
    screenshot: tuple[bytes, str] | None,
    logo: tuple[bytes, str] | None,
) -> bytes:
    content = pack["content"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", readme_text(pack))
        archive.writestr("pack.md", pack_to_markdown(pack))
        archive.writestr("pack.json", json.dumps(pack_to_public_json(pack), indent=2, ensure_ascii=False))
        archive.writestr("taglines.txt", "\n".join(content["taglines"]) + "\n")
        archive.writestr("descriptions/description-50.txt", content["descriptions"]["short_50"] + "\n")
        archive.writestr("descriptions/description-150.txt", content["descriptions"]["medium_150"] + "\n")
        archive.writestr("descriptions/description-500.txt", content["descriptions"]["long_500"] + "\n")
        archive.writestr("first-comment.txt", content["first_comment"] + "\n")
        archive.writestr("categories.txt", "\n".join(content.get("categories") or []) + "\n")
        archive.writestr("tags.txt", "\n".join(content.get("tags") or []) + "\n")
        archive.writestr(
            "checklist.md",
            "# Submission checklist\n\n" + checklist_to_markdown(pack.get("checklist") or {}) + "\n",
        )
        archive.writestr("brand.json", json.dumps(pack.get("brand") or {}, indent=2, ensure_ascii=False))
        if screenshot:
            data, content_type = screenshot
            ext = IMAGE_EXTENSIONS.get(content_type, "png")
            archive.writestr(f"screenshot.{ext}", data)
        if logo:
            archive.writestr(f"logo/{logo[1]}", logo[0])
    return buffer.getvalue()


def create_app(
    settings: Settings | None = None,
    store: Any | None = None,
    context_client: Any | None = None,
    llm_provider: Any | None = None,
    dodo_client: Any | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    store = store or build_store(settings)
    context_client = context_client or ContextDevClient(
        api_key=settings.context_dev_api_key,
        base_url=settings.context_dev_base_url,
        timeout=settings.context_dev_timeout_seconds,
    )
    llm_provider = llm_provider or build_llm_provider(settings)
    dodo_client = dodo_client or DodoClient(
        api_key=settings.dodo_payments_api_key,
        environment=settings.dodo_payments_environment,
        base_url=settings.dodo_payments_base_url or None,
        timeout=settings.dodo_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if hasattr(store, "ensure_indexes"):
            store.ensure_indexes()
        yield
        close = getattr(store, "close", None)
        if callable(close):
            close()

    app = FastAPI(title="LaunchPack", lifespan=lifespan)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    def render(
        request: Request,
        name: str,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        payload: dict[str, Any] = {
            "request": request,
            "settings": settings,
            "price_display": settings.price_display,
            "contact_email": settings.contact_email,
            "year": datetime.now(timezone.utc).year,
        }
        if context:
            payload.update(context)
        return templates.TemplateResponse(
            request=request, name=name, context=payload, status_code=status_code
        )

    def not_found(request: Request) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "not_found"}, status_code=404)
        return render(request, "not_found.html", {}, status_code=404)

    # ------------------------------------------------------------------
    # Pack generation (runs after a verified payment, or on a free retry)
    # ------------------------------------------------------------------
    async def generate_for_order(order_id: str) -> None:
        if not store.begin_generation(order_id):
            return
        try:
            order = store.get_order(order_id)
            if not order:
                raise RuntimeError("Order not found.")
            preview = store.get_preview(order.get("preview_id", ""))
            if not preview:
                raise RuntimeError("Preview not found.")
            url = preview["url"]
            host = preview.get("host") or (urlparse(url).hostname or "")

            # Paid-only Context.dev calls: screenshot + brand API.
            screenshot_result = await context_client.scrape(url, include_screenshot=True)
            if not screenshot_result.screenshot_bytes:
                raise ContextDevError("The screenshot could not be captured.")
            brand_raw = await context_client.brand(host)
            brand = normalize_brand(brand_raw)

            source_text = preview.get("source_text") or ""
            facts = dict(preview.get("facts") or extract_facts(url, source_text, "", "", host))
            facts.setdefault("host", host)
            facts.setdefault("url", url)

            content, provider_used = await generate_pack_content(facts, source_text, llm_provider)
            checklist = build_checklist(load_directories(settings.directories_path))
            token = order.get("pack_token") or generate_token(32)
            screenshot_bytes = screenshot_result.screenshot_bytes
            screenshot_type = screenshot_result.screenshot_content_type or "image/png"

            pack_doc = {
                "id": token,
                "order_id": order_id,
                "product_name": facts.get("name") or host,
                "url": url,
                "host": host,
                "brand": brand,
                "content": content,
                "checklist": checklist,
                "screenshot_content_type": screenshot_type,
                "generated_at": utcnow_iso(),
                "llm_provider": provider_used,
            }
            store.save_screenshot(order_id, screenshot_bytes, screenshot_type)
            store.save_pack(token, pack_doc)
            store.set_pack_status(order_id, "ready", pack_token=token)
        except Exception:
            logger.exception("Pack generation failed for order %s", order_id)
            store.set_pack_status(
                order_id,
                "failed",
                error="We could not build your pack. Please try again. Retries are free.",
            )

    # ------------------------------------------------------------------
    # Public pages
    # ------------------------------------------------------------------
    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    def static_file(name: str, media_type: str) -> Response:
        path = STATIC_DIR / name
        if not path.is_file():
            return Response(status_code=404)
        return Response(
            content=path.read_bytes(),
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon_svg() -> Response:
        return static_file("favicon.svg", "image/svg+xml")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon_ico() -> Response:
        return static_file("favicon.ico", "image/x-icon")

    @app.get("/favicon-32.png", include_in_schema=False)
    async def favicon_png() -> Response:
        return static_file("favicon-32.png", "image/png")

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    async def apple_touch_icon() -> Response:
        return static_file("apple-touch-icon.png", "image/png")

    @app.get("/", response_class=HTMLResponse)
    async def landing(request: Request) -> HTMLResponse:
        return render(request, "index.html", {"error": None})

    @app.post("/preview", response_class=HTMLResponse)
    async def create_preview(request: Request, url: str = Form("")) -> Response:
        ip = client_ip(request, settings.trust_proxy_headers)
        ip_key = hash_ip(ip)
        allowed, retry_after = store.consume_preview_quota(
            ip_key, settings.preview_rate_limit, settings.preview_rate_window_seconds
        )
        if not allowed:
            minutes = max(1, (retry_after + 59) // 60)
            return render(
                request,
                "index.html",
                {"error": f"Too many previews from your network. Try again in {minutes} minute(s)."},
                status_code=429,
            )

        try:
            normalized = validate_public_url(url)
        except URLValidationError as exc:
            return render(request, "index.html", {"error": str(exc)}, status_code=400)

        try:
            scrape = await context_client.scrape(normalized, include_screenshot=False)
        except ContextDevError as exc:
            return render(request, "index.html", {"error": str(exc)}, status_code=422)

        markdown = (scrape.markdown or "").strip()
        if not markdown:
            return render(
                request,
                "index.html",
                {"error": "We could not read text from that page. Check that the URL loads in a browser."},
                status_code=422,
            )

        host = urlparse(normalized).hostname or ""
        source_text = markdown[: settings.max_source_chars]
        facts = extract_facts(normalized, source_text, scrape.title, scrape.description, host)
        tagline = await generate_preview_tagline(facts, source_text, llm_provider)
        preview_id = generate_token(24)
        store.save_preview(
            {
                "id": preview_id,
                "url": normalized,
                "host": host,
                "facts": facts,
                "source_text": source_text,
                "tagline": tagline,
                "ip_hash": ip_key,
                "created_at": utcnow_iso(),
            }
        )
        return RedirectResponse(url=f"/preview/{preview_id}", status_code=303)

    @app.get("/preview/{preview_id}", response_class=HTMLResponse)
    async def preview_page(request: Request, preview_id: str) -> Response:
        preview = store.get_preview(preview_id)
        if not preview:
            return not_found(request)
        order = store.get_order_by_preview(preview_id)
        pack_url = None
        if order and order.get("status") == "paid" and order.get("pack_token"):
            pack_url = f"/pack/{order['pack_token']}"
        return render(request, "preview.html", {"preview": preview, "pack_url": pack_url, "error": None})

    @app.post("/preview/{preview_id}/checkout")
    async def start_checkout(request: Request, preview_id: str) -> Response:
        preview = store.get_preview(preview_id)
        if not preview:
            return not_found(request)

        existing = store.get_order_by_preview(preview_id)
        if existing and existing.get("status") == "paid":
            if existing.get("pack_token"):
                return RedirectResponse(url=f"/pack/{existing['pack_token']}", status_code=303)
            return RedirectResponse(url=f"/checkout/success?order_id={existing['id']}", status_code=303)

        if not (dodo_client.configured and settings.dodo_payments_product_id):
            return render(
                request,
                "preview.html",
                {
                    "preview": preview,
                    "pack_url": None,
                    "error": "Payments are not configured yet. Add the Dodo Payments keys on the server and try again.",
                },
                status_code=503,
            )

        if existing and existing.get("status") == "pending":
            order = existing
        else:
            order_id = "ord_" + generate_token(18)
            order = {
                "id": order_id,
                "preview_id": preview_id,
                "url": preview["url"],
                "host": preview.get("host", ""),
                "status": "pending",
                "pack_status": "pending",
                "amount_minor": None,
                "amount": None,
                "currency": None,
                "payment_id": None,
                "pack_token": generate_token(32),
                "checkout_session_id": None,
                "checkout_url": None,
                "error": None,
                "date": None,
                "created_at": utcnow_iso(),
                "updated_at": utcnow_iso(),
            }
            store.create_order(order)

        base_url = (settings.app_base_url or str(request.base_url)).rstrip("/")
        return_url = f"{base_url}/checkout/success?order_id={order['id']}"
        try:
            session = await dodo_client.create_checkout(
                product_id=settings.dodo_payments_product_id,
                order_id=order["id"],
                preview_id=preview_id,
                return_url=return_url,
            )
        except DodoError as exc:
            logger.warning("Checkout creation failed for order %s: %s", order["id"], exc)
            return render(
                request,
                "preview.html",
                {"preview": preview, "pack_url": None, "error": str(exc)},
                status_code=502,
            )

        store.update_order(
            order["id"],
            {
                "checkout_url": session["checkout_url"],
                "checkout_session_id": session.get("session_id", ""),
                "updated_at": utcnow_iso(),
            },
        )
        return RedirectResponse(url=session["checkout_url"], status_code=303)

    @app.get("/checkout/success", response_class=HTMLResponse)
    async def checkout_success(request: Request, order_id: str = "") -> Response:
        order = store.get_order(order_id) if order_id else None
        if order and order.get("status") == "paid" and order.get("pack_token"):
            return RedirectResponse(url=f"/pack/{order['pack_token']}", status_code=303)
        return render(request, "checkout_success.html", {"order": order, "order_id": order_id})

    @app.get("/api/checkout/{order_id}")
    async def checkout_status(order_id: str) -> JSONResponse:
        order = store.get_order(order_id)
        if not order:
            return JSONResponse({"error": "not_found"}, status_code=404)
        pack_url = None
        if order.get("status") == "paid" and order.get("pack_token"):
            pack_url = f"/pack/{order['pack_token']}"
        preview_url = f"/preview/{order['preview_id']}" if order.get("preview_id") else None
        return JSONResponse(
            {
                "order_id": order["id"],
                "status": order.get("status"),
                "pack_status": order.get("pack_status"),
                "pack_url": pack_url,
                "preview_url": preview_url,
            }
        )

    # ------------------------------------------------------------------
    # Dodo Payments webhook
    # ------------------------------------------------------------------
    @app.post("/webhooks/dodo")
    async def dodo_webhook(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
        raw_body = await request.body()
        headers = {
            "webhook-id": request.headers.get("webhook-id", ""),
            "webhook-signature": request.headers.get("webhook-signature", ""),
            "webhook-timestamp": request.headers.get("webhook-timestamp", ""),
        }
        try:
            event = verify_webhook(raw_body, headers, settings.dodo_payments_webhook_key)
        except WebhookError as exc:
            logger.warning("Rejected Dodo webhook: %s", exc)
            return JSONResponse({"error": "invalid_signature"}, status_code=401)

        webhook_id = headers["webhook-id"]
        event_type = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if not store.claim_webhook(webhook_id, event_type):
            return JSONResponse({"received": True, "duplicate": True})

        try:
            if event_type == "payment.succeeded":
                fields = parse_payment_event(data)
                if fields["status"] and fields["status"] != "succeeded":
                    logger.info("Ignoring payment.succeeded with status %r", fields["status"])
                    return JSONResponse({"received": True, "ignored": True})
                order = None
                if fields["order_id"]:
                    order = store.get_order(fields["order_id"])
                if order is None and fields["payment_id"]:
                    order = store.get_order_by_payment(fields["payment_id"])
                if order is None:
                    logger.warning("No order found for Dodo payment %s", fields["payment_id"])
                    return JSONResponse({"received": True, "ignored": True})
                amount = format_amount(fields["amount_minor"])
                _, newly_paid = store.mark_order_paid(
                    order["id"],
                    payment_id=fields["payment_id"],
                    amount_minor=fields["amount_minor"],
                    amount=amount,
                    currency=fields["currency"],
                    date=fields["date"],
                    webhook_id=webhook_id,
                )
                if newly_paid:
                    background_tasks.add_task(generate_for_order, order["id"])
                return JSONResponse({"received": True})

            if event_type == "payment.failed":
                fields = parse_payment_event(data)
                if fields["order_id"]:
                    order = store.get_order(fields["order_id"])
                    if order and order.get("status") == "pending":
                        store.update_order(
                            order["id"],
                            {
                                "status": "failed",
                                "error": "Payment failed.",
                                "updated_at": utcnow_iso(),
                            },
                        )
                return JSONResponse({"received": True})

            return JSONResponse({"received": True, "ignored": True})
        except Exception:
            logger.exception("Dodo webhook handling failed for %s", webhook_id)
            store.release_webhook(webhook_id)
            return JSONResponse({"error": "webhook_processing_failed"}, status_code=500)

    # ------------------------------------------------------------------
    # Private pack pages
    # ------------------------------------------------------------------
    @app.get("/pack/{token}", response_class=HTMLResponse)
    async def pack_page(request: Request, token: str) -> Response:
        order = store.get_order_by_pack_token(token)
        if not order:
            return not_found(request)
        pack = store.get_pack(token) if order.get("pack_status") == "ready" else None
        if pack is None:
            if order.get("pack_status") == "failed":
                state = "failed"
            elif order.get("status") == "paid":
                state = "generating"
            elif order.get("status") == "failed":
                state = "payment_failed"
            else:
                state = "awaiting_payment"
            return render(
                request,
                "processing.html",
                {
                    "order": order,
                    "token": token,
                    "state": state,
                    "error": order.get("error") if state == "failed" else None,
                },
            )
        return render(request, "result.html", {"pack": pack, "token": token, "order": order})

    @app.get("/api/pack/{token}/status")
    async def pack_status(token: str) -> JSONResponse:
        order = store.get_order_by_pack_token(token)
        if not order:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(
            {
                "order_status": order.get("status"),
                "pack_status": order.get("pack_status"),
                "ready": order.get("pack_status") == "ready",
                "failed": order.get("pack_status") == "failed",
            }
        )

    @app.post("/pack/{token}/retry")
    async def retry_generation(background_tasks: BackgroundTasks, token: str) -> Response:
        order = store.get_order_by_pack_token(token)
        if not order:
            return JSONResponse({"error": "not_found"}, status_code=404)
        if order.get("status") == "paid" and order.get("pack_status") == "failed":
            background_tasks.add_task(generate_for_order, order["id"])
        return RedirectResponse(url=f"/pack/{token}", status_code=303)

    @app.get("/pack/{token}/screenshot")
    async def pack_screenshot(token: str) -> Response:
        order = store.get_order_by_pack_token(token)
        if not order or order.get("pack_status") != "ready":
            return Response(status_code=404)
        screenshot = store.get_screenshot(order["id"])
        if not screenshot:
            return Response(status_code=404)
        data, content_type = screenshot
        return Response(
            content=data,
            media_type=content_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/pack/{token}/download.zip")
    async def download_zip(token: str) -> Response:
        order = store.get_order_by_pack_token(token)
        if not order or order.get("pack_status") != "ready":
            return JSONResponse({"error": "pack_not_ready"}, status_code=404)
        pack = store.get_pack(token)
        if not pack:
            return JSONResponse({"error": "not_found"}, status_code=404)
        brand = pack.get("brand") or {}
        logo_url = None
        for candidate in (
            (brand.get("logo_light") or {}).get("url"),
            (brand.get("icon_light") or {}).get("url"),
            (brand.get("favicon") or {}).get("url"),
        ):
            if candidate:
                logo_url = candidate
                break
        logo = await fetch_logo_asset(logo_url)
        screenshot = store.get_screenshot(order["id"])
        archive = build_zip_bytes(pack, screenshot, logo)
        filename = f"launchpack-{slugify(pack.get('product_name', 'pack'))}.zip"
        return Response(
            content=archive,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # Admin
    # ------------------------------------------------------------------
    def admin_denied() -> Response:
        if not settings.admin_password:
            return Response(
                "Admin export is disabled. Set ADMIN_PASSWORD on the server.",
                status_code=503,
                media_type="text/plain",
            )
        return Response(
            "Admin login required.",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="LaunchPack Admin"'},
            media_type="text/plain",
        )

    @app.get("/admin", response_class=HTMLResponse)
    async def admin_page(request: Request) -> Response:
        if not verify_admin(request.headers.get("authorization"), settings.admin_password):
            return admin_denied()
        return render(request, "admin.html", {"orders": store.list_orders()})

    @app.get("/admin/orders.csv")
    async def admin_orders_csv(request: Request) -> Response:
        if not verify_admin(request.headers.get("authorization"), settings.admin_password):
            return admin_denied()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "order_id",
                "date",
                "amount",
                "currency",
                "status",
                "pack_status",
                "payment_id",
                "product_url",
                "preview_id",
            ]
        )
        for order in store.list_orders():
            writer.writerow(
                [
                    order.get("id", ""),
                    order.get("date") or order.get("created_at", ""),
                    order.get("amount") or "",
                    order.get("currency") or "",
                    order.get("status", ""),
                    order.get("pack_status", ""),
                    order.get("payment_id") or "",
                    order.get("url") or "",
                    order.get("preview_id") or "",
                ]
            )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        return Response(
            content=output.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="launchpack-orders-{stamp}.csv"'},
        )

    # ------------------------------------------------------------------
    # Legal and contact pages
    # ------------------------------------------------------------------
    @app.get("/privacy", response_class=HTMLResponse)
    async def privacy(request: Request) -> HTMLResponse:
        return render(request, "privacy.html", {})

    @app.get("/terms", response_class=HTMLResponse)
    async def terms(request: Request) -> HTMLResponse:
        return render(request, "terms.html", {})

    @app.get("/refunds", response_class=HTMLResponse)
    async def refunds(request: Request) -> HTMLResponse:
        return render(request, "refunds.html", {})

    @app.get("/contact", response_class=HTMLResponse)
    async def contact(request: Request) -> HTMLResponse:
        return render(request, "contact.html", {})

    @app.exception_handler(404)
    async def handle_404(request: Request, exc: Exception) -> Response:
        return not_found(request)

    @app.exception_handler(500)
    async def handle_500(request: Request, exc: Exception) -> Response:
        logger.exception("Unhandled server error on %s", request.url.path)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "server_error"}, status_code=500)
        return render(request, "server_error.html", {}, status_code=500)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    return app


app = create_app()
