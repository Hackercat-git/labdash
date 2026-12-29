"""Update radar, DNS check, quorum, and the Vaultwarden and Tailscale widgets."""
import socket
import struct
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from labdash import dnscheck, integrations, updates
from labdash.alerts import Alerts
from labdash.monitoring import quorum
from labdash.proxmox import ProxmoxError


class UpdateTests(unittest.TestCase):
    def test_parse_and_pick(self):
        self.assertEqual(updates.parse("v1.37.2"), (1, 37, 2))
        self.assertGreater(updates.parse("1.37.10"), updates.parse("1.37.9"))      # numeric, not text order
        self.assertEqual(updates.parse("?"), ())
        self.assertEqual(updates.pick({"a": {"b": "2.1"}}, "a.b"), "2.1")
        self.assertEqual(updates.pick({"v": {"major": 2, "minor": 12, "revision": 3}}, "v"), "2.12.3")
        self.assertEqual(updates.pick({"v": {"major": 1, "minor": 2, "patch": 3}}, "v"), "1.2.3")

    def entry(self):
        return {"name": "Vaultwarden", "repo": "dani-garcia/vaultwarden", "current_url": "http://x/api/config",
                "current_path": "version"}

    def test_behind_and_current(self):
        resp = mock.Mock(json=lambda: {"version": "1.37.2"})
        with mock.patch("labdash.updates.tls.request", return_value=resp):
            r = updates.check(self.entry(), fetch_latest=lambda repo: "1.37.5")
            self.assertEqual((r["current"], r["latest"], r["behind"], r["ok"]), ("1.37.2", "1.37.5", True, True))
            r = updates.check(self.entry(), fetch_latest=lambda repo: "1.37.2")
            self.assertFalse(r["behind"])

    def test_failures_are_not_reported_as_behind(self):
        import requests
        with mock.patch("labdash.updates.tls.request", side_effect=requests.ConnectionError()):
            r = updates.check(self.entry(), fetch_latest=lambda repo: "1.0")
        self.assertEqual((r["ok"], r["behind"], r["current"]), (False, False, None))

    def test_bad_entries_are_dropped(self):
        c = updates.UpdateChecker([{"name": "a", "repo": "../x", "current_url": "http://x"}, {"name": "b", "repo": "o/r", "current_url": "http://x"}])
        self.assertEqual([e["name"] for e in c.entries], ["b"])


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        n = SimpleNamespace(send=lambda *a, **k: self.sent.append(a[0]), enabled=True, notify_start=False)
        self.a = Alerts(n, {}, None, SimpleNamespace(muted=lambda k: False, quiet=lambda: False, maintenance=lambda: 0))
        self.a.batch = None

    def test_update_alert_once_per_release_and_quiet_at_start(self):
        u = lambda latest: [{"name": "Vaultwarden", "current": "1.37.2", "latest": latest, "behind": True, "ok": True}]
        self.a.evaluate_updates(u("1.37.5"))
        self.assertEqual(self.sent, [])                       # first poll: only shown on the page
        self.a.evaluate_updates(u("1.37.6"))
        self.a.evaluate_updates(u("1.37.6"))
        self.assertEqual(self.sent, ["Update available: Vaultwarden"])

    def test_dns_needs_two_failures_and_announces_recovery(self):
        d = lambda ok: [{"name": "pve.lan", "host": "dashboard.pve.lan", "ok": ok, "error": "no answer"}]
        self.a.evaluate_dns(d(True))
        self.a.evaluate_dns(d(False))
        self.assertEqual(self.sent, [])
        self.a.evaluate_dns(d(False))
        self.a.evaluate_dns(d(True))
        self.assertEqual(self.sent, ["DNS problem: pve.lan", "DNS OK again: pve.lan"])

    def test_quorum_lost_and_restored(self):
        self.a.evaluate_quorum(None)
        self.a.evaluate_quorum({"quorate": True, "nodes": 2, "online": 2})
        self.a.evaluate_quorum({"quorate": False, "nodes": 2, "online": 1})
        self.a.evaluate_quorum({"quorate": False, "nodes": 2, "online": 1})
        self.a.evaluate_quorum({"quorate": True, "nodes": 2, "online": 2})
        self.assertEqual(self.sent, ["Cluster has no quorum", "Cluster quorum restored"])


