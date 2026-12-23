from __future__ import annotations

import base64
import csv
import io

from conftest import TEST_URL, buy_pack, launch_client


def _auth(username: str = "admin", password: str = "admin-secret") -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_admin_pages_require_password_and_csv_has_order_fields(tmp_path):
    with launch_client(tmp_path) as bundle:
        info = buy_pack(bundle)

        no_auth = bundle.client.get("/admin")
        assert no_auth.status_code == 401
        assert no_auth.headers["www-authenticate"].startswith("Basic")
        assert bundle.client.get("/admin", headers=_auth(password="wrong")).status_code == 401
        assert bundle.client.get("/admin/orders.csv").status_code == 401

        page = bundle.client.get("/admin", headers=_auth())
        assert page.status_code == 200
        assert "Orders" in page.text
        assert info["order_id"] in page.text
        assert TEST_URL in page.text
        assert "pay_test_123" in page.text

        csv_response = bundle.client.get("/admin/orders.csv", headers=_auth())
        assert csv_response.status_code == 200
        assert csv_response.headers["content-type"].startswith("text/csv")
        assert "attachment" in csv_response.headers["content-disposition"]

        rows = list(csv.reader(io.StringIO(csv_response.text)))
        assert rows[0] == [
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
        assert len(rows) == 2
        row = dict(zip(rows[0], rows[1]))
        assert row["order_id"] == info["order_id"]
        assert row["date"] == "2026-12-23T10:00:00Z"
        assert row["amount"] == "8.00"
        assert row["currency"] == "USD"
        assert row["status"] == "paid"
        assert row["pack_status"] == "ready"
        assert row["payment_id"] == "pay_test_123"
        assert row["product_url"] == TEST_URL
        assert row["preview_id"] == info["preview_id"]
        assert info["token"] not in csv_response.text


def test_admin_export_is_disabled_without_password(tmp_path):
    with launch_client(tmp_path, admin_password="") as bundle:
        assert bundle.client.get("/admin").status_code == 503
        assert bundle.client.get("/admin/orders.csv").status_code == 503
