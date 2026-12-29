"""Longer-lived usage figures: traffic per guest per day, disk growth per guest, internet outages and Minecraft playtime."""
import socket
import time

KEEP_DAYS = 45
MAX_GAP = 300           # seconds; a longer pause (restart, outage) is not counted


def _day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def internet_up(targets=(("1.1.1.1", 443), ("8.8.8.8", 443)), timeout=3):
    """True when at least one well-known address accepts a connection."""
    for target in targets:
        try:
            with socket.create_connection(target, timeout=timeout):
                return True
        except OSError:
            continue
    return False


class Usage:
    def __init__(self, history):
        self.h = history
        self.last = {}
        with self.h.lock:
            self.h.conn.execute("CREATE TABLE IF NOT EXISTS traffic (day TEXT, id TEXT, rx REAL, tx REAL, PRIMARY KEY (day, id))")
            self.h.conn.execute("CREATE TABLE IF NOT EXISTS gdisk (day TEXT, id TEXT, used REAL, PRIMARY KEY (day, id))")
            self.h.conn.execute("CREATE TABLE IF NOT EXISTS outages (start INTEGER PRIMARY KEY, stop INTEGER)")
            self.h.conn.execute("CREATE TABLE IF NOT EXISTS playtime (day TEXT, player TEXT, seconds REAL, PRIMARY KEY (day, player))")
            self.h.conn.execute("CREATE TABLE IF NOT EXISTS wear (day TEXT, dev TEXT, life REAL, PRIMARY KEY (day, dev))")
            self.h.conn.commit()

    def record_wear(self, smart, now=None):
        day = _day(now or time.time())
        self._add("INSERT OR REPLACE INTO wear VALUES (?,?,?)",
                  [(day, str(s["dev"]), float(s["life"])) for s in smart or [] if s.get("life") is not None])

    def wear_forecast(self):
        """``{disk: days of life left}`` for disks that lost at least 1% over at least two weeks of samples."""
        with self.h.lock:
            rows = self.h.conn.execute("SELECT dev, day, life FROM wear ORDER BY day").fetchall()
        first, latest = {}, {}
        for dev, day, life in rows:
            first.setdefault(dev, (day, life))
            latest[dev] = (day, life)
        out = {}
        for dev, (day, life) in latest.items():
            start, was = first[dev]
            days = (time.mktime(time.strptime(day, "%Y-%m-%d")) - time.mktime(time.strptime(start, "%Y-%m-%d"))) / 86400
            if days >= 14 and was - life >= 1:
                out[dev] = int(life / ((was - life) / days))
        return out

    def _gap(self, key, now):
        """Seconds since the previous call for ``key``, 0 on the first call or after a long pause."""
        prev, self.last[key] = self.last.get(key), now
        return now - prev if prev and 0 < now - prev <= MAX_GAP else 0

    def _add(self, sql, rows):
        if rows:
            with self.h.lock:
                self.h.conn.executemany(sql, rows)
                self.h.conn.commit()

    def record_guests(self, guests, now=None):
        now = now or time.time()
        day, gap = _day(now), self._gap("traffic", now)
        running = [g for g in guests if g.get("running")]
        if gap:
            self._add("INSERT INTO traffic VALUES (?,?,?,?) ON CONFLICT(day, id) DO UPDATE SET rx=rx+excluded.rx, tx=tx+excluded.tx",
                      [(day, str(g["id"]), g["net_in"] * gap, g["net_out"] * gap) for g in running if g.get("net_in") is not None])
        self._add("INSERT OR REPLACE INTO gdisk VALUES (?,?,?)", [(day, str(g["id"]), g["disk_used"]) for g in running if g.get("disk_used")])

    def record_internet(self, up, now=None):
        now = int(now or time.time())
        with self.h.lock:
            row = self.h.conn.execute("SELECT start FROM outages WHERE stop IS NULL").fetchone()
            if not up and not row:
                self.h.conn.execute("INSERT OR IGNORE INTO outages VALUES (?, NULL)", (now,))
            elif up and row:
                self.h.conn.execute("UPDATE outages SET stop=? WHERE start=?", (now, row[0]))
            self.h.conn.commit()

    def record_players(self, widgets, now=None):
        now = now or time.time()
        gap = self._gap("players", now)
        names = {i["title"] for w in widgets or [] if w.get("type") == "minecraft" and w.get("ok") for i in w.get("items") or []}
        if gap:
            self._add("INSERT INTO playtime VALUES (?,?,?) ON CONFLICT(day, player) DO UPDATE SET seconds=seconds+excluded.seconds",
                      [(_day(now), n, gap) for n in names])

    def prune(self, now=None):
        cut = _day((now or time.time()) - KEEP_DAYS * 86400)
        with self.h.lock:
            for table in ("traffic", "gdisk", "playtime"):
                self.h.conn.execute(f"DELETE FROM {table} WHERE day < ?", (cut,))
            self.h.conn.commit()

    def summary(self, names, now=None):
        """``names`` is ``{guest id as text: name}``."""
        now = now or time.time()
        today, week = _day(now), _day(now - 6 * 86400)
        with self.h.lock:
            q = self.h.conn.execute
            traffic = q("SELECT id, SUM(CASE WHEN day=? THEN rx+tx ELSE 0 END), SUM(rx+tx) FROM traffic WHERE day>=? GROUP BY id", (today, week)).fetchall()
            disk = q("SELECT id, day, used FROM gdisk WHERE day>=? ORDER BY day", (week,)).fetchall()
            outages = q("SELECT start, stop FROM outages WHERE start>=? ORDER BY start DESC", (int(now - 30 * 86400),)).fetchall()
            play = q("SELECT player, SUM(CASE WHEN day=? THEN seconds ELSE 0 END), SUM(seconds) FROM playtime WHERE day>=? GROUP BY player",
                     (today, week)).fetchall()
        first, latest = {}, {}
        for gid, day, used in disk:
            first.setdefault(gid, (day, used))
            latest[gid] = (day, used)
        growth = [{"id": gid, "name": names.get(gid, gid), "bytes": latest[gid][1] - first[gid][1], "since": first[gid][0]}
                  for gid in latest if latest[gid][0] != first[gid][0] and abs(latest[gid][1] - first[gid][1]) >= 100 << 20]
        return {"wear": self.wear_forecast(), "traffic": sorted(({"id": i, "name": names.get(i, i), "today": t, "week": w} for i, t, w in traffic), key=lambda x: -x["week"])[:8],
                "growth": sorted(growth, key=lambda x: -x["bytes"])[:8],
                "outages": {"n": len(outages), "seconds": sum((stop or now) - start for start, stop in outages),
                            "last": [{"start": s, "stop": e} for s, e in outages[:5]]},
                "playtime": sorted(({"player": p, "today": t, "week": w} for p, t, w in play), key=lambda x: -x["week"])[:8]}
