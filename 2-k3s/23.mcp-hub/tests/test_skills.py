#!/usr/bin/env python3
from pathlib import Path
import subprocess
import sys
import unittest

import yaml

HUB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB / "files"))
import hub_services


class SkillsRenderTests(unittest.TestCase):
    def test_both_hubs_serve_their_own_forgejo_repo(self):
        self.assertEqual(hub_services.PATHS["skills"], "/skills")
        repos = {"homelab": "spypsarras/skills.git", "work": "spypsarras/skills-work.git"}
        for environment, repo in repos.items():
            with self.subTest(environment=environment):
                docs = list(yaml.safe_load_all(subprocess.check_output(
                    ["kustomize", "build", str(HUB / "instances" / environment)])))
                deployment = next(doc for doc in docs if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "skills-mcp")
                pod = deployment["spec"]["template"]["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                containers = {container["name"]: container for container in pod["containers"]}
                self.assertRegex(containers["git-sync"]["image"], r"^registry\.k8s\.io/git-sync/git-sync:v[\d.]+@sha256:[0-9a-f]{64}$")
                sync_env = {env["name"]: env for env in containers["git-sync"]["env"]}
                settings = sync_env["GITSYNC_REPO"]["valueFrom"]["configMapKeyRef"]
                config = next(doc for doc in docs if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == settings["name"])
                self.assertEqual(config["data"][settings["key"]],
                                 "http://forgejo.forgejo.svc.cluster.local:3000/" + repo)
                self.assertEqual(sync_env["GITSYNC_USERNAME"]["valueFrom"]["secretKeyRef"], {"name": "skills-git", "key": "username"})
                self.assertEqual(containers["git-sync"]["readinessProbe"]["httpGet"], {"path": "/", "port": "sync"})
                self.assertEqual(sync_env["GITSYNC_HTTP_BIND"]["value"], ":8080")
                serve_env = {env["name"]: env for env in containers["skills"]["env"]}
                self.assertEqual(serve_env["SKILLS_UPSTREAM_TOKEN"]["valueFrom"]["secretKeyRef"],
                                 {"name": "mcp-hub-skills", "key": "token"})
                self.assertEqual(sync_env["GITSYNC_ROOT"]["value"], "/git/root")
                self.assertEqual(serve_env["SKILLS_ROOT"]["value"], "/git/root/" + sync_env["GITSYNC_LINK"]["value"])
                self.assertIn('until [ -e "$SKILLS_ROOT" ]; do sleep 2; done && exec python', containers["skills"]["command"][2])
                mounts = {mount["name"]: mount for mount in containers["skills"]["volumeMounts"]}
                self.assertTrue(mounts["git"]["readOnly"])
                self.assertFalse(any(doc["kind"] == "Secret" for doc in docs))
                self.assertTrue(all(doc["metadata"].get("namespace") == "mcp-hub-" + environment
                                    for doc in docs if doc["kind"] != "Namespace"))

    def test_forgejo_admits_only_the_skills_backends(self):
        policy = next(doc for doc in yaml.safe_load_all((HUB.parent / "38.forgejo/network-policy.yaml").read_text())
                      if doc["metadata"]["name"] == "forgejo-ingress")
        peers = policy["spec"]["ingress"][0]["from"]
        for environment in ("homelab", "work"):
            self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "mcp-hub-" + environment}},
                           "podSelector": {"matchLabels": {"app": "skills-mcp"}}}, peers)


if __name__ == "__main__":
    unittest.main()
