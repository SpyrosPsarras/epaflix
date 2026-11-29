import ipaddress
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
    "physaddr": "1.3.6.1.2.1.2.2.1.6",
}
class SnmpError(Exception):
    pass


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


def mac_bytes(value):
    if re.fullmatch(r"[0-9A-Fa-f]{1,2}(:[0-9A-Fa-f]{1,2}){5}", value):
        return bytes(int(x, 16) for x in value.split(":"))
    return raw_bytes(value)


def chassis_and_next(chassis):
    n = int.from_bytes(chassis, "big")
    return {mac(chassis), mac(((n + 1) % (1 << 48)).to_bytes(6, "big"))}


def mac(b):
    return ":".join(f"{x:02x}" for x in b)


def port_id(value):
    b = raw_bytes(value)
    text = b.decode("latin-1")
    return text if text.isprintable() and text.strip() else mac(b)


def suffix(oid, base):
    return oid[len(base) + 1:]


def facts(raw):
    for key, text in raw.items():
        if key != "physaddr" and any(v.startswith(("No Such", "No more variables")) for _, v in rows(text)):
            raise SnmpError(f"{key}: no such object")
    names = {suffix(o, OIDS["ifname"]): port_id(v) for o, v in rows(raw.get("ifname"))}
    bport = {suffix(o, OIDS["bport"]): v for o, v in rows(raw.get("bport"))}
    if not names or not bport:
        raise SnmpError("no ports")
    reported = {b: names[i] for b, i in bport.items() if i in names}
    ports = {b: reported.get(b, f"port {b}") for b in bport}
    fdb = {}
    fdb_rows = rows(raw.get("fdb"))
    for o, v in fdb_rows:
        octets = suffix(o, OIDS["fdb"]).split(".")[1:]
        if len(octets) == 6 and v in ports:
            fdb.setdefault(mac(bytes(int(x) for x in octets)), set()).add(v)
    if fdb_rows and not fdb:
        raise SnmpError("address table does not map to bridge ports")
    remport = {suffix(o, OIDS["remport"]): port_id(v) for o, v in rows(raw.get("remport"))}
    lldp = []
    for o, v in rows(raw.get("remchassis")):
        idx = suffix(o, OIDS["remchassis"])
        if idx.count(".") == 2:
            lldp.append((idx.split(".")[1], mac(raw_bytes(v)), remport.get(idx)))
    chassis = next((raw_bytes(v) for _, v in rows(raw.get("chassis"))), b"")
    if len(chassis) != 6:
        raise SnmpError("no chassis id")
    descr = next((v for _, v in rows(raw.get("descr"))), None)
    own = {mac(b) for _, v in rows(raw.get("physaddr")) if len(b := mac_bytes(v)) == 6 and any(b)} | chassis_and_next(chassis)
    return {"descr": descr, "chassis": mac(chassis), "ports": ports, "reported": reported, "fdb": fdb, "lldp": lldp,
            "own": own}


def host_macs(scans):
    out = {}
    for alias, scan in scans.items():
        if not scan.get("pve"):
            continue
        for nic in (scan.get("hardware") or {}).get("nics") or []:
            name, addr = nic.get("ifname") or "", (nic.get("address") or "").lower()
            if nic.get("link_type") == "ether" and addr and not VIRTUAL.match(name):
                out.setdefault(addr, set()).add((f"hw/{alias}", name))
        bmc = scan.get("bmc") or {}
        if bmc.get("mac"):
            out.setdefault(bmc["mac"].lower(), set()).add((f"hw/{alias}", bmc_name(scan)))
    return {m: next(iter(owners)) for m, owners in out.items() if len(owners) == 1}


def bmc_name(scan):
    vendor = ((scan.get("hardware") or {}).get("vendor") or "").lower()
    return "iLO" if vendor.startswith("hp") else "iDRAC" if vendor.startswith("dell") else "BMC"


def bmc_addresses(scans):
    out = set()
    for s in scans.values():
        value = (s.get("bmc") or {}).get("ip")
        if not isinstance(value, str):
            continue
        try:
            ip = ipaddress.IPv4Address(value)
        except ValueError:
            continue
        if ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_link_local):
            out.add(str(ip))
    return sorted(out)


def bmc_failed(scans):
    return {f"hw/{a}" for a, s in scans.items() if s.get("pve") and (s.get("bmc") or {}).get("error")}


def gateway(scans):
    return next(((g["ip"], g["mac"].lower()) for _, s in sorted(scans.items())
                 if (g := s.get("gateway") or {}).get("ip") and g.get("mac")), None)


def items(scans, switch_facts, targets, known_chassis=None):
    sw = {name: f for name, f in switch_facts.items() if f}
    chassis = {c: n for c, n in (known_chassis or {}).items() if n in targets}
    chassis.update({f["chassis"]: name for name, f in sw.items()})
    gw = gateway(scans)
    hosts = host_macs(scans)
    owned = {}
    for name, f in sw.items():
        for m in f.get("own", ()):
            owned.setdefault(m, set()).add(name)
    links = {name: [] for name in sw}
    uplinks = {name: set() for name in sw}
    pairs = {}
    for name, f in sw.items():
        for local, rem_chassis, rem_port in f["lldp"]:
            peer = chassis.get(rem_chassis)
            if not peer or peer == name:
                continue
            uplinks[name].add(local)
            if peer in sw:
                match = [bp for bp, port in sw[peer]["reported"].items() if port == rem_port]
                if len(match) == 1:
                    uplinks[peer].add(match[0])
            here = f["ports"].get(local, local)
            a, b = sorted((name, peer))
            ports = (here, rem_port) if name == a else (rem_port, here)
            pairs.setdefault((a, b), {})[name] = ports
    for (a, b), seen in sorted(pairs.items()):
        if b in links:
            pa, pb = seen.get(b) or seen[a]
            links[b].append({"peer": f"sw/{a}", "label": f"{pa} ↔ {pb}", "type": "ethernet"})
    sightings = {}
    for name, f in sw.items():
        for addr, bports in f["fdb"].items():
            for bp in bports - uplinks[name]:
                sightings.setdefault(addr, set()).add((name, bp))
    for addr, where in sorted(sightings.items()):
        if len(where) != 1:
            continue
        name, bp = next(iter(where))
        port = sw[name]["ports"].get(bp, bp)
        if addr in hosts:
            node, nic = hosts[addr]
            links[name].append({"peer": node, "label": f"{nic} ↔ {port}", "type": "ethernet"})
        elif gw and addr == gw[1]:
            links[name].append({"peer": f"router/{gw[0]}", "label": port, "type": "ethernet"})
        elif len(owned.get(addr, ())) == 1 and (owner := next(iter(owned[addr]))) != name:
            links[name].append({"peer": f"sw/{owner}", "label": f"mgmt ↔ {port}", "type": "ethernet"})
    out = []
    if gw:
        out.append({"kind": "Network", "name": f"router/{gw[0]}", "tags": ["sync"],
                    "labels": {"source": "gateway", "mac": gw[1]}, "runsOn": []})
    for name in sorted(sw):
        f = sw[name]
        labels = {"source": f"snmp:{name}", "chassis": f["chassis"]}
        if f.get("descr"):
            labels["model"] = f["descr"]
        out.append({"kind": "Network", "name": f"sw/{name}", "tags": ["sync"], "labels": labels,
                    "runsOn": [], "links": sorted(links[name], key=lambda l: (l["peer"], l["label"]))})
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
