import os
import tempfile
import unittest
from unittest import mock

from labdash import timeline
from labdash.history import History


class MergeTests(unittest.TestCase):
    def test_merge_orders_newest_first_and_labels_kinds(self):
        events = [{"t": 100, "level": "bad", "title": "Site down", "text": "x"},
                  {"t": 300, "level": "system", "title": "Labdash updated: 2.8.4 to 2.9.0", "text": ""}]
        actions = [{"ts": 200, "source": "the dashboard", "action": "reboot", "target": "jellyfin (102)", "ok": 1, "detail": ""},
                   {"ts": 250, "source": "Telegram", "action": "stop", "target": "x (1)", "ok": 0, "detail": "denied"}]
        out = timeline.merge(events, actions)
        self.assertEqual([i["t"] for i in out], [300, 250, 200, 100])
        self.assertEqual([i["kind"] for i in out], ["system", "action", "action", "alert"])
        self.assertEqual(out[1]["level"], "bad")
        self.assertIn("failed", out[1]["title"])
        self.assertEqual(out[2]["title"], "reboot jellyfin (102)")
        self.assertEqual(out[0]["level"], "info")

    def test_limit_and_empty(self):
        self.assertEqual(timeline.merge(None, None), [])
        many = [{"t": i, "level": "info", "title": str(i), "text": ""} for i in range(10)]
        self.assertEqual(len(timeline.merge(many, [], limit=4)), 4)


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "last_version.txt")
        self.history = mock.Mock()

    def test_first_start_stores_without_event(self):
        self.assertFalse(timeline.record_version(self.history, self.path, "2.9.0"))
        self.history.add_event.assert_not_called()
        self.assertEqual(open(self.path).read(), "2.9.0")

    def test_update_writes_one_event(self):
        timeline.record_version(self.history, self.path, "2.8.4")
        self.assertTrue(timeline.record_version(self.history, self.path, "2.9.0"))
        self.history.add_event.assert_called_once_with("Labdash updated: 2.8.4 to 2.9.0", "", "system")
        self.assertFalse(timeline.record_version(self.history, self.path, "2.9.0"))
        self.assertEqual(self.history.add_event.call_count, 1)

    def test_real_history_keeps_the_system_event(self):
        h = History(path=":memory:")
        timeline.record_version(h, self.path, "1.0")
        timeline.record_version(h, self.path, "1.1")
        ev = h.events()
        self.assertEqual((ev[0]["level"], ev[0]["title"]), ("system", "Labdash updated: 1.0 to 1.1"))


if __name__ == "__main__":
    unittest.main()
