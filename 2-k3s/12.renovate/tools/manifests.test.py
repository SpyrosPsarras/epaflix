#!/usr/bin/env python3
import json
import subprocess
import unittest
from pathlib import Path

import yaml

RENOVATE = Path(__file__).resolve().parents[1]

ALLOWED_COMMANDS = [
    r"^bash env/tools/sync-lock\.sh$",
    r"^bash 2-k3s/13\.t3code/env/tools/sync-shared\.sh$",
    r"^bash images/openclaw-discord/sync-lock\.sh$",
    r"^bash images/llama-prism/sync-checksum\.sh$",
    r"^bash 2-k3s/08\.servarr/tools/sync-tdarr-plugin-checksums\.sh$",
    r"^bash 2-k3s/36\.home-assistant/tools/sync-checksums\.sh$",
    r"^bash 2-k3s/43\.snapotter/tools/enable-mcp\.sh$",
    r"^bash 2-k3s/17\.remote-pi/cliproxy/tools/sync-checksums\.sh$",
]


def documents(name):
    return [doc for doc in yaml.safe_load_all((RENOVATE / name).read_text()) if doc]


def only(name):
    [doc] = documents(name)
    return doc


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.values = only("values.yaml")

    def test_chart(self):
        kustomization = only("kustomization.yaml")
        [chart] = kustomization["helmCharts"]
        self.assertEqual({k: v for k, v in chart.items() if k != "version"}, {
            "name": "mend-renovate-ce",
            "repo": "https://mend.github.io/renovate-ce-ee",
            "releaseName": "renovate",
            "namespace": "renovate",
            "valuesFile": "values.yaml",
        })
        self.assertEqual(kustomization["generators"], ["ksops-generator.yaml"])
        self.assertEqual(only("ksops-generator.yaml")["files"], ["renovate-ce.enc.yaml", "renovate-registry.enc.yaml", "renovate-forgejo.enc.yaml"])
        for gone in ("cronjob.yaml", "secret-app.yaml"):
            self.assertNotIn(gone, kustomization["resources"])
            self.assertFalse((RENOVATE / gone).exists())

    def test_values(self):
        renovate = self.values["renovate"]
        self.assertEqual(self.values["fullnameOverride"], "renovate")
        self.assertEqual(renovate["existingSecret"], "renovate-ce")
        self.assertEqual(renovate["mendRnvAcceptTos"], "y")
        self.assertEqual(renovate["mendRnvPlatform"], "github")
        self.assertEqual(renovate["mendRnvAutoDiscoverFilter"].split(","), ["SpyrosPsarras/epaflix", "SpyrosPsarras/airvpn-bluetit",
            "SpyrosPsarras/llama-prism-image", "SpyrosPsarras/openclaw-discord-image", "SpyrosPsarras/windmill-screener",
            "SpyrosPsarras/t3-runtime"])
        self.assertEqual(renovate["mendRnvCronJobSchedulerAll"], "20 * * * *")
        self.assertIs(renovate["mendRnvPrometheusMetricsEnabled"], True)
        self.assertEqual(renovate["mendRnvWorkerExecutionTimeout"], 30)
        self.assertIs(renovate["mendRnvApiEnabled"], True)
        self.assertIs(renovate["mendRnvJobsApiEnabled"], True)
        self.assertEqual(renovate["mendRnvDiskUsageWarnThreshold"], 90)
        self.assertEqual(renovate["mendRnvLogHistoryTTLDays"], 14)
        self.assertIn({"name": "MEND_RNV_WEBHOOK_REQUEST_FOLLOW_UP", "value": "true"}, renovate["extraEnvVars"])
        self.assertIn({"name": "RENOVATE_GIT_AUTHOR", "value": "Renovate Bot <renovate@epaflix.com>"}, renovate["extraEnvVars"])
        # The private registry login never appears in values: it comes from an encrypted Secret.
        self.assertIn({"name": "RENOVATE_HOST_RULES", "valueFrom": {"secretKeyRef": {"name": "renovate-registry", "key": "hostRules"}}},
                      renovate["extraEnvVars"])
        cache = self.values["cachePersistence"]
        self.assertEqual((cache["enabled"], cache["storageClass"]), (True, "truenas-iscsi"))

    def test_secret_has_every_key_encrypted(self):
        secret = only("renovate-ce.enc.yaml")
        self.assertEqual((secret["kind"], secret["metadata"]["name"]), ("Secret", "renovate-ce"))
        self.assertEqual(set(secret["stringData"]), {"mendRnvLicenseKey", "mendRnvGithubAppId", "mendRnvGithubAppKey", "mendRnvWebhookSecret", "mendRnvServerApiSecret"})
        for value in secret["stringData"].values():
            self.assertTrue(value.startswith("ENC["))

    def test_scratch_in_ram(self):
        volumes = {v["name"]: v for v in self.values["extraVolumes"]}
        mount = next(m for m in self.values["extraVolumeMounts"] if m["mountPath"] == "/tmp")
        self.assertEqual(volumes[mount["name"]]["emptyDir"]["medium"], "Memory")

    def test_global_config(self):
        source = self.values["renovate"]["config"].strip()
        self.assertTrue(source.startswith("module.exports = ") and source.endswith(";"))
        config = json.loads(source.removeprefix("module.exports = ").removesuffix(";"))
        self.assertEqual(config, {
            "platformCommit": "disabled",
            "onboarding": False,
            "requireConfig": "required",
            "repositoryCache": "enabled",
            "persistRepoData": True,
            "cachePrivatePackages": True,
            "allowedCommands": ALLOWED_COMMANDS,
        })

    def test_snapotter_mcp_patch_still_applies(self):
        # Renovate applies it once SnapOtter releases its MCP server. If this fails, update mcp.patch for your change.
        subprocess.run(["git", "apply", "--check", "2-k3s/43.snapotter/tools/mcp.patch"], cwd=RENOVATE.parents[1], check=True)

    def test_webhook_route(self):
        route = only("ingressroute.yaml")
        self.assertEqual(route["kind"], "IngressRoute")
        self.assertEqual(route["spec"]["entryPoints"], ["websecure"])
        [rule] = route["spec"]["routes"]
        self.assertEqual(rule["match"], "Host(`renovate.epaflix.com`) && Path(`/webhook`)")
        self.assertEqual([m["name"] for m in rule["middlewares"]], ["security-headers"])
        self.assertEqual(rule["services"], [{"name": "renovate", "port": 80}])

    def test_network_policy(self):
        policy = only("network-policy.yaml")
        self.assertEqual(policy["spec"]["podSelector"], {"matchLabels": {"app.kubernetes.io/name": "mend-renovate-ce"}})
        self.assertEqual(policy["spec"]["policyTypes"], ["Ingress"])
        self.assertEqual(policy["spec"]["ingress"], [{
            "from": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "traefik-system"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
                },
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
                },
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "gh-runner"}},
                    "podSelector": {"matchLabels": {"epaflix.com/runner": "renovate"}},
                },
            ],
            "ports": [{"port": 8080, "protocol": "TCP"}],
        }])

    def test_kick_workflow(self):
        workflow = yaml.safe_load((RENOVATE.parents[1] / ".github/workflows/renovate-kick.yml").read_text())
        self.assertEqual(workflow[True], {"push": {"branches": ["main"]}})
        job = workflow["jobs"]["kick"]
        self.assertEqual(job["runs-on"], "arc-renovate")
        run = job["steps"][0]["run"]
        self.assertIn("http://renovate.renovate.svc.cluster.local/api/v1/repos/SpyrosPsarras%2Fepaflix/-/jobs/run", run)
        self.assertIn('"status":"running"', run)
        self.assertGreaterEqual(job["timeout-minutes"], 30)
        self.assertEqual(job["steps"][0]["env"]["RENOVATE_API_SECRET"], "${{ secrets.RENOVATE_CE_API_SECRET }}")

    def test_service_monitor(self):
        monitor = only("servicemonitor.yaml")
        self.assertEqual(monitor["metadata"]["labels"]["release"], "kube-prometheus-stack")
        self.assertEqual(monitor["spec"]["selector"], {"matchLabels": {"app.kubernetes.io/name": "mend-renovate-ce"}})
        self.assertEqual([(e["port"], e["path"]) for e in monitor["spec"]["endpoints"]], [("http", "/metrics")])



