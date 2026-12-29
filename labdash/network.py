"""Devices on the LAN: a first scan is the baseline, every device that shows up later is reported until you accept it."""
import json
import os
import re
import threading

MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


def is_random(mac):
    """A locally administered MAC address: phones and laptops use one per network, so it says little about the device."""
    return bool(int(mac[1], 16) & 2)


class LanWatch:
    def __init__(self, path, names=None, ignore=()):
        self.path, self.names = path, {str(k).lower(): str(v) for k, v in (names or {}).items()}
        self.ignore = {str(m).lower() for m in ignore}
        self.lock = threading.Lock()
        self.known = self._load()            # None until the first scan

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return {m: v for m, v in d.items() if MAC.match(m)}
        except (OSError, ValueError, AttributeError):
            return None

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.known, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def update(self, devices, now):
        """Compare a scan with what is known. Returns the devices that are new (empty on the very first scan)."""
        devices = [d for d in devices or [] if MAC.match(str(d.get("mac", ""))) and d["mac"] not in self.ignore]
        with self.lock:
            if self.known is None:
                self.known = {d["mac"]: {"ip": d["ip"], "first": now} for d in devices}
                self._save()
                return []
            new = [d for d in devices if d["mac"] not in self.known and not is_random(d["mac"])]
            for d in devices:
                if d["mac"] in self.known:
                    self.known[d["mac"]]["ip"] = d["ip"]
            return new

    def accept(self, mac, now):
        mac = str(mac).lower()
        if not MAC.match(mac):
            raise ValueError("not a MAC address")
        with self.lock:
            if self.known is None:
                self.known = {}
            self.known.setdefault(mac, {"ip": "", "first": now})
            self._save()

    def view(self, devices):
        """Scan result with a name and a flag for the ones that are not known (yet)."""
        with self.lock:
            known = dict(self.known or {})
        return sorted(({"ip": d["ip"], "mac": d["mac"], "name": self.names.get(d["mac"], ""), "random": is_random(d["mac"]),
                        "new": self.known is not None and d["mac"] not in known and not is_random(d["mac"])}
                       for d in devices or [] if d["mac"] not in self.ignore),
                      key=lambda d: tuple(int(x) for x in d["ip"].split(".")))
