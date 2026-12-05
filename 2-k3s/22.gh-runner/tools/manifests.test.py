#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml

RUNNER = Path(__file__).resolve().parents[1]
ROOT = RUNNER.parents[1]
CHARTS = "oci://ghcr.io/actions/actions-runner-controller-charts"


def load(path):
    [doc] = [d for d in yaml.safe_load_all(path.read_text()) if d]
    return doc


def scale_set(name):
    return load(RUNNER / f"scale-set-{name}.yaml")


def runner_container(values):
    [container] = values["template"]["spec"]["containers"]
    return container


class ManifestTests(unittest.TestCase):
    def test_charts(self):
        charts = load(RUNNER / "kustomization.yaml")["helmCharts"]
        self.assertEqual([(c["name"], c["repo"], c["releaseName"], c["namespace"]) for c in charts], [
            ("gha-runner-scale-set-controller", CHARTS, "arc", "arc-systems"),
            ("gha-runner-scale-set", CHARTS, "arc-epaflix", "gh-runner"),
            ("gha-runner-scale-set", CHARTS, "arc-renovate", "gh-runner"),
        ])
        self.assertIs(charts[0]["includeCRDs"], True)
        self.assertEqual([c.get("valuesFile") for c in charts[1:]], ["scale-set-epaflix.yaml", "scale-set-renovate.yaml"])
        self.assertIn("arc-namespace.yaml", load(RUNNER / "kustomization.yaml")["resources"])
        self.assertNotIn("deployment.yaml", load(RUNNER / "kustomization.yaml")["resources"])
        self.assertFalse((RUNNER / "deployment.yaml").exists())
        self.assertFalse((RUNNER / "storage.yaml").exists())

    def test_scale_sets(self):
        for name in ("epaflix", "renovate"):
            values = scale_set(name)
            self.assertEqual(values["runnerScaleSetName"], f"arc-{name}")
            self.assertEqual(values["githubConfigUrl"], "https://github.com/SpyrosPsarras/epaflix")
            self.assertEqual(values["githubConfigSecret"], "arc-github-app")
            self.assertEqual((values["minRunners"], values["maxRunners"]), (0, 3))
            self.assertEqual(values["controllerServiceAccount"], {"namespace": "arc-systems", "name": "arc-gha-rs-controller"})
            self.assertEqual(runner_container(values)["name"], "runner")
            self.assertIs(values["template"]["spec"]["automountServiceAccountToken"], False)

    def test_ssh_key_only_on_epaflix(self):
        epaflix = scale_set("epaflix")["template"]["spec"]
        self.assertEqual(epaflix["volumes"], [{"name": "ssh-key", "secret": {"secretName": "gh-runner-secrets", "items": [{"key": "id_ed25519", "path": "id_ed25519"}]}}])
        self.assertIn({"name": "ssh-key", "mountPath": "/keys", "readOnly": True}, runner_container(scale_set("epaflix"))["volumeMounts"])
        self.assertIn("exec /home/runner/run.sh", runner_container(scale_set("epaflix"))["command"][-1])
        renovate = scale_set("renovate")["template"]
        self.assertNotIn("volumes", renovate["spec"])
        self.assertEqual(renovate["metadata"]["labels"], {"epaflix.com/runner": "renovate"})

    def test_workflows(self):
        for workflow, job, runner in (("dns-tripwire.yml", "tripwire", "arc-epaflix"), ("renovate-kick.yml", "kick", "arc-renovate")):
            doc = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
            self.assertEqual(doc["jobs"][job]["runs-on"], runner)

    def test_argo_application(self):
        app = load(ROOT / "2-k3s/11.argocd/apps/app-gh-runner.yaml")
        self.assertIn("SkipDryRunOnMissingResource=true", app["spec"]["syncPolicy"]["syncOptions"])

    def test_runner_secret_keeps_only_the_ssh_key(self):
        doc = load(RUNNER / "runner-secrets.enc.yaml")
        self.assertEqual(set(doc["stringData"]), {"id_ed25519"})

    def test_app_secret_encrypted(self):
        self.assertIn("arc-github-app.enc.yaml", load(RUNNER / "ksops-generator.yaml")["files"])
        doc = load(RUNNER / "arc-github-app.enc.yaml")
        self.assertEqual((doc["metadata"]["name"], doc["metadata"]["namespace"]), ("arc-github-app", "gh-runner"))
        self.assertEqual(set(doc["stringData"]), {"github_app_id", "github_app_installation_id", "github_app_private_key"})
        for value in doc["stringData"].values():
            self.assertTrue(value.startswith("ENC["))


if __name__ == "__main__":
    unittest.main()
