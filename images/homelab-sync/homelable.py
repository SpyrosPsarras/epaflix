import re
import uuid

import build

DESIGN = "Homelab index"
NS = uuid.UUID("5d0f3c3e-6a51-4f0b-9a57-3c2b9e1f7a10")
MARK = ("managed-by", "homelab-sync")
NAME_KEY = "index-name"
HOST_KEYS = {"files", "live-config", "os", "kernel", "packages", "scan-errors"}
COMMON_KEYS = {MARK[0], NAME_KEY, "tags", "source", "gone-since"}
SYNC_KEYS = {
    "hw": COMMON_KEYS | {"model", "serial", "cpu", "memory"},
    "pve": COMMON_KEYS | HOST_KEYS,
    "vm": COMMON_KEYS | HOST_KEYS | {"vmid", "disks"},
    "lxc": COMMON_KEYS | HOST_KEYS | {"vmid", "disks"},
    "app": COMMON_KEYS | {"kind", "namespace", "path", "sync", "health", "indexed"},
    "k3s": COMMON_KEYS | {"nodes"},
    "sw": COMMON_KEYS | {"model", "chassis"},
    "router": COMMON_KEYS | {"mac"},
}


def sync_keys(name):
    return SYNC_KEYS.get(name.split("/", 1)[0].lower(), COMMON_KEYS)


LINKS = {"pve": "virtual", "k3s": "cluster"}
TYPES = {"hw": "server", "pve": "proxmox", "vm": "vm", "lxc": "lxc", "sw": "switch", "router": "router", "k3s": "proxmox"}
BMC_NAMES = ("iLO", "iDRAC", "BMC")
NEST = {"pve": ("vm", "lxc"), "k3s": ("app",)}
COLS = {"pve": 3, "k3s": 8}
ICONS = {"k3s": "brand:k3s"}
ROWS = ("hw", "pve", "app", "k3s")
ABOVE = {"sw": -1, "router": -2}
OWNED = ("label", "type", "ip", "check_method", "check_target", "properties", "notes",
         "parent_id", "container_mode", "cpu_count", "ram_gb")
STEP_X, ROW_Y, GUEST_X, GUEST_Y, GUEST_COLS = 260, 700, 220, 120, 3
BOX_W = GUEST_COLS * GUEST_X + 40
IP = re.compile(r"(?:^|,)ip=(\d{1,3}(?:\.\d{1,3}){3})(?:/\d+)?(?:,|$)")


def node_id(name):
    return str(uuid.uuid5(NS, name.lower()))


def edge_id(source, target, label=None):
    return str(uuid.uuid5(NS, f"edge:{source}:{target}" + (f":{label}" if label else "")))


def _want(source, target, kind, label=None, up=False):
    e = {"id": edge_id(source, target, label), "source": source, "target": target, "type": kind,
         "source_handle": "top" if up else "bottom", "target_handle": "bottom" if up else "top"}
    if label:
        e["label"] = label
    return e


def _edges(nodes_items, stored_edges, ids, kept, hold=frozenset()):
    desired = {}
    for it in nodes_items:
        kind = LINKS.get(it["name"].split("/", 1)[0].lower())
        target = node_id(it["name"])
        for host in it.get("runsOn") or [] if kind else []:
            source = node_id(host)
            if source in ids and target in ids:
                desired[edge_id(source, target)] = _want(source, target, kind)
        for link in it.get("links") or []:
            source = node_id(link["peer"])
            if source in ids and target in ids:
                w = _want(source, target, link["type"], link["label"], up=True)
                desired[w["id"]] = w
    out = []
    for e in stored_edges:
        if e.get("source") not in ids or e.get("target") not in ids:
            continue
        if e.get("id") not in (edge_id(e.get("source"), e.get("target")),
                               edge_id(e.get("source"), e.get("target"), e.get("label"))):
            desired.pop(e.get("id"), None)
            out.append(e)
        elif e["id"] in desired:
            want = desired.pop(e["id"])
            out.append(dict(e, type=want["type"]))
        elif e.get("target") in kept or e.get("source") in kept or (
                e.get("source") in hold and (e.get("label") or "").split(" ↔ ")[0] in BMC_NAMES):
            out.append(e)
    return out + list(desired.values())


def node_type(name):
    return TYPES.get(name.split("/", 1)[0].lower(), "generic")


