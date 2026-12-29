import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.history import History


def make(cfg=None, history=None, controllable=True):
    sent = []
    n = SimpleNamespace(send=lambda title, text="", *a, **k: sent.append((title, text)), enabled=True, notify_start=False)
    a = Alerts(n, cfg or {}, history, AlertSettings(None))
    a.guest_names = {102: "jellyfin"}
    a.controllable = lambda gid: controllable
    return a, sent


APP = {"id": "jf", "name": "Jellyfin", "guest": 102, "ok": False}


class HealTests(unittest.TestCase):
    def heal_alerts(self, **kw):
        a, sent = make({"autoheal": {"enabled": True, "after_failures": 3, **kw}})
        calls = []
        a.heal = lambda gid: calls.append(gid) or None
        a.apps_ready = True
        return a, sent, calls

    def test_off_by_default(self):
        a, sent = make()
        a.heal = lambda gid: self.fail("must not run")
        a.apps_ready = True
        for _ in range(6):
            a.evaluate_apps([APP])

    def test_dry_run_is_the_default_and_does_nothing(self):
        a, sent, calls = self.heal_alerts()
        for _ in range(5):
            a.evaluate_apps([APP])
        self.assertEqual(calls, [])
        self.assertIn("Auto-heal would restart jellyfin", [t for t, _ in sent])

    def test_dry_run_never_claims_to_give_up(self):
        a, sent, calls = self.heal_alerts(max_per_hour=1)
        for i in range(8):
            a._autoheal(APP, 9, now=1000 + i * 700)
        self.assertEqual([t for t, _ in sent if "gave up" in t], [])
        self.assertLessEqual(len([t for t, _ in sent]), 3)     # once an hour, not every check

    def test_alerts_about_the_container_being_updated_are_muted(self):
        n = SimpleNamespace(send=lambda *a, **k: self.fail("must be muted"), enabled=True, notify_start=False)
        a = Alerts(n, {}, None, AlertSettings(None))
        a.safe_active = lambda: "126"
        a.send("Stopped: tools (CT 126)", "", "bad", keys=("guest:126",))
        sent = []
        n2 = SimpleNamespace(send=lambda title, text="", *x, **k: sent.append(title), enabled=True, notify_start=False)
        b = Alerts(n2, {}, None, AlertSettings(None))
        b.safe_active = lambda: "126"
        b.send("Stopped: docker (CT 107)", "", "bad", keys=("guest:107",))
        self.assertEqual(sent, ["Stopped: docker (CT 107)"])

    def test_restarts_after_failures_then_waits(self):
        a, sent, calls = self.heal_alerts(dry_run=False)
        a.evaluate_apps([APP])
        a.evaluate_apps([APP])
        self.assertEqual(calls, [])                           # only two failures so far
        a.evaluate_apps([APP])
        self.assertEqual(calls, [102])
        for _ in range(5):
            a.evaluate_apps([APP])
        self.assertEqual(calls, [102])                        # 10 minutes between restarts
        self.assertIn("Auto-heal restarted jellyfin", [t for t, _ in sent])

    def test_limit_per_hour_and_protected(self):
        a, sent, calls = self.heal_alerts(dry_run=False, max_per_hour=1)
        a._autoheal(APP, 3, now=1000)
        a._autoheal(APP, 9, now=1000 + 700)
        self.assertEqual(calls, [102])
        self.assertIn("Auto-heal gave up on jellyfin", [t for t, _ in sent])
        b, bsent = make({"autoheal": {"enabled": True, "dry_run": False}}, controllable=False)
        b.heal = lambda gid: self.fail("protected")
        b._autoheal(APP, 9)

    def test_only_listed_apps_and_error_reported(self):
        a, sent, calls = self.heal_alerts(dry_run=False, apps=["other"])
        a._autoheal(APP, 9)
        self.assertEqual(calls, [])
        b, bsent, _ = self.heal_alerts(dry_run=False)
        b.heal = lambda gid: "action not allowed"
        b._autoheal(APP, 9)
        self.assertEqual(bsent[0][0], "Auto-heal could not restart jellyfin")


class MonthlyTests(unittest.TestCase):
    def test_monthly_due_once_a_month(self):
        s = AlertSettings(None)
        t = time.mktime((2026, 12, 1, 8, 10, 0, 0, 0, -1))
        self.assertFalse(s.monthly_due(1, "08:00", t - 86400))
        self.assertTrue(s.monthly_due(1, "08:00", t))
        self.assertFalse(s.monthly_due(1, "08:00", t + 60))
        self.assertTrue(s.monthly_due(1, "08:00", t + 31 * 86400 - 3600 * 0))   # next month, same day-of-month rule
        self.assertFalse(s.monthly_due(31, "08:00", t))

    def test_report_text(self):
        h = History(":memory:")
        now = time.time()
        for title, dt in (("App down: Jellyfin", 5 * 86400), ("App recovered: Jellyfin", 5 * 86400 - 1800), ("Docker container x is unhealthy", 3600),
                          ("Docker container y is unhealthy", 7200), ("Labdash updated: 2.19.1 to 2.20.0", 100)):
            h.conn.execute("INSERT INTO events VALUES (?,?,?,?)", (int(now - dt), "bad" if "down" in title else "warn" if "Docker" in title else "info", title, ""))
        a, _ = make({}, history=h)
        a.weekly_extra = lambda: {"uptime": {"app:jf": {"d30": 99.5}, "app:x": {"d30": 100.0}}}
        text = a.monthly_text({"nodes": [], "guests": []}, None, [{"id": "app:jf", "name": "Jellyfin", "ok": True}], now)
        self.assertIn("Jellyfin 99.5%", text)
        self.assertIn("Services at 100%: 1 of 2", text)
        self.assertIn("Outages: 1, longest Jellyfin for 30 min", text)
        self.assertIn("Noisiest alerts: Docker container", text)
        self.assertIn("Labdash updates installed: 1", text)


if __name__ == "__main__":
    unittest.main()
