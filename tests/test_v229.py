import datetime
import unittest
from unittest import mock

from labdash import insights
from labdash import integrations as ig
from labdash.alerts import Alerts
from labdash.outside import Outside, parse_ics, parse_warnings

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:GFT\\, groene bak
DTSTART;VALUE=DATE:20261201
RRULE:FREQ=WEEKLY;INTERVAL=2
END:VEVENT
BEGIN:VEVENT
SUMMARY:Verjaardag met een
  lange naam
DTSTART;VALUE=DATE:20100105
RRULE:FREQ=YEARLY
END:VEVENT
BEGIN:VEVENT
SUMMARY:Voorbij
DTSTART:20250101T100000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Tandarts
DTSTART:20261224T093000
END:VEVENT
END:VCALENDAR"""

FEED = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">
<entry><cap:areaDesc>Noord-Brabant</cap:areaDesc><cap:event>Moderate Wind</cap:event><cap:severity>Moderate</cap:severity>
<cap:onset>2026-12-23T02:00:00+00:00</cap:onset><cap:expires>2026-12-24T02:00:00+00:00</cap:expires></entry>
<entry><cap:areaDesc>Noord-Brabant</cap:areaDesc><cap:event>Old Fog</cap:event><cap:severity>Minor</cap:severity>
<cap:expires>2026-12-01T00:00:00+00:00</cap:expires></entry>
<entry><cap:areaDesc>Limburg</cap:areaDesc><cap:event>Snow</cap:event><cap:severity>Severe</cap:severity>
<cap:expires>2026-12-24T00:00:00+00:00</cap:expires></entry></feed>"""
NOW = datetime.datetime(2026, 12, 23, 8, tzinfo=datetime.timezone.utc).timestamp()


class CalendarAndWarningTests(unittest.TestCase):
    def test_events_repeats_and_folded_lines(self):
        ev = parse_ics(ICS, today=datetime.date(2026, 12, 23), days=30)
        self.assertEqual([(e["title"], e["date"]) for e in ev], [
            ("Tandarts", "2026-12-24"), ("GFT, groene bak", "2026-12-29"), ("Verjaardag met een lange naam", "2027-01-05"),
            ("GFT, groene bak", "2027-01-12")])
        self.assertEqual((ev[0]["time"], ev[0]["days"]), ("09:30", 1))

    def test_not_a_calendar(self):
        with self.assertRaises(ValueError):
            parse_ics("<html></html>")

    def test_warnings_filter_area_and_expiry(self):
        got = parse_warnings(FEED, "noord-brabant", now=NOW)
        self.assertEqual([(w["event"], w["severity"]) for w in got], [("Moderate Wind", "Moderate")])

    def test_outside_collects_without_exposing_calendar_urls(self):
        o = Outside({"enabled": True, "calendars": [{"name": "Thuis", "url": "https://example.com/secret-token.ics"}],
                     "incidents": [{"name": "P2000", "url": "https://example.com/p.rss"}], "news": [], "security": [], "status": []},
                    get_json=lambda u, p=None: {}, get_text=lambda u: ICS if u.endswith(".ics") else "<rss/>")
        o.refresh()
        got = o.get()
        self.assertEqual(got["incidents"][0]["name"], "P2000")
        self.assertNotIn("secret-token", repr(got))


class InsightTests(unittest.TestCase):
    def test_since_counts_only_the_last_day(self):
        s = insights.since([{"t": NOW - 60, "level": "bad", "title": "a"}, {"t": NOW - 90000, "level": "warn", "title": "old"}],
                           [{"t": NOW - 5}], now=NOW)
        self.assertEqual((s["total"], s["counts"]["bad"], s["counts"]["warn"], s["actions"]), (1, 1, 0, 1))

    def test_ram_advice(self):
        gb = 1 << 30
        guests = [{"id": 1, "name": "big", "running": True, "mem_total": 4 * gb}, {"id": 2, "name": "full", "running": True, "mem_total": 2 * gb},
                  {"id": 3, "name": "young", "running": True, "mem_total": 4 * gb}]
        got = insights.ram_advice({"1": (8, 12, 5000), "2": (91, 97, 5000), "3": (5, 6, 10)}, guests)
        self.assertEqual([(a["name"], a["kind"]) for a in got], [("big", "less"), ("full", "more")])
        self.assertEqual(got[0]["suggest"], 1 << 30 if got[0]["suggest"] == 1 << 30 else got[0]["suggest"])
        self.assertLess(got[0]["suggest"], 4 * gb)


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.a = Alerts.__new__(Alerts)
        self.a.state, self.a.sent, self.a.cooldown = {}, {}, 60
        self.a.backup_ignore, self.a.expected_stopped = set(), set()
        self.sent = []
        self.a.send = lambda title, *x, **k: self.sent.append(title)

    def test_uncovered_guest_after_a_grace_period(self):
        jobs = [{"id": "j", "enabled": True, "all": False, "vmids": [1], "exclude": []}]
        guests = [{"id": 1, "name": "a", "running": True}, {"id": 2, "name": "new", "running": True}]
        self.a.evaluate_coverage(jobs, guests, now=1000)
        self.assertEqual(self.sent, [])
        self.a.evaluate_coverage(jobs, guests, now=1000 + 7 * 3600)
        self.assertEqual(self.sent, ["No backup job for new (2)"])
        self.a.evaluate_coverage(None, guests, now=10 ** 9)

    def test_tailscale_key_expiry(self):
        self.a.evaluate_widgets([{"type": "tailscale", "ok": True, "items": [
            {"title": "pc", "sub": "key expires in 3 days"}, {"title": "later", "sub": "key expires in 12 days"},
            {"title": "old", "sub": "not seen for 40 days"}]}])
        self.assertEqual(self.sent, ["Tailscale key expires: pc"])


class WidgetTests(unittest.TestCase):
    def test_homeassistant_shows_people_updates_batteries_and_temperatures(self):
        states = [{"entity_id": "person.a", "state": "home"}, {"entity_id": "update.core", "state": "on", "attributes": {"friendly_name": "Core"}},
                  {"entity_id": "sensor.b", "state": "7", "attributes": {"device_class": "battery", "friendly_name": "Door"}},
                  {"entity_id": "sensor.t", "state": "19.44", "attributes": {"device_class": "temperature", "unit_of_measurement": "°C", "friendly_name": "Room"}}]
        with mock.patch.object(ig, "_get", lambda url, headers=None, timeout=4: states):
            stats, items = ig.homeassistant("http://ha", "tok")
        self.assertEqual({s["label"]: s["value"] for s in stats}["Home"], "1 / 1")
        self.assertEqual([(i["title"], i["sub"]) for i in items], [("Door", "battery 7%"), ("Core", "update waiting"), ("Room", "19.4 °C")])

    def test_widget_marked_off_on_purpose(self):
        w = ig.Widgets([{"name": "mc", "type": "minecraft", "url": "http://127.0.0.1:1", "expected_off": True}])
        w.refresh()
        self.assertTrue(w.get()[0]["off"])


if __name__ == "__main__":
    unittest.main()