def ips(hosts, scans):
    out = {}
    for alias, target in hosts.items():
        addr = target.rsplit("@", 1)[-1]
        if (scans.get(alias) or {}).get("pve"):
            out[f"hw/{alias}"] = addr
    by_name = {}
    for scan in scans.values():
        pve = (scan or {}).get("pve") or {}
        for r in pve.get("resources", []):
            # A guest on an offline node has no name in /cluster/resources.
            if r.get("type") not in ("qemu", "lxc") or not r.get("name"):
                continue
            prefix = "vm" if r["type"] == "qemu" else "lxc"
            short = r["name"].split(".")[0]
            cfg = (pve.get("guests") or {}).get(str(r["vmid"])) or {}
            by_name[short] = f"{prefix}/{short}"
            for key in ("net0", "ipconfig0"):
                m = IP.search(str(cfg.get(key) or ""))
                if m:
                    out[f"{prefix}/{short}"] = m.group(1)
                    break
    for alias, target in hosts.items():
        if (scans.get(alias) or {}).get("pve"):
            continue
        name = ((scans.get(alias) or {}).get("host") or "").split(".")[0]
        guest = by_name.get(name) or by_name.get(alias)
        if guest:
            out[guest] = target.rsplit("@", 1)[-1]
    return out


def _props(it):
    props = [{"key": MARK[0], "value": MARK[1]}, {"key": NAME_KEY, "value": it["name"]}] if "sync" in (it.get("tags") or []) else []
    other = sorted(t for t in it.get("tags") or [] if t != "sync")
    if other:
        props.append({"key": "tags", "value": ", ".join(other)})
    props += [{"key": k, "value": v} for k, v in sorted((it.get("labels") or {}).items())]
    return [dict(p, icon=None, visible=False) for p in props]


def _prop(node, key):
    return next((p.get("value") for p in node.get("properties") or [] if p.get("key") == key), None)


def _name(node):
    return _prop(node, NAME_KEY) or node.get("label") or ""


def _is_sync(node):
    return _prop(node, MARK[0]) == MARK[1] and node.get("id") == node_id(_name(node))


def check_canvas(canvas):
    if not (isinstance(canvas, dict) and isinstance(canvas.get("nodes"), list) and isinstance(canvas.get("edges"), list)
            and isinstance(canvas.get("viewport"), dict) and "custom_style" in canvas):
        raise ValueError("incomplete canvas response")
    return canvas


def _merge_props(new, old, reserved):
    old_by = {p.get("key"): p for p in old or []}
    out = [dict(p, icon=(old_by.get(p["key"]) or {}).get("icon"), visible=(old_by.get(p["key"]) or {}).get("visible", False))
           for p in new]
    keys = {p["key"] for p in new}
    return out + [dict(p, value=build.scrub(p["value"])) if isinstance(p.get("value"), str) else p for p in old or []
                  if p.get("key") not in keys and p.get("key") not in reserved]


def stored_items(canvas):
    items, raw = [], []
    for n in canvas.get("nodes") or []:
        if not _is_sync(n):
            raw.append(n)
            continue
        props = {p.get("key"): p.get("value") for p in n.get("properties") or []}
        tags = ["sync"] + [t.strip() for t in (props.pop("tags", "") or "").split(",") if t.strip()]
        props.pop(MARK[0], None)
        props.pop(NAME_KEY, None)
        items.append({"name": _name(n), "tags": tags, "labels": props, "notes": n.get("notes"), "runsOn": [], "node": n})
    return items, raw


def _row(name):
    prefix = name.split("/", 1)[0].lower()
    return ABOVE.get(prefix, ROWS.index(prefix) if prefix in ROWS else len(ROWS))


def _step(row):
    return BOX_W + 40 if row == ROWS.index("pve") else STEP_X


def _prefix(name):
    return (name or "").split("/", 1)[0].lower()


def _host(it, names):
    host = ((it.get("runsOn") or [""])[0] or "")
    ok = _prefix(it["name"]) in NEST.get(_prefix(host), ()) and host.lower() in names
    return host if ok else None


def _slot(node, cols):
    return round(((node.get("pos_y") or 0) - 60) / GUEST_Y) * cols + round(((node.get("pos_x") or 0) - 20) / GUEST_X)


