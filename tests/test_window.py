import unittest
from types import SimpleNamespace

from labdash.alertsettings import AlertSettings
from labdash.window import Window


class Rig:
    """A fake cluster: every reboot resets the uptime; ``stuck`` guests never come back."""

    def __init__(self, stuck=(), refuse=()):
        self.t = 1000.0
        self.up = {1: 5000, 2: 8000, 3: 100}
        self.running = {1: True, 2: True, 3: True}
        self.stuck, self.refuse = set(stuck), set(refuse)
        self.rebooted_at = {}
        self.calls, self.events = [], []
        self.settings = AlertSettings(None)
        self.history = SimpleNamespace(add_event=lambda title, text="", level="info": self.events.append(title))
        self.window = Window(self.run_power, self.guests, self.settings, self.history, protected=[3],
                             step_timeout=60, poll=5, sleep=self.sleep, clock=lambda: self.t, threaded=False)

    def sleep(self, s):
        self.t += s

    def run_power(self, gid, action, source):
        self.calls.append((gid, action, source))
        if gid in self.refuse:
            return "action not allowed", 403
        if gid not in self.stuck:
            self.rebooted_at[gid] = self.t
        return None, 200

    def guests(self):
        out = []
        for gid, up in self.up.items():
            if gid in self.rebooted_at:
                up = self.t - self.rebooted_at[gid]        # a restarted guest counts its uptime from zero
            out.append({"id": gid, "name": f"ct{gid}", "running": self.running[gid], "uptime": up})
        return out


class WindowTests(unittest.TestCase):
    def test_restarts_in_order_and_mutes_alerts(self):
        r = Rig()
        self.assertIsNone(r.window.start([2, 1], 30))
        self.assertEqual([c[0] for c in r.calls], [2, 1])
        self.assertTrue(all(c[1:] == ("reboot", "maintenance window") for c in r.calls))
        st = r.window.status()
        self.assertEqual([s["state"] for s in st["steps"]], ["done", "done"])
        self.assertFalse(st["running"])
        self.assertTrue(r.settings.maintenance(r.t))
        self.assertEqual(r.events, ["Maintenance window started", "Maintenance window finished"])

    def test_stops_at_the_first_guest_that_does_not_come_back(self):
        r = Rig(stuck=[2])
        r.window.start([2, 1], 30)
        self.assertEqual([c[0] for c in r.calls], [2])
        st = r.window.status()
        self.assertEqual([s["state"] for s in st["steps"]], ["failed", "skipped"])
        self.assertIn("did not come back", st["steps"][0]["note"])
        self.assertIn("did not come back", r.events[-1])

    def test_refused_action_fails_that_step(self):
        r = Rig(refuse=[1])
        r.window.start([1, 2], 30)
        st = r.window.status()
        self.assertEqual(st["steps"][0]["state"], "failed")
        self.assertEqual(st["steps"][0]["note"], "action not allowed")
        self.assertEqual(st["steps"][1]["state"], "skipped")

    def test_validation(self):
        r = Rig()
        self.assertIn("protected", r.window.start([3], 30))
        self.assertIn("unknown", r.window.start([99], 30))
        self.assertIn("choose", r.window.start([], 30))
        self.assertIn("choose", r.window.start([1, 1], 30))
        self.assertIn("minutes", r.window.start([1], 1))
        self.assertEqual(r.window.start(["x"], 30), "invalid input")
        r.running[2] = False
        self.assertIn("not running", r.window.start([2], 30))
        self.assertEqual(r.calls, [])

    def test_only_one_window_at_a_time(self):
        r = Rig()
        r.window.state["running"] = True
        self.assertIn("already running", r.window.start([1], 30))


if __name__ == "__main__":
    unittest.main()
