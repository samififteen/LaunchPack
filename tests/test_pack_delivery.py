from __future__ import annotations

import io
import json
import zipfile

from app.pack import (
    build_checklist,
    extract_facts,
    load_directories,
    normalize_brand,
)
from conftest import SAMPLE_MARKDOWN, TEST_URL, buy_pack, launch_client


def _sample_pack():
    facts = extract_facts(TEST_URL, SAMPLE_MARKDOWN, "Acme Notes | Notes for makers", "Acme Notes keeps launch notes and tasks in one place.", "93.184.216.34")
    return facts


def test_results_page_has_copy_buttons_screenshot_and_private_link(tmp_path, monkeypatch):
    async def fake_logo(url):
        return (b"fake-logo-bytes", "logo.png")

    monkeypatch.setattr("app.main.fetch_logo_asset", fake_logo)

    with launch_client(tmp_path) as bundle:
        info = buy_pack(bundle)
        token = info["token"]
        response = bundle.client.get(f"/pack/{token}")
        assert response.status_code == 200
        html = response.text
        assert "Acme Notes" in html
        assert "Your LaunchPack is ready" in html
        assert "Download ZIP" in html
        assert f'href="/pack/{token}/download.zip"' in html
        assert f'src="/pack/{token}/screenshot"' in html
        assert "#0ea5e9" in html
        for index in range(5):
            assert f'data-copy-target="tagline-{index}"' in html
        for target in ("desc-50", "desc-150", "desc-500", "categories-copy", "tags-copy", "first-comment"):
            assert f'data-copy-target="{target}"' in html
        assert "Copy all" in html
        assert "Suggested categories" in html
        assert "Suggested tags" in html
        assert "Maker's first comment" in html
        assert "Submission checklist" in html
        assert "No directories have been added yet" in html
        assert "navigator.clipboard" in html

        screenshot = bundle.client.get(f"/pack/{token}/screenshot")
        assert screenshot.status_code == 200
        assert screenshot.headers["content-type"].startswith("image/png")
        assert screenshot.content.startswith(b"\x89PNG")

        download = bundle.client.get(f"/pack/{token}/download.zip")
        assert download.status_code == 200
        assert download.headers["content-type"] == "application/zip"
        assert "attachment" in download.headers["content-disposition"]
        assert "launchpack-acme-notes.zip" in download.headers["content-disposition"]

        archive = zipfile.ZipFile(io.BytesIO(download.content))
        names = set(archive.namelist())
        expected = {
            "README.txt",
            "pack.md",
            "pack.json",
            "taglines.txt",
            "descriptions/description-50.txt",
            "descriptions/description-150.txt",
            "descriptions/description-500.txt",
            "first-comment.txt",
            "categories.txt",
            "tags.txt",
            "checklist.md",
            "brand.json",
            "screenshot.png",
            "logo/logo.png",
        }
        assert expected.issubset(names)

        taglines = [line for line in archive.read("taglines.txt").decode().splitlines() if line]
        assert len(taglines) == 5
        assert all(len(line) < 60 for line in taglines)

        data = json.loads(archive.read("pack.json").decode())
        assert data["product_name"] == "Acme Notes"
        assert data["url"] == TEST_URL
        assert len(data["content"]["taglines"]) == 5
        assert len(archive.read("descriptions/description-50.txt").decode().strip()) <= 50
        assert len(archive.read("descriptions/description-150.txt").decode().strip()) <= 150
        assert len(archive.read("descriptions/description-500.txt").decode().strip()) <= 500
        assert archive.read("screenshot.png") == bundle.store.get_screenshot(info["order_id"])[0]
        assert archive.read("logo/logo.png") == b"fake-logo-bytes"
        assert "No directories have been added yet" in archive.read("checklist.md").decode()
        markdown = archive.read("pack.md").decode()
        assert "Taglines (under 60 characters)" in markdown
        assert "Maker's first comment" in markdown


