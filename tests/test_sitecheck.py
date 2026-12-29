"""Website checks: up, certificate, sitemap, robots.txt, text, indexing, DNS, alert rules and the status payload."""
import unittest
from types import SimpleNamespace
from unittest import mock

from labdash import sitecheck
from labdash.alerts import Alerts


def resp(status=200, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {})


SITEMAP = '<?xml version="1.0"?><urlset><url><loc>https://x.nl/a</loc></url><url><loc>https://x.nl/b</loc></url></urlset>'


def fake_get(pages):
    def _get(url, timeout=6):
        status, body, headers = pages.get(url, (404, "", {}))
        return resp(status, headers), body, 42
    return _get


class CheckTests(unittest.TestCase):
    def test_site_ok(self):
        pages = {"https://x.nl": (200, "<html>Example.com</html>", {}),
                 "https://x.nl/sitemap.xml": (200, SITEMAP, {}),
                 "https://x.nl/robots.txt": (200, "User-agent: *\nAllow: /\n", {})}
        with mock.patch.object(sitecheck, "_get", fake_get(pages)), \
                mock.patch.object(sitecheck, "check_cert", return_value={"days": 60, "error": None}):
            r = sitecheck.check_site({"name": "X", "url": "https://x.nl", "expect_text": "Example", "min_urls": 2})
        self.assertTrue(r["ok"])
        by = {c["name"]: c for c in r["checks"]}
        self.assertEqual(by["sitemap"]["detail"], "2 URLs")
        self.assertEqual(by["certificate"]["level"], "ok")
        self.assertEqual(by["text"]["level"], "ok")

    def test_down_and_expired_certificate_are_bad(self):
        with mock.patch.object(sitecheck, "_get", fake_get({})), \
                mock.patch.object(sitecheck, "check_cert", return_value={"days": None, "error": "invalid or self-signed"}):
            r = sitecheck.check_site({"name": "X", "url": "https://x.nl"})
        self.assertFalse(r["ok"])
        levels = {c["name"]: c["level"] for c in r["checks"]}
        self.assertEqual(levels["up"], "bad")
        self.assertEqual(levels["certificate"], "bad")
        self.assertEqual(levels["sitemap"], "bad")

    def test_expiring_certificate_is_warning_not_bad(self):
        pages = {"https://x.nl": (200, "ok", {}), "https://x.nl/sitemap.xml": (200, SITEMAP, {}),
                 "https://x.nl/robots.txt": (200, "", {})}
        with mock.patch.object(sitecheck, "_get", fake_get(pages)), \
                mock.patch.object(sitecheck, "check_cert", return_value={"days": 5, "error": None}):
            r = sitecheck.check_site({"name": "X", "url": "https://x.nl"})
        self.assertTrue(r["ok"])
        self.assertEqual([c for c in r["checks"] if c["name"] == "certificate"][0]["level"], "warn")

    def test_missing_text_is_bad(self):
        with mock.patch.object(sitecheck, "_get", fake_get({"http://x.nl": (200, "empty", {})})):
            checks, _, _ = sitecheck.check_up("http://x.nl", "Example")
        self.assertEqual([c["level"] for c in checks], ["ok", "bad"])

    def test_sitemap_must_be_xml_and_have_urls(self):
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/sitemap.xml": (200, "<html></html>", {})})):
            self.assertEqual(sitecheck.check_sitemap("https://x.nl")["level"], "bad")
        empty = '<urlset></urlset>'
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/sitemap.xml": (200, empty, {})})):
            self.assertEqual(sitecheck.check_sitemap("https://x.nl")["level"], "warn")

    def test_robots_blocking_everything_warns(self):
        body = "User-agent: *\nDisallow: /\n"
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/robots.txt": (200, body, {})})):
            self.assertEqual(sitecheck.check_robots("https://x.nl")["level"], "warn")
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/robots.txt": (200, "User-agent: *\nDisallow: /api/\n", {})})):
            self.assertEqual(sitecheck.check_robots("https://x.nl")["level"], "ok")

    def test_robots_block_is_fine_for_a_noindex_site(self):
        body = "User-agent: *\nDisallow: /\n"
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/robots.txt": (200, body, {})})):
            self.assertEqual(sitecheck.check_robots("https://x.nl", expect_block=True)["level"], "ok")

    def test_sitemap_index_is_counted_as_sitemaps(self):
        index = '<sitemapindex><sitemap><loc>https://x.nl/s1.xml</loc></sitemap></sitemapindex>'
        with mock.patch.object(sitecheck, "_get", fake_get({"https://x.nl/sitemap.xml": (200, index, {})})):
            c = sitecheck.check_sitemap("https://x.nl")
        self.assertEqual((c["level"], c["detail"]), ("ok", "index with 1 sitemap(s)"))

    def test_indexing_expectation(self):
        noindex = '<meta name="robots" content="noindex,follow">'
        self.assertEqual(sitecheck.check_indexable(resp(), noindex, True)["level"], "warn")
        self.assertEqual(sitecheck.check_indexable(resp(), "<html></html>", False)["level"], "warn")
        self.assertEqual(sitecheck.check_indexable(resp(headers={"X-Robots-Tag": "noindex"}), "", False)["level"], "ok")
        self.assertEqual(sitecheck.check_indexable(resp(), "<html></html>", True)["level"], "ok")

    def test_dns_checks(self):
        def doh(name, rtype):
            return ["10 mail.x.nl."] if rtype == "MX" else ["v=spf1 include:x ~all"]
        with mock.patch.object(sitecheck, "_doh", doh):
            levels = {c["name"]: c["level"] for c in sitecheck.check_dns("x.nl")}
        self.assertEqual(levels, {"MX": "ok", "SPF": "ok"})
        with mock.patch.object(sitecheck, "_doh", lambda n, t: []):
            levels = {c["name"]: c["level"] for c in sitecheck.check_dns("x.nl")}
        self.assertEqual(levels, {"MX": "warn", "SPF": "warn"})

    def test_one_broken_entry_does_not_stop_the_rest(self):
        checker = sitecheck.SiteChecker([{"name": "A", "url": "https://a.nl"}, {"name": "B", "url": "https://b.nl"}])
        with mock.patch.object(sitecheck, "check_site",
                               side_effect=[RuntimeError("boom"), {"name": "B", "url": "https://b.nl", "link": None,
                                                                    "ok": True, "checks": [], "checked": 1}]):
            checker.refresh()
        got = {r["name"]: r["ok"] for r in checker.get()}
        self.assertEqual(got, {"A": False, "B": True})


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        notifier = SimpleNamespace(send=lambda *a, **k: self.sent.append(a[0]), enabled=True, notify_start=False)
        settings = SimpleNamespace(muted=lambda keys: False, quiet=lambda: False, maintenance=lambda: 0)
        self.alerts = Alerts(notifier, {}, None, settings)
        self.alerts.batch = None

    def site(self, level):
        return [{"name": "X", "checks": [{"name": "up", "level": level, "detail": "d"}]}]

    def test_two_failures_alert_then_recovery(self):
        a = self.alerts
        a.evaluate_sites(self.site("ok"))            # first run only primes
        a.evaluate_sites(self.site("bad"))
        self.assertEqual(self.sent, [])              # one failure is not enough
        a.evaluate_sites(self.site("bad"))
        self.assertEqual(self.sent, ["Website problem: X"])
        a.evaluate_sites(self.site("bad"))
        self.assertEqual(len(self.sent), 1)          # no repeat
        a.evaluate_sites(self.site("ok"))
        self.assertEqual(self.sent[-1], "Website OK again: X")

    def test_warning_alert_respects_cooldown(self):
        a = self.alerts
        a.evaluate_sites(self.site("ok"))
        a.evaluate_sites(self.site("warn"))
        a.evaluate_sites(self.site("warn"))
        self.assertEqual(self.sent, ["Website warning: X"])


