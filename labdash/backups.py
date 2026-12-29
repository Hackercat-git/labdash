"""Backup overview: every archive per guest, recent backup runs and advice on space and gaps."""
from labdash.proxmox import ProxmoxError


def inventory(client, resources):
    """All backup archives, plus the storages that could not be listed. Shared storages are counted once."""
    items, errors, seen = [], [], set()
    for r in resources or []:
        if r.get("type") != "storage" or "backup" not in (r.get("content") or ""):
            continue
        if r.get("status") not in (None, "available"):
            continue
        try:
            found = client._get(f"/nodes/{r['node']}/storage/{r['storage']}/content?content=backup")
        except ProxmoxError:
            errors.append({"node": r["node"], "storage": r["storage"]})
            continue
        for it in found or []:
            key = (r["storage"], it.get("volid")) if r.get("shared") else (r["node"], r["storage"], it.get("volid"))
            if it.get("vmid") is None or key in seen:
                continue
            seen.add(key)
            items.append({"guest": int(it["vmid"]), "time": it.get("ctime", 0), "size": it.get("size", 0),
                          "node": r["node"], "storage": r["storage"]})
    return {"items": items, "errors": errors}


def jobs(client):
    """Scheduled backup jobs (``/cluster/backup``), or None when the token may not read them."""
    try:
        found = client._get("/cluster/backup")
    except ProxmoxError:
        return None
    out = []
    for j in found or []:
        ids = {int(x) for x in str(j.get("vmid") or "").replace(" ", "").split(",") if x.isdigit()}
        out.append({"id": str(j.get("id") or ""), "schedule": str(j.get("schedule") or j.get("starttime") or ""),
                    "storage": str(j.get("storage") or ""), "enabled": str(j.get("enabled", 1)) not in ("0", "False"),
                    "all": str(j.get("all", 0)) in ("1", "True"), "vmids": sorted(ids),
                    "exclude": sorted({int(x) for x in str(j.get("exclude") or "").replace(" ", "").split(",")
                                       if x.isdigit()})})
    return out


def coverage(job_list, guest_ids):
    """Per guest: the ids of the enabled jobs that include it. None when the jobs are unknown."""
    if job_list is None:
        return None
    cover = {gid: [] for gid in guest_ids}
    for j in job_list:
        if not j["enabled"]:
            continue
        for gid in guest_ids:
            if (j["all"] and gid not in j["exclude"]) or gid in j["vmids"]:
                cover[gid].append(j["id"])
    return cover


def runs(client, nodes, limit=15):
    """Recent backup tasks, newest first, with their duration."""
    out = []
    for node in nodes:
        try:
            tasks = client._get(f"/nodes/{node}/tasks?typefilter=vzdump&limit={limit}")
        except ProxmoxError:
            continue
        for t in tasks or []:
            start, end = t.get("starttime", 0), t.get("endtime")
            vmid = str(t.get("id") or "")
            out.append({"node": node, "guest": int(vmid) if vmid.isdigit() else None, "start": start,
                        "seconds": end - start if end else None, "status": str(t.get("status") or "running")})
    return sorted(out, key=lambda t: t["start"], reverse=True)[:limit]


def _gb(size):
    return f"{size / 1e9:.1f} GB"


