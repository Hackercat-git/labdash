"""Capacity planner: would a new container or VM fit on a node, judged by what is actually in use."""

GB = 1073741824
RAM_LIMIT = 0.85          # used RAM share after adding the guest
SWAP_LIMIT = 0.50         # a node that already swaps this much is full, whatever "free" RAM says
DISK_LIMIT = 0.90


def fit(nodes, guests, ram_gb, disk_gb):
    """One verdict per online node: ``ok``, ``tight`` or ``no``, with the numbers and the reasons behind it."""
    out = []
    for n in nodes or []:
        if not n.get("online"):
            continue
        ram, disk = ram_gb * GB, disk_gb * GB
        mem_total, disk_total = n.get("mem_total") or 0, n.get("disk_total") or 0
        mem_used, disk_used = n.get("mem_used") or 0, n.get("disk_used") or 0
        swap_total, swap_used = n.get("swap_total") or 0, n.get("swap_used") or 0
        mine = [g for g in guests or [] if g.get("node") == n["name"] and g.get("running")]
        promised = sum(g.get("mem_total") or 0 for g in mine)
        reasons, level = [], "ok"
        if not mem_total:
            out.append({"node": n["name"], "verdict": "no", "reasons": ["no memory figures for this node"]})
            continue
        after = (mem_used + ram) / mem_total
        swap = swap_used / swap_total if swap_total else 0
        if after > RAM_LIMIT:
            level = "no"
            reasons.append(f"RAM would reach {after * 100:.0f}% (limit {RAM_LIMIT * 100:.0f}%)")
        elif after > RAM_LIMIT - 0.10:
            level = "tight"
            reasons.append(f"RAM would reach {after * 100:.0f}%")
        if swap > SWAP_LIMIT:
            level = "no"
            reasons.append(f"swap is already {swap * 100:.0f}% full")
        if disk_total and (disk_used + disk) / disk_total > DISK_LIMIT:
            level = "no"
            reasons.append(f"storage would reach {(disk_used + disk) / disk_total * 100:.0f}%")
        if (promised + ram) > mem_total * 1.25 and level == "ok":
            level = "tight"
            reasons.append(f"{(promised + ram) / GB:.0f} GB promised to guests on {mem_total / GB:.0f} GB")
        out.append({"node": n["name"], "verdict": level, "reasons": reasons or ["fits with room to spare"],
                    "ram_after": round(after * 100), "ram_free_gb": round((mem_total * RAM_LIMIT - mem_used) / GB, 1),
                    "swap": round(swap * 100), "disk_free_gb": round((disk_total * DISK_LIMIT - disk_used) / GB, 1) if disk_total else None})
    return out
