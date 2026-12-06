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

    def test_argo_lists_overlook(self):
        apps = ROOT / "2-k3s/11.argocd/apps"
        self.assertIn("app-overlook.yaml", yaml.safe_load((apps / "kustomization.yaml").read_text())["resources"])
        app = documents(apps / "app-overlook.yaml")[0]
        self.assertEqual(app["spec"]["source"]["path"], "2-k3s/41.overlook")
        self.assertEqual(app["spec"]["destination"]["namespace"], "overlook")


class SecretTests(unittest.TestCase):
    def test_secret_holds_exactly_keys(self):
        keys = resource("secrets.enc.yaml", "Secret", "overlook-keys")
        self.assertEqual(keys["metadata"]["namespace"], "overlook")
        self.assertEqual(set(keys["stringData"]), KEYS)
        self.assertIn("sops", keys)
        auth = resource("traefik-htpasswd.enc.yaml", "Secret", "overlook-traefik-htpasswd")
        self.assertEqual(auth["metadata"]["namespace"], "overlook")
        self.assertEqual(set(auth["stringData"]), {"users"})
        self.assertIn("sops", auth)
        for secret in (keys, auth):
            for value in secret["stringData"].values():
                self.assertTrue(value.startswith("ENC[AES256_GCM,"))


class SourceAdmissionTests(unittest.TestCase):
    def test_paperless_and_immich_admit_overlook(self):
        overlook = peer("overlook", {"app": "overlook"})
        for path, name, port in [("2-k3s/33.paperless/network-policy.yaml", "paperless-ingress", 8000),
                                 ("2-k3s/39.immich/network-policy.yaml", "immich-server-ingress", 2283)]:
            policy = next(d for d in documents(ROOT / path) if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == name)
            with self.subTest(policy=name):
                self.assertIn({"from": [overlook], "ports": [tcp(port)]}, policy["spec"]["ingress"])


class OverlookExposureTests(unittest.TestCase):
    def route(self, name):
        return resource("ingress.yaml", "IngressRoute", name)["spec"]

    def test_page_route_excludes_mcp_and_requires_login(self):
        spec = self.route("overlook-https")
        rule = spec["routes"][0]
        self.assertEqual(spec["entryPoints"], ["internal"])
        self.assertIn("Host(`overlook.epaflix.com`)", rule["match"])
        self.assertIn("!PathPrefix(`/mcp`)", rule["match"])
        self.assertIn({"name": "authentik-forwardauth", "namespace": "traefik-system"}, rule["middlewares"])
        self.assertEqual(rule["services"], [{"name": "overlook", "port": 8080}])

    def test_outpost_route_outranks_page_route(self):
        outpost = self.route("overlook-outpost-https")["routes"][0]
        page = self.route("overlook-https")["routes"][0]
        self.assertIn("PathPrefix(`/outpost.goauthentik.io/`)", outpost["match"])
        self.assertGreater(outpost["priority"], page["priority"])
        self.assertEqual(outpost["services"], [{"name": "authentik-server", "namespace": "app-authentik", "port": 80}])

    def test_icon_route_is_exact_path(self):
        rule = self.route("overlook-icon-https")["routes"][0]
        self.assertEqual(rule["match"], "Host(`overlook.epaflix.com`) && Path(`/apple-touch-icon.png`)")
        self.assertNotIn("authentik-forwardauth", [m["name"] for m in rule.get("middlewares", [])])

    def test_traefik_api_is_cluster_only(self):
        route = resource("traefik-api.yaml", "IngressRoute", "traefik-api")["spec"]
        self.assertEqual(route["entryPoints"], ["traefik"])
        rule = route["routes"][0]
        self.assertEqual(rule["match"], "PathPrefix(`/api`)")
        self.assertEqual(rule["middlewares"], [{"name": "traefik-api-auth"}])
        self.assertEqual(rule["services"], [{"kind": "TraefikService", "name": "api@internal"}])
        auth = resource("traefik-api.yaml", "Middleware", "traefik-api-auth")["spec"]
        self.assertEqual(auth, {"basicAuth": {"secret": "overlook-traefik-htpasswd"}})
        traefik = ROOT / "2-k3s/05.traefik-deployment"
        service = next(d for d in documents(traefik / "ingress/traefik-api-service.yaml") if d["kind"] == "Service")
        self.assertEqual(service["spec"]["type"], "ClusterIP")
        self.assertEqual(service["spec"]["ports"], [{"name": "traefik", "port": 8080, "targetPort": 8080, "protocol": "TCP"}])
        self.assertIn("ingress/traefik-api-service.yaml", yaml.safe_load((traefik / "kustomization.yaml").read_text())["resources"])
        self.assertIn("traefik-api.yaml", yaml.safe_load((APP / "kustomization.yaml").read_text())["resources"])

    def test_dns_records_present(self):
        pihole = ROOT / "1-proxmox/pihole"
        self.assertIn("address=/overlook.epaflix.com/192.168.10.102\n", (pihole / "dnsmasq.d/10-epaflix.conf").read_text())
        self.assertIn('local-zone: "overlook.epaflix.com." static\n', (pihole / "unbound.conf.d/no-aaaa-leak.conf").read_text())


