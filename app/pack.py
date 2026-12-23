"""Fact extraction, tagline/pack generation, brand cleanup and checklist building."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .llm import (
    DESCRIPTION_LIMITS,
    LLMError,
    RulesProvider,
    clean_text,
    finalize_pack,
    grounding_text,
    is_grounded,
    truncate_at_word,
)

logger = logging.getLogger("launchpack.pack")

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def extract_facts(url: str, markdown: str, title: str = "", description: str = "", host: str = "") -> dict[str, Any]:
    host = host or (urlparse(url).hostname or "")
    name = _extract_name(title, markdown, host)
    return {
        "url": url,
        "host": host,
        "name": name,
        "title": clean_text(title),
        "description": clean_text(description),
    }


def _extract_name(title: str, markdown: str, host: str) -> str:
    title = clean_text(title)
    if title:
        first = re.split(r"\s+[|–—·]\s+|\s+-\s+", title)[0].strip()
        if first and len(first) <= 80:
            return first
    match = re.search(r"^#\s+(.+)$", str(markdown or ""), flags=re.M)
    if match:
        heading = clean_text(match.group(1).strip("#*_ `"))
        if heading and len(heading) <= 80:
            return heading
    label = (host or "Your product").split(".")[0].replace("-", " ").replace("_", " ").strip()
    return label[:1].upper() + label[1:] if label else "Your product"


async def generate_preview_tagline(
    facts: dict[str, Any], source_text: str, llm_provider: Any
) -> str:
    tagline = ""
    try:
        tagline = await llm_provider.preview_tagline(facts, source_text)
    except Exception:
        logger.exception("Preview tagline generation failed; using grounded fallback.")
    tag = clean_text(tagline).strip(" \"'“”").rstrip(".")
    if len(tag) >= 60 or not tag or not is_grounded(tag, grounding_text(facts, source_text)):
        tag = await RulesProvider().preview_tagline(facts, source_text)
    return tag[:59]


async def generate_pack_content(
    facts: dict[str, Any], source_text: str, llm_provider: Any
) -> tuple[dict[str, Any], str]:
    raw: Any = None
    provider_used = getattr(llm_provider, "name", "rules")
    try:
        raw = await llm_provider.generate_pack(facts, source_text)
    except Exception:
        logger.exception("Pack generation with LLM failed; using grounded fallback.")
        raw = None
        provider_used = "rules"
    content = finalize_pack(raw, facts, source_text)
    return content, provider_used


def _safe_color(value: Any) -> str | None:
    if isinstance(value, str) and HEX_COLOR_RE.match(value.strip()):
        return value.strip()
    return None


def _safe_image_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith("https://") or value.startswith("http://"):
        return value
    return None


def _image(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    url = _safe_image_url(value.get("url"))
    if not url:
        return None
    return {"url": url, "width": value.get("width"), "height": value.get("height")}


def _image_pair(value: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(value, dict):
        return None, None
    return _image(value.get("light")), _image(value.get("dark"))


def normalize_brand(raw_brand: Any) -> dict[str, Any]:
    brand = raw_brand if isinstance(raw_brand, dict) else {}
    colors = brand.get("colors") if isinstance(brand.get("colors"), dict) else {}
    palette: list[dict[str, str]] = []
    raw_palette = colors.get("palette")
    if isinstance(raw_palette, list):
        for item in raw_palette:
            if not isinstance(item, dict):
                continue
            hex_value = _safe_color(item.get("hex"))
            if hex_value:
                palette.append({"hex": hex_value, "name": clean_text(item.get("name") or "")})
            if len(palette) >= 8:
                break

    logo_light, logo_dark = _image_pair(brand.get("logo"))
    icon_light, icon_dark = _image_pair(brand.get("icon"))
    favicon = _image(brand.get("favicon"))

    return {
        "name": clean_text(brand.get("name") or ""),
        "slogan": clean_text(brand.get("slogan") or ""),
        "logo_light": logo_light,
        "logo_dark": logo_dark,
        "icon_light": icon_light or favicon,
        "icon_dark": icon_dark,
        "favicon": favicon,
        "colors": {
            "primary": _safe_color(colors.get("primary")),
            "background": _safe_color(colors.get("background")),
            "text": _safe_color(colors.get("text")),
            "palette": palette,
        },
    }


def load_directories(path: str | Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("Could not read directories file at %s", path)
        return []
    directories = raw.get("directories") if isinstance(raw, dict) else None
    if not isinstance(directories, list):
        return []
    return [entry for entry in directories if isinstance(entry, dict)]


def build_checklist(directories: list[dict[str, Any]]) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for directory in directories:
        name = clean_text(directory.get("name") or "")
        if not name:
            # Empty template entries are skipped.
            continue
        raw_steps = directory.get("steps")
        steps: list[str] = []
        if isinstance(raw_steps, list):
            steps = [clean_text(step) for step in raw_steps if clean_text(step)]
        if not steps:
            steps = [
                "Open the submission page.",
                "Use the product name, one tagline and the matching description from this pack.",
                "Paste the maker's first comment where the form asks for more detail.",
                "Submit the listing and mark this directory as done.",
            ]
        entries.append(
            {
                "name": name,
                "url": clean_text(directory.get("url") or ""),
                "submit_url": clean_text(directory.get("submit_url") or ""),
                "category": clean_text(directory.get("category") or ""),
                "notes": clean_text(directory.get("notes") or ""),
                "steps": steps,
            }
        )
    return {
        "entries": entries,
        "configured": bool(entries),
        "message": (
            ""
            if entries
            else "No directories have been added yet. Add real entries to directories.json to build your checklist."
        ),
    }


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "pack").lower()).strip("-")
    return (slug or "pack")[:48]


def checklist_to_markdown(checklist: dict[str, Any]) -> str:
    if not checklist.get("configured"):
        return f"_{checklist.get('message', 'No directories configured.')}_"
    lines: list[str] = []
    for entry in checklist.get("entries", []):
        lines.append(f"## {entry['name']}")
        if entry.get("url"):
            lines.append(f"- Site: {entry['url']}")
        if entry.get("submit_url"):
            lines.append(f"- Submit: {entry['submit_url']}")
        if entry.get("category"):
            lines.append(f"- Category: {entry['category']}")
        if entry.get("notes"):
            lines.append(f"- Notes: {entry['notes']}")
        for index, step in enumerate(entry.get("steps", []), start=1):
            lines.append(f"{index}. {step}")
        lines.append("")
    return "\n".join(lines).strip()


def pack_to_markdown(pack: dict[str, Any]) -> str:
    content = pack["content"]
    brand = pack.get("brand") or {}
    colors = brand.get("colors") or {}
    lines = [
        f"# Launch pack for {pack['product_name']}",
        "",
        f"Website: {pack['url']}",
        f"Generated: {pack.get('generated_at', '')}",
        "",
        "## Taglines (under 60 characters)",
        "",
    ]
    for tagline in content["taglines"]:
        lines.append(f"- {tagline}")
    lines.extend(
        [
            "",
            "## Short description (max 50 characters)",
            "",
            content["descriptions"]["short_50"],
            "",
            "## Medium description (max 150 characters)",
            "",
            content["descriptions"]["medium_150"],
            "",
            "## Long description (max 500 characters)",
            "",
            content["descriptions"]["long_500"],
            "",
            "## Suggested categories",
            "",
            ", ".join(content.get("categories") or []) or "None",
            "",
            "## Tags",
            "",
            ", ".join(content.get("tags") or []) or "None",
            "",
            "## Maker's first comment",
            "",
            content["first_comment"],
            "",
            "## Brand",
            "",
        ]
    )
    for key in ("primary", "background", "text"):
        if colors.get(key):
            lines.append(f"- {key.title()} color: {colors[key]}")
    if brand.get("logo_light") or brand.get("logo_dark"):
        lines.append("- Logo: see logo/ in the ZIP file")
    lines.extend(["", "## Submission checklist", "", checklist_to_markdown(pack.get("checklist") or {})])
    return "\n".join(lines).strip() + "\n"


def pack_to_public_json(pack: dict[str, Any]) -> dict[str, Any]:
    return {
        "product_name": pack.get("product_name"),
        "url": pack.get("url"),
        "host": pack.get("host"),
        "generated_at": pack.get("generated_at"),
        "brand": pack.get("brand"),
        "content": pack.get("content"),
        "checklist": pack.get("checklist"),
    }


def readme_text(pack: dict[str, Any]) -> str:
    return (
        f"LaunchPack for {pack['product_name']}\n"
        f"Website: {pack['url']}\n"
        f"Generated: {pack.get('generated_at', '')}\n\n"
        "Files in this ZIP:\n"
        "- pack.md: all copy in one readable file\n"
        "- pack.json: the same data as JSON\n"
        "- taglines.txt: 5 taglines, one per line\n"
        "- descriptions/: descriptions capped at 50, 150 and 500 characters\n"
        "- first-comment.txt: the maker's first comment\n"
        "- categories.txt and tags.txt: suggested categories and tags\n"
        "- checklist.md: submission checklist from directories.json\n"
        "- brand.json: brand colors and logo URLs\n"
        "- screenshot.* and logo/ (when available)\n\n"
        "All copy was generated only from text found on the product website.\n"
        "Check the copy before you submit it to any directory.\n"
    )
