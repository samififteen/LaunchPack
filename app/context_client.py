"""Context.dev API client: scrape and brand lookup.

Docs used:
- POST {base}/web/scrape with formats.markdown / formats.screenshot
  (https://docs.context.dev/scrape/overview, /scrape/screenshot)
- POST {base}/brand with {"type": "by_domain", "domain": ...}
  (https://docs.context.dev/brand/overview)
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass

import httpx


class ContextDevError(RuntimeError):
    """A Context.dev request failed in a way the user should see."""


@dataclass
class ScrapeResult:
    url: str
    markdown: str = ""
    title: str = ""
    description: str = ""
    screenshot_bytes: bytes | None = None
    screenshot_content_type: str | None = None
    request_id: str = ""


def _friendly_http_error(status_code: int, body: str) -> str:
    code = ""
    try:
        payload = httpx.Response(200, content=body.encode("utf-8")).json()
        if isinstance(payload, dict):
            code = str(payload.get("code") or payload.get("error_code") or "")
    except Exception:
        code = ""
    if status_code == 401:
        return "The page reader is not configured correctly. Check CONTEXT_DEV_API_KEY."
    if status_code == 429:
        return "The page reader is busy right now. Try again in a minute."
    if code:
        return f"Could not read that page ({code}). Check that the URL is public and loads in a browser."
    return "Could not read that page. Check that the URL is public and loads in a browser."


def _decode_data_url(data_url: str) -> tuple[bytes, str]:
    header, sep, encoded = (data_url or "").partition(",")
    if not sep or ";base64" not in header:
        raise ContextDevError("The screenshot could not be decoded.")
    content_type = header[len("data:"):].split(";", 1)[0].strip() if header.startswith("data:") else ""
    if not content_type.startswith("image/"):
        content_type = "image/png"
    try:
        return base64.b64decode(encoded), content_type
    except Exception as exc:
        raise ContextDevError("The screenshot could not be decoded.") from exc


class ContextDevClient:
    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://api.context.dev/v1",
        timeout: float = 90.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = http_client

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def _post(self, path: str, payload: dict) -> dict:
        url = f"{self.base_url}{path}"
        try:
            if self._http is not None:
                response = await self._http.post(url, json=payload, headers=self._headers())
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(url, json=payload, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise ContextDevError("The page took too long to load. Try again.") from exc
        except httpx.HTTPError as exc:
            raise ContextDevError("Could not reach the page reader. Try again in a minute.") from exc

        if response.status_code >= 400:
            raise ContextDevError(_friendly_http_error(response.status_code, response.text))
        try:
            data = response.json()
        except ValueError as exc:
            raise ContextDevError("The page reader returned an invalid response.") from exc
        if not isinstance(data, dict):
            raise ContextDevError("The page reader returned an invalid response.")
        return data

    async def scrape(self, url: str, include_screenshot: bool = False) -> ScrapeResult:
        """Scrape one URL. One request: markdown for the preview, screenshot for the paid pack."""
        if include_screenshot:
            payload: dict = {
                "url": url,
                "formats": {"screenshot": True},
                "screenshotParams": {"area": "viewport", "format": "png"},
            }
        else:
            payload = {
                "url": url,
                "formats": {"markdown": True},
                "sharedParams": {"mainContentOnly": True},
            }

        data = await self._post("/web/scrape", payload)
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        result = ScrapeResult(
            url=str(data.get("url") or url),
            title=str(metadata.get("title") or ""),
            description=str(metadata.get("description") or ""),
            request_id=str(data.get("request_id") or ""),
        )

        markdown_out = data.get("markdown")
        if isinstance(markdown_out, dict) and markdown_out.get("requested"):
            if markdown_out.get("success"):
                result.markdown = str(markdown_out.get("data") or "")
            else:
                code = markdown_out.get("error_code") or "error"
                raise ContextDevError(
                    f"Could not read that page ({code}). Check that the URL is public and loads in a browser."
                )

        screenshot_out = data.get("screenshot")
        if isinstance(screenshot_out, dict) and screenshot_out.get("requested"):
            if not screenshot_out.get("success"):
                code = screenshot_out.get("error_code") or "error"
                raise ContextDevError(f"Could not take a screenshot of that page ({code}).")
            screenshot_bytes, content_type = _decode_data_url(str(screenshot_out.get("data") or ""))
            result.screenshot_bytes = screenshot_bytes
            result.screenshot_content_type = content_type

        if not include_screenshot and not result.markdown.strip():
            raise ContextDevError("We could not read text from that page. Check that the URL loads in a browser.")
        if include_screenshot and not result.screenshot_bytes:
            raise ContextDevError("The screenshot could not be captured.")
        return result

    async def brand(self, domain: str) -> dict:
        """Brand lookup by domain. Call only after payment."""
        if not self.api_key:
            raise ContextDevError("Brand lookup is not configured. Set CONTEXT_DEV_API_KEY.")
        data = await self._post("/brand", {"type": "by_domain", "domain": domain})
        brand = data.get("brand")
        if not isinstance(brand, dict):
            raise ContextDevError("The brand lookup returned no brand data.")
        return brand