class StatusPayloadTests(unittest.TestCase):
    def test_app_updates_do_not_clash_with_the_apt_update_counts(self):
        import os
        import tempfile
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        app = create_app({"proxmox": {"host": "127.0.0.1", "port": 1, "token_id": "a@pve!b", "token_secret": "x", "timeout": 1},
                          "apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
                          "schedules_file": os.path.join(d, "r.json"), "sites_extra_file": os.path.join(d, "x.json")}, history_path=":memory:")
        data = app.test_client().get("/api/status").get_json()
        self.assertIsInstance(data["updates"], dict)            # existing: apt updates per guest id
        self.assertIsInstance(data["app_updates"], list)        # update radar


class QuorumTests(unittest.TestCase):
    def test_reads_cluster_status(self):
        c = mock.Mock()
        c._get.return_value = [{"type": "cluster", "quorate": 1}, {"type": "node", "online": 1}, {"type": "node", "online": 0}]
        self.assertEqual(quorum(c), {"quorate": True, "nodes": 2, "online": 1})
        c._get.return_value = [{"type": "node", "online": 1}]
        self.assertIsNone(quorum(c))                           # standalone
        c._get.side_effect = ProxmoxError("x")
        self.assertIsNone(quorum(c))


class FakeDns:
    """Tiny UDP DNS server answering one A record for any name (or NXDOMAIN)."""

    def __init__(self, ip="10.0.0.50", rcode=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.ip, self.rcode = ip, rcode
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        data, addr = self.sock.recvfrom(512)
        question = data[12:]
        head = data[:2] + struct.pack(">HHHHH", 0x8180 | self.rcode, 1, 0 if self.rcode else 1, 0, 0)
        answer = b"" if self.rcode else b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(self.ip)
        self.sock.sendto(head + question + answer, addr)


class DnsTests(unittest.TestCase):
    def test_resolves_and_compares(self):
        s = FakeDns()
        self.assertEqual(dnscheck.resolve("127.0.0.1", "dashboard.pve.lan", port=s.port), ["10.0.0.50"])

    def test_check_flags_wrong_address(self):
        with mock.patch.object(dnscheck, "resolve", return_value=["10.0.0.1"]):
            r = dnscheck.check({"name": "n", "server": "x", "host": "a.lan", "expect": "10.0.0.50"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "expected 10.0.0.50")

    def test_nxdomain_and_bad_names(self):
        s = FakeDns(rcode=3)
        with self.assertRaises(ValueError):
            dnscheck.resolve("127.0.0.1", "nope.pve.lan", port=s.port)
        for bad in ("", "a b.lan", "x" * 70 + ".lan", "a..lan"):
            with self.assertRaises(ValueError):
                dnscheck.resolve("127.0.0.1", bad)

    def test_timeout_is_a_failed_check(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))                        # nobody answers
        with mock.patch.object(dnscheck, "resolve", side_effect=socket.timeout()):
            r = dnscheck.check({"name": "n", "server": "127.0.0.1", "host": "a.lan"})
        sock.close()
        self.assertFalse(r["ok"])


class WidgetTests(unittest.TestCase):
    def test_vaultwarden_shows_version_and_update_state(self):
        with mock.patch.object(integrations, "_request"), \
             mock.patch.object(integrations, "_get", return_value="1.37.2"), \
             mock.patch("labdash.updates.latest_release", return_value="1.37.5"):
            stats, _ = integrations.vaultwarden("http://vw", "")
        self.assertEqual({s["label"]: s["value"] for s in stats}, {"Version": "1.37.2", "Latest": "1.37.5", "Status": "update available"})

    def test_tailscale_counts_online_stale_and_expiring(self):
        now = time.time()
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        devices = {"devices": [
            {"hostname": "mac", "connectedToControl": True, "lastSeen": iso(now), "expires": iso(now + 200 * 86400)},
            {"hostname": "DESKTOP-EXAMPLE", "connectedToControl": False, "lastSeen": iso(now - 60 * 86400), "keyExpiryDisabled": True},
            {"hostname": "phone", "connectedToControl": True, "lastSeen": iso(now), "expires": iso(now + 3 * 86400)}]}
        with mock.patch.object(integrations, "_get", return_value=devices):
            stats, items = integrations.tailscale("https://api.tailscale.com", "k")
        s = {x["label"]: x["value"] for x in stats}
        self.assertEqual((s["Devices"], s["Online"], s["Silent > 30 d"], s["Key expiring"]), (3, 2, 1, 1))
        self.assertEqual({i["title"] for i in items}, {"DESKTOP-EXAMPLE", "phone"})




if __name__ == "__main__":
    unittest.main()
