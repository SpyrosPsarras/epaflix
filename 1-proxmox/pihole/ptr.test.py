#!/usr/bin/env python3
"""Every IPv4 in the dnsmasq address= lines has exactly one PTR record, naming one of its own forward names."""
import ipaddress
import pathlib
import re
import unittest

DIR = pathlib.Path(__file__).resolve().parent / "dnsmasq.d"
ADDRESS = re.compile(r"^address=/([^/]+)/([0-9.]+)\s*$")
PTR = re.compile(r"^ptr-record=([0-9.]+)\.in-addr\.arpa,([^,\s]+)\s*$")


def records():
    forward, ptr = {}, {}
    for f in sorted(DIR.glob("*.conf")):
        for line in f.read_text().splitlines():
            if m := ADDRESS.match(line):
                forward.setdefault(m.group(2), set()).add(m.group(1))
            elif m := PTR.match(line):
                ip = ".".join(reversed(m.group(1).split(".")))
                ptr.setdefault(ip, []).append(m.group(2))
            elif line.startswith("ptr-record="):
                raise AssertionError(f"{f.name}: malformed {line!r}")
    return forward, ptr


class Ptr(unittest.TestCase):
    def test_every_forward_ip_has_one_ptr_to_its_own_name(self):
        forward, ptr = records()
        for ip, names in forward.items():
            ipaddress.IPv4Address(ip)
            with self.subTest(ip=ip):
                self.assertEqual(len(ptr.get(ip, [])), 1, f"{ip} needs exactly one ptr-record")
                self.assertIn(ptr[ip][0], names, f"{ip} PTR must be one of its address= names")

    def test_no_ptr_without_forward(self):
        forward, ptr = records()
        self.assertEqual(sorted(set(ptr) - set(forward)), [])

    def test_traefik_internal_name(self):
        self.assertEqual(records()[1]["192.168.10.102"], ["traefik.epaflix.com"])


if __name__ == "__main__":
    unittest.main()
