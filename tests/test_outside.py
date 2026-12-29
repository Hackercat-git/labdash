import datetime
import unittest

import requests

from labdash.outside import Outside, clean, easter, holidays, moon, parse_feed, parse_weather, safe_url, status_view

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>First &amp; <b>best</b></title><link>https://example.com/a</link><pubDate>Mon, 21 Dec 2026 12:00:00 +0000</pubDate></item>
<item><title>Evil</title><link>javascript:alert(1)</link></item>
<item><title></title><link>https://example.com/empty</link></item>
<item><title>Third</title><link>https://example.com/c</link></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom one</title><link href="https://example.com/x"/><updated>2026-12-21T10:00:00Z</updated></entry></feed>"""


class FeedTests(unittest.TestCase):
    def test_rss_is_cleaned_and_links_checked(self):
        items = parse_feed(RSS)
        self.assertEqual([i["title"] for i in items], ["First & best", "Evil", "Third"])
        self.assertEqual(items[0]["url"], "https://example.com/a")
        self.assertEqual(items[1]["url"], "")
        self.assertEqual(items[0]["ts"], 1797854400)

    def test_atom_and_limit(self):
        self.assertEqual(parse_feed(ATOM)[0]["url"], "https://example.com/x")
        self.assertEqual(len(parse_feed(RSS, limit=1)), 1)

    def test_entity_attacks_and_junk_are_refused(self):
        self.assertEqual(parse_feed('<!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'), [])
        self.assertEqual(parse_feed("niet xml"), [])
        self.assertEqual(parse_feed(None), [])
        self.assertEqual(parse_feed("x" * 700000), [])

    def test_text_helpers(self):
        self.assertEqual(clean("  a <script>x</script>\n b  "), "a x b")
        self.assertEqual(safe_url("javascript:alert(1)"), "")
        self.assertEqual(safe_url("https://a.nl/x?y=1"), "https://a.nl/x?y=1")


class CalendarTests(unittest.TestCase):
    def test_easter_dates(self):
        self.assertEqual(easter(2026), datetime.date(2026, 4, 5))
        self.assertEqual(easter(2027), datetime.date(2027, 3, 28))

    def test_next_holidays_and_countdown(self):
        h = holidays(datetime.date(2026, 12, 21), count=3, extra=[{"name": "Trip", "date": "2026-12-23"}, {"name": "bad", "date": "x"}])
        self.assertEqual([x["name"] for x in h], ["Trip", "Christmas Day", "Boxing Day"])
        self.assertEqual(h[0]["days"], 2)

    def test_kings_day_moves_when_on_sunday(self):
        first = next(x for x in holidays(datetime.date(2025, 4, 1), count=20) if x["name"] == "King's Day")
        self.assertEqual(first["date"], "2025-04-26")      # 27 April 2025 is a Sunday

    def test_moon_is_new_on_the_reference_date_and_full_half_a_month_later(self):
        self.assertEqual(moon(947182440)["name"], "new moon")
        self.assertEqual(moon(947182440 + 14.765 * 86400)["name"], "full moon")
        self.assertGreaterEqual(moon(947182440 + 14.765 * 86400)["lit"], 99)


class WeatherTests(unittest.TestCase):
    def test_parses_and_survives_missing_fields(self):
        w = parse_weather({"current": {"temperature_2m": 5.6, "weather_code": 2}, "daily": {"time": ["2026-12-21"], "weather_code": [45], "temperature_2m_max": [9.4]},
                           "minutely_15": {"precipitation": [0.0, 0.4, None, 0.1]}},
                          {"current": {"european_aqi": 44, "birch_pollen": 3, "grass_pollen": 0}})
        self.assertEqual(w["now"]["text"], "partly cloudy")
        self.assertEqual(w["days"][0]["text"], "fog")
        self.assertIsNone(w["days"][0]["min"])
        self.assertEqual(w["rain_soon"], 0.5)
        self.assertEqual(w["air"]["pollen"], {"birch": 3})
        self.assertIsNone(parse_weather({})["rain_soon"])

    def test_status_view(self):
        self.assertEqual(status_view({"status": {"indicator": "minor", "description": "Partially <b>Degraded</b>"}}), {"indicator": "minor", "text": "Partially Degraded"})
        self.assertEqual(status_view({"status": {"indicator": "weird"}})["indicator"], "unknown")
        self.assertEqual(status_view(None)["indicator"], "unknown")


