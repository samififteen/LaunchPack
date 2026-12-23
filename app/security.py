"""URL validation, webhook signature checks and admin authentication."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from urllib.parse import urlsplit, urlunsplit

from fastapi import Request

BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
    ".lan",
    ".intranet",
    ".private",
)
BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
}
ALLOWED_PORTS = {None, 80, 443}
WEBHOOK_TOLERANCE_SECONDS = 300


class URLValidationError(ValueError):
    """Raised when a submitted URL is not a public HTTP(S) URL."""


class WebhookError(ValueError):
    """Raised when a webhook signature or payload is not valid."""


def _is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _resolve_host(hostname: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise URLValidationError("Could not find that domain. Check the URL and try again.") from exc
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in addresses:
            addresses.append(str(sockaddr[0]))
    return addresses


def validate_public_url(raw: str) -> str:
    """Return a normalized public http(s) URL, or raise URLValidationError."""
    value = (raw or "").strip()
    if not value:
        raise URLValidationError("Enter your product URL.")
    if len(value) > 2048:
        raise URLValidationError("That URL is too long.")
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise URLValidationError("That URL contains invalid characters.")

    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise URLValidationError("That does not look like a valid URL.") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise URLValidationError("Use a public http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise URLValidationError("URLs with a username or password are not allowed.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise URLValidationError("That URL has an invalid port.") from exc
    if port not in ALLOWED_PORTS:
        raise URLValidationError("Use a standard web URL on port 80 or 443.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname or len(hostname) > 253:
        raise URLValidationError("Enter a URL with a valid domain name.")
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_SUFFIXES):
        raise URLValidationError("Local and private addresses are not allowed.")

    # Literal IP address?
    try:
        ipaddress.ip_address(hostname)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if not _is_public_ip(hostname):
            raise URLValidationError("Local and private addresses are not allowed.")
    else:
        for address in _resolve_host(hostname):
            if not _is_public_ip(address):
                raise URLValidationError("Local and private addresses are not allowed.")

    host_for_netloc = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host_for_netloc
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host_for_netloc}:{port}"
    path = parsed.path or "/"
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


def client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def hash_ip(ip: str) -> str:
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:32]


def generate_token(nbytes: int = 32) -> str:
    import secrets

    return secrets.token_urlsafe(nbytes)


def _decode_webhook_key(secret: str) -> bytes:
    secret = (secret or "").strip()
    if not secret:
        raise WebhookError("Webhook secret is not configured.")
    if secret.startswith("whsec_"):
        encoded = secret[len("whsec_"):]
        try:
            key = base64.b64decode(encoded + "=" * (-len(encoded) % 4))
        except Exception as exc:
            raise WebhookError("Webhook secret is not valid base64.") from exc
    else:
        key = secret.encode("utf-8")
    if not key:
        raise WebhookError("Webhook secret is empty.")
    return key


def verify_webhook(
    raw_body: bytes,
    headers: dict[str, str],
    secret: str,
    tolerance_seconds: int = WEBHOOK_TOLERANCE_SECONDS,
) -> dict:
    """Verify a Standard Webhooks signature (as used by Dodo Payments)."""
    webhook_id = (headers.get("webhook-id") or "").strip()
    timestamp = (headers.get("webhook-timestamp") or "").strip()
    signatures = (headers.get("webhook-signature") or "").strip()
    if not webhook_id or not timestamp or not signatures:
        raise WebhookError("Missing webhook signature headers.")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise WebhookError("Invalid webhook timestamp.") from exc
    if abs(int(time.time()) - ts) > tolerance_seconds:
        raise WebhookError("Webhook timestamp is outside the allowed window.")

    key = _decode_webhook_key(secret)
    signed = f"{webhook_id}.{timestamp}.".encode("utf-8") + raw_body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode("ascii")

    matched = False
    for part in signatures.split():
        if "," not in part:
            continue
        version, signature = part.split(",", 1)
        if version == "v1" and hmac.compare_digest(signature.strip(), expected):
            matched = True
            break
    if not matched:
        raise WebhookError("Webhook signature mismatch.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebhookError("Webhook body is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise WebhookError("Webhook body must be a JSON object.")
    return payload


def verify_admin(authorization: str | None, expected_password: str) -> bool:
    """Check HTTP Basic auth. Any username is accepted; the password must match."""
    if not expected_password or not authorization:
        return False
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return False
    try:
        decoded = base64.b64decode(encoded.strip()).decode("utf-8")
    except Exception:
        return False
    _, _, password = decoded.partition(":")
    return hmac.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))
