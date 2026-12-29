"""DNS checks: ask one DNS server (for example the Pi-hole) whether a name still resolves to the right address.

Configure ``dns_checks: [{name, server, host, expect?}]``. Uses a plain UDP query, so it tests the server itself and
not the resolver of this container.
"""
import random
import socket
import struct
import threading
import time

HOST_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._")


def _skip_name(buf, pos):
    while True:
        n = buf[pos]
        if n == 0:
            return pos + 1
        if n & 0xC0 == 0xC0:
            return pos + 2
        pos += 1 + n


def resolve(server, host, timeout=2.0, port=53):
    """A record addresses for ``host`` from ``server``. Raises OSError/ValueError when there is no usable answer."""
    if not host or set(host) - HOST_OK or any(not 0 < len(p) < 64 for p in host.rstrip(".").split(".")):
        raise ValueError("bad host name")
    qid = random.randrange(65536)
    query = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    query += b"".join(bytes([len(p)]) + p.encode() for p in host.rstrip(".").split(".")) + b"\0" + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(query, (server, port))
        buf, _ = s.recvfrom(1500)
    if len(buf) < 12 or struct.unpack(">H", buf[:2])[0] != qid:
        raise ValueError("bad reply")
    rcode, answers = buf[3] & 0x0F, struct.unpack(">H", buf[6:8])[0]
    if rcode:
        raise ValueError(f"dns error {rcode}")
    pos = _skip_name(buf, 12) + 4
    ips = []
    for _ in range(answers):
        pos = _skip_name(buf, pos)
        rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", buf[pos:pos + 10])
        pos += 10
        if rtype == 1 and rdlen == 4:
            ips.append(".".join(str(b) for b in buf[pos:pos + 4]))
        pos += rdlen
    if not ips:
        raise ValueError("no answer")
    return ips


def check(entry, now=None):
    out = {"name": entry["name"], "host": entry["host"], "ok": False, "ips": [], "ms": None, "error": ""}
    start = time.time()
    try:
        out["ips"] = resolve(entry["server"], entry["host"])
        out["ms"] = round((time.time() - start) * 1000)
        out["ok"] = not entry.get("expect") or entry["expect"] in out["ips"]
        if not out["ok"]:
            out["error"] = f"expected {entry['expect']}"
    except (OSError, ValueError, struct.error, IndexError) as e:
        out["error"] = str(e) or e.__class__.__name__
    return out


class DnsChecker:
    def __init__(self, entries, interval=300):
        self.entries = [e for e in (entries or []) if isinstance(e, dict) and e.get("name") and e.get("server") and e.get("host")]
        self.interval = interval
        self.results = []
        self.on_update = None
        self._lock = threading.Lock()

    def start(self):
        if self.entries:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.refresh()
            except Exception:
                pass
            time.sleep(self.interval)

    def refresh(self):
        results = [check(e) for e in self.entries]
        with self._lock:
            self.results = results
        if self.on_update:
            self.on_update(results)

    def get(self):
        with self._lock:
            return list(self.results)
