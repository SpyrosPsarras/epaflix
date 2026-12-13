import unittest
import uuid

import build
import fixtures as fx
import homelable as hl
import topology as tp

HOSTS = {"takaros": "root@192.168.10.10", "k3s-worker-61": "ubuntu@192.168.10.61",
         "pihole": "root@192.168.10.32", "truenas": "truenas_admin@192.168.10.200"}


def fresh_items():
    return build.build_items(fx.k8s(), fx.scans(), fx.repo(), set(), {"forgejo", "rackpeek", "loose"})


def canvas_of(body):
    return {"nodes": body["nodes"], "edges": body["edges"], "viewport": body["viewport"],
            "custom_style": body["custom_style"]}


def by_label(body):
    return {n["label"]: n for n in body["nodes"]}


class Homelable(unittest.TestCase):
    def test_node_id_stable(self):
        self.assertEqual(hl.node_id("App/Forgejo"), hl.node_id("app/forgejo"))
        uuid.UUID(hl.node_id("app/forgejo"))

    def test_ips(self):
        scans = fx.scans()
        scans["takaros"]["pve"]["resources"] += [
            {"type": "lxc", "node": "takaros", "vmid": 1077, "name": "static"},
            {"type": "qemu", "node": "takaros", "vmid": 1078, "name": "dhcp"},
            {"type": "qemu", "node": "takaros", "vmid": 1079, "name": "cloud"},
            {"type": "qemu", "node": "shypowder", "vmid": 1064, "status": "unknown"}]
        scans["takaros"]["pve"]["guests"].update({
            "1077": {"net0": "name=eth0,bridge=vmbr0,ip=192.168.10.77/24,gw=192.168.10.1"},
            "1078": {"net0": "virtio=AA:BB,bridge=vmbr0", "ipconfig0": "ip=dhcp"},
            "1079": {"ipconfig0": "ip=192.168.10.79/24,gw=192.168.10.1"}})
        got = hl.ips(HOSTS, scans)
        self.assertEqual(got["hw/takaros"], "192.168.10.10")
        self.assertEqual(got["vm/k3s-worker-61"], "192.168.10.61")
        self.assertEqual(got["lxc/pihole"], "192.168.10.32")
        self.assertEqual(got["vm/truenas"], "192.168.10.200")
        self.assertEqual(got["lxc/static"], "192.168.10.77")
        self.assertEqual(got["vm/cloud"], "192.168.10.79")
        self.assertNotIn("vm/dhcp", got)
        self.assertFalse(any(k.startswith("pve/") for k in got))

    def test_ip_by_reported_hostname(self):
        scans = fx.scans()
        scans["takaros"]["pve"]["resources"].append({"type": "lxc", "node": "takaros", "vmid": 1031, "name": "proxmox-backup-server"})
        scans["takaros"]["pve"]["guests"]["1031"] = {"net0": "name=eth0,bridge=vmbr0,ip=dhcp"}
        scans["proxmox-backup"] = dict(scans["pihole"], host="proxmox-backup-server")
        got = hl.ips(dict(HOSTS, **{"proxmox-backup": "root@192.168.10.31"}), scans)
        self.assertEqual(got["lxc/proxmox-backup-server"], "192.168.10.31")

    def test_proxmox_host_ip_not_given_to_same_named_guest(self):
        scans = fx.scans()
        scans["takaros"]["pve"]["resources"].append({"type": "vm", "node": "takaros", "vmid": 1099, "name": "takaros"})
        scans["takaros"]["pve"]["resources"][-1]["type"] = "qemu"
        got = hl.ips(HOSTS, scans)
        self.assertEqual(got["hw/takaros"], "192.168.10.10")
        self.assertNotIn("vm/takaros", got)

    def test_roundtrip(self):
        items = fresh_items()
        body = hl.payload(items, {}, {}, "d1")
        stored, raw = hl.stored_items(canvas_of(body))
        self.assertEqual(raw, [])
        want = {i["name"]: i for i in items if i["kind"] != "Service"}
        self.assertEqual({s["name"] for s in stored}, set(want))
        for s in stored:
            self.assertEqual(s["tags"], ["sync"])
            self.assertEqual(s["labels"], want[s["name"]]["labels"])

    def test_service_items_not_nodes(self):
        items = fresh_items()
        workloads = {i["name"] for i in items if i["kind"] == "Service"}
        self.assertIn("forgejo/deploy/forgejo", workloads)
        self.assertFalse(workloads & set(by_label(hl.payload(items, {}, {}, "d1"))))

    def test_guest_nested(self):
        nodes = by_label(hl.payload(fresh_items(), {}, {}, "d1"))
        self.assertEqual(nodes["vm/k3s-worker-61"]["parent_id"], hl.node_id("pve/takaros"))
        self.assertEqual(nodes["pve/takaros"]["type"], "proxmox")
        self.assertIs(nodes["pve/takaros"]["container_mode"], True)
        self.assertEqual(nodes["app/forgejo"]["parent_id"], hl.node_id("k3s/epaflix"))

    def test_ping_check(self):
        nodes = by_label(hl.payload(fresh_items(), {}, {"hw/takaros": "192.168.10.10"}, "d1"))
        self.assertEqual((nodes["hw/takaros"]["ip"], nodes["hw/takaros"]["check_method"],
                          nodes["hw/takaros"]["check_target"]), ("192.168.10.10", "ping", "192.168.10.10"))
        self.assertIsNone(nodes["pve/takaros"]["ip"])
        self.assertIsNone(nodes["pve/takaros"]["check_method"])

    def test_hand_made_kept(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        mine = {"id": "hand-1", "label": "my-switch", "type": "switch", "properties": [], "pos_x": 5, "pos_y": 6,
                "device_id": "dev-9", "notes": "mine"}
        edge = {"id": "e1", "source": "hand-1", "target": hl.node_id("hw/takaros"), "type": "ethernet"}
        canvas["nodes"].append(mine)
        canvas["edges"] = [edge]
        canvas["viewport"] = {"x": 1, "y": 2, "zoom": 0.5}
        canvas["custom_style"] = {"bg": "dark"}
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        self.assertIn(dict(mine, changed_facts=[]), body["nodes"])
        self.assertIn(edge, body["edges"])
        self.assertEqual(sum(1 for e in body["edges"] if e["id"] == "e1"), 1)
        self.assertEqual(body["viewport"], {"x": 1, "y": 2, "zoom": 0.5})
        self.assertEqual(body["custom_style"], {"bg": "dark"})

    def test_geometry_kept(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        n = next(x for x in canvas["nodes"] if x["label"] == "app/forgejo")
        n.update(pos_x=4321, pos_y=99, width=300, height=90, custom_colors={"bg": "#123"}, custom_icon="git",
                 device_id="dev-1")
        items = fresh_items()
        items.append(build.item("System", "app/brand-new", "k8s", ["k3s/epaflix"]))
        nodes = by_label(hl.payload(items, canvas, {}, "d1"))
        kept = nodes["app/forgejo"]
        self.assertEqual((kept["pos_x"], kept["pos_y"], kept["width"], kept["height"], kept["custom_colors"],
                          kept["custom_icon"], kept["device_id"]),
                         (4321, 99, 300, 90, {"bg": "#123"}, "git", "dev-1"))
        positions = [(x["pos_x"], x["pos_y"]) for x in nodes.values() if x["parent_id"] is None]
        self.assertEqual(len(positions), len(set(positions)))

    def test_same_ip_hand_card_kept(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        twin = dict(next(n for n in canvas["nodes"] if n["label"] == "hw/takaros"), id="hand-twin", pos_x=7)
        canvas["nodes"].append(twin)
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        self.assertIn(dict(twin, changed_facts=[]), body["nodes"])
        self.assertEqual(sum(1 for n in body["nodes"] if n["label"] == "hw/takaros"), 2)

    def test_human_properties_kept(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        n = next(x for x in canvas["nodes"] if x["label"] == "app/forgejo")
        n["properties"].append({"key": "owner", "value": "spyros", "icon": "user", "visible": True})
        next(p for p in n["properties"] if p["key"] == "health").update(icon="heart", visible=True)
        props = {p["key"]: p for p in by_label(hl.payload(fresh_items(), canvas, {}, "d1"))["app/forgejo"]["properties"]}
        self.assertEqual(props["owner"], {"key": "owner", "value": "spyros", "icon": "user", "visible": True})
        self.assertEqual((props["health"]["icon"], props["health"]["visible"]), ("heart", True))

    def test_sync_keys_cover_build_labels(self):
        for i in fresh_items():
            if i["kind"] != "Service":
                self.assertFalse(set(i["labels"]) - hl.sync_keys(i["name"]), i["name"])

    def test_human_property_with_workload_key_kept(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        n = next(x for x in canvas["nodes"] if x["label"] == "app/forgejo")
        n["properties"].append({"key": "version", "value": "pinned by me", "icon": None, "visible": True})
        n["properties"].append({"key": "owner", "value": "see t3code-work", "icon": None, "visible": True})
        n["properties"].append({"key": "replicas", "value": 0, "icon": None, "visible": True})
        n["properties"].append({"key": "critical", "value": False, "icon": None, "visible": True})
        props = {p["key"]: p["value"] for p in by_label(hl.payload(fresh_items(), canvas, {}, "d1"))["app/forgejo"]["properties"]}
        self.assertEqual(props["version"], "pinned by me")
        self.assertNotIn("t3code-work", props["owner"])
        self.assertEqual((props["replicas"], props["critical"]), (0, False))

    def test_host_and_cluster_edges(self):
        body = hl.payload(fresh_items(), {}, {}, "d1")
        edges = {(e["source"], e["target"]): e for e in body["edges"]}
        host = edges[(hl.node_id("hw/takaros"), hl.node_id("pve/takaros"))]
        self.assertEqual((host["type"], host["id"]), ("virtual", hl.edge_id(host["source"], host["target"])))
        cluster = edges[(hl.node_id("vm/k3s-worker-61"), hl.node_id("k3s/epaflix"))]
        self.assertEqual(cluster["type"], "cluster")
        self.assertNotIn((hl.node_id("vm/k3s-master-51"), hl.node_id("k3s/epaflix")), edges)
        self.assertFalse(any(e["target"] == hl.node_id("app/forgejo") or e["source"] == hl.node_id("app/forgejo")
                             for e in body["edges"]))
        self.assertEqual(len(edges), 2)

    def test_sync_edge_keeps_style_and_stays_single(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        sync_edge = next(e for e in canvas["edges"] if e["type"] == "cluster")
        sync_edge.update(custom_color="#f00", waypoints=[{"x": 1.0, "y": 2.0}])
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        same = [e for e in body["edges"] if e["id"] == sync_edge["id"]]
        self.assertEqual(len(same), 1)
        self.assertEqual((same[0]["custom_color"], same[0]["waypoints"]), ("#f00", [{"x": 1.0, "y": 2.0}]))
        self.assertEqual(len(body["edges"]), 2)

    def test_reconnected_sync_edge_wins(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        e = next(x for x in canvas["edges"] if x["type"] == "cluster")
        e["source"] = hl.node_id("hw/takaros")
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        same = [x for x in body["edges"] if x["id"] == e["id"]]
        self.assertEqual(same, [e])

    def test_edge_to_missing_node_dropped(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        canvas["edges"].append({"id": "dangling", "source": hl.node_id("hw/takaros"), "target": "gone-node"})
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        self.assertNotIn("dangling", [x["id"] for x in body["edges"]])
        ids = {n["id"] for n in body["nodes"]}
        self.assertTrue(all(x["source"] in ids and x["target"] in ids for x in body["edges"]))

    def test_unmarked_node_keeps_sync_edge_when_source_fails(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        pve = next(n for n in canvas["nodes"] if n["label"] == "pve/takaros")
        pve["properties"] = [p for p in pve["properties"] if p["key"] != "managed-by"]
        items = [i for i in fresh_items() if i.get("labels", {}).get("source") != "takaros"]
        names = {i["name"].lower() for i in items}
        items += [i for i in hl.stored_items(canvas)[0] if i["name"].lower() not in names]
        body = hl.payload(items, canvas, {}, "d1")
        self.assertIn(hl.edge_id(hl.node_id("hw/takaros"), hl.node_id("pve/takaros")), [x["id"] for x in body["edges"]])

    def test_stale_sync_edge_dropped(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        items = fresh_items()
        next(i for i in items if i["name"] == "k3s/epaflix")["runsOn"] = []
        body = hl.payload(items, canvas, {}, "d1")
        self.assertFalse(any(e["type"] == "cluster" for e in body["edges"]))

    def net_items(self):
        facts = {n: tp.facts(fx.snmp_raw(h)) for n, (_, h) in fx.TARGETS.items()}
        return fresh_items() + tp.items(fx.network_scans(), facts, fx.TARGETS)

    def test_switch_and_router_nodes(self):
        nodes = by_label(hl.payload(self.net_items(), {}, {}, "d1"))
        self.assertEqual(nodes["sw/core-8024f"]["type"], "switch")
        self.assertEqual(nodes["router/192.0.2.1"]["type"], "router")
        self.assertLess(nodes["router/192.0.2.1"]["pos_y"], nodes["sw/core-8024f"]["pos_y"])
        self.assertLess(nodes["sw/core-8024f"]["pos_y"], nodes["hw/takaros"]["pos_y"])
        for i in self.net_items():
            if i["kind"] != "Service":
                self.assertFalse(set(i["labels"]) - hl.sync_keys(i["name"]), i["name"])

    def test_cable_lines_labelled(self):
        body = hl.payload(self.net_items(), {}, {}, "d1")
        lab = {n["id"]: n["label"] for n in body["nodes"]}
        cables = sorted((lab[e["source"]], lab[e["target"]], e["label"], e["source_handle"], e["target_handle"])
                        for e in body["edges"] if e.get("label"))
        self.assertEqual(cables, [
            ("hw/takaros", "sw/core-8024f", "nic4 ↔ Te1/0/1", "top", "bottom"),
            ("hw/takaros", "sw/core-8024f", "nic5 ↔ Te1/0/6", "top", "bottom"),
            ("hw/takaros", "sw/edge-gs724t", "iLO ↔ g1", "top", "bottom"),
            ("router/192.0.2.1", "sw/core-8024f", "Te1/0/24", "top", "bottom"),
            ("sw/core-8024f", "sw/edge-gs724t", "Te1/0/23 ↔ g5", "top", "bottom"),
            ("sw/core-8024f", "sw/edge-gs724t", "mgmt ↔ g21", "top", "bottom")])
        self.assertEqual(len({e["id"] for e in body["edges"]}), len(body["edges"]))

    def test_relabelled_cable_line_kept_as_drawn(self):
        canvas = canvas_of(hl.payload(self.net_items(), {}, {}, "d1"))
        e = next(x for x in canvas["edges"] if x.get("label") == "Te1/0/24")
        e["label"] = "uplink to ISP router"
        body = hl.payload(self.net_items(), canvas, {}, "d1")
        same = [x for x in body["edges"] if x["id"] == e["id"]]
        self.assertEqual(same, [e])
        self.assertFalse(any(x.get("label") == "Te1/0/24" for x in body["edges"]))

    def test_apps_inside_k3s_box(self):
        nodes = by_label(hl.payload(fresh_items(), {}, {}, "d1"))
        k3s = nodes["k3s/epaflix"]
        self.assertEqual((k3s["type"], k3s["container_mode"], k3s["custom_icon"], k3s["width"]),
                         ("proxmox", True, "brand:k3s", 8 * hl.GUEST_X + 40))
        apps = [n for n in nodes.values() if n["label"].startswith("app/")]
        self.assertTrue(apps and all(n["parent_id"] == k3s["id"] for n in apps))
        self.assertEqual(len({(n["pos_x"], n["pos_y"]) for n in apps}), len(apps))
        self.assertTrue(all(0 < n["pos_x"] < k3s["width"] and 0 < n["pos_y"] < k3s["height"] for n in apps))

    def test_free_app_moves_into_box_once(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        k3s = next(n for n in canvas["nodes"] if n["label"] == "k3s/epaflix")
        k3s.update(container_mode=False, custom_icon="brand:kubernetes")
        k3s.pop("width"); k3s.pop("height")
        app = next(n for n in canvas["nodes"] if n["label"] == "app/forgejo")
        app.update(parent_id=None, pos_x=5000, pos_y=1400)
        nodes = by_label(hl.payload(fresh_items(), canvas, {}, "d1"))
        self.assertEqual(nodes["app/forgejo"]["parent_id"], k3s["id"])
        self.assertLess(nodes["app/forgejo"]["pos_x"], 5000)
        self.assertEqual(nodes["k3s/epaflix"]["custom_icon"], "brand:kubernetes")
        self.assertEqual(nodes["k3s/epaflix"]["width"], 8 * hl.GUEST_X + 40)
        again = canvas_of(hl.payload(fresh_items(), canvas_of({"nodes": list(nodes.values()), "edges": [], "viewport": {}, "custom_style": None}), {}, "d1"))
        moved = next(n for n in again["nodes"] if n["label"] == "app/forgejo")
        self.assertEqual((moved["pos_x"], moved["pos_y"]), (nodes["app/forgejo"]["pos_x"], nodes["app/forgejo"]["pos_y"]))

    def test_moved_apps_avoid_occupied_slots(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        k3s = next(n for n in canvas["nodes"] if n["label"] == "k3s/epaflix")
        apps = [n for n in canvas["nodes"] if n["label"].startswith("app/")]
        keep, moved = apps[0], apps[1:]
        keep.update(pos_x=20 + 2 * hl.GUEST_X, pos_y=60)
        for n in moved:
            n.update(parent_id=None, pos_x=9000, pos_y=1400)
        canvas["nodes"].append({"id": "mine", "label": "my note", "type": "generic", "properties": [],
                                "parent_id": k3s["id"], "pos_x": 20, "pos_y": 60})
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        inside = [(n["pos_x"], n["pos_y"]) for n in body["nodes"] if n.get("parent_id") == k3s["id"]]
        self.assertEqual(len(inside), len(set(inside)))
        self.assertIn((20 + 2 * hl.GUEST_X, 60), inside)

    def test_unmarked_app_card_keeps_its_slot(self):
        canvas = canvas_of(hl.payload(fresh_items(), {}, {}, "d1"))
        k3s = next(n for n in canvas["nodes"] if n["label"] == "k3s/epaflix")
        apps = sorted((n for n in canvas["nodes"] if n["label"].startswith("app/")), key=lambda n: n["label"])
        mine, moved = apps[0], apps[1:]
        mine["properties"] = [p for p in mine["properties"] if p["key"] != "managed-by"]
        for n in moved:
            n.update(parent_id=None, pos_x=9000, pos_y=1400)
        body = hl.payload(fresh_items(), canvas, {}, "d1")
        inside = [(n["pos_x"], n["pos_y"]) for n in body["nodes"] if n.get("parent_id") == k3s["id"]]
        self.assertEqual(len(inside), len(set(inside)))

    def test_bmc_line_held_when_probe_fails(self):
        facts = {n: tp.facts(fx.snmp_raw(h)) for n, (_, h) in fx.TARGETS.items()}
        canvas = canvas_of(hl.payload(self.net_items(), {}, {}, "d1"))
        scans = fx.network_scans()
        scans["takaros"]["bmc"] = {"error": "no MAC"}
        items = fresh_items() + tp.items(scans, facts, fx.TARGETS)
        held = hl.payload(items, canvas, {}, "d1", hold=tp.bmc_failed(scans))
        self.assertIn("iLO ↔ g1", [e.get("label") for e in held["edges"]])
        dropped = hl.payload(items, canvas, {}, "d1")
        self.assertNotIn("iLO ↔ g1", [e.get("label") for e in dropped["edges"]])
        self.assertIn("nic4 ↔ Te1/0/1", [e.get("label") for e in held["edges"]])

    def test_workload_docs(self):
        docs = hl.workload_docs(fresh_items())
        self.assertIn("app/forgejo", docs)
        self.assertIn("## forgejo/deploy/forgejo", docs["app/forgejo"])
        self.assertIn("## truenas/app/silo", docs["vm/truenas"])
        self.assertFalse(any("t3code-work" in b for b in docs.values()))
        self.assertEqual(docs, hl.workload_docs(list(reversed(fresh_items()))))



if __name__ == "__main__":
    unittest.main()
