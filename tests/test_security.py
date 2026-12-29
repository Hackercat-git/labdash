import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from labdash import security, updates
from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.monitoring import load_facts


def nvd(cid="CVE-2025-1111", sev="HIGH", score=8.1, kev=False, status="Analyzed", text="A  bug\nin   x."):
    c = {"id": cid, "vulnStatus": status, "published": "2025-02-03T10:00:00.000", "descriptions": [{"lang": "es", "value": "x"}, {"lang": "en", "value": text}],
         "metrics": {"cvssMetricV31": [{"cvssData": {"baseScore": score, "baseSeverity": sev}}]}}
    if kev:
        c["cisaExploitAdd"] = "2025-03-01"
    return {"cve": c}


def feed(items=None, versions=None, cfg=None, crt=None, nvd_error=False, path=None, epss=None):
    calls = []

    def fetch(cpe, key):
        calls.append(cpe)
        if nvd_error:
            raise requests.ConnectionError()
        return (items or {}).get(cpe.split(":")[3], [])

    f = security.SecurityFeed(
        {"enabled": True, "watch": [{"name": "Jellyfin", "cpe": "jellyfin:jellyfin"}, {"name": "NPM", "cpe": "nginxproxymanager:nginx_proxy_manager"}],
         "domains": ["example.nl"], **(cfg or {})},
        lambda: versions or {"Jellyfin": "10.10.3", "NPM": "2.12.1"}, state_path=path or os.path.join(tempfile.mkdtemp(), "s.json"),
        fetch_nvd=fetch, fetch_epss=lambda ids: epss if epss is not None else {i: 4.2 for i in ids},
        fetch_crt=crt or (lambda d: []), sleep=lambda s: None, clock=lambda: 1_800_000_000)
    f.calls = calls
    return f


class ParseTests(unittest.TestCase):
    def test_cve_fields(self):
        f = security.parse_cve(nvd(kev=True))
        self.assertEqual((f["id"], f["severity"], f["score"], f["kev"]), ("CVE-2025-1111", "high", 8.1, True))
        self.assertEqual(f["summary"], "A bug in x.")
        self.assertEqual(f["published"], "2025-02-03")
        self.assertTrue(f["url"].endswith("CVE-2025-1111"))

    def test_rejected_and_odd_ids_are_dropped(self):
        self.assertIsNone(security.parse_cve(nvd(status="Rejected")))
        self.assertIsNone(security.parse_cve(nvd(cid="not-a-cve")))

    def test_falls_back_to_cvss2_and_to_medium(self):
        item = {"cve": {"id": "CVE-2020-0001", "metrics": {"cvssMetricV2": [{"baseSeverity": "HIGH", "cvssData": {"baseScore": 7.5}}]}}}
        self.assertEqual(security.parse_cve(item)["severity"], "high")
        self.assertEqual(security.parse_cve({"cve": {"id": "CVE-2020-0002"}})["severity"], "medium")

    def test_cpe_name(self):
        self.assertEqual(security.cpe_name("jellyfin:jellyfin", "v10.10.3"), "cpe:2.3:a:jellyfin:jellyfin:10.10.3:*:*:*:*:*:*:*")

    def test_order_puts_exploited_first(self):
        rows = [{"id": "A", "kev": False, "severity": "critical", "score": 9.8}, {"id": "B", "kev": True, "severity": "medium", "score": 5},
                {"id": "C", "kev": False, "severity": "high", "score": 7}]
        self.assertEqual([r["id"] for r in security.order(rows)], ["B", "A", "C"])