class LinkTargetTests(unittest.TestCase):
    def links(self):
        return {link["name"]: link for link in config()["apps"] + config()["tools"]}

    def test_proxmox_source_link_and_dot_watch_one_host(self):
        exporter = documents(ROOT / "2-k3s/10.observability/pve-exporter/servicemonitor.yaml")[0]
        ip = exporter["spec"]["endpoints"][0]["params"]["target"][0]
        blackbox = yaml.safe_load((ROOT / "2-k3s/10.observability/blackbox-values.yaml").read_text())
        host = next(t["hostname"] for t in blackbox["serviceMonitor"]["targets"] if t["url"] == f"https://{ip}:8006")
        link = self.links()["Proxmox"]
        self.assertEqual(link["check"], "ProxmoxHostDown")
        self.assertEqual(link["url"], f"https://{host}:8006")
        self.assertEqual(config()["sources"]["proxmox"][0]["url"], f"https://{host}:8006")

    def test_minio_dot_probes_the_console_port(self):
        proxy = documents(ROOT / "2-k3s/05.traefik-deployment/ingress/minio-proxy.yaml")
        route = next(d for d in proxy if d["kind"] == "IngressRoute" and any("minio-console" in r["match"] for r in d["spec"]["routes"]))
        port = next(r for r in route["spec"]["routes"] if "minio-console" in r["match"])["services"][0]["port"]
        blackbox = yaml.safe_load((ROOT / "2-k3s/10.observability/blackbox-values.yaml").read_text())
        target = next(t for t in blackbox["serviceMonitor"]["targets"] if t["name"] == "minio")
        self.assertEqual(target["url"], f"192.168.10.200:{port}")
        relabel = next(r for r in blackbox["serviceMonitor"]["defaults"]["additionalRelabeling"] if r.get("replacement") == "minio-probe")
        self.assertTrue(re.fullmatch(relabel["regex"], target["url"]))

    def test_no_link_to_removed_or_routeless_pages(self):
        self.assertNotIn("Renovate", self.links())
        self.assertTrue(self.links()["CLIProxy"]["url"].endswith("/management.html"))

    def test_check_links_open_in_a_browser(self):
        link = config()["sources"]["prometheus"][0]["link"]
        host = link.split("//")[1]
        self.assertEqual(link, f"https://{host}")
        routes = documents(ROOT / "2-k3s/10.observability/ingress/prometheus-ingressroute.yaml")
        page = next(d for d in routes if d["metadata"]["name"] == "prometheus-https")["spec"]
        self.assertEqual(page["entryPoints"], ["internal"])
        self.assertIn(f"Host(`{host}`)", page["routes"][0]["match"])
        self.assertIn({"name": "authentik-forwardauth", "namespace": "traefik-system"}, page["routes"][0]["middlewares"])
        outpost = next(d for d in routes if d["metadata"]["name"] == "prometheus-outpost-https")["spec"]["routes"][0]
        self.assertIn("PathPrefix(`/outpost.goauthentik.io/`)", outpost["match"])
        self.assertIn("ingress/prometheus-ingressroute.yaml", yaml.safe_load((ROOT / "2-k3s/10.observability/kustomization.yaml").read_text())["resources"])
        pihole = ROOT / "1-proxmox/pihole"
        self.assertIn(f"address=/{host}/192.168.10.102\n", (pihole / "dnsmasq.d/10-epaflix.conf").read_text())
        self.assertIn(f'local-zone: "{host}." static\n', (pihole / "unbound.conf.d/no-aaaa-leak.conf").read_text())

    def test_roborock_admin_is_linked(self):
        self.assertEqual(self.links()["Roborock"], {"name": "Roborock", "url": "https://api-rr.epaflix.com:555/admin", "check": "RoborockDown"})

    def test_paperless_accepts_overlook_host(self):
        paperless = documents(ROOT / "2-k3s/33.paperless/paperless.yaml")
        deployment = next(d for d in paperless if d["kind"] == "Deployment" and d["metadata"]["name"] == "paperless")
        env = {e["name"]: e.get("value") for c in deployment["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
        hosts = env["PAPERLESS_ALLOWED_HOSTS"].split(",")
        host = config()["sources"]["paperless"][0]["url"].split("//")[1].split(":")[0]
        gpt = next(d for d in documents(ROOT / "2-k3s/33.paperless/paperless-gpt.yaml") if d["kind"] == "Deployment")
        gpt_env = {e["name"]: e.get("value") for c in gpt["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
        gpt_host = gpt_env["PAPERLESS_BASE_URL"].split("//")[1].split(":")[0]
        self.assertEqual(set(hosts), {"paperless.epaflix.com", "localhost", host, gpt_host})


if __name__ == "__main__":
    unittest.main()
