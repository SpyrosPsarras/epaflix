import unittest

import fixtures as fx
import topology as tp


def by_name(items):
    return {i["name"]: i for i in items}


class Topology(unittest.TestCase):
    def facts(self):
        return {n: tp.facts(fx.snmp_raw(h)) for n, (_, h) in fx.TARGETS.items()}

    def test_facts_parse_switch_output(self):
        f = tp.facts(fx.snmp_raw("192.0.2.6"))
        self.assertEqual(f["chassis"], fx.CORE_CHASSIS)
        self.assertEqual(f["descr"], "Powerconnect 8024F, 4.2.0.4, VxWorks 6.6")
        self.assertEqual(f["fdb"][fx.TAKAROS_NIC4], {"1"})
        self.assertEqual(f["ports"]["4"], "Te1/0/24")
        self.assertEqual(f["lldp"], [("3", fx.EDGE_CHASSIS, "g5")])

    def test_port_id_as_mac(self):
        self.assertEqual(tp.port_id("02 00 00 00 00 B0 "), "02:00:00:00:00:b0")
        self.assertEqual(tp.port_id("67 35 "), "g5")

    def test_host_macs_skip_virtual_and_bridges(self):
        macs = tp.host_macs(fx.network_scans())
        self.assertEqual(macs[fx.TAKAROS_NIC4], ("hw/takaros", "nic4"))
        self.assertEqual(macs[fx.TAKAROS_NIC5], ("hw/takaros", "nic5"))
        self.assertEqual(macs[fx.TAKAROS_ILO], ("hw/takaros", "iLO"))
        self.assertEqual(len(macs), 3)

    def test_items_and_links(self):
        items = by_name(tp.items(fx.network_scans(), self.facts(), fx.TARGETS))
        core = items["sw/core-8024f"]
        self.assertEqual(core["labels"], {"source": "snmp:core-8024f", "model": "Powerconnect 8024F, 4.2.0.4, VxWorks 6.6",
                                          "chassis": fx.CORE_CHASSIS})
        self.assertEqual(sorted((l["peer"], l["label"]) for l in core["links"]),
                         [("hw/takaros", "nic4 ↔ Te1/0/1"), ("hw/takaros", "nic5 ↔ Te1/0/6"), ("router/192.0.2.1", "Te1/0/24")])
        edge = items["sw/edge-gs724t"]
        self.assertEqual([(l["peer"], l["label"]) for l in edge["links"]],
                         [("hw/takaros", "iLO ↔ g1"), ("sw/core-8024f", "Te1/0/23 ↔ g5"), ("sw/core-8024f", "mgmt ↔ g21")])
        self.assertEqual(items["router/192.0.2.1"]["labels"], {"source": "gateway", "mac": fx.ROUTER_MAC})

    def test_failed_switch_has_no_item(self):
        facts = self.facts()
        facts.pop("edge-gs724t")
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))
        self.assertNotIn("sw/edge-gs724t", items)
        self.assertIn("sw/core-8024f", items)

    def test_down_switch_still_marks_uplink(self):
        facts = self.facts()
        facts.pop("core-8024f")
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS, {fx.CORE_CHASSIS: "core-8024f"}))
        self.assertEqual([(l["peer"], l["label"]) for l in items["sw/edge-gs724t"]["links"]],
                         [("hw/takaros", "iLO ↔ g1"), ("sw/core-8024f", "Te1/0/23 ↔ g5")])
        self.assertEqual(tp.known_chassis([{"name": "sw/core-8024f", "labels": {"chassis": fx.CORE_CHASSIS}},
                                           {"name": "hw/takaros", "labels": {"chassis": "x"}}]),
                         {fx.CORE_CHASSIS: "core-8024f"})

    def raw(self, host, **changes):
        r = fx.snmp_raw(host)
        r.update(changes)
        return r

    def test_uplink_matched_by_bridge_port_not_name(self):
        r = self.raw("192.0.2.5", locport='.1.0.8802.1.1.2.1.3.7.1.3.1 "02 00 00 00 00 B1 "\n.1.0.8802.1.1.2.1.3.7.1.3.2 "02 00 00 00 00 B2 "')
        facts = self.facts()
        facts["edge-gs724t"] = tp.facts(r)
        edge = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))["sw/edge-gs724t"]
        labels = [(l["peer"], l["label"]) for l in edge["links"]]
        self.assertIn(("sw/core-8024f", "Te1/0/23 ↔ g5"), labels)
        self.assertFalse(any("nic4" in lab or lab == "g5" for _, lab in labels))

    def test_switch_link_seen_from_one_side(self):
        facts = self.facts()
        facts["edge-gs724t"] = tp.facts(self.raw("192.0.2.5", remchassis="", remport=""))
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))
        labels = [(l["peer"], l["label"]) for l in items["sw/edge-gs724t"]["links"]]
        self.assertEqual([x for x in labels if x[1] == "Te1/0/23 ↔ g5"], [("sw/core-8024f", "Te1/0/23 ↔ g5")])

    def test_mac_on_two_access_ports_is_skipped(self):
        r = fx.snmp_raw("192.0.2.5")
        r["fdb"] += "\n.1.3.6.1.2.1.17.7.1.2.2.1.2.1.2.0.0.0.16.5 1"
        facts = self.facts()
        facts["edge-gs724t"] = tp.facts(r)
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))
        self.assertFalse(any("nic5" in l["label"] for i in items.values() for l in i.get("links", [])))
        self.assertTrue(any("nic4" in l["label"] for l in items["sw/core-8024f"]["links"]))

    def test_uplink_vlan_row_does_not_hide_access_port(self):
        r = fx.snmp_raw("192.0.2.6")
        r["fdb"] += "\n.1.3.6.1.2.1.17.7.1.2.2.1.2.20.2.0.0.0.16.4 3"
        facts = self.facts()
        facts["core-8024f"] = tp.facts(r)
        core = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))["sw/core-8024f"]
        self.assertIn(("hw/takaros", "nic4 ↔ Te1/0/1"), [(l["peer"], l["label"]) for l in core["links"]])

    def test_same_port_name_on_two_bridge_ports_is_ambiguous(self):
        r = fx.snmp_raw("192.0.2.6")
        r["ifname"] = r["ifname"].replace("Te1/0/6", "Te1/0/1")
        r["fdb"] += "\n.1.3.6.1.2.1.17.7.1.2.2.1.2.1.2.0.0.0.16.4 2"
        facts = self.facts()
        facts["core-8024f"] = tp.facts(r)
        core = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))["sw/core-8024f"]
        self.assertFalse(any("nic4" in l["label"] for l in core["links"]))

    def test_one_sided_lldp_still_excludes_peer_uplink(self):
        facts = self.facts()
        facts["edge-gs724t"] = tp.facts(self.raw("192.0.2.5", remchassis="", remport=""))
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))
        core = [(l["peer"], l["label"]) for l in items["sw/core-8024f"]["links"]]
        self.assertIn(("hw/takaros", "nic4 ↔ Te1/0/1"), core)
        self.assertIn(("router/192.0.2.1", "Te1/0/24"), core)

    def test_fallback_label_never_matches_lldp(self):
        r = fx.snmp_raw("192.0.2.5")
        r["ifname"] = ".1.3.6.1.2.1.31.1.1.1.1.2 g5"
        r["fdb"] += "\n.1.3.6.1.2.1.17.7.1.2.2.1.2.1.2.0.0.0.16.5 1"
        edge = tp.facts(self.raw("192.0.2.5", ifname=r["ifname"], fdb=r["fdb"], remchassis="", remport=""))
        self.assertEqual(edge["ports"]["1"], "port 1")
        core_raw = fx.snmp_raw("192.0.2.6")
        core_raw["remport"] = core_raw["remport"].replace('"67 35 "', '"70 6F 72 74 20 31 "')
        core_raw["fdb"] = "\n".join(l for l in core_raw["fdb"].splitlines() if ".2.0.0.0.16.5 " not in l)
        facts = {"core-8024f": tp.facts(core_raw), "edge-gs724t": edge}
        items = by_name(tp.items(fx.network_scans(), facts, fx.TARGETS))
        self.assertIn(("hw/takaros", "nic5 ↔ port 1"), [(l["peer"], l["label"]) for l in items["sw/edge-gs724t"]["links"]])

    def test_switch_own_macs_and_bmc_name(self):
        f = tp.facts(fx.snmp_raw("192.0.2.6"))
        self.assertEqual(f["own"], {fx.CORE_CHASSIS, fx.CORE_MGMT})
        self.assertEqual(tp.mac_bytes("5c:26:a:9f:6:c5"), bytes.fromhex("5c260a9f06c5"))
        self.assertEqual(tp.bmc_addresses(fx.network_scans()), ["192.0.2.2"])
        odd = {"a": {"bmc": {"ip": "8.8.8.8"}}, "b": {"bmc": {"ip": "idrac.example"}}, "c": {"bmc": {"ip": "192.168.10.4"}},
               "d": {"bmc": {"error": "no MAC"}}, "e": {"bmc": None}, "f": {"bmc": {"ip": "0.0.0.0"}},
               "g": {"bmc": {"ip": 3232238084}}, "h": {"bmc": {"ip": "169.254.1.1"}}}
        self.assertEqual(tp.bmc_addresses(odd), ["192.168.10.4"])
        self.assertEqual(tp.bmc_addresses({"g": {"bmc": {"ip": 3232238084}}}), [])
        self.assertEqual(tp.bmc_failed({"x": {"pve": {"a": 1}, "bmc": {"error": "no MAC"}}, "y": {"pve": {"a": 1}}}), {"hw/x"})

    def test_unsupported_physaddr_keeps_switch_readable(self):
        f = tp.facts(self.raw("192.0.2.6", physaddr=".1.3.6.1.2.1.2.2.1.6 No Such Object available on this agent at this OID"))
        self.assertEqual(f["own"], {fx.CORE_CHASSIS, fx.CORE_MGMT})
        self.assertEqual(f["fdb"][fx.TAKAROS_NIC4], {"1"})
        self.assertEqual(tp.bmc_name({"hardware": {"vendor": "Dell Inc."}}), "iDRAC")
        self.assertEqual(tp.bmc_name({"hardware": {"vendor": "HP"}}), "iLO")
        self.assertEqual(tp.bmc_name({"hardware": {}}), "BMC")

    def test_shared_mac_is_not_a_cable(self):
        scans = fx.network_scans()
        scans["takaros"]["hardware"]["nics"].append({"ifname": "nic6", "link_type": "ether", "address": fx.TAKAROS_NIC5})
        self.assertNotIn(fx.TAKAROS_NIC5, tp.host_macs(scans))

    def test_incomplete_snmp_is_a_failure(self):
        for change in ({"chassis": ".1.0.8802.1.1.2.1.3.2.0 No Such Object available on this agent at this OID"},
                       {"bport": ""}, {"ifname": ""},
                       {"bport": ".1.3.6.1.2.1.17.1.4.1.2.9 9"}):
            with self.assertRaises(tp.SnmpError, msg=change):
                tp.facts(self.raw("192.0.2.6", **change))
        self.assertEqual(tp.facts(self.raw("192.0.2.6", fdb=""))["fdb"], {})

    def test_removed_switch_chassis_ignored(self):
        targets = {"core-8024f": fx.TARGETS["core-8024f"]}
        facts = {"core-8024f": self.facts()["core-8024f"]}
        core = by_name(tp.items(fx.network_scans(), facts, targets, {fx.EDGE_CHASSIS: "aaa-retired"}))["sw/core-8024f"]
        self.assertFalse(any(l["peer"] == "sw/aaa-retired" for l in core["links"]))

    def test_no_gateway_no_router(self):
        scans = fx.network_scans()
        scans["takaros"]["gateway"] = None
        items = by_name(tp.items(scans, self.facts(), fx.TARGETS))
        self.assertFalse(any(n.startswith("router/") for n in items))
        self.assertFalse(any(l["peer"].startswith("router/") for l in items["sw/core-8024f"]["links"]))

    def test_parse_targets_and_ips(self):
        self.assertEqual(tp.parse_targets("a=v3@192.0.2.6 b=v2c@192.0.2.5 bad=v1@x junk"),
                         {"a": ("v3", "192.0.2.6"), "b": ("v2c", "192.0.2.5")})
        self.assertEqual(tp.ip_map(fx.network_scans(), fx.TARGETS),
                         {"sw/core-8024f": "192.0.2.6", "sw/edge-gs724t": "192.0.2.5", "router/192.0.2.1": "192.0.2.1"})


if __name__ == "__main__":
    unittest.main()
