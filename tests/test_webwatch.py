import os
import tempfile
import time
import unittest
from unittest import mock

import requests

from labdash import webwatch as ww

NOW = 1_800_000_000


def fake_query(records):
    return lambda name, rtype, timeout=15: records.get((name, rtype), [])


MAIL_OK = {("ex.nl", "TXT"): ['"v=spf1 +a +mx -all"'], ("_dmarc.ex.nl", "TXT"): ['"v=DMARC1; p=quarantine"'], ("ex.nl", "MX"): ["10 mail.ex.nl."]}


class MailTests(unittest.TestCase):
    def test_healthy(self):
        m = ww.mail_records("ex.nl", fake_query(MAIL_OK))
        self.assertEqual((m["spf"], m["dmarc"], m["mx"], m["issues"]), ("v=spf1 +a +mx -all", "v=DMARC1; p=quarantine", ["mail.ex.nl"], []))

    def test_problems(self):
        q = fake_query({("ex.nl", "TXT"): ['"v=spf1 +all"'], ("ex.nl", "MX"): ["10 m.ex.nl."], ("_dmarc.ex.nl", "TXT"): ['"v=DMARC1; p=none"']})
        self.assertEqual(ww.mail_records("ex.nl", q)["issues"], ["SPF allows every sender (+all or ?all)", "DMARC policy is only 'none'"])
        self.assertEqual(ww.mail_records("ex.nl", fake_query({("ex.nl", "MX"): ["10 m.ex."]}))["issues"], ["no SPF record", "no DMARC record"])

    def test_domain_without_mail_has_no_issues(self):
        self.assertEqual(ww.mail_records("ex.nl", fake_query({}))["issues"], [])

    def test_dkim_selectors(self):
        q = fake_query({**MAIL_OK, ("google._domainkey.ex.nl", "TXT"): ['"k=rsa"']})
        m = ww.mail_records("ex.nl", q, selectors=["google", "other"])
        self.assertEqual(m["dkim"], {"google": True, "other": False})
        self.assertEqual(m["issues"], ["DKIM selector 'other' not found"])


class LookupTests(unittest.TestCase):
    def resp(self, data, status=200):
        r = mock.Mock(status_code=status, ok=status < 400)
        r.json.return_value = data
        r.raise_for_status.side_effect = None if status < 400 else requests.HTTPError()
        return r

    def test_rdap_with_and_without_expiry(self):
        with mock.patch("labdash.webwatch.requests.get", return_value=self.resp({"events": [{"eventAction": "registration", "eventDate": "2026-06-19T06:21:31Z"},
                                                                                           {"eventAction": "expiration", "eventDate": "2027-05-23T07:52:43Z"}], "status": ["active"]})):
            r = ww.rdap("ex.com")
        self.assertEqual((r["registered"], r["status"]), ("2026-06-19", ["active"]))
        self.assertGreater(r["expires"], 1_700_000_000)
        with mock.patch("labdash.webwatch.requests.get", return_value=self.resp({"events": [{"eventAction": "registration", "eventDate": "2026-06-19T06:21:31Z"}]})):
            self.assertIsNone(ww.rdap("ex.nl")["expires"])

    def test_internetdb_404_means_nothing_known(self):
        with mock.patch("labdash.webwatch.requests.get", return_value=self.resp({}, 404)):
            self.assertEqual(ww.internetdb("1.2.3.4"), {"ports": [], "vulns": [], "hostnames": []})
        with mock.patch("labdash.webwatch.requests.get", return_value=self.resp({"ports": [443, 22], "vulns": ["CVE-2020-1"]})):
            self.assertEqual(ww.internetdb("1.2.3.4")["ports"], [22, 443])

    def test_public_ip_must_look_like_an_address(self):
        with mock.patch("labdash.webwatch.requests.get", return_value=self.resp({"ip": "<html>"})):
            with self.assertRaises(ValueError):
                ww.public_ip()


def watch(rdap=None, mail=None, ip="1.1.1.1", idb=None, cfg=None, path=None, now=NOW):
    w = ww.WebWatch({"enabled": True, "domains": ["ex.nl"], **(cfg or {})}, path or os.path.join(tempfile.mkdtemp(), "s.json"),
                    rdap=rdap or (lambda d: {"expires": None, "registered": "2026-01-01", "status": []}),
                    mail=mail or (lambda d, selectors=(): ww.mail_records(d, fake_query(MAIL_OK))),
                    ip=(lambda: ip) if isinstance(ip, str) else ip, idb=idb or (lambda i: {"ports": [], "vulns": [], "hostnames": []}), clock=lambda: now)
    w.events = []
    w.on_events = w.events.extend
    return w


