import json
import socket
import threading
import unittest
from unittest import mock

from labdash import integrations as ig
from labdash import minecraft as mc


class FakeMinecraft:
    """A server that answers one status request, to test the real packet handling."""

    def __init__(self, status, garbage=False):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.status, self.garbage = status, garbage
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        conn, _ = self.sock.accept()
        with conn:
            conn.settimeout(3)
            conn.recv(512)                                    # handshake (+ status request)
            conn.settimeout(0.3)
            try:
                conn.recv(512)                                # drain the status request so closing never resets the connection
            except OSError:
                pass
            conn.settimeout(3)
            if self.garbage:
                conn.sendall(b"\x05hello")
                return
            text = json.dumps(self.status).encode()
            payload = b"\x00" + mc._varint(len(text)) + text
            conn.sendall(mc._varint(len(payload)) + payload)
            conn.shutdown(socket.SHUT_WR)
            try:
                conn.recv(16)
            except OSError:
                pass

    def close(self):
        self.sock.close()


class MinecraftTests(unittest.TestCase):
    STATUS = {"version": {"name": "1.21.4"}, "players": {"online": 2, "max": 20, "sample": [{"name": "Alex"}, {"name": "Sam"}]}}

    def test_status_roundtrip(self):
        srv = FakeMinecraft(self.STATUS)
        try:
            self.assertEqual(mc.status("127.0.0.1", srv.port)["players"]["online"], 2)
        finally:
            srv.close()

    def test_garbage_is_an_error_not_a_hang(self):
        srv = FakeMinecraft(self.STATUS, garbage=True)
        try:
            with self.assertRaises(ValueError):
                mc.status("127.0.0.1", srv.port)
        finally:
            srv.close()

    def test_widget(self):
        srv = FakeMinecraft(self.STATUS)
        try:
            stats, items = ig.minecraft(f"http://127.0.0.1:{srv.port}", "")
        finally:
            srv.close()
        self.assertEqual(stats[0], {"label": "Players", "value": "2 / 20"})
        self.assertEqual([i["title"] for i in items], ["Alex", "Sam"])

    def test_motd_lines_in_the_sample_are_not_players(self):
        status = {"version": {"name": "x"}, "players": {"online": 0, "max": 5, "sample": [{"name": "\u00a7fWelcome"}, {"name": "Alex"}]}}
        srv = FakeMinecraft(status)
        try:
            _, items = ig.minecraft(f"http://127.0.0.1:{srv.port}", "")
        finally:
            srv.close()
        self.assertEqual([i["title"] for i in items], ["Alex"])

    def test_varint(self):
        self.assertEqual(mc._varint(0), b"\x00")
        self.assertEqual(mc._varint(300), b"\xac\x02")


class ApiWidgetTests(unittest.TestCase):
    def test_immich(self):
        data = {"/api/server/statistics": {"photos": 10, "videos": 2, "usage": 5e9, "usageByUser": [{"userName": "m", "photos": 10, "videos": 2, "usage": 5e9}]},
                "/api/server/storage": {"diskUsagePercentage": 41.7}}
        with mock.patch.object(ig, "_get", lambda url, headers=None, timeout=4: data[url.replace("http://i", "")]):
            stats, items = ig.immich("http://i", "k")
        self.assertEqual({s["label"]: s["value"] for s in stats}, {"Photos": 10, "Videos": 2, "Library": "5 GB", "Disk used": "42%"})
        self.assertEqual(items[0]["title"], "m")

    def test_homeassistant_unavailable_entities(self):
        states = [{"entity_id": "light.a", "state": "on"}, {"entity_id": "light.b", "state": "off"},
                  {"entity_id": "sensor.x", "state": "unavailable", "attributes": {"friendly_name": "Door sensor"}}]
        with mock.patch.object(ig, "_get", lambda url, headers=None, timeout=4: states):
            stats, items = ig.homeassistant("http://ha", "tok")
        self.assertEqual({s["label"]: s["value"] for s in stats}, {"Entities": 3, "Unavailable": 1, "Lights on": 1})
        self.assertEqual(items, [{"title": "Door sensor", "sub": "unavailable", "pct": None}])

    def test_github_counts_and_cache(self):
        ig._gh_cache.clear()
        calls = []

        def fake(url, headers=None, timeout=4):
            calls.append(url)
            return {"total_count": 2} if "search/issues" in url else {"workflow_runs": [{"conclusion": "failure"}]}
        with mock.patch.object(ig, "_get", fake):
            stats, items = ig.github("https://api.github.com", "tok", "a/b, c/d")
            again = ig.github("https://api.github.com", "tok", "a/b, c/d")
        self.assertEqual({s["label"]: s["value"] for s in stats}, {"Open PRs": 4, "CI failing": 2, "Repos": 2})
        self.assertIn("CI failure", items[0]["sub"])
        self.assertEqual(len(calls), 6)                       # the second call came from the cache
        self.assertEqual(again[0], stats)

    def test_github_needs_a_token(self):
        with self.assertRaises(ValueError):
            ig.github("https://api.github.com", "", "a/b")

    def test_widgets_class_survives_an_unreachable_minecraft_server(self):
        w = ig.Widgets([{"name": "mc", "type": "minecraft", "url": "http://127.0.0.1:1"}])
        w.refresh()
        self.assertFalse(w.get()[0]["ok"])


if __name__ == "__main__":
    unittest.main()
