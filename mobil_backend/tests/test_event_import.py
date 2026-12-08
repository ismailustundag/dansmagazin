import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import events


class FakeCursor:
    def __init__(self, existing=None, candidates=None):
        self.existing = existing
        self.candidates = candidates or []
        self.mode = ""
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "SELECT id, status" in sql and "source_ref" in sql:
            self.mode = "duplicate"
        elif "ABS(LEFT" in sql and "mobile_event_submissions" in sql:
            self.mode = "duplicate_candidates"
        elif "INSERT INTO mobile_event_submissions" in sql:
            self.mode = "insert"
        else:
            self.mode = "other"

    def fetchone(self):
        if self.mode == "duplicate":
            return self.existing
        if self.mode == "insert":
            return {"id": 321}
        return None

    def fetchall(self):
        if self.mode == "duplicate_candidates":
            return self.candidates
        return []


class FakeConnection:
    def __init__(self, existing=None, candidates=None):
        self.cur = FakeCursor(existing=existing, candidates=candidates)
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


class EventImportTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(events.admin_router)
        self.client = TestClient(app)
        self.payload = {
            "external_id": "instagram:123",
            "source_url": "https://www.instagram.com/p/example/",
            "event_name": "Abant Dance Festival",
            "description": "Dans festivali",
            "event_date": "2027-01-15",
            "end_at": "2027-01-17",
            "city": "Bolu",
            "country_code": "TR",
            "event_kind": "festival",
            "dance_styles": ["salsa", "bachata"],
            "status": "pending",
        }

    def test_import_creates_pending_event(self):
        conn = FakeConnection()
        with patch.object(events, "ADMIN_TOKEN", "admin-token"), patch.object(events, "db_conn", return_value=conn):
            response = self.client.post(
                "/admin/events/import",
                json=self.payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 321)
        self.assertEqual(response.json()["status"], "pending")
        self.assertFalse(response.json()["duplicate"])
        insert = next(params for sql, params in conn.cur.calls if "INSERT INTO mobile_event_submissions" in sql)
        self.assertEqual(insert[21], "pending")
        self.assertEqual(insert[26], "instagram")
        self.assertEqual(insert[27], "instagram:123")

    def test_import_stores_each_translation_in_its_language(self):
        conn = FakeConnection()
        payload = {
            **self.payload,
            "source_language": "en",
            "event_name": "Abant Dance Festival",
            "description": "A dance festival in Bolu.",
            "translations": {
                "tr": {"event_name": "Abant Dans Festivali", "description": "Bolu'da bir dans festivali."},
                "en": {"event_name": "Abant Dance Festival", "description": "A dance festival in Bolu."},
                "es": {"event_name": "Festival de Danza de Abant", "description": "Un festival de danza en Bolu."},
            },
        }
        with patch.object(events, "ADMIN_TOKEN", "admin-token"), patch.object(events, "db_conn", return_value=conn):
            response = self.client.post(
                "/admin/events/import",
                json=payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        translation_calls = [
            params
            for sql, params in conn.cur.calls
            if "INSERT INTO mobile_event_translations" in sql
        ]
        self.assertEqual({params[1] for params in translation_calls}, {"tr", "en", "es"})
        english = next(params for params in translation_calls if params[1] == "en")
        turkish = next(params for params in translation_calls if params[1] == "tr")
        self.assertEqual(english[3], "A dance festival in Bolu.")
        self.assertEqual(turkish[3], "Bolu'da bir dans festivali.")

    def test_duplicate_returns_existing_event(self):
        conn = FakeConnection(existing={"id": 42, "status": "pending"})
        with patch.object(events, "ADMIN_TOKEN", "admin-token"), patch.object(events, "db_conn", return_value=conn):
            response = self.client.post(
                "/admin/events/import",
                json=self.payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 42)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(any("INSERT INTO mobile_event_submissions" in sql for sql, _ in conn.cur.calls))
        duplicate_query = next((sql, params) for sql, params in conn.cur.calls if "SELECT id, status" in sql)
        self.assertIn("event_name", duplicate_query[0])
        self.assertEqual(duplicate_query[1][2], self.payload["event_name"])
        self.assertEqual(duplicate_query[1][3], self.payload["city"])
        self.assertEqual(duplicate_query[1][4], self.payload["event_date"])

    def test_duplicate_without_cover_is_backfilled(self):
        conn = FakeConnection(existing={"id": 42, "status": "approved", "cover_path": ""})
        payload = {
            **self.payload,
            "cover_image_url": "https://scontent.cdninstagram.com/example.jpg",
        }
        with (
            patch.object(events, "ADMIN_TOKEN", "admin-token"),
            patch.object(events, "db_conn", return_value=conn),
            patch.object(events, "_save_remote_event_cover", return_value="/tmp/example.jpg"),
        ):
            response = self.client.post(
                "/admin/events/import",
                json=payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        update = next((sql, params) for sql, params in conn.cur.calls if "SET cover_path" in sql)
        self.assertEqual(update[1], ("/tmp/example.jpg", 42))

    def test_similar_published_event_is_detected_as_duplicate(self):
        conn = FakeConnection(
            candidates=[
                {
                    "id": 42,
                    "status": "approved",
                    "cover_path": "/existing.jpg",
                    "event_name": "İzmir Dance Festival – Ephesus Edition",
                    "event_date": "2027-01-15T00:00:00+03:00",
                    "start_at": "",
                    "city": "Bolu",
                    "venue": "Festival Hotel",
                    "organizer_name": "Abant Dance",
                }
            ]
        )
        payload = {
            **self.payload,
            "event_name": "Izmir Dance Festival Ephesus Edition 2027",
            "venue": "Festival Hotel",
            "organizer_name": "Abant Dance",
        }
        with patch.object(events, "ADMIN_TOKEN", "admin-token"), patch.object(events, "db_conn", return_value=conn):
            response = self.client.post(
                "/admin/events/import",
                json=payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 42)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(any("INSERT INTO mobile_event_submissions" in sql for sql, _ in conn.cur.calls))

    def test_similar_name_in_different_city_is_not_duplicate(self):
        conn = FakeConnection(
            candidates=[
                {
                    "id": 42,
                    "status": "approved",
                    "cover_path": "",
                    "event_name": "Abant Dance Festival",
                    "event_date": "2027-01-15",
                    "start_at": "",
                    "city": "İstanbul",
                    "venue": "Festival Hotel",
                    "organizer_name": "Abant Dance",
                }
            ]
        )
        with patch.object(events, "ADMIN_TOKEN", "admin-token"), patch.object(events, "db_conn", return_value=conn):
            response = self.client.post(
                "/admin/events/import",
                json=self.payload,
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["duplicate"])

    def test_remote_cover_host_validation(self):
        self.assertTrue(events._is_allowed_remote_event_cover_url("https://scontent.cdninstagram.com/a.jpg"))
        self.assertTrue(events._is_allowed_remote_event_cover_url("https://scontent.xx.fbcdn.net/a.jpg"))
        self.assertFalse(events._is_allowed_remote_event_cover_url("http://scontent.cdninstagram.com/a.jpg"))
        self.assertFalse(events._is_allowed_remote_event_cover_url("https://cdninstagram.com.example.org/a.jpg"))

    def test_past_event_is_rejected(self):
        with patch.object(events, "ADMIN_TOKEN", "admin-token"):
            response = self.client.post(
                "/admin/events/import",
                json={**self.payload, "event_date": "2020-01-01"},
                headers={"X-Admin-Token": "admin-token"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Geçmiş", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
