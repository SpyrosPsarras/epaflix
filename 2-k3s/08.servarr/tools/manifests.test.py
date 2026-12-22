#!/usr/bin/env python3
import copy
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import yaml

SERVARR = Path(__file__).resolve().parents[1]
class ConfigarrLoader(yaml.SafeLoader):
    pass


ConfigarrLoader.add_constructor("!env", ConfigarrLoader.construct_scalar)


def documents(path):
    return [doc for doc in yaml.safe_load_all((SERVARR / path).read_text()) if doc]


def resource(path, kind, name):
    return next(doc for doc in documents(path) if doc["kind"] == kind and doc["metadata"]["name"] == name)


def configarr():
    config_map = resource("configarr/configarr.yaml", "ConfigMap", "configarr-config")
    return yaml.load(config_map["data"]["config.yml"], Loader=ConfigarrLoader)


class ConfigarrTests(unittest.TestCase):
    def test_lidarr_accepts_flac_but_ranks_it_last(self):
        profile, = configarr()["lidarr"]["main"]["quality_profiles"]
        self.assertEqual([q["name"] for q in profile["qualities"]][-2:], ["FLAC", "FLAC 24bit"])
        self.assertEqual(profile["upgrade"]["until_quality"], "320")


class TdarrTests(unittest.TestCase):
    def pod(self, kind, name):
        self.assertTrue((SERVARR / "tdarr/tdarr.yaml").is_file(), "Tdarr workloads are missing")
        return resource("tdarr/tdarr.yaml", kind, name)["spec"]["template"]["spec"]

    def pods(self):
        return [self.pod("Deployment", "tdarr"), self.pod("DaemonSet", "tdarr-node")]

    def media_mounts(self, pod):
        media = {
            volume["name"] for volume in pod["volumes"]
            if volume.get("persistentVolumeClaim", {}).get("claimName") == "servarr-media"
        }
        return {
            mount["mountPath"]: mount.get("subPath")
            for mount in pod["containers"][0]["volumeMounts"] if mount["name"] in media
        }

    def test_tdarr_images_pinned(self):
        kustomization, = documents("kustomization.yaml")
        self.assertTrue({"tdarr/tdarr.yaml", "tdarr/network-policy.yaml", "tdarr/ingressroute.yaml"}
                        <= set(kustomization["resources"]))
        images = {image["name"]: image.get("newTag", "") for image in kustomization["images"]}
        tags = [images.get(f"ghcr.io/haveagitgat/{name}", "") for name in ("tdarr", "tdarr_node")]
        for tag in tags:
            self.assertRegex(tag, r"^\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
        self.assertEqual(tags[0].split("@")[0], tags[1].split("@")[0])

    def test_node_daemonset_per_worker(self):
        pod = self.pod("DaemonSet", "tdarr-node")
        terms = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
        self.assertEqual(terms, [{"matchExpressions": [{
            "key": "kubernetes.io/hostname", "operator": "In",
            "values": [f"k3s-worker-{number}" for number in range(61, 65)],
        }]}])
        self.assertIn({"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}, pod["tolerations"])
        env = {item["name"]: item for item in pod["containers"][0]["env"]}
        self.assertEqual(env["nodeName"]["valueFrom"]["fieldRef"]["fieldPath"], "spec.nodeName")
        for count, value in {"transcodecpuWorkers": "1", "healthcheckcpuWorkers": "1",
                             "transcodegpuWorkers": "0", "healthcheckgpuWorkers": "0"}.items():
            self.assertEqual(env[count]["value"], value)
        self.assertEqual(env["serverURL"]["value"], "http://tdarr.servarr.svc.cluster.local:8266")

    def test_resources_bounded(self):
        for pod in self.pods():
            for container in pod["containers"] + pod.get("initContainers", []):
                self.assertTrue(container["resources"]["limits"]["memory"], container["name"])
        node = self.pod("DaemonSet", "tdarr-node")["containers"][0]["resources"]["limits"]
        self.assertEqual(node, {"memory": "4Gi", "cpu": "2"})

    def test_only_library_subpaths_are_mounted(self):
        for pod in self.pods():
            self.assertEqual(self.media_mounts(pod), {
                "/media/movies": "movies", "/media/tvshows": "tvshows", "/media/animes": "animes",
            })
            for volume in pod["volumes"]:
                self.assertNotIn("emptyDir", volume, volume["name"])

    def test_no_sa_token(self):
        for pod in self.pods():
            self.assertIs(pod.get("automountServiceAccountToken"), False)

    def test_plugin_fetch_pinned(self):
        pod = self.pod("Deployment", "tdarr")
        init = next(container for container in pod["initContainers"] if container["name"] == "fetch-plugins")
        script = init["args"][-1]
        sources = re.findall(
            r"https://raw\.githubusercontent\.com/nichols89ben/Tdarr_DoVi_Processing/"
            r"([0-9a-f]{40})/FlowPlugins/LocalFlowPlugins/DoVI/(\w+)/1\.0\.0/index\.js", script,
        )
        self.assertCountEqual([plugin for _, plugin in sources], ["checkHDRType", "checkDoViProfile"])
        self.assertEqual(len({revision for revision, _ in sources}), 1)
        mount = next(mount for mount in init["volumeMounts"] if mount["name"] == "plugin-checksums")
        volume = next(volume for volume in pod["volumes"] if volume["name"] == mount["name"])
        self.assertIn(f"sha256sum -c {mount['mountPath']}/plugins.sha256", script)
        config = volume["configMap"]["name"]
        kustomization, = documents("kustomization.yaml")
        generator = next(entry for entry in kustomization["configMapGenerator"] if entry["name"] == config)
        self.assertIn("tdarr/plugins.sha256", generator["files"])
        checksums = (SERVARR / "tdarr/plugins.sha256").read_text().splitlines()
        self.assertCountEqual([line.split()[1] for line in checksums],
                              [f"{name}/1.0.0/index.js" for _, name in sources])
        for line in checksums:
            self.assertRegex(line, r"^[0-9a-f]{64}  ")

    def test_media_proxy_service_targets_sidecar(self):
        pod = self.pod("Deployment", "tdarr")
        sidecar = next((container for container in pod["containers"] if container["name"] == "media-proxy"), None)
        self.assertIsNotNone(sidecar, "Tdarr media proxy sidecar is missing")
        notify = next(container for container in self.pod("DaemonSet", "tdarr-node")["containers"]
                      if container["name"] == "notify-proxy")
        self.assertEqual(sidecar["image"], notify["image"])
        self.assertEqual(sidecar["securityContext"], notify["securityContext"])
        self.assertEqual(sidecar["resources"], notify["resources"])
        self.assertEqual(sidecar["ports"], [{"name": "media-proxy", "containerPort": 8267}])
        self.assertEqual(sidecar["command"], ["python3", "/proxy/media-proxy.py"])
        self.assertEqual(sidecar["volumeMounts"], [{"name": "media-proxy", "mountPath": "/proxy", "readOnly": True}])
        self.assertNotIn("env", sidecar)
        self.assertNotIn("envFrom", sidecar)
        self.assertIn({"name": "media-proxy", "configMap": {"name": "tdarr-media-proxy"}}, pod["volumes"])
        kustomization, = documents("kustomization.yaml")
        self.assertIn({"name": "tdarr-media-proxy", "files": ["tdarr/media-proxy.py"]},
                      kustomization["configMapGenerator"])
        ports = resource("tdarr/tdarr.yaml", "Service", "tdarr")["spec"]["ports"]
        self.assertIn({"name": "media-proxy", "port": 8267, "targetPort": "media-proxy"}, ports)

    def test_network_policy(self):
        path = "tdarr/network-policy.yaml"
        self.assertTrue((SERVARR / path).is_file(), "Tdarr network policies are missing")

        def peer(app_labels, namespace=None):
            selector = {"podSelector": {"matchLabels": app_labels}}
            if namespace:
                selector["namespaceSelector"] = {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
            return selector

        def tcp(port):
            return {"port": port, "protocol": "TCP"}

        server = resource(path, "NetworkPolicy", "tdarr-ingress")["spec"]
        self.assertEqual(server["podSelector"], peer({"app": "tdarr"})["podSelector"])
        self.assertEqual(server["policyTypes"], ["Ingress"])
        self.assertCountEqual(server["ingress"], [
            {"from": [peer({"app.kubernetes.io/name": "traefik"}, "traefik-system")], "ports": [tcp(8265)]},
            {"from": [peer({"app": "overlook"}, "overlook")], "ports": [tcp(8265)]},
            {"from": [peer({"app": "tdarr-node"})], "ports": [tcp(8266)]},
            {"from": [peer({"app.kubernetes.io/name": "openclaw"}, "discord-media")], "ports": [tcp(8267)]},
        ])
        node = resource(path, "NetworkPolicy", "tdarr-node-egress")["spec"]
        self.assertEqual(node["podSelector"], peer({"app": "tdarr-node"})["podSelector"])
        self.assertEqual(node["policyTypes"], ["Egress"])
        self.assertCountEqual(node["egress"], [
            {"to": [peer({"app": "tdarr"})], "ports": [tcp(8266)]},
            {"to": [peer({"app": "holyarrs"})], "ports": [tcp(6262)]},
            {"to": [peer({"app": "jellyfin"})], "ports": [tcp(8096)]},
            {"to": [peer({"k8s-app": "kube-dns"}, "kube-system")],
             "ports": [{"port": 53, "protocol": "UDP"}, tcp(53)]},
        ])


def peer(app_labels, namespace=None):
    selector = {"podSelector": {"matchLabels": app_labels}}
    if namespace:
        selector["namespaceSelector"] = {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
    return selector


def env_of(container):
    return {item["name"]: item.get("value", item.get("valueFrom")) for item in container.get("env", [])}


def pinned(name):
    kustomization, = documents("kustomization.yaml")
    return next(image["newTag"] for image in kustomization["images"] if image["name"] == name)


class SlskdTests(unittest.TestCase):
    def pod(self):
        return resource("slskd/slskd.yaml", "Deployment", "slskd")["spec"]["template"]["spec"]

    def container(self, name):
        pod = self.pod()
        return next(c for c in pod["containers"] + pod.get("initContainers", []) if c["name"] == name)

    def test_vpn_sidecar_gates_slskd(self):
        gluetun = self.container("gluetun")
        self.assertIn(gluetun, self.pod()["initContainers"])
        self.assertEqual(gluetun["restartPolicy"], "Always")
        self.assertIn("startupProbe", gluetun)
        self.assertLessEqual({
            "VPN_SERVICE_PROVIDER": "airvpn", "VPN_TYPE": "wireguard",
            "SERVER_COUNTRIES": "Netherlands,Germany,Sweden", "FIREWALL_VPN_INPUT_PORTS": "46327",
            "FIREWALL_INPUT_PORTS": "5030,9999", "FIREWALL_OUTBOUND_SUBNETS": "10.42.0.0/16",
        }.items(), env_of(gluetun).items())
        slskd_env = env_of(self.container("slskd"))
        self.assertEqual(slskd_env["SLSKD_SLSK_LISTEN_PORT"], "46327")
        self.assertEqual([k for k in slskd_env if k.startswith("SLSKD_VPN")], [])

    def test_download_dirs_created_before_slskd(self):
        init = self.pod()["initContainers"]
        self.assertEqual(init[0]["name"], "download-dirs")
        self.assertIn("mkdir -p /media/downloads/soulseek /media/downloads/soulseek-incomplete",
                      " ".join(init[0]["command"]))
        self.assertEqual(init[0]["securityContext"]["runAsUser"], 568)

    def test_no_service_links(self):
        pod = self.pod()
        self.assertIs(pod["enableServiceLinks"], False)
        self.assertEqual(pod["dnsConfig"]["nameservers"], ["127.0.0.1"])

    def test_library_read_only(self):
        media = {v["name"] for v in self.pod()["volumes"]
                 if v.get("persistentVolumeClaim", {}).get("claimName") == "servarr-media"}
        mounts = {m["mountPath"]: (m.get("subPath"), m.get("readOnly", False))
                  for m in self.container("slskd")["volumeMounts"] if m["name"] in media}
        self.assertEqual(mounts, {"/media/music": ("music", True), "/media/downloads": ("downloads", False)})

    def test_paths_and_retention(self):
        env = env_of(self.container("slskd"))
        self.assertEqual(env["SLSKD_SHARED_DIR"], "/media/music")
        self.assertEqual(env["SLSKD_DOWNLOADS_DIR"], "/media/downloads/soulseek")
        self.assertEqual(env["SLSKD_INCOMPLETE_DIR"], "/media/downloads/soulseek-incomplete")
        self.assertEqual(env["SLSKD_SHARE_CACHE_RETENTION"], "1440")
        mount = next(m for m in self.container("slskd")["volumeMounts"] if m["name"] == "slskd-yml")
        self.assertEqual(env["SLSKD_CONFIG"], mount["mountPath"] + "/slskd.yml")
        config = yaml.safe_load(resource("slskd/slskd.yaml", "ConfigMap", "slskd-config")["data"]["slskd.yml"])
        self.assertEqual(config["retention"], {"search": 1440, "files": {"complete": 43200, "incomplete": 43200}})

    def test_ingress_sources(self):
        rules = resource("slskd/network-policy.yaml", "NetworkPolicy", "slskd-ingress")["spec"]["ingress"]
        tcp = lambda port: [{"port": port, "protocol": "TCP"}]
        self.assertCountEqual(rules, [
            {"from": [peer({"app.kubernetes.io/name": "traefik"}, "traefik-system"), peer({"app": "soularr"}),
                      peer({"app": "holyarrs"}), peer({"app.kubernetes.io/name": "prometheus"}, "observability")],
             "ports": tcp(5030)},
        ])

    def test_images_pinned(self):
        for name in ("slskd/slskd", "qmcgaw/gluetun"):
            self.assertRegex(pinned(name), r"^v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")


class SoularrTests(unittest.TestCase):
    def config(self):
        import configparser
        parser = configparser.RawConfigParser()
        parser.read_string(resource("soularr/soularr.yaml", "ConfigMap", "soularr-config")["data"]["config.ini"])
        return parser

    def test_config_points_at_shared_downloads(self):
        config = self.config()
        self.assertEqual(config["Lidarr"]["download_dir"], "/media/downloads/soulseek")
        self.assertEqual(config["Slskd"]["download_dir"], "/media/downloads/soulseek")
        self.assertEqual(config["Lidarr"]["api_key"], "${LIDARR_API_KEY}")
        self.assertEqual(config["Lidarr"]["host_url"], "http://lidarr:8686")
        self.assertEqual(config["Slskd"]["host_url"], "http://slskd:5030")

    def test_search_settings(self):
        config = self.config()
        self.assertEqual(config["Search Settings"]["allowed_filetypes"],
                         "mp3 320,flac,flac 24/44.1,flac 24/48,flac 24/96,flac 24/192")
        self.assertEqual(config["Search Settings"]["search_source"], "missing")
        self.assertEqual(config["Search Settings"]["failed_import_denylist"], "True")
        self.assertEqual(config["Logging"]["log_to_file"], "False")

    def test_runtime(self):
        pod = resource("soularr/soularr.yaml", "Deployment", "soularr")["spec"]["template"]["spec"]
        container, = pod["containers"]
        env = env_of(container)
        self.assertEqual(env["LIDARR_API_KEY"], {"secretKeyRef": {"name": "music-stack", "key": "lidarr-api-key"}})
        self.assertEqual(env["SCRIPT_INTERVAL"], "300")
        self.assertEqual(env["WEBUI_ENABLED"], "false")
        self.assertEqual(container["args"], ["--config-dir", "/config", "--var-dir", "/data"])
        data = next(m for m in container["volumeMounts"] if m["mountPath"] == "/data")
        volume = next(v for v in pod["volumes"] if v["name"] == data["name"])
        self.assertEqual(volume["persistentVolumeClaim"]["claimName"], "soularr-data-pithari")
        self.assertRegex(pinned("mrusse08/soularr"), r"^v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")

    def test_lidarr_admits_soularr(self):
        rules = resource("lidarr/network-policy.yaml", "NetworkPolicy", "lidarr-ingress")["spec"]["ingress"]
        self.assertTrue(any(peer({"app": "soularr"}) in rule["from"] and {"port": 8686, "protocol": "TCP"} in rule["ports"]
                            for rule in rules))


class QbittorrentAgentTests(unittest.TestCase):
    """The agent container's shell is PID 1 in its container, which ignores SIGTERM unless it traps it.

    Untrapped, every stop waited for SIGKILL at the 120 s grace period (2026-12-20 backup failure).
    """

    def run_agent(self, entrypoint_body):
        pod = resource("qbittorrent/qbittorrent.yaml", "Deployment", "qbittorrent")["spec"]["template"]["spec"]
        agent = next(c for c in pod["containers"] if c["name"] == "agent")
        self.assertEqual(agent["command"][:2], ["/bin/sh", "-c"])
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "agent-entrypoint.sh"
            stub.write_text("#!/bin/sh\n" + entrypoint_body + "\n")
            stub.chmod(0o755)
            script = agent["command"][2].replace("/agent-entrypoint.sh", str(stub))
            err = Path(tmp) / "stderr"
            with err.open("w") as errf:
                # Own process group: in the pod, PID 1 exiting kills the rest; here the test cleans up.
                proc = subprocess.Popen(["sh", "-c", script], stderr=errf, start_new_session=True)
                try:
                    time.sleep(0.5)
                    self.assertIsNone(proc.poll(), "the agent command must keep running")
                    proc.send_signal(signal.SIGTERM)
                    try:
                        rc = proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        rc = None
                finally:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            return rc, err.read_text()

    def test_exits_cleanly_on_sigterm(self):
        rc, _ = self.run_agent("while true; do sleep 1; done")
        self.assertEqual(rc, 0, "a TERM trap must end the container at once instead of waiting for SIGKILL")

    def test_failed_entrypoint_falls_back_and_still_exits_on_sigterm(self):
        rc, err = self.run_agent("exit 1")
        self.assertIn("agent disabled", err)
        self.assertEqual(rc, 0)


class HolyarrsTests(unittest.TestCase):
    def test_key_stays_owner_only(self):
        pod = resource("holyarrs/holyarrs.yaml", "Deployment", "holyarrs")["spec"]["template"]["spec"]
        self.assertEqual(pod["securityContext"]["fsGroupChangePolicy"], "OnRootMismatch")
        init, = [c for c in pod["initContainers"] if c["name"] == "key-permissions"]
        self.assertIn({"name": "config", "mountPath": "/config"}, init["volumeMounts"])
        with tempfile.TemporaryDirectory() as tmp:
            command = [part.replace("/config", tmp) for part in init["command"] + init["args"]]
            self.assertEqual(subprocess.run(command).returncode, 0, "a missing key must not block start-up")
            key = Path(tmp, "holyarrs.key")
            key.write_text("k")
            key.chmod(0o660)
            self.assertEqual(subprocess.run(command).returncode, 0)
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def refresh_folders(self, edit=lambda state, folder: None, fstype="nfs4", raw=None, before=lambda config: None):
        """Run the init container on a made-up state.json: (output, state before, state after)."""
        pod = resource("holyarrs/holyarrs.yaml", "Deployment", "holyarrs")["spec"]["template"]["spec"]
        init, = [c for c in pod["initContainers"] if c["name"] == "key-permissions"]
        self.assertIn({"name": "media", "mountPath": "/media", "readOnly": True}, init["volumeMounts"])
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            media, plugins = Path(tmp, "library"), Path(tmp, "conf/plugins")
            plugins.mkdir(parents=True)
            grants = {}
            for name in ("movies", "tvshows"):
                (media / name).mkdir(parents=True)
                st = (media / name).stat()
                grants[name] = {"path": f"{media}/{name}", "mode": "read", "dev": st.st_dev, "ino": st.st_ino}
            state = {"list_counter": 7, "plugins": {
                "jemplex": {"id": "jemplex", "enabled": True, "approval": {"hosts": None, "folders": None}},
                "old": {"id": "old", "enabled": False, "disabled_reason": "<nil> é"},
                "whisper": {"id": "whisper", "enabled": True, "approval": {"grants": grants}}}}
            edit(state, grants["movies"])
            file = plugins / "state.json"
            file.write_text(json.dumps(state) if raw is None else raw)
            file.chmod(0o700)
            mountinfo = Path(tmp, "mountinfo")
            mountinfo.write_text(f"1 0 0:1 / / rw - overlay overlay rw\n2 1 0:49 / {media} ro - {fstype} nas:/media rw\n")
            before(plugins)
            old = file.read_text()
            command = [part.replace("/config", f"{tmp}/conf").replace("/media", str(media))
                       .replace("/proc/self/mountinfo", str(mountinfo)) for part in init["command"] + init["args"]]
            run = subprocess.run(command, capture_output=True, text=True)
            plugins.chmod(0o700)
            self.assertEqual(run.returncode, 0, "the check must never stop HolyArrs from starting")
            self.assertEqual(len(run.stdout.splitlines()), 1, run.stdout)
            self.assertEqual(sorted(p.name for p in plugins.iterdir()), ["state.json"])
            self.assertEqual(file.stat().st_mode & 0o777, 0o700)
            return run.stdout, old, file.read_text()

    def test_changed_device_is_refreshed_and_nothing_else(self):
        def edit(state, folder):
            folder["dev"] += 1
        out, old, new = self.refresh_folders(edit)
        self.assertIn("device number refreshed: whisper/movies", out)
        want = copy.deepcopy(json.loads(old))
        want["plugins"]["whisper"]["approval"]["grants"]["movies"]["dev"] -= 1
        self.assertEqual(json.loads(new), want)

    def test_everything_else_leaves_the_file_alone(self):
        def device(state, folder):
            folder["dev"] += 1

        def inode(state, folder):
            folder["dev"] += 1
            folder["ino"] += 1

        def missing(state, folder):
            folder["dev"] += 1
            folder["path"] += "-gone"

        def outside(state, folder):
            st = os.stat("/usr")
            folder.update(path="/usr", dev=st.st_dev + 1, ino=st.st_ino)

        def link(state, folder):
            folder["dev"] += 1
            os.symlink(folder["path"], folder["path"] + "-link")
            folder["path"] += "-link"

        def no_device(state, folder):
            # tvshows did change, but one grant this script cannot read stops the whole run.
            state["plugins"]["whisper"]["approval"]["grants"]["tvshows"]["dev"] += 1
            del folder["dev"]

        def text_device(state, folder):
            state["plugins"]["whisper"]["approval"]["grants"]["tvshows"]["dev"] += 1
            folder["dev"] = str(folder["dev"])

        def list_schema(state, folder):
            folder["dev"] += 1
            state["plugins"] = list(state["plugins"].values())

        def empty_list(key):
            def edit(state, folder):
                folder["dev"] += 1
                approval = state["plugins"]["jemplex"]["approval"]
                (state["plugins"]["jemplex"] if key == "approval" else approval)[key] = []
            return edit

        cases = {
            "same": ({}, "nothing to change"),
            "changed inode": ({"edit": inode}, "nothing to change"),
            "missing path": ({"edit": missing}, "nothing to change"),
            "outside /media": ({"edit": outside}, "nothing to change"),
            "symlink": ({"edit": link}, "nothing to change"),
            "not NFS": ({"edit": device, "fstype": "ext4"}, "not on NFS"),
            "grant without device": ({"edit": no_device}, "nothing changed: KeyError"),
            "device as text": ({"edit": text_device}, "nothing changed: TypeError"),
            "approval as an empty list": ({"edit": empty_list("approval")}, "nothing changed: TypeError"),
            "grants as an empty list": ({"edit": empty_list("grants")}, "nothing changed: TypeError"),
            "plugins as a list": ({"edit": list_schema}, "nothing changed: AttributeError"),
            "broken JSON": ({"raw": "{"}, "nothing changed: JSONDecodeError"),
        }
        if os.geteuid():  # root ignores the mode
            cases["folder not writable"] = ({"edit": device, "before": lambda d: d.chmod(0o500)}, "nothing changed: PermissionError")
        for name, (kwargs, message) in cases.items():
            with self.subTest(name):
                out, old, new = self.refresh_folders(**kwargs)
                self.assertIn(message, out)
                self.assertEqual(new, old)

    def test_a_hung_check_does_not_block_start(self):
        pod = resource("holyarrs/holyarrs.yaml", "Deployment", "holyarrs")["spec"]["template"]["spec"]
        init, = [c for c in pod["initContainers"] if c["name"] == "key-permissions"]
        with tempfile.TemporaryDirectory() as tmp:
            command = [part.replace("/config", tmp).replace("KILL 30", "KILL 1") for part in init["command"]]
            run = subprocess.run(command + ["import time; time.sleep(20)"], capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0)
        self.assertIn("HolyArrs starts anyway", run.stdout)

    def test_lidarr_and_slskd_admit_holyarrs(self):
        rules = resource("lidarr/network-policy.yaml", "NetworkPolicy", "lidarr-ingress")["spec"]["ingress"]
        self.assertTrue(any(peer({"app": "holyarrs"}) in rule["from"] and {"port": 8686, "protocol": "TCP"} in rule["ports"]
                            for rule in rules))
        rules = resource("slskd/network-policy.yaml", "NetworkPolicy", "slskd-ingress")["spec"]["ingress"]
        self.assertTrue(any(peer({"app": "holyarrs"}) in rule["from"] and {"port": 5030, "protocol": "TCP"} in rule["ports"]
                            for rule in rules))


if __name__ == "__main__":
    unittest.main()
