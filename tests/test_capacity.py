import unittest

from labdash import backups, capacity, timeline

GB = 1073741824
NODE = {"name": "pve", "online": True, "mem_total": 16 * GB, "mem_used": 8 * GB, "disk_total": 500 * GB,
        "disk_used": 200 * GB, "swap_total": 8 * GB, "swap_used": GB}


class CapacityTests(unittest.TestCase):
    def verdict(self, node=None, ram=2, disk=8, guests=()):
        return capacity.fit([{**NODE, **(node or {})}], list(guests), ram, disk)[0]

    def test_fits_with_room(self):
        v = self.verdict()
        self.assertEqual(v["verdict"], "ok")
        self.assertEqual(v["ram_free_gb"], 5.6)

    def test_tight_near_the_ram_limit(self):
        self.assertEqual(self.verdict(ram=5)["verdict"], "tight")

    def test_no_when_ram_would_exceed_the_limit(self):
        v = self.verdict(ram=8)
        self.assertEqual(v["verdict"], "no")
        self.assertIn("RAM would reach", v["reasons"][0])

    def test_a_swapping_node_is_full_whatever_ram_says(self):
        v = self.verdict(node={"swap_used": 7 * GB})
        self.assertEqual(v["verdict"], "no")
        self.assertTrue(any("swap" in r for r in v["reasons"]))

    def test_storage_limit(self):
        self.assertEqual(self.verdict(disk=300)["verdict"], "no")

    def test_promised_memory_makes_it_tight(self):
        guests = [{"node": "pve", "running": True, "mem_total": 20 * GB}]
        self.assertEqual(self.verdict(ram=1, guests=guests)["verdict"], "tight")

    def test_offline_nodes_are_skipped_and_missing_figures_are_no(self):
        self.assertEqual(capacity.fit([{"name": "x", "online": False}], [], 1, 1), [])
        self.assertEqual(capacity.fit([{"name": "x", "online": True}], [], 1, 1)[0]["verdict"], "no")


class AboutTests(unittest.TestCase):
    ITEMS = [{"t": 3, "kind": "alert", "level": "bad", "title": "Stopped: Jellyfin (CT 102)", "text": ""},
             {"t": 2, "kind": "action", "level": "info", "title": "reboot jellyfin (102)", "text": "via the dashboard"},
             {"t": 1, "kind": "alert", "level": "bad", "title": "App down: Seerr", "text": "Two consecutive checks failed."}]

    def test_filters_case_insensitive_on_title_and_text(self):
        self.assertEqual([i["t"] for i in timeline.about(self.ITEMS, "JELLYFIN")], [3, 2])
        self.assertEqual([i["t"] for i in timeline.about(self.ITEMS, "dashboard")], [2])
        self.assertEqual(timeline.about(self.ITEMS, ""), self.ITEMS)


class OffsiteTests(unittest.TestCase):
    NOW = 1_000_000_000
    GUESTS = [{"id": 1, "name": "a", "running": True}, {"id": 2, "name": "b", "running": True}, {"id": 3, "name": "c", "running": True}]

    def items(self):
        return {"items": [
            {"guest": 1, "time": self.NOW - 3600, "size": 10, "node": "pve", "storage": "local"},
            {"guest": 1, "time": self.NOW - 7200, "size": 10, "node": "pve", "storage": "backupnode-backup"},
            {"guest": 2, "time": self.NOW - 3600, "size": 10, "node": "pve", "storage": "local"},
            {"guest": 3, "time": self.NOW - 20 * 86400, "size": 10, "node": "pve", "storage": "backupnode-backup"},
        ], "errors": []}

    def test_rows_and_advice(self):
        out = backups.overview(self.items(), self.GUESTS, now=self.NOW, offsite=["backupnode-backup"])
        rows = {r["id"]: r for r in out["rows"]}
        self.assertEqual(rows[1]["offsite"], self.NOW - 7200)
        self.assertIsNone(rows[2]["offsite"])
        advice = " ".join(out["advice"])
        self.assertIn("b (2)", advice)          # no offsite copy at all
        self.assertIn("c (3)", advice)          # offsite copy too old
        self.assertNotIn("a (1)", advice.split("for:")[-1])

    def test_silent_without_configuration(self):
        out = backups.overview(self.items(), self.GUESTS, now=self.NOW)
        self.assertFalse(any("outside this node" in a for a in out["advice"]))


if __name__ == "__main__":
    unittest.main()
