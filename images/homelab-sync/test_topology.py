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
        self.assertEqual(f["fdb"][fx.TAKAROS_NIC4], "Te1/0/1")
        self.assertEqual(f["fdb"][fx.ROUTER_MAC], "Te1/0/24")
        self.assertEqual(f["lldp"], [("Te1/0/23", fx.EDGE_CHASSIS, "g5")])

    def test_port_id_as_mac(self):
        self.assertEqual(tp.port_id("02 00 00 00 00 B0 "), "02:00:00:00:00:b0")
        self.assertEqual(tp.port_id("67 35 "), "g5")

    def test_host_macs_skip_virtual_and_bridges(self):
        macs = tp.host_macs(fx.network_scans())
        self.assertEqual(macs[fx.TAKAROS_NIC4], ("hw/takaros", "nic4"))
        self.assertEqual(macs[fx.TAKAROS_NIC5], ("hw/takaros", "nic5"))
        self.assertEqual(len(macs), 2)

    def test_items_and_links(self):
        items = by_name(tp.items(fx.network_scans(), self.facts(), fx.TARGETS))
        core = items["sw/core-8024f"]
        self.assertEqual(core["labels"], {"source": "snmp:core-8024f", "model": "Powerconnect 8024F, 4.2.0.4, VxWorks 6.6",
                                          "chassis": fx.CORE_CHASSIS})
        self.assertEqual(sorted((l["peer"], l["label"]) for l in core["links"]),
                         [("hw/takaros", "nic4 ↔ Te1/0/1"), ("hw/takaros", "nic5 ↔ Te1/0/6"), ("router/192.0.2.1", "Te1/0/24")])
        edge = items["sw/edge-gs724t"]
        self.assertEqual([(l["peer"], l["label"]) for l in edge["links"]], [("sw/core-8024f", "Te1/0/23 ↔ g5")])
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
                         [("sw/core-8024f", "Te1/0/23 ↔ g5")])
        self.assertEqual(tp.known_chassis([{"name": "sw/core-8024f", "labels": {"chassis": fx.CORE_CHASSIS}},
                                           {"name": "hw/takaros", "labels": {"chassis": "x"}}]),
                         {fx.CORE_CHASSIS: "core-8024f"})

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
