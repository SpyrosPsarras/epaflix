#!/usr/bin/env python3
import json
import re
import unittest
from pathlib import Path

import yaml

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
ALERTS = ROOT / "2-k3s/10.observability/alertmanager-config"
KEYS = {
    "PROXMOX_SECRET", "TRAEFIK_PASSWORD", "JELLYFIN_KEY", "RADARR_KEY", "SONARR_KEY",
    "PROWLARR_KEY", "QBITTORRENT_KEY", "SEERR_KEY", "HOMEASSISTANT_TOKEN", "PAPERLESS_TOKEN", "IMMICH_KEY",
}
AREAS = {"servers", "network", "storage", "apps"}
TRAEFIK = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "traefik-system"}},
    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
}


def peer(namespace, labels):
    return {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
        "podSelector": {"matchLabels": labels},
    }


SOURCES = [
    (peer("observability", {"app.kubernetes.io/name": "prometheus"}), 9090),
    (peer("observability", {"app.kubernetes.io/name": "alertmanager"}), 9093),
    (TRAEFIK, 8080),
    (peer("servarr", {"app": "jellyfin"}), 8096),
    (peer("servarr", {"app": "radarr"}), 7878),
    (peer("servarr", {"app": "sonarr"}), 8989),
    (peer("servarr", {"app": "prowlarr"}), 9696),
    (peer("servarr", {"app": "qbittorrent"}), 8080),
    (peer("servarr", {"app": "tdarr"}), 8265),
    (peer("servarr", {"app": "seerr"}), 5055),
    (peer("home-assistant", {"app": "home-assistant"}), 8123),
    (peer("paperless", {"app": "paperless"}), 8000),
    (peer("immich", {"app.kubernetes.io/instance": "immich", "app.kubernetes.io/name": "server"}), 2283),
]


def documents(path):
    return [doc for doc in yaml.safe_load_all(Path(path).read_text()) if doc]


def resource(path, kind, name):
    return next(doc for doc in documents(APP / path) if doc["kind"] == kind and doc["metadata"]["name"] == name)


def config():
    return yaml.safe_load((APP / "overlook.yaml").read_text())


def alert_groups():
    return [
        group
        for name in ("custom-alerts.yaml", "tls-alerts.yaml")
        for group in yaml.safe_load((ALERTS / name).read_text())["spec"]["groups"]
    ]


def tcp(port):
    return {"port": port, "protocol": "TCP"}


class OverlookConfigTests(unittest.TestCase):
    def test_every_link_check_names_a_rule(self):
        rules = {rule["alert"] for group in alert_groups() for rule in group["rules"] if "alert" in rule}
        for link in config()["apps"] + config()["tools"]:
            with self.subTest(link=link["name"]):
                self.assertIn(link.get("check"), rules)

    def test_link_names_are_unique_and_https(self):
        links = config()["apps"] + config()["tools"]
        names = [link["name"] for link in links]
        self.assertEqual(len(names), len(set(names)))
        for link in links:
            self.assertTrue(link["url"].startswith("https://"), link["name"])

    def test_every_area_group_exists(self):
        groups = {group["name"] for group in alert_groups()}
        areas = config()["sources"]["prometheus"][0]["areas"]
        self.assertNotIn("general.rules", areas)
        for name, area in areas.items():
            with self.subTest(group=name):
                self.assertIn(name, groups)
                self.assertIn(area, AREAS)

    def test_env_vars_match_keys(self):
        self.assertEqual(set(re.findall(r"\$\{([A-Z_]+)\}", (APP / "overlook.yaml").read_text())), KEYS)

    def test_mcp_and_pihole_stay_off(self):
        self.assertNotIn("mcp", config())
        self.assertNotIn("pihole", config()["sources"])


class OverlookManifestTests(unittest.TestCase):
    def test_deployment(self):
        deployment = resource("deployment.yaml", "Deployment", "overlook")
        pod = deployment["spec"]["template"]["spec"]
        container = pod["containers"][0]
        self.assertEqual(container["image"], "ghcr.io/bnlqn/overlook")
        self.assertEqual(container["envFrom"], [{"secretRef": {"name": "overlook-keys"}}])
        self.assertEqual(deployment["metadata"]["annotations"]["secret.reloader.stakater.com/reload"], "overlook-keys")
        self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["enableServiceLinks"], False)
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/")
        self.assertEqual(container["livenessProbe"]["httpGet"]["path"], "/")

    def test_egress_reaches_every_source_port(self):
        egress = resource("network-policy.yaml", "NetworkPolicy", "overlook")["spec"]["egress"]
        for source, port in SOURCES:
            with self.subTest(source=source["podSelector"], port=port):
                self.assertTrue(any(source in rule.get("to", []) and tcp(port) in rule.get("ports", []) for rule in egress))

    def test_ingress_admits_only_traefik(self):
        ingress = resource("network-policy.yaml", "NetworkPolicy", "overlook")["spec"]["ingress"]
        self.assertEqual(ingress, [{"from": [TRAEFIK], "ports": [tcp(8080)]}])

    def test_renovate_holds_overlook(self):
        rules = json.loads((ROOT / ".github/renovate.json").read_text())["packageRules"]
        self.assertTrue(any(rule.get("matchPackageNames") == ["ghcr.io/bnlqn/overlook"] and rule.get("automerge") is False for rule in rules))

    def test_reloader_watches_overlook(self):
        values = yaml.safe_load((ROOT / "2-k3s/16.reloader/values.yaml").read_text())
        self.assertIn("overlook", values["reloader"]["namespaces"])

    def test_argo_lists_overlook(self):
        apps = ROOT / "2-k3s/11.argocd/apps"
        self.assertIn("app-overlook.yaml", yaml.safe_load((apps / "kustomization.yaml").read_text())["resources"])
        app = documents(apps / "app-overlook.yaml")[0]
        self.assertEqual(app["spec"]["source"]["path"], "2-k3s/41.overlook")
        self.assertEqual(app["spec"]["destination"]["namespace"], "overlook")


if __name__ == "__main__":
    unittest.main()