class ForgejoTests(unittest.TestCase):
    def setUp(self):
        self.job = only("forgejo/cronjob.yaml")
        self.pod = self.job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.env = {e["name"]: e for e in self.pod["containers"][0]["env"]}

    def test_listed(self):
        resources = only("kustomization.yaml")["resources"]
        self.assertIn("forgejo/cronjob.yaml", resources)
        self.assertIn("forgejo/network-policy.yaml", resources)

    def test_scope_and_no_automerge_surface(self):
        value = lambda n: self.env[n]["value"]
        self.assertEqual((value("RENOVATE_PLATFORM"), value("RENOVATE_ENDPOINT")), ("forgejo", "https://git.epaflix.com/api/v1/"))
        self.assertEqual(value("RENOVATE_AUTODISCOVER_FILTER"), "homelab/*")
        self.assertEqual((value("RENOVATE_ONBOARDING"), value("RENOVATE_REQUIRE_CONFIG")), ("false", "required"))
        self.assertEqual(value("RENOVATE_BINARY_SOURCE"), "global")
        self.assertEqual(self.env["RENOVATE_TOKEN"]["valueFrom"]["secretKeyRef"], {"name": "renovate-forgejo", "key": "RENOVATE_TOKEN"})

    def test_restricted_pod(self):
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertTrue(self.pod["securityContext"]["runAsNonRoot"])
        container = self.pod["containers"][0]
        self.assertRegex(container["image"], r"^ghcr\.io/renovatebot/renovate:[0-9.]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(container["securityContext"], {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}})
        self.assertEqual(self.job["spec"]["concurrencyPolicy"], "Forbid")

    def test_network_policy(self):
        policy = only("forgejo/network-policy.yaml")["spec"]
        self.assertEqual(policy["podSelector"], {"matchLabels": {"app": "renovate-forgejo"}})
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertNotIn("ingress", policy)
        ports = sorted(p["port"] for rule in policy["egress"] for p in rule["ports"])
        self.assertEqual(ports, [53, 53, 443, 8443])

if __name__ == "__main__":
    unittest.main()