class WatchTests(unittest.TestCase):
    def test_expiry_warnings_once_per_step(self):
        days = [45]
        w = watch(rdap=lambda d: {"expires": NOW + days[0] * 86400, "registered": None, "status": []})
        w.refresh()
        self.assertEqual(len(w.events), 1)
        self.assertEqual(w.events[0][2], "warn")
        w.refresh()
        self.assertEqual(len(w.events), 1)                     # same step: no repeat
        days[0] = 5
        w.refresh()
        self.assertEqual(w.events[-1][2], "bad")
        self.assertEqual(len(w.events), 2)
        days[0] = 400                                          # renewed
        w.refresh()
        days[0] = 20
        w.refresh()
        self.assertEqual(len(w.events), 3)

    def test_no_expiry_published_is_calm(self):
        w = watch()
        w.refresh()
        self.assertEqual(w.events, [])
        row = w.get()["domains"][0]
        self.assertEqual((row["ok"], row["days"]), (True, None))

    def test_mail_issue_reported_once_and_change_reported(self):
        path = os.path.join(tempfile.mkdtemp(), "s.json")
        weak = {("ex.nl", "TXT"): ['"v=spf1 -all"'], ("ex.nl", "MX"): ["10 m.ex."]}
        w = watch(mail=lambda d, selectors=(): ww.mail_records(d, fake_query(weak)), path=path)
        w.refresh()
        self.assertEqual([e[0] for e in w.events], ["Mail DNS problem: ex.nl"])
        w.refresh()
        self.assertEqual(len(w.events), 1)
        changed = {**weak, ("ex.nl", "TXT"): ['"v=spf1 +a -all"']}
        w2 = watch(mail=lambda d, selectors=(): ww.mail_records(d, fake_query(changed)), path=path)
        w2.refresh()
        self.assertEqual([e[0] for e in w2.events], ["Mail DNS changed: ex.nl"])

    def test_public_ip_ports_and_vulns(self):
        path = os.path.join(tempfile.mkdtemp(), "s.json")
        w = watch(cfg={"domains": []}, path=path, idb=lambda i: {"ports": [443], "vulns": [], "hostnames": []})
        w.refresh()
        self.assertEqual(w.events, [])                          # the first run is the baseline
        w2 = watch(cfg={"domains": []}, path=path, idb=lambda i: {"ports": [443, 3389], "vulns": ["CVE-2024-0001"], "hostnames": []})
        w2.refresh()
        self.assertEqual([e[0] for e in w2.events], ["New open port(s) visible from the internet: 3389", "Internet scanners link 1 CVE(s) to your address"])
        w3 = watch(cfg={"domains": []}, path=path, ip="2.2.2.2", idb=lambda i: {"ports": [443, 3389, 8080], "vulns": ["CVE-2024-0001"], "hostnames": []})
        w3.refresh()
        self.assertEqual([e[0] for e in w3.events], ["Public IP address changed"])     # a new address resets the port baseline

    def test_lookup_failures_do_not_raise_or_alert(self):
        def boom(*a, **k):
            raise requests.ConnectionError()
        w = watch(rdap=boom, mail=boom, ip=boom)
        w.refresh()
        self.assertEqual(w.events, [])
        self.assertFalse(w.get()["domains"][0]["ok"])
        self.assertIsNone(w.get()["exposure"])

    def test_bad_domains_are_ignored(self):
        w = ww.WebWatch({"enabled": True, "domains": ["not a domain", "../x", "ok.nl"]})
        self.assertEqual(w.domains, ["ok.nl"])


class ApiTests(unittest.TestCase):
    def test_security_api_has_web_block(self):
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        c = create_app({"apps_store": j("a"), "alert_settings_file": j("s"), "schedules_file": j("r"), "reminders_file": j("m"),
                        "sites_extra_file": j("x")}, history_path=":memory:").test_client()
        web = c.get("/api/security").get_json()["web"]
        self.assertEqual((web["enabled"], web["domains"], web["exposure"]), (False, [], None))


if __name__ == "__main__":
    unittest.main()