class OutsideTests(unittest.TestCase):
    def make(self, fail=False):
        def get_json(url, params=None):
            if fail:
                raise requests.ConnectionError("down")
            if "air-quality" in url:
                return {"current": {"european_aqi": 10}}
            if "open-meteo" in url:
                return {"current": {"temperature_2m": 1}, "daily": {"time": []}}
            if "frankfurter" in url:
                return {"rates": {"USD": 1.07, "GBP": "x"}}
            return {"status": {"indicator": "none", "description": "All Systems Operational"}}
        o = Outside({"enabled": True, "lat": 52.4, "lon": 4.9, "place": "Amsterdam", "currencies": ["usd", "gbp", "bad!"], "countdowns": [{"name": "X", "date": "2027-01-01"}]},
                    get_json=get_json, get_text=lambda url: RSS)
        return o

    def test_refresh_and_get(self):
        o = self.make()
        o.refresh()
        d = o.get()
        self.assertEqual(d["weather"]["now"]["temp"], 1)
        self.assertEqual(d["money"], {"USD": 1.07})
        self.assertEqual(d["currencies"], ["USD", "GBP"])
        self.assertEqual(len(d["news"]), 2)
        self.assertEqual(d["news"][0]["items"][0]["title"], "First & best")
        self.assertTrue(all(s["indicator"] == "none" for s in d["status"]))
        self.assertTrue(any(h["name"] == "X" for h in d["holidays"]) or datetime.date.today() > datetime.date(2027, 1, 1))

    def test_failing_sources_are_reported_and_never_raise(self):
        o = self.make(fail=True)
        o.refresh()
        d = o.get()
        self.assertIsNone(d["weather"])
        self.assertEqual(d["weather_error"], "ConnectionError")
        self.assertEqual(d["status"][0]["indicator"], "unknown")
        self.assertTrue(d["holidays"])           # computed locally, always there

    def test_bad_config_is_safe(self):
        o = Outside({"enabled": True, "lat": "abc", "lon": 999, "news": [{"name": "x", "url": "http://insecure"}, "y"]}, get_json=lambda *a, **k: {}, get_text=lambda u: "")
        self.assertIsNone(o.lat)
        self.assertIsNone(o.lon)
        self.assertEqual(o.news, [])
        o.refresh()
        self.assertIsNone(o.get()["weather"])
        self.assertFalse(Outside(None).enabled)


class RouteTests(unittest.TestCase):
    def test_endpoint_needs_no_config(self):
        import os
        import tempfile
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        app = create_app({"proxmox": {"host": "127.0.0.1", "port": 1, "token_id": "a@pve!b", "token_secret": "x", "timeout": 1},
                          "apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
                          "schedules_file": os.path.join(d, "r.json")}, history_path=":memory:")
        r = app.test_client().get("/api/outside")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertFalse(body["enabled"])
        self.assertTrue(body["holidays"])


if __name__ == "__main__":
    unittest.main()


class UiPolishTests(unittest.TestCase):
    def test_default_news_feeds_are_live_feeds(self):
        from labdash.outside import DEFAULT_NEWS
        self.assertTrue(all("feedburner" not in s["url"] for s in DEFAULT_NEWS))

    def test_css_themes_links_and_wraps_action_buttons(self):
        import os
        css = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "labdash", "static", "labdash.css"), encoding="utf-8").read()
        self.assertIn(".rows a { color:var(--accent)", css)
        self.assertRegex(css, r"\.wact \{[^}]*flex-wrap:wrap")

    def test_facts_script_marks_disabled_rules(self):
        import os
        text = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "install", "pve-host-facts.sh"), encoding="utf-8").read()
        self.assertIn('x["disabled"]', text)
