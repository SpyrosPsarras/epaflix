#!/usr/bin/env python3
"""Offline request, client generation and Kustomize fixtures for the hubs."""

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HUB = Path(__file__).resolve().parents[1]
ROOT = HUB.parents[1]
sys.path[:0] = [str(HUB / "files"), str(HUB / "tools")]
import hub_clients
import hub_services


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def fixture(path, environment, names=("searxng",)):
    path.mkdir(parents=True, exist_ok=True)
    services = {"environment": environment, "services": list(names)}
    credentials = {"clients": {"fixture": digest(environment + ".fixture-client")}, "upstreams": {
        name: {"url": "https://" + environment + ".example.test/mcp", "token": environment + "-backend-fixture"}
        for name in names}}
    for name, value in (("services.json", services), ("credentials.json", credentials)):
        (path / name).write_text(json.dumps(value))
    return services, credentials


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def test_vanta_is_work_only(self):
        for names in (["vanta"], ["searxng", "vanta"]):
            with self.assertRaisesRegex(ValueError, "work-only"):
                hub_services.validate_services({"environment": "homelab", "services": names}, "homelab")
            self.assertEqual(hub_services.validate_services({"environment": "work", "services": names}, "work")
                             ["services"], names)

    def test_instances_reject_retired_vault_routes_even_with_reader_marker(self):
        for environment in ("homelab", "work"):
            for name in ("vaultwarden", "vault-secret", "vault-attachment"):
                for marker in ({}, {"vault_reader": "restricted-v1"}):
                    config = {"environment": environment, "services": [name], **marker}
                    with self.subTest(environment=environment, service=name, marker=bool(marker)):
                        with self.assertRaises(ValueError):
                            hub_services.validate_services(config, environment)

    def test_client_cli_uses_same_allowlist_and_removes_stale_servers(self):
        homelab_config = hub_clients.pi({}, "https://homelab.example.test", "HOMELAB_MCP_TOKEN",
                                       services={"environment": "homelab", "services": ["searxng", "gmail", "drive"]})
        work_config = hub_clients.pi({}, "https://work.example.test", "WORK_MCP_TOKEN",
                                    services={"environment": "work", "services": ["searxng"]})
        self.assertEqual(set(homelab_config["mcpServers"]), {"searxng", "gmail", "drive"})
        self.assertFalse({"gmail", "drive"} & set(work_config["mcpServers"]))
        for config, env_var in ((homelab_config, "HOMELAB_MCP_TOKEN"), (work_config, "WORK_MCP_TOKEN")):
            for entry in config["mcpServers"].values():
                self.assertEqual(entry["headers"], {"Authorization": "Bearer ${" + env_var + "}"})
        for environment in hub_services.ENVIRONMENTS:
            path = self.home / environment
            names = ("searxng", "gmail", "drive") if environment == "homelab" else ("searxng",)
            services, _ = fixture(path, environment, names=names)
            for kind, register, key in (("pi", hub_clients.pi, "mcpServers"),
                                        ("claude", hub_clients.claude, "mcpServers"),
                                        ("opencode", hub_clients.opencode, "mcp")):
                target = path / (kind + ".json")
                initial = register({}, "https://legacy.example.test", "FIXTURE_TOKEN")
                initial[key]["unrelated"] = {"url": "https://unrelated.example.test"}
                target.write_text(json.dumps(initial))
                cmd = [sys.executable, str(HUB / "tools/hub_clients.py"), kind, str(target),
                       "https://" + environment + ".example.test", "FIXTURE_TOKEN", str(path / "services.json")]
                env = {**os.environ, "MCP_HUB_INSTANCE": environment}
                subprocess.run(cmd, env=env, check=True, capture_output=True)
                generated = json.loads(target.read_text())
                self.assertEqual(set(generated[key]), set(names) | {"unrelated"})
                if kind == "pi":
                    for name in names:
                        self.assertEqual(generated[key][name]["headers"], {"Authorization": "Bearer ${FIXTURE_TOKEN}"})
                for name in services["services"]:
                    self.assertEqual(generated[key][name]["url"],
                                     "https://" + environment + ".example.test" + hub_services.PATHS[name])
                before = target.stat().st_mtime_ns
                subprocess.run(cmd, env=env, check=True, capture_output=True)
                self.assertEqual(target.stat().st_mtime_ns, before)
                failed = subprocess.run(cmd, env={**env, "MCP_HUB_INSTANCE": "invalid"}, capture_output=True)
                self.assertNotEqual(failed.returncode, 0)
                self.assertEqual(target.stat().st_mtime_ns, before)
            codex = path / "codex"
            codex.mkdir()
            (codex / "config.toml").write_text(''.join(
                '[mcp_servers.' + name + ']\nurl="https://legacy.example.test/' + name + '"\n'
                for name in ("vaultwarden", "gmail", "drive")))
            calls = []
            hub_clients.codex(str(codex), "https://hub.example.test", "FIXTURE_TOKEN",
                              run=lambda cmd, **kwargs: calls.append(cmd), services=services)
            self.assertTrue(["codex", "mcp", "remove", "vaultwarden"] in calls)
            self.assertEqual({cmd[3] for cmd in calls if cmd[2] == "add"}, set(names))
            for name in {"gmail", "drive"} - set(names):
                self.assertIn(["codex", "mcp", "remove", name], calls)
            for cmd in calls:
                if cmd[2] == "add":
                    self.assertEqual(cmd[-2:], ["--bearer-token-env-var", "FIXTURE_TOKEN"])

    def test_bootstrap_targets_only_selected_namespace_without_auth_flows(self):
        spec = importlib.util.spec_from_file_location("bootstrap_notion", HUB / "tools/bootstrap-notion.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        for environment in hub_services.ENVIRONMENTS:
            with patch.object(bootstrap.subprocess, "run") as run:
                bootstrap._kubectl("fixture-context", "get", "secret", "mcp-hub-notion-grant",
                                   namespace="mcp-hub-" + environment)
                self.assertEqual(run.call_args.args[0][3:5], ["-n", "mcp-hub-" + environment])
            with patch.object(sys, "argv", ["bootstrap-notion.py", "--instance", environment]), \
                    patch.object(bootstrap, "_json", side_effect=AssertionError) as json_call, \
                    patch.object(bootstrap, "_existing", side_effect=AssertionError) as existing, \
                    patch.object(bootstrap, "_authorize", side_effect=AssertionError) as authorize, \
                    patch.object(bootstrap, "_kubectl", side_effect=AssertionError) as kubectl, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as missing_context_exit:
                    bootstrap.main()
                self.assertEqual(missing_context_exit.exception.code, 2)
                self.assertFalse(any(mock.called for mock in (json_call, existing, authorize, kubectl)))
            synthetic_tokens = (environment + "-synthetic-access", environment + "-synthetic-refresh")
            with patch.object(sys, "argv", ["bootstrap-notion.py", "--instance", environment,
                                             "--context", "fixture-context"]), \
                    patch.object(bootstrap, "_json", side_effect=[{"token_endpoint": "https://notion.example.test/token"},
                        {"access_token": synthetic_tokens[0], "refresh_token": synthetic_tokens[1]}]), \
                    patch.object(bootstrap, "_existing", return_value=None) as existing, \
                    patch.object(bootstrap, "_register", return_value=("fixture-client", "")) as register, \
                    patch.object(bootstrap, "_authorize", return_value=("fixture-code", "fixture-verifier")), \
                    patch.object(bootstrap, "_kubectl", return_value=subprocess.CompletedProcess([], 0)) as kubectl, \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                bootstrap.main()
                existing.assert_called_once_with("fixture-context", "mcp-hub-notion-grant",
                                                 namespace="mcp-hub-" + environment)
                self.assertEqual(register.call_args.kwargs["client_name"], "mcp-hub " + environment)
                self.assertEqual(kubectl.call_args.kwargs["namespace"], "mcp-hub-" + environment)
                self.assertEqual(json.loads(kubectl.call_args.kwargs["stdin"])["metadata"]["namespace"],
                                 "mcp-hub-" + environment)
                kubectl_args = kubectl.call_args.args
                self.assertEqual(kubectl_args, ("fixture-context", "create", "-f", "-"))
                secret_data = json.loads(kubectl.call_args.kwargs["stdin"])["data"]
                secret_stdin = " ".join(base64.b64decode(value).decode() for value in secret_data.values())
                self.assertTrue(all(token in secret_stdin for token in synthetic_tokens))
                self.assertTrue(all(token not in repr(kubectl_args) for token in synthetic_tokens))
                self.assertTrue(all(token not in output.getvalue() + errors.getvalue() for token in synthetic_tokens))
            with patch.object(bootstrap.subprocess, "run") as run:
                with self.assertRaises(TypeError):
                    bootstrap._kubectl("fixture-context", "get", "secret", "mcp-hub-notion-grant")
                run.assert_not_called()
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--context", "fixture-context"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as missing_instance:
            bootstrap.main()
        self.assertEqual(missing_instance.exception.code, 2)
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--service", "vanta", "--instance", "homelab",
                                         "--context", "fixture-context"]), \
                patch.object(bootstrap, "_json", side_effect=AssertionError) as json_call, \
                patch.object(bootstrap, "_existing", side_effect=AssertionError) as existing, \
                patch.object(bootstrap, "_kubectl", side_effect=AssertionError) as kubectl, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as homelab_vanta:
            bootstrap.main()
        self.assertEqual(homelab_vanta.exception.code, 2)
        self.assertFalse(any(mock.called for mock in (json_call, existing, kubectl)))
        synthetic_tokens = ("vanta-synthetic-access", "vanta-synthetic-refresh")
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--service", "vanta", "--instance", "work",
                                         "--context", "fixture-context"]), \
                patch.object(bootstrap, "_json", side_effect=[{"token_endpoint": "https://vanta.example.test/token"},
                    {"access_token": synthetic_tokens[0], "refresh_token": synthetic_tokens[1]}]) as json_call, \
                patch.object(bootstrap, "_existing", return_value=None) as existing, \
                patch.object(bootstrap, "_register", return_value=("fixture-client", "")), \
                patch.object(bootstrap, "_authorize", return_value=("fixture-code", "fixture-verifier")) as authorize, \
                patch.object(bootstrap, "_kubectl", return_value=subprocess.CompletedProcess([], 0)) as kubectl, \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            bootstrap.main()
        self.assertEqual(json_call.call_args_list[0].args[0],
                         "https://mcp.eu.vanta.com/.well-known/oauth-authorization-server")
        existing.assert_called_once_with("fixture-context", "mcp-hub-vanta-grant", namespace="mcp-hub-work")
        self.assertEqual(authorize.call_args.args[2]["scope"], "mcp-api.all:write")
        self.assertEqual(json_call.call_args.args[1]["resource"], "https://mcp.eu.vanta.com")
        secret = json.loads(kubectl.call_args.kwargs["stdin"])
        self.assertEqual((secret["metadata"]["name"], secret["metadata"]["namespace"]),
                         ("mcp-hub-vanta-grant", "mcp-hub-work"))
        data = {key: base64.b64decode(value).decode() for key, value in secret["data"].items()}
        self.assertEqual(data["resource"], "https://mcp.eu.vanta.com")
        self.assertEqual((data["access_token"], data["refresh_token"]), synthetic_tokens)
        self.assertEqual(kubectl.call_args.args, ("fixture-context", "create", "-f", "-"))
        self.assertTrue(all(token not in output.getvalue() + errors.getvalue() for token in synthetic_tokens))


