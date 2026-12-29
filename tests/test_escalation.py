import time
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts, parse_dependencies
from labdash.alertsettings import AlertSettings


def make(cfg=None):
    sent = []
    notifier = SimpleNamespace(send=lambda title, *a, **k: sent.append(title), enabled=True, notify_start=False)
    return Alerts(notifier, cfg or {}, None, AlertSettings(None)), sent


class EscalationTests(unittest.TestCase):
    def test_open_problem_is_repeated_then_stops(self):
        a, sent = make({"alerts": {"escalate_minutes": 30, "escalate_repeat_minutes": 60, "escalate_max": 2}})
        a.send("App down: Jellyfin", "", "bad", keys=("app:Media|Jellyfin",))
        t0 = time.time()
        a.escalate(t0 + 29 * 60)
        self.assertEqual(sent, ["App down: Jellyfin"])
        a.escalate(t0 + 31 * 60)
        self.assertEqual(sent[-1], "Still unresolved: App down: Jellyfin")
        a.escalate(t0 + 60 * 60)                       # 29 min after the first repeat: not yet
        self.assertEqual(len(sent), 2)
        a.escalate(t0 + 95 * 60)
        self.assertEqual(len(sent), 3)
        a.escalate(t0 + 300 * 60)                      # max reached: silent
        self.assertEqual(len(sent), 3)

    def test_recovery_ends_the_escalation(self):
        a, sent = make()
        a.send("Website problem: x", "", "bad", keys=("site:x",))
        a.send("Website OK again: x", "", "ok", keys=("site:x",))
        a.escalate(time.time() + 3600)
        self.assertEqual(len(sent), 2)

    def test_one_off_failures_are_not_escalated(self):
        a, sent = make()
        a.send("Backup failed", "", "bad", keys=())
        a.escalate(time.time() + 7200)
        self.assertEqual(sent, ["Backup failed"])

    def test_maintenance_holds_escalation(self):
        a, sent = make()
        a.send("Job problem: j", "", "bad", keys=("beat:j",))
        a.settings.set_maintenance(120)
        a.escalate(time.time() + 3600)
        self.assertEqual(sent, ["Job problem: j"])      # the original went out; no repeat during maintenance


class DependencyTests(unittest.TestCase):
    CFG = {"dependencies": [{"root": 112, "dependents": ["Jellyfin", "*"]}]}

    def test_parse(self):
        self.assertEqual(parse_dependencies([{"root": "112", "dependents": ["a", None]}, {"root": "x"}, {"dependents": ["b"]}, {"root": 1}]),
                         {112: {"a"}})
        self.assertEqual(parse_dependencies(None), {})

    def stop_root(self, a):
        a.state["guest:112"] = False
        a.guest_names[112] = "nginxproxymanager"

    def test_apps_are_muted_while_the_root_is_down_and_their_recovery_too(self):
        a, sent = make(self.CFG)
        self.stop_root(a)
        a.send("App down: Seerr", "", "bad", keys=("app:Media|Seerr", "guest:125"))
        self.assertEqual(sent, [])
        a.state["guest:112"] = True
        a.send("App recovered: Seerr", "", "ok", keys=("app:Media|Seerr", "guest:125"))
        self.assertEqual(sent, [])                         # never announced, so no recovery either

    def test_alerts_flow_when_the_root_is_up(self):
        a, sent = make(self.CFG)
        a.state["guest:112"] = True
        a.send("App down: Seerr", "", "bad", keys=("app:Media|Seerr",))
        self.assertEqual(sent, ["App down: Seerr"])

    def test_wildcard_only_covers_apps_and_services(self):
        a, sent = make(self.CFG)
        self.stop_root(a)
        a.send("Website problem: example.com", "", "bad", keys=("site:example.com",))
        self.assertEqual(sent, ["Website problem: example.com"])

    def test_the_root_itself_is_always_reported_and_names_the_dependents(self):
        a, sent = make(self.CFG)
        a.ready = True
        a.state["guest:112"] = True
        a._guests({"guests": [{"id": 112, "name": "nginxproxymanager", "type": "CT", "node": "pve", "running": False}]})
        self.assertEqual(len(sent), 1)
        self.assertIn("Stopped", sent[0])


class WeeklyTests(unittest.TestCase):
    def test_due_once_on_the_right_day(self):
        s = AlertSettings(None)
        monday_0830 = time.mktime((2026, 12, 21, 8, 30, 0, 0, 0, -1))
        self.assertFalse(s.weekly_due(1, "08:00", monday_0830))     # Tuesday wanted
        self.assertFalse(s.weekly_due(0, "09:30", monday_0830))     # not yet
        self.assertTrue(s.weekly_due(0, "08:00", monday_0830))
        self.assertFalse(s.weekly_due(0, "08:00", monday_0830 + 60))
        self.assertFalse(s.weekly_due(0, "nonsense", monday_0830))

    def test_report_text(self):
        a, sent = make({"weekly_report": {"enabled": True}})
        a.weekly_extra = lambda: {"uptime": {"site:x": {"d7": 98.5}, "site:y": {"d7": 100}},
                                  "updates": [{"name": "Vaultwarden", "behind": True, "latest": "1.37.5"}],
                                  "beats": [{"name": "cve-backup", "state": "late"}]}
        text = a.weekly_text({"guests": [], "nodes": []}, None, [])
        self.assertIn("x 98.5%", text)
        self.assertNotIn("y 100", text)
        self.assertIn("Vaultwarden 1.37.5", text)
        self.assertIn("cve-backup", text)

    def test_tick_sends_the_report_once(self):
        a, sent = make({"weekly_report": {"enabled": True, "day": "monday", "time": "08:00"}})
        t = time.mktime((2026, 12, 21, 8, 10, 0, 0, 0, -1))
        summary = {"guests": [], "nodes": []}
        a.tick(summary, None, [], t)
        a.tick(summary, None, [], t + 60)
        self.assertEqual(sent.count("Weekly report"), 1)


if __name__ == "__main__":
    unittest.main()
