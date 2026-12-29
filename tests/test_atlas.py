import unittest

from labdash import atlas


DATA = {
    "nodes": [{"name": "pve", "ip": "10.0.0.187", "online": True, "tailscale": "100.1.1.1"}],
    "guests": [
        {"id": 118, "name": "vaultwarden", "type": "CT", "node": "pve", "ip": "10.0.0.96", "running": True,
         "ports": [{"port": 8000, "label": "web"}], "tags": ["pw"]},
        {"id": 106, "name": "heimdall", "type": "CT", "node": "pve", "ip": "10.0.0.67", "running": False},
        {"id": 200, "name": "vm", "type": "VM", "node": "pve", "ip": None, "running": True},
    ],
    "hosts": [{"name": "Mac mini", "ip": "10.0.0.73", "online": True, "os": "macOS"}],
    "protected": [118],
    "updates": {"118": 3},
}
ROUTES = [
    {"domain": "vaultwarden.pve.lan", "forward_host": "10.0.0.96", "forward_port": 8000, "scheme": "https"},
    {"domain": "old.pve.lan", "forward_host": "10.0.0.250", "forward_port": 80, "scheme": "http"},
    {"domain": "mac.pve.lan", "forward_host": "10.0.0.73", "forward_port": 3000, "scheme": "http"},
]


class AtlasTests(unittest.TestCase):
    def setUp(self):
        self.out = atlas.build(DATA, ROUTES)
        self.rows = {(r["kind"], r["id"]): r for r in self.out["rows"]}

    def test_routes_are_joined_on_ip(self):
        r = self.rows[("ct", 118)]
        self.assertEqual([x["domain"] for x in r["routes"]], ["vaultwarden.pve.lan"])
        self.assertEqual(r["routes"][0]["url"], "https://vaultwarden.pve.lan")
        self.assertEqual(r["routes"][0]["to"], "https://10.0.0.96:8000")
        self.assertEqual(self.rows[("host", "Mac mini")]["routes"][0]["domain"], "mac.pve.lan")

    def test_machine_without_route_and_without_ip(self):
        self.assertEqual(self.rows[("ct", 106)]["routes"], [])
        self.assertEqual(self.rows[("vm", 200)]["routes"], [])

    def test_route_to_unknown_ip_is_loose(self):
        self.assertEqual([x["domain"] for x in self.out["loose"]], ["old.pve.lan"])

    def test_guest_details(self):
        r = self.rows[("ct", 118)]
        self.assertTrue(r["protected"])
        self.assertEqual(r["updates"], 3)
        self.assertEqual(r["ports"], [{"port": 8000, "label": "web"}])
        self.assertFalse(self.rows[("ct", 106)]["online"])

    def test_nodes_hosts_and_guests_all_present(self):
        self.assertEqual(sorted(k for k, _ in self.rows), ["ct", "ct", "host", "node", "vm"])

    def test_empty_input(self):
        self.assertEqual(atlas.build({}, None), {"rows": [], "loose": []})
        self.assertEqual(atlas.build({}, [{"nodomain": 1}, "x"]), {"rows": [], "loose": []})


if __name__ == "__main__":
    unittest.main()
