from __future__ import annotations

from conftest import TEST_URL, create_preview, launch_client


def test_landing_page_has_headline_url_input_sample_and_price(tmp_path):
    with launch_client(tmp_path) as bundle:
        response = bundle.client.get("/")
        assert response.status_code == 200
        html = response.text
        assert 'name="viewport"' in html
        assert "Your launch pack, ready before you post." in html
        assert html.count("<h1") == 1
        assert 'name="url"' in html
        assert "Get free preview" in html
        assert "$8 one time" in html
        assert 'id="sample"' in html
        assert "Sample pack" in html
        assert "Acme Notes" in html
        for path in ("/privacy", "/terms", "/refunds", "/contact"):
            assert f'href="{path}"' in html


def test_legal_contact_and_health_pages(tmp_path):
    with launch_client(tmp_path) as bundle:
        for path, text in (
            ("/privacy", "Privacy policy"),
            ("/terms", "Terms of service"),
            ("/refunds", "Refund policy"),
            ("/contact", "support@example.com"),
        ):
            response = bundle.client.get(path)
            assert response.status_code == 200
            assert text in response.text
        health = bundle.client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}


def test_free_preview_scrapes_once_and_blurs_the_rest(tmp_path):
    with launch_client(tmp_path) as bundle:
        preview_id = create_preview(bundle)
        assert bundle.context.markdown_calls == 1
        assert bundle.context.screenshot_calls == 0
        assert bundle.context.brand_calls == 0

        response = bundle.client.get(f"/preview/{preview_id}")
        assert response.status_code == 200
        html = response.text
        assert "Free preview" in html
        assert "Acme Notes" in html
        assert "Generated tagline" in html
        assert "Unlock the full pack" in html
        assert "Unlock full pack" in html
        assert "$8 one time" in html
        assert "locked-blur" in html
        assert f'action="/preview/{preview_id}/checkout"' in html
        # Paid data is not present on the free preview page.
        assert "#0ea5e9" not in html
        assert "/screenshot" not in html
        assert "Brand colours" not in html


def test_preview_rate_limit_per_ip(tmp_path):
    with launch_client(tmp_path, preview_rate_limit=2) as bundle:
        create_preview(bundle)
        create_preview(bundle)
        blocked = bundle.client.post("/preview", data={"url": TEST_URL}, follow_redirects=False)
        assert blocked.status_code == 429
        assert "Too many previews" in blocked.text
        assert bundle.context.markdown_calls == 2


def test_preview_rate_limit_uses_forwarded_ip_when_enabled(tmp_path):
    with launch_client(tmp_path, preview_rate_limit=1, trust_proxy_headers=True) as bundle:
        first = bundle.client.post(
            "/preview",
            data={"url": TEST_URL},
            headers={"X-Forwarded-For": "203.0.113.10"},
            follow_redirects=False,
        )
        assert first.status_code == 303
        blocked = bundle.client.post(
            "/preview",
            data={"url": TEST_URL},
            headers={"X-Forwarded-For": "203.0.113.10"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
        other = bundle.client.post(
            "/preview",
            data={"url": TEST_URL},
            headers={"X-Forwarded-For": "203.0.113.11"},
            follow_redirects=False,
        )
        assert other.status_code == 303


def test_preview_rejects_private_and_local_urls_without_scraping(tmp_path):
    with launch_client(tmp_path, preview_rate_limit=10) as bundle:
        for url in ("http://127.0.0.1/", "http://localhost/", "http://192.168.1.2/"):
            response = bundle.client.post("/preview", data={"url": url}, follow_redirects=False)
            assert response.status_code == 400
            assert "Local and private addresses are not allowed." in response.text
        empty = bundle.client.post("/preview", data={"url": ""}, follow_redirects=False)
        assert empty.status_code == 400
        assert "Enter your product URL." in empty.text
        assert bundle.context.markdown_calls == 0


def test_preview_handles_scrape_errors(tmp_path):
    with launch_client(tmp_path) as bundle:
        bundle.context.fail_markdown = True
        response = bundle.client.post("/preview", data={"url": TEST_URL}, follow_redirects=False)
        assert response.status_code == 422
        assert "Could not read that page" in response.text
        assert bundle.context.markdown_calls == 1


def test_unknown_preview_is_404(tmp_path):
    with launch_client(tmp_path) as bundle:
        response = bundle.client.get("/preview/does-not-exist")
        assert response.status_code == 404
        assert "We could not find that page" in response.text
