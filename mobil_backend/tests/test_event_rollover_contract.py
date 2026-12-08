import ast
import unittest
from pathlib import Path


EVENTS_SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "events.py"


class EventRolloverContractTests(unittest.TestCase):
    def _rollover_source(self):
        source = EVENTS_SOURCE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        rollover = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_rollover_and_expire_events"
        )
        return ast.get_source_segment(source, rollover) or ""

    def test_rollover_is_serialized_before_rows_are_loaded(self):
        function_source = self._rollover_source()

        lock_position = function_source.find("pg_advisory_xact_lock")
        load_position = function_source.find("FROM mobile_event_submissions")

        self.assertGreaterEqual(lock_position, 0)
        self.assertGreater(load_position, lock_position)

    def test_rollover_does_not_exclude_woo_linked_events(self):
        function_source = self._rollover_source()

        self.assertNotIn("source_type,'') <> 'woo'", function_source)

    def test_rollover_deactivates_the_linked_live_event_before_expiring(self):
        function_source = self._rollover_source()
        deactivate_position = function_source.rfind("_ensure_live_event_state(conn, int(r[\"id\"]), activate=False)")
        expire_position = function_source.rfind("UPDATE mobile_event_submissions SET status='expired'")

        self.assertGreaterEqual(deactivate_position, 0)
        self.assertGreater(expire_position, deactivate_position)


if __name__ == "__main__":
    unittest.main()