def _place(name, parent, taken, children, cols=GUEST_COLS):
    if parent:
        used = children.setdefault(parent, set())
        i = 0
        while i in used:
            i += 1
        used.add(i)
        return 20 + (i % cols) * GUEST_X, 60 + (i // cols) * GUEST_Y
    row, col = _row(name), 0
    while (row, col) in taken:
        col += 1
    taken.add((row, col))
    return col * _step(row), row * ROW_Y


def payload(items, canvas, ip_map, design_id, hold=()):
    stored = {n["id"]: n for n in canvas.get("nodes") or [] if _is_sync(n)}
    raw = [dict(n, changed_facts=[]) for n in canvas.get("nodes") or [] if not _is_sync(n)]
    raw_ids = {n["id"] for n in raw}
    nodes_items = [it for it in items if it.get("kind") != "Service"]
    names = {it["name"].lower() for it in nodes_items}
    guests = {}
    for it in nodes_items:
        host = _host(it, names)
        if host:
            guests[host.lower()] = guests.get(host.lower(), 0) + 1
    taken, children, nodes = set(), {}, []
    moving = {node_id(it["name"]) for it in nodes_items
              if "node" not in it and (stored.get(node_id(it["name"])) or {}).get("parent_id")
              != (node_id(h) if (h := _host(it, names)) else None)}
    parent_cols = {node_id(it["name"]): COLS.get(_prefix(it["name"]), GUEST_COLS) for it in nodes_items}
    for n in [n for n in stored.values() if n["id"] not in moving] + raw:
        if n.get("parent_id"):
            children.setdefault(n["parent_id"], set()).add(_slot(n, parent_cols.get(n["parent_id"], GUEST_COLS)))
    for n in stored.values():
        if n.get("parent_id"):
            continue
        else:
            row = _row(_name(n))
            taken.add((row, round((n.get("pos_x") or 0) / _step(row))))
    for it in nodes_items:
        name = it["name"]
        nid = node_id(name)
        if nid in raw_ids:
            continue
        old = stored.get(nid)
        if old and "node" in it:
            node = dict(old)
            node["properties"] = _merge_props(_props(it), old.get("properties"), sync_keys(name))
            node["notes"] = it.get("notes")
            nodes.append(node)
            continue
        base = {k: v for k, v in (old or {}).items() if k not in OWNED}
        base["id"] = nid
        host = _host(it, names)
        parent = node_id(host) if host else None
        if not old or old.get("parent_id") != parent:
            base["pos_x"], base["pos_y"] = _place(name, parent, taken, children, COLS.get(_prefix(host), GUEST_COLS))
        if node_type(name) == "proxmox" and not (old or {}).get("container_mode"):
            cols = COLS.get(_prefix(name), GUEST_COLS)
            base["width"] = cols * GUEST_X + 40
            base["height"] = 80 + -(-guests.get(name.lower(), 0) // cols) * GUEST_Y
        if _prefix(name) in ICONS and not base.get("custom_icon"):
            base["custom_icon"] = ICONS[_prefix(name)]
        ip = ip_map.get(name)
        base.update({
            "label": name,
            "type": node_type(name),
            "ip": ip,
            "check_method": "ping" if ip else None,
            "check_target": ip,
            "properties": _merge_props(_props(it), (old or {}).get("properties"), sync_keys(name)),
            "notes": it.get("notes"),
            "parent_id": parent,
            "container_mode": node_type(name) == "proxmox",
            "cpu_count": it.get("cores"),
            "ram_gb": it.get("ram"),
        })
        nodes.append(base)
    ids = {n["id"] for n in nodes} | raw_ids
    for n in nodes:
        if n["parent_id"] not in ids:
            n["parent_id"] = None
    missing = set(stored) - ids
    if missing:
        raise ValueError(f"{len(missing)} stored nodes would be deleted")
    kept = {n["id"] for n in canvas.get("nodes") or []} - {node_id(it["name"]) for it in nodes_items if "node" not in it}
    edges = _edges(nodes_items, canvas.get("edges") or [], ids, kept, {node_id(h) for h in hold})
    return {"design_id": design_id, "nodes": nodes + raw, "edges": edges,
            "viewport": canvas.get("viewport") or {}, "custom_style": canvas.get("custom_style")}


def workload_docs(items):
    by_parent = {}
    for it in sorted((i for i in items if i.get("kind") == "Service"), key=lambda i: i["name"].lower()):
        parent = (it.get("runsOn") or [None])[0]
        if not parent:
            continue
        lines = [f"## {it['name']}", ""]
        lines += [f"- **{k}**: {v}" for k, v in sorted((it.get("labels") or {}).items())]
        by_parent.setdefault(parent, []).append("\n".join(lines))
    return {p: "\n\n".join(parts) + "\n" for p, parts in by_parent.items()}
