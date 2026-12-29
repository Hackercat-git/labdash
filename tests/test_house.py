import unittest
from unittest import mock

from labdash.alerts import Alerts
from labdash.backups import overview

HA = [{"type": "homeassistant", "ok": True, "items": [{"title": "Raam zolder", "sub": "open"},
                                                     {"title": "Hue motion", "sub": "battery 11%"},
                                                     {"title": "Telefoon", "sub": "battery 19%"}]}]


class HouseTests(unittest.TestCase):
    def alerts(self):
        a = Alerts.__new__(Alerts)
        a.send = mock.Mock()
        a._cool = mock.Mock(return_value=True)
        return a

    def test_battery_and_open_window_with_rain(self):
        a = self.alerts()
        a.evaluate_house(HA, {"weather": {"rain_soon": 1.2}})
        self.assertEqual([c.args[0] for c in a.send.call_args_list],
                         ["Battery nearly empty: Hue motion", "Rain is coming and something is open"])

    def test_dry_weather_or_no_weather(self):
        a = self.alerts()
        a.evaluate_house(HA, {})
        self.assertEqual(a.send.call_count, 1)


class BackupJumpTests(unittest.TestCase):
    def test_only_a_big_jump_is_reported(self):
        def arch(guest, time, gb):
            return {"guest": guest, "time": time, "size": gb * 1e9, "storage": "nas", "node": "pve"}
        data = {"items": [arch(100, 1, 2), arch(100, 2, 5), arch(101, 1, 2), arch(101, 2, 2.4)]}
        guests = [{"id": 100, "name": "a", "running": True}, {"id": 101, "name": "b", "running": True}]
        line = [x for x in overview(data, guests)["advice"] if x.startswith("Latest backup")]
        self.assertEqual(line, ["Latest backup much larger than the one before: a (100) 2.0 GB to 5.0 GB"])
