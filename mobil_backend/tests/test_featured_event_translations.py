import unittest

from app.routers import profile


class _Cursor:
    def __init__(self):
        self.query = ""
        self.values = None

    def execute(self, query, values=None):
        self.query = query
        self.values = values

    def fetchall(self):
        return []


class _Connection:
    def __init__(self):
        self.cur = _Cursor()

    def cursor(self):
        return self.cur


class FeaturedEventTranslationTests(unittest.TestCase):
    def test_requested_language_is_used_for_featured_event_lookup(self):
        conn = _Connection()

        self.assertEqual(profile._fetch_featured_events(conn, "EN-us"), [])

        self.assertEqual(conn.cur.values, ("en",))
        self.assertIn("mobile_event_translations requested_translation", conn.cur.query)
        self.assertIn("mobile_event_translations default_translation", conn.cur.query)

    def test_unsupported_language_falls_back_to_turkish(self):
        conn = _Connection()

        profile._fetch_featured_events(conn, "de")

        self.assertEqual(conn.cur.values, ("tr",))


if __name__ == "__main__":
    unittest.main()
