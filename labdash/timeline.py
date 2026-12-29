"""One stream of everything that happened: alerts, power actions, updates, maintenance and reminders."""
import os


def merge(events, actions, limit=300):
    """Combine stored alert/system events and action-log rows into one list, newest first.

    Each item: ``t`` (unix time), ``kind`` (alert, system or action), ``level`` (ok, info, warn, bad), ``title``, ``text``.
    """
    items = []
    for e in events or []:
        kind = "system" if e.get("level") == "system" else "alert"
        items.append({"t": e["t"], "kind": kind, "level": "info" if kind == "system" else e.get("level") or "info",
                      "title": e.get("title") or "", "text": e.get("text") or ""})
    for a in actions or []:
        ok = bool(a.get("ok"))
        text = "via " + str(a.get("source") or "?") + ("" if ok else ": " + str(a.get("detail") or "failed"))
        items.append({"t": a["ts"], "kind": "action", "level": "info" if ok else "bad",
                      "title": f"{a.get('action')} {a.get('target')}" + ("" if ok else " failed"), "text": text})
    items.sort(key=lambda i: i["t"], reverse=True)
    return items[:limit]


def about(items, term):
    """Keep the items that mention ``term`` (a service name or guest id) in title or text, case-insensitive."""
    term = str(term or "").strip().lower()
    if not term:
        return items
    return [i for i in items if term in (i["title"] + " " + i["text"]).lower()]


def record_version(history, path, version):
    """Write a system event when the running version differs from the one seen at the previous start."""
    try:
        with open(path, encoding="utf-8") as f:
            old = f.read().strip()
    except OSError:
        old = ""
    if old == version:
        return False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(version)
    except OSError:
        return False
    if old and history:
        history.add_event(f"Labdash updated: {old} to {version}", "", "system")
        return True
    return False
