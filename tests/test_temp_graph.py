import time
import unittest

from labdash.history import History


class TempGraphTests(unittest.TestCase):
    def test_only_sensors_with_a_line(self):
        h = History(":memory:")
        now = int(time.time())
        h.conn.executemany("INSERT INTO samples VALUES (?,?,?,?,?)",
                           [(now - 3600, "temp", "cpu", 60.0, 0.0), (now, "temp", "cpu", 70.0, 0.0), (now, "temp", "gpu", 40.0, 0.0)])
        self.assertEqual(h.temp_graphs({"cpu": 1, "gpu": 1, "none": 1}), {"cpu": [60.0, 70.0]})
