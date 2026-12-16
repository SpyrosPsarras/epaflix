#!/usr/bin/env python3
import json
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def documents(path):
    return [doc for doc in yaml.safe_load_all((ROOT / path).read_text()) if doc]


def resource(path, kind, name):
    return next(doc for doc in documents(path) if doc["kind"] == kind and doc["metadata"]["name"] == name)


class GpuAppsTests(unittest.TestCase):
    def test_gpu_scheduling(self):
        for path, name in [("2-k3s/08.servarr/jellyfin/jellyfin.yaml", "jellyfin"), ("2-k3s/32.ai/llama-server.yaml", "llama-server")]:
            deployment = resource(path, "Deployment", name)
            self.assertEqual(deployment["spec"]["replicas"], 1)
            self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
            pod = deployment["spec"]["template"]["spec"]
            self.assertEqual(pod["runtimeClassName"], "nvidia")
            self.assertEqual(pod["nodeSelector"], {"gpu": "nvidia"})
            self.assertIn({"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}, pod["tolerations"])
            container = pod["containers"][0]
            for bound in ["requests", "limits"]:
                self.assertEqual(container["resources"][bound]["nvidia.com/gpu"], 1)
            self.assertIn({"name": "NVIDIA_DRIVER_CAPABILITIES", "value": "all"}, container["env"])

    def test_k3s_agent_upgrade_reaches_gpu_worker(self):
        plan = resource("2-k3s/maintenance/system-upgrade/plans/system-upgrade-plans.yaml", "Plan", "k3s-agent")
        self.assertIn({"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}, plan["spec"]["tolerations"])

    def test_local_data_is_prebound_and_retained(self):
        for path, namespace, claims in [
            ("2-k3s/08.servarr/jellyfin/storage.yaml", "servarr", {"jellyfin-config": "/srv/jellyfin/config", "jellyfin-fast": "/srv/llama-models/jellyfin"}),
            ("2-k3s/32.ai/storage.yaml", "ai", {"llama-server-data": "/srv/llama-server", "llama-models-data": "/srv/llama-models", "open-webui-data": "/srv/open-webui"}),
        ]:
            for name, local_path in claims.items():
                pv = resource(path, "PersistentVolume", name + "-pv")["spec"]
                pvc = resource(path, "PersistentVolumeClaim", name)["spec"]
                self.assertEqual(pv["local"]["path"], local_path)
                self.assertEqual(pv["persistentVolumeReclaimPolicy"], "Retain")
                self.assertEqual(pvc["volumeName"], name + "-pv")
                self.assertEqual(pv["claimRef"], {"namespace": namespace, "name": name})
                affinity = pv["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"][0]
                self.assertEqual(affinity, {"key": "kubernetes.io/hostname", "operator": "In", "values": ["k3s-worker-64"]})

    def test_jellyfin_media_and_scratch_paths(self):
        pod = resource("2-k3s/08.servarr/jellyfin/jellyfin.yaml", "Deployment", "jellyfin")["spec"]["template"]["spec"]
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertEqual(volumes["media"]["persistentVolumeClaim"]["claimName"], "servarr-media")
        mounts = {mount["mountPath"]: mount for mount in pod["containers"][0]["volumeMounts"]}
        for folder in ["animes", "movies", "tvshows"]:
            self.assertEqual(mounts["/" + folder]["subPath"], folder)
        for path, sub_path in [("/cache", "cache"), ("/cache/transcodes", "transcodes"), ("/config/transcodes", "transcodes")]:
            self.assertEqual(volumes[mounts[path]["name"]]["persistentVolumeClaim"]["claimName"], "jellyfin-fast")
            self.assertEqual(mounts[path]["subPath"], sub_path)
        self.assertNotIn("tdarr", str(mounts))

    def test_jellyfin_routes(self):
        path = "2-k3s/08.servarr/jellyfin/jellyfin.yaml"
        service = resource(path, "Service", "jellyfin")["spec"]
        self.assertEqual(service["selector"], {"app": "jellyfin"})
        self.assertEqual(service["ports"][0]["port"], 8096)
        self.assertEqual([d["metadata"]["name"] for d in documents(path) if d["kind"] == "Service"], ["jellyfin"])
        for route in documents("2-k3s/08.servarr/jellyfin/ingressroute.yaml"):
            self.assertEqual(route["spec"]["routes"][0]["match"], "Host(`jellyfin.epaflix.com`)")
            self.assertEqual(route["spec"]["routes"][0]["services"], [{"name": "jellyfin", "port": 8096}])

    def test_open_webui_uses_llama_server_and_local_redis(self):
        pod = resource("2-k3s/32.ai/open-webui.yaml", "Deployment", "open-webui")["spec"]["template"]["spec"]
        self.assertNotIn("runtimeClassName", pod)
        self.assertNotIn("tolerations", pod)
        claims = {volume["name"]: volume["persistentVolumeClaim"]["claimName"] for volume in pod["volumes"] if "persistentVolumeClaim" in volume}
        self.assertEqual(claims, {"data": "open-webui-data-pithari"})
        pvc = resource("2-k3s/32.ai/storage.yaml", "PersistentVolumeClaim", "open-webui-data-pithari")["spec"]
        self.assertEqual(pvc["storageClassName"], "truenas-iscsi")
        webui, redis = pod["containers"]
        env = {entry["name"]: entry for entry in webui["env"]}
        self.assertEqual(env["USE_OLLAMA_DOCKER"]["value"], "false")
        self.assertEqual(env["ENABLE_OLLAMA_API"]["value"], "false")
        self.assertEqual(env["OPENAI_API_BASE_URL"]["value"], "http://llama-server.ai.svc.cluster.local:8080/v1")
        self.assertIn("127.0.0.1:6379", env["REDIS_URL"]["value"])
        self.assertEqual(env["REDIS_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"], "open-webui-redis-env")
        self.assertEqual(webui["envFrom"], [{"secretRef": {"name": "open-webui-env"}}])
        self.assertEqual(redis["envFrom"], [{"secretRef": {"name": "open-webui-redis-env"}}])
        for container in pod["containers"]:
            self.assertNotIn("nvidia.com/gpu", container["resources"]["limits"])
            self.assertIn("readinessProbe", container)
            self.assertIn("livenessProbe", container)

    def test_llama_server_model_and_consumers(self):
        path = "2-k3s/32.ai/llama-server.yaml"
        container = resource(path, "Deployment", "llama-server")["spec"]["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry.get("value") for entry in container["env"]}
        self.assertEqual((env["FAMILY"], env["MODEL"], env["MODEL_PATH"]), ("qwen4-35b-a3b", "GSQ-RCO-IQ3_S", "/models"))
        self.assertEqual(env["API_KEY"], "none")
        self.assertIn("llama-server.ai.svc.cluster.local", env["STRATA_ALLOWED_HOSTS"].split(","))
        self.assertEqual(env["VISION"], "cpu")
        self.assertIn("idle-unload=300", env["STRATA_SET"].split())
        defaults = json.loads((ROOT / "2-k3s/32.ai/files/run-defaults.json").read_text())
        self.assertEqual(defaults["aliases"], ["qwen4-35b-a3b"])
        generator = documents("2-k3s/32.ai/kustomization.yaml")[0]["configMapGenerator"]
        self.assertIn({"name": "llama-server-run-defaults", "files": ["files/run-defaults.json"]}, generator)
        mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}
        self.assertEqual(mounts["/data/config/strata/run-defaults.json"]["subPath"], "run-defaults.json")
        self.assertTrue(mounts["/models"]["readOnly"])
        self.assertEqual(resource(path, "Service", "llama-server")["spec"]["ports"][0]["port"], 8080)
        gpt = resource("2-k3s/33.paperless/paperless-gpt.yaml", "Deployment", "paperless-gpt")["spec"]["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry.get("value") for entry in gpt["env"]}
        self.assertEqual(env["LLM_PROVIDER"], "openai")
        self.assertEqual(env["LLM_MODEL"], "qwen4-35b-a3b")
        self.assertEqual(env["OPENAI_BASE_URL"], "http://llama-server.ai.svc.cluster.local:8080/v1")

    def test_open_webui_is_lan_only(self):
        routes = documents("2-k3s/32.ai/ingressroute.yaml")
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["spec"]["entryPoints"], ["internal"])

    def test_memory_requests_fit_the_node(self):
        def mib(memory):
            return int(memory[:-2]) * (1024 if memory.endswith("Gi") else 1)

        llama = resource("2-k3s/32.ai/llama-server.yaml", "Deployment", "llama-server")["spec"]["template"]["spec"]["containers"][0]["resources"]
        self.assertEqual(llama["requests"]["memory"], llama["limits"]["memory"])
        total_mib = 0
        for path, name in [("2-k3s/08.servarr/jellyfin/jellyfin.yaml", "jellyfin"), ("2-k3s/32.ai/llama-server.yaml", "llama-server")]:
            for container in resource(path, "Deployment", name)["spec"]["template"]["spec"]["containers"]:
                total_mib += mib(container["resources"]["requests"]["memory"])
        self.assertLessEqual(total_mib, 22 * 1024)

    def test_secret_envelopes_and_app_wiring(self):
        for name in ["open-webui-env", "open-webui-redis-env"]:
            secret = documents("2-k3s/32.ai/" + name + ".enc.yaml")[0]
            self.assertEqual(secret["kind"], "Secret")
            self.assertEqual(secret["metadata"]["namespace"], "ai")
            self.assertIn("sops", secret)
            self.assertTrue(all(value.startswith("ENC[AES256_GCM,") for value in secret["data"].values()))
        apps = documents("2-k3s/11.argocd/apps/kustomization.yaml")[0]
        self.assertIn("app-ai.yaml", apps["resources"])
        servarr = documents("2-k3s/08.servarr/kustomization.yaml")[0]
        self.assertIn("jellyfin/jellyfin.yaml", servarr["resources"])
        self.assertNotIn("jellyfin/jellyfin-truenas-redirect.yaml", servarr["resources"])


if __name__ == "__main__":
    unittest.main()
