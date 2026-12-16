"""Offline checks for the host inputs promoted from homelab-infra (README.md here).

They catch a hand edit, a missing or extra file and a Silo image without a digest. Freshness
against homelab-infra is checked by its promote_inputs.py --verify before merge, not here.
"""
import hashlib
import ipaddress
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "https://git.epaflix.com/homelab/homelab-infra.git"
TARGETS = {"dns.json": "inputs/infra/dns.json", "homelab-ssh.conf": "2-k3s/13.t3code-homelab/files/homelab-ssh.conf",
           "aaaa-tripwire.sh": "2-k3s/maintenance/files/aaaa-tripwire.sh"}
PUBLIC_LB = "192.168.10.101"


def check(root):
    release = json.loads((root / "inputs/infra/release.json").read_text())
    assert set(release) == {"source", "source_sha", "silo_image", "files"}, "release.json keys"
    assert release["source"] == SOURCE, "release.json source"
    assert re.fullmatch(r"[0-9a-f]{40}", release["source_sha"]), "source_sha is not a commit"
    assert re.fullmatch(r"\S+:\S+@sha256:[0-9a-f]{64}", release["silo_image"]), "silo_image needs a digest"
    assert set(release["files"]) == set(TARGETS), "release.json files"
    for name, target in TARGETS.items():
        assert hashlib.sha256((root / target).read_bytes()).hexdigest() == release["files"][name], "checksum: " + target
    dns = json.loads((root / TARGETS["dns.json"]).read_text())
    assert set(dns) == {"address", "local_zone"}, "dns.json keys"
    for name, ip in dns["address"].items():
        ipaddress.IPv4Address(ip)
        # The rule the nightly tripwire enforces live: a LAN name needs a local zone, or the wildcard's AAAA leaks.
        if name.endswith(".epaflix.com") and ip != PUBLIC_LB:
            assert dns["local_zone"].get(name) == "static", "no local zone: " + name
    assert set(dns["local_zone"]) <= set(dns["address"]), "local zone without a record"


class Inputs(unittest.TestCase):
    def test_promoted_inputs(self):
        check(ROOT)

    def fixture(self, change):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        for path in ["inputs/infra/release.json", *TARGETS.values()]:
            (tmp / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / path, tmp / path)
        release = json.loads((tmp / "inputs/infra/release.json").read_text())
        dns = json.loads((tmp / TARGETS["dns.json"]).read_text())
        change(tmp, release, dns)
        # Keep dns.json's checksum current, so each case fails only on what it changed.
        (tmp / TARGETS["dns.json"]).write_text(json.dumps(dns))
        release["files"]["dns.json"] = hashlib.sha256((tmp / TARGETS["dns.json"]).read_bytes()).hexdigest()
        (tmp / "inputs/infra/release.json").write_text(json.dumps(release))
        return tmp

    def test_rejects(self):
        cases = {
            "hand edit": lambda t, r, d: (t / TARGETS["homelab-ssh.conf"]).write_text("Host x\n"),
            "missing entry": lambda t, r, d: r["files"].pop("aaaa-tripwire.sh"),
            "extra entry": lambda t, r, d: r["files"].update({"other": "0" * 64}),
            "silo without digest": lambda t, r, d: r.update(silo_image="pgsty/silo:v1"),
            "lan name without zone": lambda t, r, d: d["address"].update({"new.epaflix.com": "192.168.10.102"}),
        }
        for label, change in cases.items():
            with self.subTest(label), self.assertRaises(AssertionError):
                check(self.fixture(change))

    def test_tailnet_and_lb_names_need_no_zone(self):
        check(self.fixture(lambda t, r, d: d["address"].update({"pod.example.ts.net": "100.64.0.9",
                                                                "web.epaflix.com": PUBLIC_LB})))


if __name__ == "__main__":
    unittest.main()