class FeedTests(unittest.TestCase):
    def test_refresh_collects_findings_with_epss(self):
        f = feed({"jellyfin": [nvd("CVE-2025-0001", "CRITICAL", 9.8), nvd("CVE-2025-0002", "LOW", 3.1)]})
        f.refresh()
        g = f.get()
        self.assertEqual([x["id"] for x in g["findings"]], ["CVE-2025-0001", "CVE-2025-0002"])
        self.assertEqual(g["findings"][0]["epss"], 4.2)
        self.assertEqual(g["findings"][0]["app"], "Jellyfin")
        self.assertEqual({a["name"]: a["count"] for a in g["apps"]}, {"Jellyfin": 2, "NPM": 0})
        self.assertIn("cpe:2.3:a:jellyfin:jellyfin:10.10.3:*:*:*:*:*:*:*", f.calls)
        self.assertEqual(f.summary(), {"total": 2, "important": 1, "kev": 0, "critical": 1})

    def test_unknown_version_is_not_queried(self):
        f = feed({"jellyfin": [nvd()]}, versions={"NPM": "2.12.1"})
        f.refresh()
        self.assertEqual(f.get()["findings"], [])
        self.assertEqual([a for a in f.get()["apps"] if a["name"] == "Jellyfin"][0]["version"], None)
        self.assertTrue(all("jellyfin" not in c for c in f.calls))

    def test_ignored_cves_are_hidden(self):
        f = feed({"jellyfin": [nvd("CVE-2025-0001"), nvd("CVE-2025-0002")]}, cfg={"ignore": ["cve-2025-0001"]})
        f.refresh()
        self.assertEqual([x["id"] for x in f.get()["findings"]], ["CVE-2025-0002"])

    def test_failed_lookup_keeps_earlier_findings(self):
        f = feed({"jellyfin": [nvd()]})
        f.refresh()
        f._nvd = mock.Mock(side_effect=requests.ConnectionError())
        f.refresh()
        self.assertEqual(len(f.get()["findings"]), 1)
        self.assertFalse(f.get()["apps"][0]["ok"])

    def test_a_fixed_app_clears_its_findings(self):
        f = feed({"jellyfin": [nvd()]})
        f.refresh()
        f._nvd = lambda cpe, key: []
        f.refresh()
        self.assertEqual(f.get()["findings"], [])

    def test_explicit_version_wins(self):
        f = feed({"jellyfin": [nvd()]}, cfg={"watch": [{"name": "Jellyfin", "cpe": "jellyfin:jellyfin", "version": "9.1"}]}, versions={})
        f.refresh()
        self.assertEqual(f.get()["findings"][0]["version"], "9.1")

    def test_bad_watch_entries_are_skipped(self):
        f = security.SecurityFeed({"enabled": True, "watch": [{"name": "x", "cpe": "has space:x"}, {"cpe": "a:b"}, "no"]}, lambda: {})
        self.assertEqual(f.watch, [])

    def test_hook_gets_findings(self):
        got = []
        f = feed({"jellyfin": [nvd()]})
        f.on_update = lambda findings, apps: got.append(len(findings))
        f.refresh()
        self.assertEqual(got, [1])


class CertWatchTests(unittest.TestCase):
    def rows(self, *names):
        return lambda d: [{"name_value": "\n".join(names), "not_before": "2026-12-01T00:00:00", "issuer_name": "C=US, O=Let's Encrypt"}]

    def test_first_run_is_a_baseline_then_new_names_are_reported(self):
        path = os.path.join(tempfile.mkdtemp(), "s.json")
        f = feed(crt=self.rows("a.example.nl", "b.example.nl", "evil.other.com"), path=path)
        got = []
        f.on_certs = got.extend
        f.refresh()
        self.assertEqual(got, [])
        self.assertEqual([c["name"] for c in f.get()["certs"]["names"]], ["a.example.nl", "b.example.nl"])   # foreign names ignored
        f2 = feed(crt=self.rows("a.example.nl", "b.example.nl", "new.example.nl"), path=path)
        f2.on_certs = got.extend
        f2.refresh()
        self.assertEqual(got, ["new.example.nl"])
        self.assertTrue([c for c in f2.get()["certs"]["names"] if c["name"] == "new.example.nl"][0]["new"])
        f3 = feed(crt=self.rows("a.example.nl", "new.example.nl"), path=path)
        f3.on_certs = got.extend
        f3.refresh()
        self.assertEqual(got, ["new.example.nl"])       # reported once

    def test_crt_failure_is_not_a_baseline(self):
        path = os.path.join(tempfile.mkdtemp(), "s.json")

        def boom(d):
            raise requests.ConnectionError()
        f = feed(crt=boom, path=path)
        f.refresh()
        self.assertFalse(f.get()["certs"]["ok"])
        self.assertFalse(os.path.exists(path))

    def test_cert_ignore(self):
        f = feed(crt=self.rows("a.example.nl", "test.example.nl"), cfg={"cert_ignore": ["test."]})
        f.refresh()
        self.assertEqual([c["name"] for c in f.get()["certs"]["names"]], ["a.example.nl"])


def make_alerts():
    sent = []
    notifier = SimpleNamespace(send=lambda title, *a, **k: sent.append((title, a)), enabled=True, notify_start=False)
    return Alerts(notifier, {}, None, AlertSettings(None)), sent


def finding(app="Jellyfin", cid="CVE-2025-0001", sev="high", kev=False):
    return {"app": app, "id": cid, "severity": sev, "score": 8.0, "kev": kev, "summary": "bug", "version": "10.1", "epss": 3.0}


