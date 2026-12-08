import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import news


class FakeCursor:
    def __init__(self, *, existing=None, target_status="pending", target_external_id="google-alert:123"):
        self.existing = existing
        self.target_status = target_status
        self.target_external_id = target_external_id
        self.mode = ""
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "FROM accounts" in sql:
            self.mode = "actor"
        elif "FOR UPDATE" in sql and "mobile_news_submissions" in sql:
            self.mode = "target"
        elif "SELECT id, status" in sql and "external_id" in sql:
            self.mode = "duplicate"
        elif "INSERT INTO mobile_news_submissions" in sql:
            self.mode = "insert"
        elif "UPDATE mobile_news_submissions" in sql:
            self.mode = "update"

    def fetchone(self):
        if self.mode == "actor":
            return {"account_id": 7, "name": "Importer", "email": "admin@example.com", "role": "super_admin"}
        if self.mode == "duplicate":
            return self.existing
        if self.mode == "target":
            return {
                "id": 123,
                "status": self.target_status,
                "external_id": self.target_external_id,
                "cover_path": "",
                "cover_source_url": "",
                "wp_post_id": 500000123,
                "submitter_name": "Importer",
            }
        if self.mode == "insert":
            return {"id": 123, "status": "pending"}
        if self.mode == "update":
            return {"id": 123, "status": "approved" if self.target_status == "approved" else "pending"}
        return None


class FakeConnection:
    def __init__(self, *, existing=None, target_status="pending", target_external_id="google-alert:123"):
        self.cur = FakeCursor(existing=existing, target_status=target_status, target_external_id=target_external_id)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        return None


class NewsImportTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(news.router)
        self.client = TestClient(self.app)
        self.base_payload = {
            "external_id": "google-alert:123",
            "source_url": "https://example.com/dance/story",
            "source_language": "en",
            "title_tr": "Dans haberi",
            "body_tr": "Bu metin Turkce zorunlu haber icerigidir.",
            "title_en": "Dance news",
            "body_en": "English article body.",
            "title_es": "",
            "body_es": "",
            "status": "pending",
        }

    def test_json_import_is_pending_and_falls_back_to_turkish(self):
        conn = FakeConnection()
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), patch.object(news, "_db_conn", return_value=conn):
            response = self.client.post(
                "/news/import",
                json=self.base_payload,
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["id"], 123)
        self.assertFalse(response.json()["duplicate"])
        insert = next(params for sql, params in conn.cur.calls if "INSERT INTO mobile_news_submissions" in sql)
        translations = json.loads(insert[5])
        self.assertEqual(translations["es"]["title"], self.base_payload["title_tr"])
        self.assertEqual(translations["es"]["body_text"], self.base_payload["body_tr"])
        self.assertEqual(conn.commits, 1)

    def test_repeated_external_id_or_source_url_returns_existing_item(self):
        conn = FakeConnection(existing={"id": 44, "status": "draft"})
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), patch.object(news, "_db_conn", return_value=conn):
            response = self.client.post(
                "/news/import",
                json=self.base_payload,
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 44)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(any("INSERT INTO mobile_news_submissions" in sql for sql, _ in conn.cur.calls))

    def test_turkish_content_is_required(self):
        payload = {**self.base_payload, "title_tr": "", "body_tr": ""}
        response = self.client.post(
            "/news/import",
            json=payload,
            headers={"Authorization": "Bearer service-token"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("title_tr", response.json()["detail"])

    def test_private_remote_image_host_is_rejected(self):
        with patch.object(news.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(HTTPException) as raised:
                news._assert_public_remote_host("https://images.example.com/cover.jpg")
        self.assertEqual(raised.exception.status_code, 400)

    def test_multipart_cover_is_forwarded_to_safe_image_storage(self):
        conn = FakeConnection()
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), \
             patch.object(news, "_db_conn", return_value=conn), \
             patch.object(news, "_save_cover_bytes", return_value="/safe/news-cover.jpg") as save_cover:
            response = self.client.post(
                "/news/import",
                data=self.base_payload,
                files={"cover_image": ("cover.png", b"image-bytes", "image/png")},
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 201)
        save_cover.assert_called_once_with(b"image-bytes")
        insert = next(params for sql, params in conn.cur.calls if "INSERT INTO mobile_news_submissions" in sql)
        self.assertEqual(insert[10], "/safe/news-cover.jpg")

    def test_patch_updates_existing_pending_import(self):
        conn = FakeConnection(target_status="pending")
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), patch.object(news, "_db_conn", return_value=conn):
            response = self.client.patch(
                "/news/import/123",
                json=self.base_payload,
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 123)
        self.assertTrue(response.json()["updated"])
        self.assertTrue(any("UPDATE mobile_news_submissions" in sql for sql, _ in conn.cur.calls))
        self.assertEqual(conn.commits, 1)

    def test_patch_updates_approved_automation_news_and_republishes(self):
        conn = FakeConnection(target_status="approved")
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), \
             patch.object(news, "_db_conn", return_value=conn), \
             patch.object(news.static_news, "enabled", return_value=True), \
             patch.object(news.static_news, "publish") as publish:
            response = self.client.patch(
                "/news/import/123",
                json=self.base_payload,
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "approved")
        publish.assert_called_once()

    def test_patch_rejects_manually_approved_news(self):
        conn = FakeConnection(target_status="approved", target_external_id="manual-news-123")
        payload = {**self.base_payload, "external_id": "manual-news-123"}
        with patch.object(news, "NEWS_IMPORT_TOKEN", "service-token"), patch.object(news, "_db_conn", return_value=conn):
            response = self.client.patch(
                "/news/import/123",
                json=payload,
                headers={"Authorization": "Bearer service-token"},
            )
        self.assertEqual(response.status_code, 409)
        self.assertFalse(any("UPDATE mobile_news_submissions" in sql for sql, _ in conn.cur.calls))


if __name__ == "__main__":
    unittest.main()
