#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent


class MountPropagationTests(unittest.TestCase):
    def test_node_sidecars_follow_host_unmounts(self):
        # Why: see node-mount-propagation.yaml.
        kustomization = yaml.safe_load((HERE / "kustomization.yaml").read_text())
        self.assertIn({"path": "node-mount-propagation.yaml"}, kustomization.get("patches", []))
        patch = yaml.safe_load((HERE / "node-mount-propagation.yaml").read_text())
        mounts = {
            (c["name"], m["mountPath"]): m["mountPropagation"]
            for c in patch["spec"]["template"]["spec"]["containers"]
            for m in c["volumeMounts"]
        }
        self.assertEqual(mounts, {
            ("driver-registrar", "/var/lib/kubelet"): "HostToContainer",
            ("cleanup", "/plugins"): "HostToContainer",
        })


if __name__ == "__main__":
    unittest.main()