class AlertTests(unittest.TestCase):
    def test_first_run_quiet_then_new_important_cve(self):
        a, sent = make_alerts()
        a.evaluate_security([finding()])
        self.assertEqual(sent, [])
        a.evaluate_security([finding(), finding(cid="CVE-2025-0002", sev="low"), finding(cid="CVE-2025-0003", sev="critical")])
        self.assertEqual([s[0] for s in sent], ["New vulnerability: Jellyfin CVE-2025-0003"])
        a.evaluate_security([finding(), finding(cid="CVE-2025-0002", sev="low"), finding(cid="CVE-2025-0003", sev="critical")])
        self.assertEqual(len(sent), 1)

    def test_exploited_cve_is_sent_even_when_low(self):
        a, sent = make_alerts()
        a.evaluate_security([])
        a.evaluate_security([finding(cid="CVE-2025-0009", sev="low", kev=True)])
        self.assertEqual(sent[0][0], "Exploited vulnerability: Jellyfin CVE-2025-0009")
        self.assertIn("ACTIVELY EXPLOITED", sent[0][1][0])

    def test_gone_cves_are_forgotten_so_they_can_come_back(self):
        a, sent = make_alerts()
        a.evaluate_security([])
        a.evaluate_security([finding()])
        a.evaluate_security([])
        self.assertNotIn("cve:Jellyfin|CVE-2025-0001", a.state)
        a.evaluate_security([finding()])
        self.assertEqual(len(sent), 2)

    def test_certs(self):
        a, sent = make_alerts()
        a.evaluate_certs([])
        a.evaluate_certs(["x.example.nl"])
        self.assertEqual(sent[0][0], "New certificate for your domain")

    def test_debian_security_updates(self):
        a, sent = make_alerts()
        a.guest_names = {101: "web"}
        a.evaluate_security_updates({"101": 2}, 1)           # baseline, security_ready is False
        self.assertEqual(sent, [])
        a.security_ready = True
        a.evaluate_security_updates({"101": 0}, 1)
        a.evaluate_security_updates({"101": 3}, 1)
        self.assertEqual(sent[0][0], "Security updates waiting: web")
        a.evaluate_security_updates({"101": 4}, 1)           # still waiting: no repeat
        self.assertEqual(len(sent), 1)
        a.evaluate_security_updates({"101": 1}, None)        # no fresh facts: ignored
        self.assertEqual(len(sent), 1)

    def test_weekly_report_mentions_vulnerabilities(self):
        a, _ = make_alerts()
        a.security_summary = lambda: {"important": 2, "kev": 1}
        text = a.weekly_text({"guests": [], "nodes": []}, None, [])
        self.assertIn("Known vulnerabilities in your software: 2 important, 1 actively exploited", text)


class RadarNotesTests(unittest.TestCase):
    def test_notes_added_only_when_behind(self):
        resp = mock.Mock(json=lambda: {"version": "1.0"}, raise_for_status=lambda: None)
        entry = {"name": "x", "repo": "o/r", "current_url": "http://x", "current_path": "version"}
        notes = lambda repo: {"notes": "Fixes CVE-2025-0001", "url": "https://github.com/o/r/releases/1.1", "security": True}
        with mock.patch("labdash.updates.tls.request", return_value=resp):
            behind = updates.check(entry, fetch_latest=lambda r: "1.1", fetch_notes=notes)
            same = updates.check(entry, fetch_latest=lambda r: "1.0", fetch_notes=notes)
        self.assertTrue(behind["security"])
        self.assertEqual(behind["notes"], "Fixes CVE-2025-0001")
        self.assertNotIn("notes", same)

    def test_notes_failure_is_harmless(self):
        resp = mock.Mock(json=lambda: {"version": "1.0"}, raise_for_status=lambda: None)
        entry = {"name": "x", "repo": "o/r", "current_url": "http://x", "current_path": "version"}

        def boom(repo):
            raise requests.ConnectionError()
        with mock.patch("labdash.updates.tls.request", return_value=resp):
            r = updates.check(entry, fetch_latest=lambda r: "1.1", fetch_notes=boom)
        self.assertTrue(r["behind"])

    def test_latest_notes_parsing(self):
        body = "## Security\n* Fixed [CVE-2025-0001](http://x) in **parser**\n"
        resp = mock.Mock(json=lambda: {"body": body, "html_url": "https://github.com/o/r/releases/1.1"}, raise_for_status=lambda: None)
        with mock.patch("labdash.updates.requests.get", return_value=resp):
            d = updates.latest_notes("o/r")
        self.assertTrue(d["security"])
        self.assertNotIn("**", d["notes"])
        self.assertIn("CVE-2025-0001", d["notes"])


class FactsTests(unittest.TestCase):
    def test_security_counts_are_loaded(self):
        import json
        p = os.path.join(tempfile.mkdtemp(), "f.json")
        with open(p, "w") as fh:
            json.dump({"ts": 1, "updates": {"101": 5}, "security": {"101": 2, "pve": 0}, "updates_ts": 1}, fh)
        self.assertEqual(load_facts(p, now=2)["security"], {"101": 2, "pve": 0})
        self.assertEqual(load_facts(None)["security"], {})


class ApiTests(unittest.TestCase):
    def test_api_when_disabled(self):
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        c = create_app({"apps_store": j("a.json"), "alert_settings_file": j("s.json"), "schedules_file": j("r.json"),
                        "reminders_file": j("rem.json"), "sites_extra_file": j("x.json")}, history_path=":memory:").test_client()
        r = c.get("/api/security").get_json()
        self.assertFalse(r["enabled"])
        self.assertEqual((r["findings"], r["notes"], r["security_updates"]), ([], [], {}))
        self.assertIsNone(c.get("/api/status").get_json().get("vulns"))


if __name__ == "__main__":
    unittest.main()