def test_private_links_are_unguessable_and_unknown_tokens_404(tmp_path):
    with launch_client(tmp_path) as bundle:
        info = buy_pack(bundle)
        token = info["token"]
        assert len(token) >= 40
        assert token != info["preview_id"]
        assert bundle.client.get("/pack/not-a-real-token").status_code == 404
        assert bundle.client.get("/pack/not-a-real-token/screenshot").status_code == 404
        assert bundle.client.get("/pack/not-a-real-token/download.zip").status_code == 404
        assert bundle.client.get("/pack/not-a-real-token/status").status_code == 404
        assert bundle.client.get("/api/pack/not-a-real-token/status").status_code == 404
        assert bundle.client.post("/pack/not-a-real-token/retry", follow_redirects=False).status_code == 404


def test_checklist_is_read_from_directories_file(tmp_path):
    with launch_client(tmp_path) as bundle:
        directories_file = tmp_path / "directories.json"
        directories_file.write_text(
            json.dumps(
                {
                    "directories": [
                        {
                            "name": "",
                            "url": "",
                            "submit_url": "",
                            "category": "",
                            "notes": "",
                            "steps": [],
                        },
                        {
                            "name": "Test Launch List",
                            "url": "https://directory.example/",
                            "submit_url": "https://directory.example/submit",
                            "category": "Launch",
                            "notes": "Free listing for new products.",
                            "steps": ["Open the form.", "Paste the short description."],
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        info = buy_pack(bundle)
        pack = bundle.store.get_pack(info["token"])
        checklist = pack["checklist"]
        assert checklist["configured"] is True
        assert [entry["name"] for entry in checklist["entries"]] == ["Test Launch List"]
        assert checklist["entries"][0]["steps"] == ["Open the form.", "Paste the short description."]

        html = bundle.client.get(f"/pack/{info['token']}").text
        assert "Test Launch List" in html
        assert "Open the form." in html
        assert "Paste the short description." in html
        assert "Open submission page" in html
        assert "Free listing for new products." in html


def test_shipped_directories_json_only_has_empty_template_entry():
    import conftest

    directories = load_directories(conftest.ROOT / "directories.json")
    assert len(directories) == 1
    entry = directories[0]
    assert entry["name"] == ""
    assert entry["url"] == ""
    assert entry["submit_url"] == ""
    assert entry["category"] == ""
    assert entry["notes"] == ""
    assert entry["steps"] == []
    checklist = build_checklist(directories)
    assert checklist["configured"] is False
    assert checklist["entries"] == []
    assert "directories.json" in checklist["message"]


def test_checklist_generates_default_steps_for_configured_directory():
    checklist = build_checklist(
        [{"name": "Example List", "url": "https://example.com", "submit_url": "", "steps": []}]
    )
    assert checklist["configured"] is True
    assert checklist["entries"][0]["name"] == "Example List"
    assert len(checklist["entries"][0]["steps"]) == 4


def test_brand_normalization_rejects_bad_colors_and_urls():
    brand = normalize_brand(
        {
            "colors": {
                "primary": "#f97316",
                "background": "red; background-image: url(javascript:alert(1))",
                "text": "#abc",
                "palette": [{"hex": "#123456", "name": "Blue"}, {"hex": "not-a-color", "name": "Bad"}],
            },
            "logo": {
                "light": {"url": "javascript:alert(1)"},
                "dark": {"url": "https://example.com/logo.png"},
            },
            "icon": {"light": None, "dark": None},
            "favicon": {"url": "data:image/png;base64,abc"},
        }
    )
    assert brand["colors"]["primary"] == "#f97316"
    assert brand["colors"]["background"] is None
    assert brand["colors"]["text"] == "#abc"
    assert brand["colors"]["palette"] == [{"hex": "#123456", "name": "Blue"}]
    assert brand["logo_light"] is None
    assert brand["logo_dark"]["url"] == "https://example.com/logo.png"
    assert brand["icon_light"] is None
    assert brand["favicon"] is None


def test_facts_use_only_site_text():
    facts = _sample_pack()
    assert facts["name"] == "Acme Notes"
    assert facts["host"] == "93.184.216.34"
    assert facts["description"] == "Acme Notes keeps launch notes and tasks in one place."
    assert "users" not in json.dumps(facts).lower()