class SiteOptionTests(unittest.TestCase):
    def run_check(self, entry):
        from unittest import mock
        ok = [sitecheck._check("up", "ok", "HTTP 200")], "", mock.Mock(headers={})
        with mock.patch.object(sitecheck, "check_up", return_value=ok), \
             mock.patch.object(sitecheck, "check_cert_days", return_value=sitecheck._check("certificate", "ok", "80 days")), \
             mock.patch.object(sitecheck, "check_sitemap", return_value=sitecheck._check("sitemap", "bad", "HTTP 404")), \
             mock.patch.object(sitecheck, "check_robots", return_value=sitecheck._check("robots.txt", "warn", "HTTP 404")):
            return sitecheck.check_site(entry)

    def test_defaults_run_sitemap_and_robots(self):
        r = self.run_check({"name": "a", "url": "https://a.example"})
        self.assertEqual([c["name"] for c in r["checks"]], ["up", "certificate", "sitemap", "robots.txt"])
        self.assertFalse(r["ok"])

    def test_sitemap_and_robots_can_be_skipped(self):
        r = self.run_check({"name": "a", "url": "https://a.example", "sitemap": False, "robots": False})
        self.assertEqual([c["name"] for c in r["checks"]], ["up", "certificate"])
        self.assertTrue(r["ok"])


if __name__ == "__main__":
    unittest.main()