def overview(data, guests, storages=(), jobs=None, expected_stopped=(), now=None, offsite=()):
    """Combine the inventory with the current guests into rows, the largest archives and advice."""
    items = (data or {}).get("items") or []
    known = {g["id"]: g for g in guests}
    per = {}
    for it in items:
        per.setdefault(it["guest"], []).append(it)
    cover = coverage(jobs, list(known))
    expected = {int(x) for x in expected_stopped}
    rows = []
    for gid, g in sorted(known.items()):
        mine = per.get(gid, [])
        ordered = sorted(mine, key=lambda i: i["time"])
        same = [i for i in ordered if ordered and i["storage"] == ordered[-1]["storage"]]
        rows.append({"id": gid, "name": g["name"], "running": g["running"], "count": len(mine),
                     "size": sum(i["size"] for i in mine),
                     "last_size": same[-1]["size"] if same else None,
                     "change": same[-1]["size"] - same[-2]["size"] if len(same) > 1 else None, "latest": max((i["time"] for i in mine), default=None),
                     "storages": sorted({i["storage"] for i in mine}),
                     "offsite": max((i["time"] for i in mine if i["storage"] in offsite), default=None),
                     "jobs": cover.get(gid, []) if cover is not None else None,
                     "expected_stopped": gid in expected and not g["running"]})
    totals = {}
    for it in items:
        t = totals.setdefault((it["node"], it["storage"]), {"node": it["node"], "storage": it["storage"],
                                                            "count": 0, "size": 0})
        t["count"] += 1
        t["size"] += it["size"]
    name = {gid: g["name"] for gid, g in known.items()}
    largest = [{**i, "name": name.get(i["guest"], "removed")}
               for i in sorted(items, key=lambda i: i["size"], reverse=True)[:10]]

    advice = []
    never = [f"{r['name']} ({r['id']})" for r in rows if r["running"] and not r["count"]]
    if never:
        advice.append("No backup found for running guests: " + ", ".join(never))
    if offsite:
        limit = (now or 0) - 8 * 86400 if now else None
        thin = [f"{r['name']} ({r['id']})" for r in rows if r["running"] and r["count"] and r["id"] not in expected
                and (not r["offsite"] or (limit and r["offsite"] < limit))]
        if thin:
            advice.append("No recent copy outside this node (" + ", ".join(offsite) + ") for: " + ", ".join(thin))
    jumped = []
    for gid, g in sorted(known.items()):
        by_storage = {}
        for i in per.get(gid, []):
            by_storage.setdefault((i.get("node"), i["storage"]), []).append(i)
        for group in by_storage.values():
            last = sorted(group, key=lambda i: i["time"])[-2:]
            if len(last) == 2 and last[1]["size"] > 1.5 * last[0]["size"] and last[1]["size"] - last[0]["size"] > 1e9:
                jumped.append(f"{g['name']} ({gid}) {_gb(last[0]['size'])} to {_gb(last[1]['size'])}")
                break
    if jumped:
        advice.append("Latest backup much larger than the one before: " + ", ".join(jumped))
    gone = [i for i in items if known and i["guest"] not in known]
    if gone:
        ids = ", ".join(str(x) for x in sorted({i["guest"] for i in gone}))
        advice.append(f"Archives of removed guests: {len(gone)} ({_gb(sum(i['size'] for i in gone))}), guest {ids}")
    if cover is not None:
        loose = [f"{r['name']} ({r['id']})" for r in rows if not r["jobs"]]
        if loose:
            advice.append("Not in any enabled backup job (only manual dumps): " + ", ".join(loose))
        job_out = []
        for j in jobs:
            members = [r for r in rows if j["id"] in r["jobs"]]
            since = (now or 0) - 8 * 86400 if now else None
            late = [f"{r['name']} ({r['id']})" for r in members
                    if since and r["storages"] and (r["latest"] or 0) < since and r["running"]]
            job_out.append({"id": j["id"], "schedule": j["schedule"], "storage": j["storage"], "enabled": j["enabled"],
                            "guests": len(members), "late": late})
    else:
        job_out = None
    stopped = [r for r in rows if not r["running"] and r["size"] > 1e9]
    if stopped:
        advice.append("Stopped guests still use " + _gb(sum(r["size"] for r in stopped)) + " of backups: " +
                      ", ".join(r["name"] for r in stopped))
    copies = {}
    for i in items:
        copies.setdefault((i["guest"], i["storage"]), []).append(i)
    extra = sum(x["size"] for group in copies.values() for x in sorted(group, key=lambda i: i["time"])[:-2])
    if extra > 1e9:
        advice.append(f"Keeping only the two newest archives per guest and storage would free {_gb(extra)}")
    for e in (data or {}).get("errors") or []:
        advice.append(f"Cannot list backups on {e['storage']} ({e['node']}): storage offline or missing rights")
    listed = {i["storage"] for i in items}
    for s in storages:
        if s.get("shared") and "backup" in s.get("name", "") and s["name"] not in listed and s.get("used", 0) > 1e9:
            advice.append(f"{s['name']} holds data but lists no backups: the API token probably lacks rights on it")
            break
    return {"rows": rows, "totals": list(totals.values()), "largest": largest, "advice": advice, "jobs": job_out}
