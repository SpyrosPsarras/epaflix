#!/usr/bin/env python3
from pathlib import Path
import subprocess
import unittest

import yaml

HUB = Path(__file__).resolve().parents[1]


class SearchTests(unittest.TestCase):
    def test_both_hubs_render_independent_authenticated_search_backends(self):
        for environment in ("homelab", "work"):
            with self.subTest(environment=environment):
                docs = list(yaml.safe_load_all(subprocess.check_output([
                    "kustomize", "build", str(HUB / "instances" / environment)])))
                deployments = {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == "Deployment"}
                self.assertEqual(set(deployments), {"mcp-hub", "searxng-mcp", "skills-mcp", "workspace-mcp"}
                                 if environment == "homelab" else {"mcp-hub", "outlook-mcp", "searxng-mcp", "skills-mcp"})
                search_deployment = deployments["searxng-mcp"]
                template = search_deployment["spec"]["template"]
                pod = template["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                env = {item["name"]: item for item in pod["containers"][0]["env"]}
                self.assertEqual(env["SEARCH_UPSTREAM_TOKEN"]["valueFrom"]["secretKeyRef"],
                                 {"name": "mcp-hub-searxng", "key": "token"})
                self.assertEqual(template["metadata"]["annotations"]["mcp-hub.epaflix.com/inputs-revision"], "r1")
                self.assertEqual(deployments["mcp-hub"]["spec"]["template"]["metadata"]["annotations"][
                    "mcp-hub.epaflix.com/inputs-revision"], "r6" if environment == "work" else "r5")
                selector = search_deployment["spec"]["selector"]["matchLabels"]
                self.assertEqual(selector, {"app": "work-searxng-mcp" if environment == "work" else "searxng-mcp"})
                self.assertEqual(template["metadata"]["labels"], selector)
                service = next(doc for doc in docs if doc["kind"] == "Service" and doc["metadata"]["name"] == "searxng-mcp")
                self.assertEqual(service["spec"]["selector"], selector)
                for doc in docs:
                    self.assertNotEqual(doc["kind"], "Secret")
                    if doc["kind"] != "Namespace":
                        self.assertEqual(doc["metadata"].get("namespace"), "mcp-hub-" + environment)


if __name__ == "__main__":
    unittest.main()
