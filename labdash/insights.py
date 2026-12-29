"""Small conclusions drawn from data Labdash already has: what happened since yesterday and which guests have the wrong amount of RAM."""
import time

MIN_SAMPLES = 1000          # roughly 17 hours of one-per-minute samples; less says nothing about a guest
MIN_SIZE = 1 << 30          # below 1 GB there is little to win


def since(events, actions, now=None, hours=24):
    """Alerts and actions of the last ``hours``: counts per level and the newest titles."""
    start = (now or time.time()) - hours * 3600
    recent = [e for e in events if e.get("t", 0) >= start]
    counts = {"bad": 0, "warn": 0, "ok": 0, "info": 0}
    for e in recent:
        counts[e.get("level") if e.get("level") in counts else "info"] += 1
    done = [a for a in actions if a.get("t", a.get("ts", 0)) >= start]
    return {"hours": hours, "counts": counts, "total": len(recent), "actions": len(done),
            "latest": [{"t": e["t"], "level": e.get("level", "info"), "title": e.get("title", "")} for e in recent[:5]]}


def ram_advice(stats, guests):
    """``stats`` is ``{guest id: (average %, peak %, samples)}`` -> guests that could do with less, or need more, memory."""
    out = []
    for g in guests:
        size = g.get("mem_total") or 0
        row = stats.get(str(g.get("id")))
        if not g.get("running") or size < MIN_SIZE or not row or row[2] < MIN_SAMPLES:
            continue
        avg, peak = row[0], row[1]
        if peak < 35:
            step = 256 << 20
            want = max(512 << 20, int(-(-size * peak / 100 * 1.6 // step)) * step)
            if size - want >= 512 << 20:
                out.append({"id": g["id"], "name": g.get("name"), "kind": "less", "avg": round(avg), "peak": round(peak), "size": size, "suggest": want})
        elif avg > 85:
            out.append({"id": g["id"], "name": g.get("name"), "kind": "more", "avg": round(avg), "peak": round(peak), "size": size, "suggest": None})
    return sorted(out, key=lambda x: -(x["size"] - (x["suggest"] or 0)))[:8]
