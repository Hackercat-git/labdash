"""The map: what runs where. Joins guests, nodes, other machines and the reverse-proxy routes on their IP address."""


def _route(h):
    scheme = h.get("scheme") if h.get("scheme") in ("http", "https") else "http"
    domain = str(h.get("domain"))
    return {"domain": domain, "url": f"https://{domain}", "to": f"{scheme}://{h.get('forward_host')}:{h.get('forward_port')}",
            "port": h.get("forward_port")}


def build(data, routes):
    """Return ``{"rows": [...], "loose": [...]}``.

    Every row is one machine (node, container, VM or other host) with its IP, the proxy routes that point at it and,
    for containers, the ports found open. ``loose`` holds routes whose target IP belongs to no known machine, which is
    usually an old proxy rule.
    """
    by_ip = {}
    for h in routes or []:
        if isinstance(h, dict) and h.get("domain"):
            by_ip.setdefault(str(h.get("forward_host") or ""), []).append(_route(h))
    used, rows = set(), []

    def row(kind, ident, name, ip, **extra):
        found = by_ip.get(ip or "", []) if ip else []
        if found:
            used.add(ip)
        rows.append({"kind": kind, "id": ident, "name": name, "ip": ip, "routes": found, **extra})

    for n in data.get("nodes") or []:
        row("node", n["name"], n["name"], n.get("ip"), online=bool(n.get("online")), tailscale=n.get("tailscale"))
    protected = set(data.get("protected") or [])
    for g in sorted(data.get("guests") or [], key=lambda x: x["id"]):
        row("vm" if g.get("type") == "VM" else "ct", g["id"], g["name"], g.get("ip"), node=g.get("node"),
            online=bool(g.get("running")), expected_stopped=bool(g.get("expected_stopped")),
            ports=[{"port": p["port"], "label": p.get("label")} for p in g.get("ports") or []],
            tags=list(g.get("tags") or []), note=g.get("note"), protected=g["id"] in protected,
            updates=(data.get("updates") or {}).get(str(g["id"])))
    for h in data.get("hosts") or []:
        row("host", h["name"], h["name"], h.get("ip"), online=bool(h.get("online")), os=h.get("os"))
    loose = [r for ip, found in by_ip.items() if ip not in used for r in found]
    return {"rows": rows, "loose": sorted(loose, key=lambda r: r["domain"])}
