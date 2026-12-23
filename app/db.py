"""Storage layer.

MongoStore is used with MongoDB Atlas in production. MemoryStore is used for
local runs without a database and for the automated tests.
"""
from __future__ import annotations

import copy
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import gridfs
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.errors import PyMongoError


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


class MemoryStore:
    """In-memory store with the same interface as MongoStore."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._previews: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, dict[str, Any]] = {}
        self._packs: dict[str, dict[str, Any]] = {}
        self._webhooks: set[str] = set()
        self._screenshots: dict[str, tuple[bytes, str]] = {}
        self._quota: dict[str, dict[str, Any]] = {}

    # --- previews -------------------------------------------------------
    def save_preview(self, doc: dict[str, Any]) -> None:
        with self._lock:
            self._previews[doc["id"]] = copy.deepcopy(doc)

    def get_preview(self, preview_id: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._previews.get(preview_id))

    def update_preview(self, preview_id: str, fields: dict[str, Any]) -> None:
        with self._lock:
            doc = self._previews.get(preview_id)
            if doc is not None:
                doc.update(copy.deepcopy(fields))

    # --- orders ---------------------------------------------------------
    def create_order(self, doc: dict[str, Any]) -> None:
        with self._lock:
            self._orders[doc["id"]] = copy.deepcopy(doc)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._orders.get(order_id))

    def get_order_by_preview(self, preview_id: str) -> dict[str, Any] | None:
        with self._lock:
            matches = [o for o in self._orders.values() if o.get("preview_id") == preview_id]
            if not matches:
                return None
            matches.sort(key=lambda o: o.get("created_at", ""), reverse=True)
            return copy.deepcopy(matches[0])

    def get_order_by_payment(self, payment_id: str) -> dict[str, Any] | None:
        with self._lock:
            for order in self._orders.values():
                if order.get("payment_id") == payment_id:
                    return copy.deepcopy(order)
            return None

    def get_order_by_pack_token(self, pack_token: str) -> dict[str, Any] | None:
        with self._lock:
            for order in self._orders.values():
                if order.get("pack_token") == pack_token:
                    return copy.deepcopy(order)
            return None

    def update_order(self, order_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                return None
            order.update(copy.deepcopy(fields))
            return copy.deepcopy(order)

    def mark_order_paid(
        self,
        order_id: str,
        payment_id: str,
        amount_minor: int,
        amount: str,
        currency: str,
        date: str,
        webhook_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        with self._lock:
            # A payment ID belongs to one order only.
            for other in self._orders.values():
                if other.get("payment_id") == payment_id and other.get("id") != order_id:
                    return copy.deepcopy(other), False
            order = self._orders.get(order_id)
            if order is None:
                return None, False
            if order.get("status") == "paid":
                return copy.deepcopy(order), False
            order.update(
                {
                    "status": "paid",
                    "payment_id": payment_id,
                    "amount_minor": amount_minor,
                    "amount": amount,
                    "currency": currency,
                    "date": date,
                    "updated_at": utcnow_iso(),
                }
            )
            return copy.deepcopy(order), True

    def set_pack_status(
        self,
        order_id: str,
        pack_status: str,
        pack_token: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                return
            order["pack_status"] = pack_status
            order["error"] = error
            order["updated_at"] = utcnow_iso()
            if pack_token:
                order["pack_token"] = pack_token

    def begin_generation(self, order_id: str) -> bool:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                return False
            if order.get("status") != "paid":
                return False
            if order.get("pack_status") not in ("pending", "failed"):
                return False
            order["pack_status"] = "generating"
            order["error"] = None
            order["updated_at"] = utcnow_iso()
            return True

    def list_orders(self) -> list[dict[str, Any]]:
        with self._lock:
            orders = [copy.deepcopy(o) for o in self._orders.values()]
            orders.sort(key=lambda o: o.get("created_at", ""), reverse=True)
            return orders

    # --- packs and screenshots -----------------------------------------
    def save_pack(self, token: str, doc: dict[str, Any]) -> None:
        with self._lock:
            stored = copy.deepcopy(doc)
            stored["id"] = token
            self._packs[token] = stored

    def get_pack(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._packs.get(token))

    def save_screenshot(self, order_id: str, data: bytes, content_type: str) -> None:
        with self._lock:
            self._screenshots[order_id] = (bytes(data), content_type)

    def get_screenshot(self, order_id: str) -> tuple[bytes, str] | None:
        with self._lock:
            return self._screenshots.get(order_id)

    # --- webhooks -------------------------------------------------------
    def claim_webhook(self, webhook_id: str, event_type: str) -> bool:
        with self._lock:
            if webhook_id in self._webhooks:
                return False
            self._webhooks.add(webhook_id)
            return True

    def release_webhook(self, webhook_id: str) -> None:
        with self._lock:
            self._webhooks.discard(webhook_id)

    # --- rate limits ----------------------------------------------------
    def consume_preview_quota(self, quota_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        window = int(now // window_seconds)
        key = f"{quota_key}:{window}"
        with self._lock:
            # Drop expired windows so the dict does not grow forever.
            for old_key in [k for k, v in self._quota.items() if v["expires"] <= now]:
                self._quota.pop(old_key, None)
            entry = self._quota.setdefault(key, {"count": 0, "expires": now + window_seconds * 2})
            entry["count"] += 1
            count = entry["count"]
        retry_after = max(1, window_seconds - int(now % window_seconds))
        return count <= limit, retry_after

    def ensure_indexes(self) -> None:  # pragma: no cover - no-op for memory
        return None

    def close(self) -> None:  # pragma: no cover - no-op for memory
        return None


class MongoStore:
    """MongoDB Atlas store."""

    def __init__(self, uri: str, db_name: str = "launchpack") -> None:
        self.client = MongoClient(uri, serverSelectionTimeoutMS=8000, tz_aware=True)
        self.db = self.client[db_name]
        self.previews = self.db["previews"]
        self.orders = self.db["orders"]
        self.packs = self.db["packs"]
        self.webhook_events = self.db["webhook_events"]
        self.rate_limits = self.db["rate_limits"]
        self.fs = gridfs.GridFS(self.db, collection="screenshots")

    def ensure_indexes(self) -> None:
        self.db.command("ping")
        self.orders.create_index("preview_id")
        self.orders.create_index(
            "payment_id",
            unique=True,
            partialFilterExpression={"payment_id": {"$type": "string"}},
        )
        self.orders.create_index(
            "pack_token",
            unique=True,
            partialFilterExpression={"pack_token": {"$type": "string"}},
        )
        self.rate_limits.create_index("expires_at", expireAfterSeconds=0)

    def close(self) -> None:
        self.client.close()

    # --- previews -------------------------------------------------------
    def save_preview(self, doc: dict[str, Any]) -> None:
        stored = {k: v for k, v in copy.deepcopy(doc).items() if k != "_id"}
        stored["_id"] = doc["id"]
        self.previews.insert_one(stored)

    def get_preview(self, preview_id: str) -> dict[str, Any] | None:
        return _clean(self.previews.find_one({"_id": preview_id}))

    def update_preview(self, preview_id: str, fields: dict[str, Any]) -> None:
        self.previews.update_one({"_id": preview_id}, {"$set": fields})

    # --- orders ---------------------------------------------------------
    def create_order(self, doc: dict[str, Any]) -> None:
        stored = {k: v for k, v in copy.deepcopy(doc).items() if k != "_id"}
        stored["_id"] = doc["id"]
        self.orders.insert_one(stored)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        return _clean(self.orders.find_one({"_id": order_id}))

    def get_order_by_preview(self, preview_id: str) -> dict[str, Any] | None:
        return _clean(self.orders.find_one({"preview_id": preview_id}, sort=[("created_at", -1)]))

    def get_order_by_payment(self, payment_id: str) -> dict[str, Any] | None:
        return _clean(self.orders.find_one({"payment_id": payment_id}))

    def get_order_by_pack_token(self, pack_token: str) -> dict[str, Any] | None:
        return _clean(self.orders.find_one({"pack_token": pack_token}))

    def update_order(self, order_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        return _clean(
            self.orders.find_one_and_update(
                {"_id": order_id}, {"$set": fields}, return_document=ReturnDocument.AFTER
            )
        )

    def mark_order_paid(
        self,
        order_id: str,
        payment_id: str,
        amount_minor: int,
        amount: str,
        currency: str,
        date: str,
        webhook_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        update = {
            "$set": {
                "status": "paid",
                "payment_id": payment_id,
                "amount_minor": amount_minor,
                "amount": amount,
                "currency": currency,
                "date": date,
                "updated_at": utcnow_iso(),
            }
        }
        try:
            updated = self.orders.find_one_and_update(
                {"_id": order_id, "status": {"$ne": "paid"}},
                update,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            existing = self.orders.find_one({"payment_id": payment_id})
            return _clean(existing), False
        if updated is not None:
            return _clean(updated), True
        existing = self.orders.find_one({"_id": order_id})
        return _clean(existing), False

    def set_pack_status(
        self,
        order_id: str,
        pack_status: str,
        pack_token: str | None = None,
        error: str | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "pack_status": pack_status,
            "error": error,
            "updated_at": utcnow_iso(),
        }
        if pack_token:
            fields["pack_token"] = pack_token
        self.orders.update_one({"_id": order_id}, {"$set": fields})

    def begin_generation(self, order_id: str) -> bool:
        updated = self.orders.find_one_and_update(
            {
                "_id": order_id,
                "status": "paid",
                "pack_status": {"$in": ["pending", "failed"]},
            },
            {
                "$set": {
                    "pack_status": "generating",
                    "error": None,
                    "updated_at": utcnow_iso(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return updated is not None

    def list_orders(self) -> list[dict[str, Any]]:
        return [_clean(doc) for doc in self.orders.find({}).sort("created_at", -1)]

    # --- packs and screenshots -----------------------------------------
    def save_pack(self, token: str, doc: dict[str, Any]) -> None:
        stored = {k: v for k, v in copy.deepcopy(doc).items() if k != "_id"}
        stored["_id"] = token
        self.packs.replace_one({"_id": token}, stored, upsert=True)

    def get_pack(self, token: str) -> dict[str, Any] | None:
        return _clean(self.packs.find_one({"_id": token}))

    def save_screenshot(self, order_id: str, data: bytes, content_type: str) -> None:
        for item in self.fs.find({"filename": order_id}):
            try:
                self.fs.delete(item._id)
            except PyMongoError:
                pass
        self.fs.put(bytes(data), filename=order_id, content_type=content_type)

    def get_screenshot(self, order_id: str) -> tuple[bytes, str] | None:
        item = self.fs.find_one({"filename": order_id})
        if item is None:
            return None
        return item.read(), str(item.content_type or "image/png")

    # --- webhooks -------------------------------------------------------
    def claim_webhook(self, webhook_id: str, event_type: str) -> bool:
        try:
            self.webhook_events.insert_one(
                {"_id": webhook_id, "type": event_type, "processed_at": utcnow_iso()}
            )
            return True
        except DuplicateKeyError:
            return False

    def release_webhook(self, webhook_id: str) -> None:
        self.webhook_events.delete_one({"_id": webhook_id})

    # --- rate limits ----------------------------------------------------
    def consume_preview_quota(self, quota_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        window = int(now // window_seconds)
        key = f"{quota_key}:{window}"
        expires = datetime.now(timezone.utc) + timedelta(seconds=window_seconds * 2)
        doc = self.rate_limits.find_one_and_update(
            {"_id": key},
            {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": expires}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        count = int(doc.get("count", 1))
        retry_after = max(1, window_seconds - int(now % window_seconds))
        return count <= limit, retry_after
