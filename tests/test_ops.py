import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.monitoring import _ops, _soc, load_facts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = 2_000_000_000


def sample(**kw):
    d = {"ts": NOW, "dumps": [{"kind": "mariadb", "ts": NOW - 3600, "size": 500000, "encrypted": True},
                              {"kind": "vaultwarden", "ts": NOW - 7200, "size": 60000, "encrypted": False}],
         "disk": {"size": 1000, "used": 700, "free": 300, "per_day": 10.0}, "trash_gb": 18.34, "f2b": {"sshd": {"now": 2, "total": 9}}}
    d.update(kw)
    return d


def make_alerts():
    a = Alerts(SimpleNamespace(send=lambda *x, **k: None, enabled=True, notify_start=False), {}, None, AlertSettings(None))
    sent = []
    a.send = lambda title, text="", level="info", **k: sent.append(title)
    return a, sent


class OpsParseTests(unittest.TestCase):
    def test_parses_dumps_disk_trash_and_bans(self):
        o = _ops(sample())
        self.assertEqual([d["kind"] for d in o["dumps"]], ["mariadb", "vaultwarden"])
        self.assertTrue(o["dumps"][0]["encrypted"])
        self.assertEqual(o["disk"]["days_left"], 30)
        self.assertEqual(o["trash_gb"], 18.3)
        self.assertEqual(o["f2b"], {"sshd": {"now": 2, "total": 9}})

    def test_no_growth_means_no_forecast(self):
        self.assertIsNone(_ops(sample(disk={"size": 10, "used": 5, "free": 5, "per_day": None}))["disk"]["days_left"])
        self.assertIsNone(_ops(sample(disk={"size": 10, "used": 5, "free": 5, "per_day": -3.0}))["disk"]["days_left"])

    def test_junk_is_safe(self):
        self.assertIsNone(_ops(None))
        self.assertIsNone(_ops("x"))
        o = _ops({"dumps": ["x", {"kind": "m", "ts": "abc"}], "disk": "kapot", "trash_gb": "veel", "f2b": {"a": 1, "b": {"now": "x"}}})
        self.assertEqual(o["dumps"][0]["ts"], None)
        self.assertIsNone(o["disk"])
        self.assertIsNone(o["trash_gb"])
        self.assertEqual(o["f2b"], {"b": {"now": 0, "total": 0}})

    def test_soc_sources_are_clamped(self):
        s = _soc({"sources": [{"ip": "1.2.3.4", "kind": "honeypot", "n": 5}, {"ip": "", "n": 3}, "x", {"ip": "5.6.7.8", "kind": "zzz", "n": "x"}]})
        self.assertEqual(s["sources"], [{"ip": "1.2.3.4", "kind": "honeypot", "n": 5}, {"ip": "5.6.7.8", "kind": "suricata", "n": 0}])

    def test_facts_file_carries_ops(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.json")
            json.dump({"ts": time.time(), "ops": sample()}, open(p, "w"))
            self.assertEqual(load_facts(p)["ops"]["trash_gb"], 18.3)
            json.dump({"ts": time.time()}, open(p, "w"))
            self.assertIsNone(load_facts(p)["ops"])
        self.assertIsNone(load_facts(None)["ops"])


class OpsAlertTests(unittest.TestCase):
    def test_fresh_dumps_are_quiet(self):
        a, sent = make_alerts()
        a.evaluate_ops(sample(), now=NOW)
        self.assertEqual(sent, [])

    def test_old_dump_alerts_once(self):
        a, sent = make_alerts()
        o = sample(dumps=[{"kind": "mariadb", "ts": NOW - 30 * 3600, "size": 1, "encrypted": True}])
        a.evaluate_ops(o, now=NOW)
        a.evaluate_ops(o, now=NOW + 60)
        self.assertEqual(sent, ["Database dump is old: mariadb"])

    def test_missing_dump_alerts(self):
        a, sent = make_alerts()
        a.evaluate_ops(sample(dumps=[{"kind": "vaultwarden", "ts": None, "size": 0, "encrypted": False}]), now=NOW)
        self.assertEqual(sent, ["No database dump found: vaultwarden"])

    def test_disk_nearly_full_by_space_or_forecast(self):
        a, sent = make_alerts()
        a.evaluate_ops(sample(disk={"size": 1000, "used": 950, "free": 50, "per_day": None}), now=NOW)
        self.assertEqual(sent, ["Back-up disk is nearly full"])
        a, sent = make_alerts()
        a.evaluate_ops(_ops(sample(disk={"size": 1000, "used": 600, "free": 400, "per_day": 40.0})), now=NOW)
        self.assertEqual(sent, ["Back-up disk is nearly full"])

    def test_stale_facts_never_alert(self):
        a, sent = make_alerts()
        a.evaluate_ops(sample(dumps=[{"kind": "mariadb", "ts": None, "size": 0, "encrypted": False}]), now=NOW + 10000)
        a.evaluate_ops(None, now=NOW)
        self.assertEqual(sent, [])


class OpsScriptTests(unittest.TestCase):
    def test_script_has_ops_mode(self):
        text = open(os.path.join(ROOT, "install", "pve-host-facts.sh"), encoding="utf-8").read()
        self.assertIn('"${2:-}" = "--ops"', text)
        self.assertIn('"ops": %s}', text)


if __name__ == "__main__":
    unittest.main()


class SocNoiseTests(unittest.TestCase):
    def test_parses_noisy_rules_and_queue(self):
        s = _soc({"noisy": [{"sid": "2019102", "text": "ET DOS SSDP", "n": 279}, {"sid": "abc", "text": "x", "n": 1}, "x"], "queue_full": {"pve": 74, "x": "y"}})
        self.assertEqual(s["noisy"], [{"sid": "2019102", "text": "ET DOS SSDP", "n": 279, "disabled": False}])
        self.assertTrue(_soc({"noisy": [{"sid": "1", "text": "x", "n": 1, "disabled": True}]})["noisy"][0]["disabled"])
        self.assertEqual(s["queue_full"], {"pve": 74, "x": 0})
        self.assertEqual(_soc({"queue_full": "kapot"})["queue_full"], {})

    def test_trash_items_are_clamped(self):
        o = _ops({"trash_items": [{"name": "a", "days": 3, "gb": "17.34"}, {"name": "", "days": 1}, "x", {"name": "b", "gb": "veel"}]})
        self.assertEqual(o["trash_items"], [{"name": "a", "days": 3, "gb": 17.3}, {"name": "b", "days": 0, "gb": 0.0}])

    def test_queue_alert_needs_fifty_and_cools_down(self):
        a, sent = make_alerts()
        soc = {"ts": NOW, "agents": {"down": []}, "queue_full": {"pve": 74, "soc": 10}}
        a.evaluate_soc(soc, now=NOW)
        a.evaluate_soc(soc, now=NOW + 60)
        self.assertEqual(sent, ["Wazuh agent queue is full on pve"])


class OpsExtraTests(unittest.TestCase):
    def test_parses_vaultwarden_backups_and_ports(self):
        o = _ops({"vw_failed": {"n": "7", "ips": [{"ip": "1.2.3.4", "n": 5}, "x"]}, "ct_dumps": [{"id": "105", "n": 2, "gb": "36.04", "newest": 5}, {"id": "abc"}, "x"],
                  "ct_dumps_total": {"n": 57, "gb": 118.9}, "new_ports": [{"ct": "112", "name": "npm", "port": 8081, "ts": 9}, {"ct": "1", "port": "x"}, "y"]})
        self.assertEqual(o["vw_failed"], {"n": 7, "ips": [{"ip": "1.2.3.4", "n": 5}]})
        self.assertEqual(o["ct_dumps"], [{"id": "105", "n": 2, "gb": 36.0, "newest": 5}])
        self.assertEqual(o["ct_dumps_total"], {"n": 57, "gb": 118.9})
        self.assertEqual(o["new_ports"][0]["port"], 8081)
        self.assertEqual(len(o["new_ports"]), 1)

    def test_missing_extras_are_none_or_empty(self):
        o = _ops({})
        self.assertIsNone(o["vw_failed"])
        self.assertIsNone(o["ct_dumps_total"])
        self.assertEqual((o["ct_dumps"], o["new_ports"]), ([], []))

    def test_vaultwarden_alert_needs_five_and_cools_down(self):
        a, sent = make_alerts()
        a.evaluate_ops(_ops(sample(vw_failed={"n": 4, "ips": []})), now=NOW)
        self.assertEqual(sent, [])
        o = _ops(sample(vw_failed={"n": 6, "ips": [{"ip": "1.2.3.4", "n": 6}]}))
        a.evaluate_ops(o, now=NOW)
        a.evaluate_ops(o, now=NOW + 60)
        self.assertEqual(sent, ["Vaultwarden: 6 failed sign-ins in 24 hours"])

    def test_new_port_alert_once(self):
        a, sent = make_alerts()
        o = _ops(sample(new_ports=[{"ct": "112", "name": "npm", "port": 8081, "ts": NOW - 100}]))
        a.evaluate_ops(o, now=NOW)
        a.evaluate_ops(o, now=NOW + 60)
        self.assertEqual(sent, ["New open port on npm: 8081"])