class RenderTests(unittest.TestCase):
    def test_homelab_stable_secret_requires_tracked_input_revision(self):
        annotation = "mcp-hub.epaflix.com/inputs-revision"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree(HUB / "files", root / "files", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HUB / "instances", root / "instances")
            overlay = root / "fixture-homelab"
            fixture(overlay, "homelab")
            config = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                      "resources": ["../instances/homelab"],
                      "secretGenerator": [{"name": "mcp-hub-instance", "namespace": "mcp-hub-homelab",
                                           "files": ["services.json", "credentials.json"],
                                           "options": {"disableNameSuffixHash": True}}]}
            (overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))

            def render(path):
                return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(path)])))

            documents = render(overlay)
            deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            template = deployment["spec"]["template"]
            self.assertEqual(deployment["metadata"]["namespace"], "mcp-hub-homelab")
            self.assertEqual(template["metadata"]["annotations"][annotation], "r5")
            volume = next(volume for volume in template["spec"]["volumes"] if volume["name"] == "instance")
            self.assertEqual(volume["secret"]["secretName"], "mcp-hub-instance")
            secret = next(doc for doc in documents if doc["kind"] == "Secret")
            self.assertEqual(secret["metadata"]["name"], "mcp-hub-instance")
            self.assertEqual(secret["metadata"]["namespace"], "mcp-hub-homelab")
            work = render(root / "instances/work")
            work_hub = next(doc for doc in work if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            self.assertEqual(work_hub["spec"]["template"]["metadata"]["annotations"][annotation], "r6")

            credentials = json.loads((overlay / "credentials.json").read_text())
            credentials["upstreams"]["searxng"]["token"] = "synthetic-rotated-upstream"
            (overlay / "credentials.json").write_text(json.dumps(credentials))
            rotated = render(overlay)
            rotated_secret = next(doc for doc in rotated if doc["kind"] == "Secret")
            self.assertNotEqual(rotated_secret["data"], secret["data"])
            self.assertEqual(next(doc for doc in rotated if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub"), deployment)

            path = root / "instances/homelab/kustomization.yaml"
            path.write_text(path.read_text().replace('"r5"', '"synthetic-r6"'))
            revised = render(overlay)
            rolled = next(doc for doc in revised if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            self.assertNotEqual(rolled["spec"]["template"], template)
            self.assertEqual(rolled["spec"]["template"]["metadata"]["annotations"][annotation], "synthetic-r6")
            rolled["spec"]["template"]["metadata"]["annotations"][annotation] = "r5"
            self.assertEqual(revised, rotated)
            self.assertEqual(render(root / "instances/work"), work)

            original_homelab = render(overlay)
            original_search = render(root / "instances/searxng")
            work_overlay = root / "fixture-work"
            fixture(work_overlay, "work", names=("searxng", "notion"))
            credentials = json.loads((work_overlay / "credentials.json").read_text())
            credentials["upstreams"]["notion"] = {"url": "https://mcp.notion.com/mcp"}
            (work_overlay / "credentials.json").write_text(json.dumps(credentials))
            config["resources"] = ["../instances/work"]
            config["secretGenerator"][0]["namespace"] = "mcp-hub-work"
            (work_overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))
            original_work = render(work_overlay)
            original_work_secret = next(doc for doc in original_work if doc["kind"] == "Secret")
            original_work_template = next(doc for doc in original_work if doc["kind"] == "Deployment"
                                          and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            credentials["clients"]["fixture"] = digest("work.synthetic-rotated-client")
            (work_overlay / "credentials.json").write_text(json.dumps(credentials))
            rotated_work = render(work_overlay)
            rotated_work_secret = next(doc for doc in rotated_work if doc["kind"] == "Secret")
            rotated_work_template = next(doc for doc in rotated_work if doc["kind"] == "Deployment"
                                         and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            self.assertNotEqual(rotated_work_secret["data"], original_work_secret["data"])
            self.assertEqual(rotated_work_template, original_work_template)
            path = root / "instances/work/kustomization.yaml"
            path.write_text(path.read_text().replace('"r6"', '"synthetic-r7"'))
            revised_work = render(work_overlay)
            revised_work_template = next(doc for doc in revised_work if doc["kind"] == "Deployment"
                                         and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            self.assertNotEqual(revised_work_template, original_work_template)
            self.assertEqual(revised_work_template["metadata"]["annotations"][annotation], "synthetic-r7")
            revised_work_template["metadata"]["annotations"][annotation] = "r6"
            self.assertEqual(revised_work, rotated_work)
            self.assertEqual(render(root / "instances/searxng"), original_search)
            self.assertEqual(render(overlay), original_homelab)

    def test_synthetic_secret_injection_and_independent_rollouts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree(HUB / "files", root / "files", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HUB / "instances", root / "instances")
            code_hashes = []
            for environment in hub_services.ENVIRONMENTS:
                overlay = root / ("fixture-" + environment)
                fixture(overlay, environment)
                config = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                          "resources": ["../instances/" + environment],
                          "secretGenerator": [{"name": "mcp-hub-instance", "namespace": "mcp-hub-" + environment,
                                               "files": ["services.json", "credentials.json"]}]}
                (overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))

                def render():
                    result = subprocess.run(["kustomize", "build", str(overlay)], check=True, capture_output=True, text=True)
                    return list(yaml.safe_load_all(result.stdout))

                documents = render()
                deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
                pod = deployment["spec"]["template"]["spec"]
                self.assertEqual(deployment["metadata"]["namespace"], "mcp-hub-" + environment)
                self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
                self.assertEqual(deployment["spec"]["replicas"], 1)
                container = pod["containers"][0]
                for probe in ("readinessProbe", "livenessProbe"):
                    self.assertEqual(container[probe]["httpGet"]["path"], "/healthz")
                secret = next(doc for doc in documents if doc["kind"] == "Secret")
                volume = next(volume for volume in pod["volumes"] if volume["name"] == "instance")
                self.assertEqual(volume["secret"]["secretName"], secret["metadata"]["name"])
                self.assertFalse(volume["secret"].get("optional", False))
                app = next(doc for doc in documents if doc["kind"] == "ConfigMap" and "hub_services.py" in doc["data"])
                self.assertNotIn("clients.json", app["data"])
                code_hashes.append(app["metadata"]["name"])
                roles = {doc["metadata"]["name"]: doc["rules"][0]["resourceNames"]
                         for doc in documents if doc["kind"] == "Role"}
                self.assertEqual(set(roles), {"mcp-hub-notion-grant"} | (
                    {"mcp-hub-outlook-grant", "mcp-hub-vanta-grant"} if environment == "work" else set()))
                self.assertTrue(all(names == [name] for name, names in roles.items()))
                hub_bindings = {doc["metadata"]["name"] for doc in documents if doc["kind"] == "RoleBinding"
                                and doc["subjects"] == [{"kind": "ServiceAccount", "name": "mcp-hub",
                                                         "namespace": "mcp-hub-" + environment}]}
                self.assertEqual(hub_bindings, {"mcp-hub-notion-grant"} | (
                    {"mcp-hub-vanta-grant"} if environment == "work" else set()))
                credentials = json.loads((overlay / "credentials.json").read_text())
                credentials["clients"]["fixture"] = digest(environment + ".rotated-fixture")
                (overlay / "credentials.json").write_text(json.dumps(credentials))
                rolled = next(doc for doc in render() if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
                self.assertNotEqual(rolled["spec"]["template"], deployment["spec"]["template"])
            self.assertEqual(len(set(code_hashes)), 1)

    def test_argocd_automates_hubs_and_runtimes_with_distinct_self_heal_policies(self):
        result = subprocess.run(["kustomize", "build", str(ROOT / "2-k3s/11.argocd/apps")],
                                check=True, capture_output=True, text=True)
        apps = {doc["metadata"]["name"]: doc for doc in yaml.safe_load_all(result.stdout)}
        for environment in hub_services.ENVIRONMENTS:
            app = apps["mcp-hub-" + environment]
            self.assertEqual(app["spec"]["syncPolicy"]["automated"], {"selfHeal": True, "prune": True})
            self.assertEqual(app["spec"]["destination"]["namespace"], "mcp-hub-" + environment)
            runtime_sync = apps["t3code-" + environment]["spec"]["syncPolicy"]["automated"]
            self.assertTrue(runtime_sync["prune"])
            self.assertFalse(runtime_sync.get("selfHeal", False))
        self.assertNotIn("vault-reader-homelab", apps)
        self.assertNotIn("mcp-hub", apps)


if __name__ == "__main__":
    unittest.main()
