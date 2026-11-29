import re

OIDS = {
    "descr": "1.3.6.1.2.1.1.1.0",
    "chassis": "1.0.8802.1.1.2.1.3.2.0",
    "ifname": "1.3.6.1.2.1.31.1.1.1.1",
    "bport": "1.3.6.1.2.1.17.1.4.1.2",
    "fdb": "1.3.6.1.2.1.17.7.1.2.2.1.2",
    "locport": "1.0.8802.1.1.2.1.3.7.1.3",
    "remchassis": "1.0.8802.1.1.2.1.4.1.1.5",
    "remport": "1.0.8802.1.1.2.1.4.1.1.7",
}
VIRTUAL = re.compile(r"^(lo|vmbr|br-|bond|veth|tap|fwbr|fwpr|fwln|docker|cni|flannel|cali|vxlan|kube|tailscale|wg)")


def rows(text):
    out = []
    for line in (text or "").splitlines():
        oid, _, value = line.strip().partition(" ")
        if oid.startswith("."):
            out.append((oid[1:], value.strip().strip('"').strip()))
    return out


def raw_bytes(value):
    parts = value.split()
    if parts and all(re.fullmatch(r"[0-9A-Fa-f]{2}", p) for p in parts):
        return bytes(int(p, 16) for p in parts)
    return value.encode()


def mac(b):
    return ":".join(f"{x:02x}" for x in b)


def port_id(value):
    b = raw_bytes(value)
    text = b.decode("latin-1")
    return text if text.isprintable() and text.strip() else mac(b)


def suffix(oid, base):
    return oid[len(base) + 1:]


def facts(raw):
    ifname = {suffix(o, OIDS["ifname"]): v for o, v in rows(raw.get("ifname"))}
    bport = {suffix(o, OIDS["bport"]): ifname.get(v, v) for o, v in rows(raw.get("bport"))}
    fdb = {}
    for o, v in rows(raw.get("fdb")):
        octets = suffix(o, OIDS["fdb"]).split(".")[1:]
        if len(octets) == 6 and v in bport:
            fdb[mac(bytes(int(x) for x in octets))] = bport[v]
    locport = {suffix(o, OIDS["locport"]): port_id(v) for o, v in rows(raw.get("locport"))}
    remport = {suffix(o, OIDS["remport"]): port_id(v) for o, v in rows(raw.get("remport"))}
    lldp = []
    for o, v in rows(raw.get("remchassis")):
        idx = suffix(o, OIDS["remchassis"])
        local = idx.split(".")[1] if idx.count(".") == 2 else None
        lldp.append((locport.get(local, local), mac(raw_bytes(v)), remport.get(idx)))
    chassis = next((mac(raw_bytes(v)) for _, v in rows(raw.get("chassis"))), None)
    descr = next((v for _, v in rows(raw.get("descr"))), None)
    return {"descr": descr, "chassis": chassis, "fdb": fdb, "lldp": lldp}


def host_macs(scans):
    out = {}
    for alias, scan in scans.items():
        if not scan.get("pve"):
            continue
        for nic in (scan.get("hardware") or {}).get("nics") or []:
            name, addr = nic.get("ifname") or "", (nic.get("address") or "").lower()
            if nic.get("link_type") == "ether" and addr and not VIRTUAL.match(name):
                out.setdefault(addr, (f"hw/{alias}", []))[1].append(name)
    return {m: (node, "+".join(sorted(names))) for m, (node, names) in out.items()}


def gateway(scans):
    return next(((g["ip"], g["mac"].lower()) for _, s in sorted(scans.items())
                 if (g := s.get("gateway") or {}).get("ip") and g.get("mac")), None)


def items(scans, switch_facts, targets, known_chassis=None):
    sw = {name: f for name, f in switch_facts.items() if f}
    chassis = dict(known_chassis or {})
    chassis.update({f["chassis"]: name for name, f in sw.items() if f.get("chassis")})
    gw = gateway(scans)
    hosts = host_macs(scans)
    out = []
    if gw:
        out.append({"kind": "Network", "name": f"router/{gw[0]}", "tags": ["sync"],
                    "labels": {"source": "gateway", "mac": gw[1]}, "runsOn": []})
    for name in sorted(sw):
        f = sw[name]
        uplinks, links = set(), []
        for local, rem_chassis, rem_port in f["lldp"]:
            peer = chassis.get(rem_chassis)
            if peer and peer != name:
                uplinks.add(local)
                if peer < name:
                    links.append({"peer": f"sw/{peer}", "label": f"{rem_port} ↔ {local}", "type": "ethernet"})
        for addr, port in sorted(f["fdb"].items()):
            if port in uplinks:
                continue
            if addr in hosts:
                node, nic = hosts[addr]
                links.append({"peer": node, "label": f"{nic} ↔ {port}", "type": "ethernet"})
            elif gw and addr == gw[1]:
                links.append({"peer": f"router/{gw[0]}", "label": port, "type": "ethernet"})
        labels = {"source": f"snmp:{name}"}
        if f.get("descr"):
            labels["model"] = f["descr"]
        if f.get("chassis"):
            labels["chassis"] = f["chassis"]
        out.append({"kind": "Network", "name": f"sw/{name}", "tags": ["sync"], "labels": labels,
                    "runsOn": [], "links": links})
    return out


def known_chassis(stored):
    return {i["labels"]["chassis"]: i["name"].split("/", 1)[1] for i in stored
            if i.get("name", "").lower().startswith("sw/") and (i.get("labels") or {}).get("chassis")}


def ip_map(scans, targets):
    out = {f"sw/{name}": host for name, (_, host) in targets.items()}
    gw = gateway(scans)
    if gw:
        out[f"router/{gw[0]}"] = gw[0]
    return out


def parse_targets(text):
    out = {}
    for entry in (text or "").split():
        name, _, rest = entry.partition("=")
        version, _, host = rest.partition("@")
        if name and version in ("v2c", "v3") and host:
            out[name] = (version, host)
    return out
