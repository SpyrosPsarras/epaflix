"""The containers that run the private hub image. CI cannot pull it, so this checks only the manifests."""
from pathlib import Path
import subprocess
import unittest

import yaml

HUB = Path(__file__).resolve().parents[1]
IMAGE = "git.epaflix.com/homelab/mcp-hub"
# deployment -> container, command, package set, mounts besides the contract
SHARED = {
    "mcp-hub": ("hub", ["python", "/app/mcp_hub.py"], "mcp", {"/instance", "/tmp"}),
    "searxng-mcp": ("search", ["python", "/app/searxng_server.py"], "mcp", {"/tmp"}),
    "skills-mcp": ("skills", ["sh", "-c", 'until [ -e "$SKILLS_ROOT" ]; do sleep 2; done && exec python /app/skills_server.py'],
                   "fastmcp", {"/git", "/tmp"}),
}
CONSUMERS = {
    "homelab": {**SHARED, "workspace-mcp": ("gateway", ["python", "/app/google_gateway.py"], "mcp", {"/tmp"})},
    "work": {**SHARED, "outlook-mcp": ("gateway", ["python", "/app/outlook_gateway.py"], "mcp",
                                       {"/tmp", "/var/run/secrets/kubernetes.io/serviceaccount"})},
}


def render(path):
    return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(HUB / "instances" / path)])))


class ImageTests(unittest.TestCase):
    def test_every_program_runs_from_the_pinned_image(self):
        for environment, consumers in CONSUMERS.items():
            docs = render(environment)
            pods = {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Deployment"}
            self.assertEqual({(name, c["name"]) for name, pod in pods.items() for c in pod["containers"] if IMAGE in c["image"]},
                             {(name, row[0]) for name, row in consumers.items()})
            self.assertEqual(len({c["image"] for pod in pods.values() for c in pod["containers"] if IMAGE in c["image"]}), 1)
            for name, (container, command, lib, mounts) in consumers.items():
                with self.subTest(environment=environment, name=name):
                    pod = pods[name]
                    self.assertEqual(pod["imagePullSecrets"], [{"name": "mcp-hub-registry-pull"}])
                    [c] = [c for c in pod["containers"] if c["name"] == container]
                    self.assertRegex(c["image"], "^" + IMAGE + "@sha256:[0-9a-f]{64}$")
                    self.assertEqual(c["command"], command)
                    self.assertNotIn("args", c)
                    self.assertEqual({e["name"]: e.get("value") for e in c["env"]}["PYTHONPATH"], "/contract:/app:/opt/" + lib)
                    # A mount over /app or /opt would hide the code in the image.
                    found = {m["mountPath"]: m for m in c["volumeMounts"]}
                    self.assertEqual(set(found), mounts | {"/contract"})
                    self.assertTrue(found["/contract"]["readOnly"])
                    [volume] = [v for v in pod["volumes"] if v["name"] == found["/contract"]["name"]]
                    self.assertEqual(volume["configMap"]["items"], [{"key": "hub_services.py", "path": "hub_services.py"}])
                    [config] = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == volume["configMap"]["name"]]
                    self.assertEqual(config["data"]["hub_services.py"], (HUB / "files/hub_services.py").read_text())
                    # No leftover volume: every one is used by some container.
                    self.assertEqual({v["name"] for v in pod["volumes"]}, {m["name"] for c in pod["containers"] for m in c["volumeMounts"]})


if __name__ == "__main__":
    unittest.main()
