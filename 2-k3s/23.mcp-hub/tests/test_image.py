"""The containers that run the private hub image. CI cannot pull it, so this checks only the manifests."""
from pathlib import Path
import subprocess
import unittest

import yaml

HUB = Path(__file__).resolve().parents[1]
IMAGE = "git.epaflix.com/homelab/mcp-hub"
# deployment -> container, command, package set, mounts besides the contract
CONSUMERS = {
    "mcp-hub": ("hub", ["python", "/app/mcp_hub.py"], "mcp", {"/instance", "/tmp"}),
    "searxng-mcp": ("search", ["python", "/app/searxng_server.py"], "mcp", {"/tmp"}),
    "workspace-mcp": ("gateway", ["python", "/app/google_gateway.py"], "mcp", {"/tmp"}),
    "skills-mcp": ("skills", ["sh", "-c", 'until [ -e "$SKILLS_ROOT" ]; do sleep 2; done && exec python /app/skills_server.py'],
                   "fastmcp", {"/git", "/tmp"}),
}


def render(path):
    return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(HUB / "instances" / path)])))


class ImageTests(unittest.TestCase):
    def test_homelab_runs_every_program_from_the_pinned_image(self):
        docs = render("homelab")
        pods = {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Deployment"}
        self.assertEqual({(name, c["name"]) for name, pod in pods.items() for c in pod["containers"] if IMAGE in c["image"]},
                         {(name, row[0]) for name, row in CONSUMERS.items()})
        self.assertEqual(len({c["image"] for pod in pods.values() for c in pod["containers"] if IMAGE in c["image"]}), 1)
        for name, (container, command, lib, mounts) in CONSUMERS.items():
            with self.subTest(name):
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

    def test_the_image_changes_nothing_else(self):
        """Probes, users, resources, ports, Secrets and other containers stay as in the shared manifests."""
        plain = {d["metadata"]["name"]: d for path in ("base", "searxng", "skills", "google") for d in render(path) if d["kind"] == "Deployment"}
        for deployment in render("homelab"):
            if deployment["kind"] != "Deployment":
                continue
            name = deployment["metadata"]["name"]
            with self.subTest(name):
                old, new = plain[name]["spec"]["template"]["spec"], deployment["spec"]["template"]["spec"]
                skip = ("containers", "volumes", "imagePullSecrets")
                self.assertEqual({k: v for k, v in new.items() if k not in skip}, {k: v for k, v in old.items() if k not in skip})
                a, b = ({c["name"]: c for c in pod["containers"]} for pod in (old, new))
                self.assertEqual(set(a), set(b))
                for key in a:
                    ours = key == CONSUMERS[name][0]
                    left, right = ({k: v for k, v in c[key].items() if not (ours and k in ("image", "command", "volumeMounts", "env"))} for c in (a, b))
                    self.assertEqual({k: v for k, v in left.items() if k != "env"}, {k: v for k, v in right.items() if k != "env"})
                    env = [{e["name"]: e.get("value") or e["valueFrom"].get("secretKeyRef") for e in c[key].get("env", []) if e["name"] != "PYTHONPATH"} for c in (a, b)]
                    self.assertEqual(*env)


if __name__ == "__main__":
    unittest.main()
