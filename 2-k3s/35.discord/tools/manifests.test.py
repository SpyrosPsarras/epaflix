#!/usr/bin/env python3
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

DISCORD = Path(__file__).resolve().parents[1]
ROOT = DISCORD.parents[1]
IMAGE = "ghcr.io/spyrospsarras/openclaw-discord"
PLUGIN_PATHS = [
    "/opt/openclaw-plugins/node_modules/@openclaw/discord",
    "/opt/openclaw-plugins/node_modules/@openclaw/searxng-plugin",
]
DISCORD_KEYS = ["DISCORD_BOT_TOKEN", "DISCORD_GUILD_ID", "DISCORD_CHANNEL_ID", "DISCORD_ROLE_ID"]
GUILD_ID = str(10**17 + 1)
CHANNEL_ID = str(10**17 + 2)


def documents(path):
    return [doc for doc in yaml.safe_load_all((DISCORD / path).read_text()) if doc]


def resource(path, kind, name):
    return next(doc for doc in documents(path) if doc["kind"] == kind and doc["metadata"]["name"] == name)


def pinned_image(app, image):
    kustomization = documents(f"{app}/kustomization.yaml")[0]
    pin = next(entry for entry in kustomization.get("images", []) if entry["name"] == image)
    return f"{pin.get('newName', image)}@{pin['digest']}"


def env_value(container, name):
    return next(entry for entry in container.get("env", []) if entry["name"] == name)


def peers(policy):
    result = set()
    for rule in policy["spec"]["egress"]:
        ports = tuple(sorted((port["protocol"], port["port"]) for port in rule["ports"]))
        for peer in rule["to"]:
            if "ipBlock" in peer:
                result.add(("ipBlock", peer["ipBlock"]["cidr"], tuple(peer["ipBlock"]["except"]), ports))
            else:
                namespace = peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
                result.add((namespace, tuple(sorted(peer["podSelector"]["matchLabels"].items())), ports))
    return result


def render(template, env):
    with tempfile.TemporaryDirectory() as work:
        config, state = Path(work, "config"), Path(work, "state")
        config.mkdir()
        (config / "openclaw.json").write_text(template)
        (config / "AGENTS.md").write_text("agent rules")
        run = subprocess.run(
            ["node", str(ROOT / "images/openclaw-discord/render.mjs"), str(config), str(state)],
            env={"PATH": os.environ["PATH"], **env}, capture_output=True, text=True,
        )
        rendered = state / "openclaw.json"
        agents = state / "workspace/AGENTS.md"
        return run, rendered.read_text() if rendered.exists() else None, agents.read_text() if agents.exists() else None


class AgentChecks:
    def setUp(self):
        self.deployment = resource(f"{self.APP}/deployment.yaml", "Deployment", "openclaw")
        self.pod = self.deployment["spec"]["template"]["spec"]
        self.gateway = next(c for c in self.pod["containers"] if c["name"] == self.CONTAINER)
        self.containers = {c["name"]: c for c in self.pod["containers"]}
        self.inits = {c["name"]: c for c in self.pod["initContainers"]}
        self.config = json.loads((DISCORD / f"{self.APP}/openclaw.json").read_text())
        self.pod_labels = self.deployment["spec"]["selector"]["matchLabels"]

    def test_deployment_shape(self):
        self.assertEqual(documents(f"{self.APP}/kustomization.yaml")[0]["namespace"], self.NAMESPACE)
        self.assertEqual(self.deployment["spec"]["replicas"], 1)
        self.assertEqual(self.deployment["spec"]["strategy"]["type"], "Recreate")
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        for container in self.pod["containers"] + self.pod["initContainers"]:
            self.assertTrue(pinned_image(self.APP, container["image"]).startswith(IMAGE + "@sha256:"))
            self.assertRegex(pinned_image(self.APP, container["image"]), r"@sha256:[0-9a-f]{64}$")
            self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(self.gateway["resources"]["requests"], {"cpu": "250m", "memory": self.MEMORY[0]})
        self.assertEqual(self.gateway["resources"]["limits"], {"cpu": "2", "memory": self.MEMORY[1]})
        self.assertIn("/startupz", str(self.gateway["startupProbe"]))
        self.assertIn("/startupz", str(self.gateway["readinessProbe"]))
        self.assertIn("/healthz", str(self.gateway["livenessProbe"]))
        kinds = {doc.get("kind") for path in (DISCORD / self.APP).glob("*.yaml") if not path.name.endswith(".enc.yaml") for doc in documents(f"{self.APP}/{path.name}")}
        self.assertNotIn("Service", kinds)

    def test_agents_md_threads(self):
        text = (DISCORD / f"{self.APP}/AGENTS.md").read_text()
        markers = [
            "## Threads",
            "Reply only in the current thread.",
            "Never post in the main channel or in another thread",
            "never create a thread",
            "A topic is a thread, whoever started it.",
            "On the first message of a thread, before anything else",
            "nextBefore",
            "Skip the current thread.",
            "This is already covered in <#thread id>.",
            "I won't reply in this thread.",
            "Do not handle the request.",
            "with `NO_REPLY` only",
            "Never answer `NO_REPLY` anywhere else.",
        ]
        positions = [text.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(re.findall(r"^## .*", text, re.M)[0], "## Threads")
        self.assertIn(self.SAME_TOPIC, text)
        self.assertNotIn("in the channel", text)

    def test_secret_env_and_readonly_config(self):
        for container in [self.gateway, self.inits["render-config"]]:
            self.assertEqual(container["envFrom"], [{"secretRef": {"name": "openclaw"}}])
            self.assertEqual(env_value(container, "OPENCLAW_CONFIG_READONLY")["value"], "1")
        render_env = self.inits["render-config"]["env"]
        for key in DISCORD_KEYS:
            ref = next(entry for entry in render_env if entry["name"] == key)["valueFrom"]["secretKeyRef"]
            self.assertEqual(ref, {"name": "openclaw", "key": key})
        script = " ".join(self.inits["render-config"]["command"])
        self.assertIn("node /opt/openclaw-discord/render.mjs /config /home/node/.openclaw", script)
        self.assertIn("openclaw config validate --json", script)
        self.assertIn(".valid===true", script)
        self.assertNotIn("grep", script)

    def test_reloader_watches_namespace(self):
        self.assertNotIn("reloader", [chart["name"] for chart in documents(f"{self.APP}/kustomization.yaml")[0].get("helmCharts", [])])
        values = documents("../16.reloader/values.yaml")[0]["reloader"]
        self.assertIs(values["watchGlobally"], False)
        self.assertNotIn("custom_annotations", values)
        self.assertIn(self.NAMESPACE, values["namespaces"])
        self.assertEqual(self.deployment["metadata"]["annotations"]["secret.reloader.stakater.com/reload"], self.RELOAD)

    def test_sticky_tmp(self):
        volumes = {volume["name"]: volume for volume in self.pod["volumes"]}
        tmp = next(mount for mount in self.gateway["volumeMounts"] if mount["mountPath"] == "/tmp")
        self.assertEqual(tmp["subPath"], "gateway-tmp")
        self.assertEqual(volumes[tmp["name"]]["emptyDir"], {})
        prepare = self.inits["prepare-tmp"]
        self.assertIn("chmod 1777", " ".join(prepare["command"]))
        self.assertIn(tmp["name"], [mount["name"] for mount in prepare["volumeMounts"]])

    def test_sticky_state(self):
        order = [c["name"] for c in self.pod["initContainers"]]
        self.assertLess(order.index("prepare-state"), order.index("render-config"))
        prepare = self.inits["prepare-state"]
        self.assertEqual(prepare["securityContext"], {
            "runAsUser": 0, "runAsNonRoot": False, "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]},
        })
        self.assertEqual(prepare["volumeMounts"], [{"name": "state", "mountPath": "/state"}])
        self.assertEqual(prepare["command"], self.STATE_COMMAND)
        for container in self.pod["containers"] + self.pod["initContainers"]:
            for mount in container.get("volumeMounts", []):
                if mount["name"] == "state" and mount["mountPath"] == "/home/node/.openclaw":
                    self.assertIn("/".join(filter(None, ["/state", mount.get("subPath")])), prepare["command"], container["name"])

    def test_state_pvc(self):
        pvc = resource(f"{self.APP}/pvc.yaml", "PersistentVolumeClaim", "openclaw-state-pithari")
        self.assertEqual(pvc["spec"]["storageClassName"], "truenas-iscsi")
        claims = [v["persistentVolumeClaim"]["claimName"] for v in self.pod["volumes"] if "persistentVolumeClaim" in v]
        self.assertEqual(claims, ["openclaw-state-pithari"])

    def test_network_policy(self):
        policy = resource(f"{self.APP}/network-policy.yaml", "NetworkPolicy", "openclaw")
        self.assertEqual(policy["spec"]["podSelector"], {"matchLabels": self.pod_labels})
        self.assertEqual(policy["spec"]["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(policy["spec"]["ingress"], [])
        windmill = yaml.safe_load_all((ROOT / "2-k3s/34.windmill/network-policy.yaml").read_text())
        public = next(doc for doc in windmill if doc["metadata"]["name"] == "windmill-workers")["spec"]["egress"][-1]["to"][0]["ipBlock"]
        expected = {
            ("kube-system", (("k8s-app", "kube-dns"),), (("TCP", 53), ("UDP", 53))),
            ("remote-pi", (("app.kubernetes.io/name", "cliproxy"),), (("TCP", 8317),)),
            ("searxng", (("app", "searxng"),), (("TCP", 8080),)),
            ("ipBlock", "0.0.0.0/0", tuple(public["except"]), (("TCP", 443),)),
        }
        self.assertEqual(peers(policy), expected | self.EXTRA_EGRESS)

    def test_openclaw_config(self):
        config = self.config
        self.assertEqual(config["agents"]["defaults"]["sandbox"]["mode"], "off")
        self.assertEqual(config["agents"]["defaults"]["model"]["primary"], self.MODEL)
        self.assertEqual(config["agents"]["defaults"]["thinkingDefault"], "high")
        for model in config["models"]["providers"]["cliproxy"]["models"]:
            self.assertIs(model["reasoning"], True)
        self.assertIs(config["agents"]["defaults"]["skipBootstrap"], True)
        self.assertEqual(config["agents"]["defaults"]["silentReply"], {"group": "allow"})
        self.assertEqual(config["models"]["providers"]["cliproxy"]["baseUrl"], "http://cliproxy.remote-pi.svc.cluster.local:8317")
        self.assertEqual(config["models"]["providers"]["cliproxy"]["api"], "anthropic-messages")
        self.assertEqual(config["models"]["providers"]["cliproxy"]["apiKey"], "${CLIPROXY_API_KEY}")
        self.assertEqual([model["id"] for model in config["models"]["providers"]["cliproxy"]["models"]], [self.MODEL.removeprefix("cliproxy/")])
        self.assertEqual(config["plugins"]["allow"], ["discord", "searxng"])
        self.assertEqual(config["plugins"]["load"]["paths"], PLUGIN_PATHS)
        self.assertIs(config["gateway"]["controlUi"]["enabled"], False)
        self.assertEqual(config["logging"]["audit"]["messages"], "all")
        self.assertEqual(config["logging"]["consoleStyle"], "json")
        discord = config["channels"]["discord"]
        self.assertEqual(discord["token"], "${DISCORD_BOT_TOKEN}")
        self.assertEqual(discord["dmPolicy"], "disabled")
        self.assertEqual(discord["groupPolicy"], "allowlist")
        self.assertEqual(discord["actions"], {"roles": False, "moderation": False, "presence": False})
        self.assertEqual(list(discord["guilds"]), ["__DISCORD_GUILD_ID__"])
        channels = discord["guilds"]["__DISCORD_GUILD_ID__"]["channels"]
        self.assertEqual(list(channels), ["__DISCORD_CHANNEL_ID__"])
        channel = channels["__DISCORD_CHANNEL_ID__"]
        self.assertEqual(channel["roles"], ["${DISCORD_ROLE_ID}"])
        self.assertIs(channel["autoThread"], True)
        self.assertEqual(channel["autoThreadName"], "generated")
        self.assertEqual(channel["autoArchiveDuration"], 10080)
        generator = documents(f"{self.APP}/kustomization.yaml")[0]["configMapGenerator"][0]
        self.assertEqual(sorted(generator["files"]), self.CONFIG_FILES)



class MediaTests(AgentChecks, unittest.TestCase):
    APP, NAMESPACE, CONTAINER, RELOAD = "media", "discord-media", "gateway", "openclaw"
    MODEL = "cliproxy/claude-sonnet-5-5"
    MEMORY = ("1Gi", "2Gi")
    SAME_TOPIC = "the same movie, series, album or artist"
    CONFIG_FILES = ["AGENTS.md", "openclaw.json"]
    STATE_COMMAND = ["chmod", "+t", "/state"]
    EXTRA_EGRESS = {
        ("servarr", (("app", app),), (("TCP", port),))
        for app, port in {"holyarrs": 6262, "jellyfin": 8096, "tdarr": 8267}.items()
    }

    def test_servarr_admits_media_agent(self):
        for _, pod_labels, ports in self.EXTRA_EGRESS:
            app, port = dict(pod_labels)["app"], dict(ports)["TCP"]
            with self.subTest(app=app):
                policies = documents(f"../08.servarr/{app}/network-policy.yaml")
                policy = next(doc for doc in policies if doc["metadata"]["name"] == f"{app}-ingress")
                rule = {"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "discord-media"}}, "podSelector": {"matchLabels": self.pod_labels}}], "ports": [{"port": port, "protocol": "TCP"}]}
                self.assertIn(rule, policy["spec"]["ingress"])

    def test_agents_md_order(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        markers = [
            "#media",
            "http://holyarrs.servarr.svc.cluster.local:6262/api/v1",
            "http://tdarr.servarr.svc.cluster.local:8267",
            "http://jellyfin.servarr.svc.cluster.local:8096",
            "Never print, echo or repeat",
            "If more than one item matches",
            "the files are kept for 7 days",
            "## Anything else",
        ]
        positions = [text.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        for key in ["HOLYARRS", "JELLYFIN"]:
            self.assertIn(f"${key}_API_KEY", text)

    def test_thread_lookup_stays_in_the_gateway(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        self.assertNotRegex(text, r"\bopenclaw\s+message\b")
        tools = self.config["tools"]
        self.assertIn("message", tools.get("alsoAllow", []))
        self.assertCountEqual(tools["message"]["actions"]["allow"], ["thread-list", "read"])
        for marker in ['action: "thread-list"', "includeArchived: true", 'action: "read"']:
            self.assertIn(marker, text)

    def test_agents_md_forbids_unfiltered_library_requests(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        for endpoint in ("titles", "movie", "series", "artist"):
            with self.subTest(endpoint=endpoint):
                self.assertNotRegex(text, rf"\bGET\s+/(?:api/v[13]/)?{endpoint}\b(?![/?-])")
        with self.subTest(rule="no full library or saved responses"):
            self.assertIn(
                "Never call HolyArrs `/titles` without a filter or ID, and never save API responses to files.",
                text,
            )

    def test_agents_md_subtitle_source(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        for marker in ["GET /titles/<title_id>/subtitles", "`made`", "`site`", "the source is unknown. Do not guess.",
                       "Copy every language object unchanged", "never from an episode or Version override"]:
            self.assertIn(marker, text)

    def test_agents_md_requests_only_through_asks(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        rule = "only through `POST /asks`. Never use `POST /titles`, `POST /shows` or `POST /artists`."
        self.assertIn(rule, text)
        self.assertIsNone(re.search(r"(POST|PUT) /(titles|shows|artists)\b(?!/<title_id>/)|/(movie|series)/lookup|\badd\b[^.]*\bmovies\b", text.replace(rule, "")))

    def test_music_goes_through_holyarrs(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        heading = "### HolyArrs: find, request and delete music"
        self.assertIn(heading, text)
        section = re.split(r"\n#{2,3} ", text.split(heading, 1)[1], maxsplit=1)[0]
        for marker in [
            "GET /artists/lookup", "term=mbid:<mbid>", "ask_albums",
            '{"kind": "artist", "id": "mbid:<mbid>", "albums": ["<album mbid>"]}',
            "`\"pending\": true`", "POST /titles/<title_id>/search", '"album_id": <album id>',
            # a whole-artist ask turns albums back on that the owner switched off
            "the same call without `albums`, only when the lookup shows no `title_id`.",
            "For an artist already in the library, always send `albums`",
            "Delete with the same two steps as for movies: `POST /titles/<title_id>/delete` for the whole artist, or add `\"album_id\": <album id>` to both calls",
            "`GET /titles/<title_id>/albums` without `included`",
        ]:
            self.assertIn(marker, section)
        for kind in ["searching", "downloading", "importing", "waiting", "waiting_on_admin", "not_out", "not_kept"]:
            with self.subTest(step=kind):
                self.assertIn(f"- `{kind}`: ", text)
        for path in ["media/AGENTS.md", "media/network-policy.yaml", "media/secrets.enc.yaml"]:
            with self.subTest(path=path):
                self.assertNotIn("lidarr", (DISCORD / path).read_text().lower())

    def test_media_egress_tdarr(self):
        policy = resource("media/network-policy.yaml", "NetworkPolicy", "openclaw")
        ports = [rule[-1] for rule in peers(policy) if rule[:2] == ("servarr", (("app", "tdarr"),))]
        self.assertEqual(ports, [(("TCP", 8267),)])

    def test_agents_tdarr_section(self):
        text = (DISCORD / "media/AGENTS.md").read_text()
        heading = "### Tdarr: make a file play on the TV"
        self.assertIn(heading, text)
        section = re.split(r"\n#{2,3} ", text.split(heading, 1)[1], maxsplit=1)[0]
        for marker in [
            "http://tdarr.servarr.svc.cluster.local:8267",
            "Look up the file in HolyArrs first",
            "/titles/<title_id>/subtitles", "relative_path", "folder_path",
            "/media/movies/", "/media/tvshows/", "/media/animes/",
            "Tdarr only fixes DTS audio and Dolby Vision. Refuse any other conversion, re-encode or downscale.",
            "Report the job result", "needs review", "lastTranscodeDate", "TranscodeDecisionMaker",
        ]:
            self.assertIn(marker, section)
        self.assertNotIn(":8265", text)

    def test_no_discord_ids_in_plaintext(self):
        for path in DISCORD.rglob("*"):
            if path.is_file() and not path.name.endswith(".enc.yaml") and "__pycache__" not in path.parts:
                self.assertIsNone(re.search(r"(?<!\d)\d{17,20}(?!\d)", path.read_text()), path)


class WindmillTests(AgentChecks, unittest.TestCase):
    APP, NAMESPACE, CONTAINER, RELOAD = "windmill", "discord-windmill", "openclaw", "openclaw,github-app"
    MODEL = "cliproxy/claude-opus-5-5"
    MEMORY = ("2Gi", "4Gi")
    SAME_TOPIC = "the same Windmill script or flow"
    CONFIG_FILES = ["AGENTS.md", "gh", "gh-token.mjs", "git-credential-gh-token", "gitconfig", "openclaw.json", "scripts-path.sh"]
    EXTRA_EGRESS = set()
    STATE_COMMAND = ["install", "-d", "-m", "3775", "/state/openclaw"]

    def mounts(self, volume):
        return [(name, mount) for name, c in {**self.containers, **self.inits}.items() for mount in c.get("volumeMounts", []) if mount["name"] == volume]

    def test_containers(self):
        self.assertEqual(sorted(self.containers), ["gh-token", "openclaw"])
        self.assertEqual(sorted(self.inits), ["clone-repo", "prepare-state", "prepare-tmp", "render-config"])
        self.assertIn(self.pod.get("shareProcessNamespace"), (None, False))

    def test_gh_token_sidecar(self):
        sidecar = self.containers["gh-token"]
        self.assertEqual(sidecar["image"], self.gateway["image"])
        self.assertEqual(sidecar["command"], ["node", "/scripts/gh-token.mjs"])
        self.assertNotIn("envFrom", sidecar)
        self.assertEqual(env_value(sidecar, "GITHUB_APP_ID")["valueFrom"]["secretKeyRef"], {"name": "github-app", "key": "app-id"})
        self.assertEqual(env_value(sidecar, "GITHUB_INSTALLATION_ID")["valueFrom"]["secretKeyRef"], {"name": "github-app", "key": "installation-id"})
        self.assertEqual(env_value(sidecar, "GITHUB_APP_KEY_FILE")["value"], "/var/run/secrets/github-app/private-key.pem")
        self.assertNotIn("gh-token", [name for name, _ in self.mounts("state")])

    def test_app_key_reaches_only_the_sidecar(self):
        volumes = {volume["name"]: volume for volume in self.pod["volumes"]}
        secret_volumes = [name for name, volume in volumes.items() if "secret" in volume]
        self.assertEqual([name for name, volume in volumes.items() if "projected" in volume], [])
        self.assertEqual(secret_volumes, ["github-app"])
        self.assertEqual(volumes["github-app"]["secret"]["secretName"], "github-app")
        self.assertEqual(volumes["github-app"]["secret"]["items"], [{"key": "private-key", "path": "private-key.pem"}])
        self.assertEqual([(name, mount["mountPath"]) for name, mount in self.mounts("github-app")], [("gh-token", "/var/run/secrets/github-app")])
        for name, container in {**self.containers, **self.inits}.items():
            refs = [entry["valueFrom"]["secretKeyRef"]["name"] for entry in container.get("env", []) if "secretKeyRef" in entry.get("valueFrom", {})]
            refs += [source["secretRef"]["name"] for source in container.get("envFrom", [])]
            if name != "gh-token":
                self.assertNotIn("github-app", refs, name)

    def test_token_volume(self):
        volumes = {volume["name"]: volume for volume in self.pod["volumes"]}
        self.assertEqual(volumes["gh-token"]["emptyDir"]["medium"], "Memory")
        mounts = dict(self.mounts("gh-token"))
        self.assertEqual(sorted(mounts), ["gh-token", "openclaw"])
        self.assertEqual(len(self.mounts("gh-token")), 2)
        self.assertEqual(mounts["gh-token"]["mountPath"], "/run/gh")
        self.assertFalse(mounts["gh-token"].get("readOnly", False))
        self.assertEqual(mounts["openclaw"]["mountPath"], "/run/gh")
        self.assertIs(mounts["openclaw"]["readOnly"], True)

    def test_gh_wrapper_and_credential_helper(self):
        image_path = "/home/node/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        self.assertEqual(env_value(self.gateway, "PATH")["value"], f"/scripts:{image_path}")
        self.assertEqual(env_value(self.gateway, "GIT_CONFIG_GLOBAL")["value"], "/scripts/gitconfig")
        self.assertEqual(dict(self.mounts("scripts"))["openclaw"]["mountPath"], "/scripts")
        wrapper = (DISCORD / "windmill/gh").read_text()
        self.assertIn('GH_TOKEN="$t" exec /usr/local/bin/gh "$@"', wrapper)
        self.assertIn('t=$(cat /run/gh/token) || exit 1', wrapper)
        helper = (DISCORD / "windmill/git-credential-gh-token").read_text()
        self.assertIn("username=x-access-token", helper)
        self.assertIn("t=$(cat /run/gh/token) || exit 1", helper)
        self.assertIn('echo "password=$t"', helper)
        gitconfig = (DISCORD / "windmill/gitconfig").read_text()
        self.assertIn("helper = /scripts/git-credential-gh-token", gitconfig)
        self.assertIn("name = homelab-windmill-bot[bot]", gitconfig)

    def test_profile_volume(self):
        volumes = {volume["name"]: volume for volume in self.pod["volumes"]}
        self.assertEqual(volumes["profile"]["configMap"], {
            "name": "openclaw-config",
            "defaultMode": 0o444,
            "items": [{"key": "scripts-path.sh", "path": "scripts-path.sh"}],
        })
        self.assertEqual(self.mounts("profile"), [
            ("openclaw", {"name": "profile", "mountPath": "/etc/profile.d", "readOnly": True}),
        ])

    def test_login_shell_path(self):
        profile = DISCORD / "windmill/scripts-path.sh"
        run = subprocess.run(
            ["sh", "-c", 'PATH=/usr/local/bin:/usr/bin:/bin; . "$1"; printf %s "$PATH"', "sh", str(profile)],
            capture_output=True, text=True, check=True,
        )
        self.assertTrue(run.stdout.startswith("/scripts:"))
        self.assertIn("/usr/local/bin", run.stdout.split(":"))

    def test_clone_repo(self):
        clone = self.inits["clone-repo"]
        script = " ".join(clone["command"])
        self.assertIn("https://github.com/SpyrosPsarras/windmill-screener.git", script)
        self.assertIn("/home/node/work/windmill-screener", script)
        self.assertNotIn("epaflix", script)
        self.assertIn("users.noreply.github.com", script)
        self.assertNotIn("envFrom", clone)
        self.assertEqual([entry for entry in clone.get("env", []) if "valueFrom" in entry], [])
        work = [(name, mount["mountPath"]) for name, mount in self.mounts("state") if mount.get("subPath") == "work"]
        self.assertEqual(sorted(work), [("clone-repo", "/home/node/work"), ("openclaw", "/home/node/work")])

    def test_agents_md(self):
        text = (DISCORD / "windmill/AGENTS.md").read_text()
        for marker in [
            "#windmill",
            'openclaw message thread list --channel discord --guild-id "$DISCORD_GUILD_ID" --channel-id "$DISCORD_CHANNEL_ID" --json',
            'openclaw message thread list --channel discord --guild-id "$DISCORD_GUILD_ID" --channel-id "$DISCORD_CHANNEL_ID" --include-archived --json',
            "--before <nextBefore>",
            "openclaw message read --channel discord --target channel:<thread id> --limit 20 --json",
            "/home/node/work/windmill-screener",
            "`windmill-screener`",
            "`f/`, `tests/`, `requirements-test.txt` and `wmill-lock.yaml`",
            "## The move from epaflix",
            "/home/node/work/windmill-screener/f/screener",
            "Never commit, push or open a pull request there",
            "bots/windmill/<short-name>",
            "-m pytest -q tests",
            "gh pr create",
            "gh pr merge --auto --merge",
            "gh pr checks",
            "--watch",
            "mergedAt",
            "1-2 hours",
            "15 minutes",
            "git fetch && git rebase origin/main && git push --force-with-lease",
            "Never merge `main`",
            "gh pr merge --disable-auto",
            "Never put anyone's name",
            "Never print, echo",
            "/run/gh/token",
            "Never edit `.github/`",
            "## Replies",
            "`O1`",
            "## Doing what was asked",
            "A change they want to check before it merges",
            "## Long jobs and memory",
            "/sys/fs/cgroup/memory.current",
            "ulimit -v 1500000",
            "one long job at a time",
        ]:
            self.assertIn(marker, text)

    def test_can_rename_only_threads(self):
        tools = self.config["tools"]
        self.assertIn("message", tools.get("alsoAllow", []))
        self.assertCountEqual(tools["message"]["actions"]["allow"], ["thread-list", "read", "channel-edit"])
        text = (DISCORD / "windmill/AGENTS.md").read_text()
        for marker in ['action: "channel-edit"', "only of the current thread"]:
            self.assertIn(marker, text)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RenderTests(unittest.TestCase):
    env = {"DISCORD_GUILD_ID": GUILD_ID, "DISCORD_CHANNEL_ID": CHANNEL_ID, "DISCORD_BOT_TOKEN": "t", "DISCORD_ROLE_ID": "r", "CLIPROXY_API_KEY": "k"}

    def test_renders_ids_and_copies_agents(self):
        run, rendered, agents = render((DISCORD / "media/openclaw.json").read_text(), self.env)
        self.assertEqual(run.returncode, 0, run.stderr)
        guild = json.loads(rendered)["channels"]["discord"]["guilds"][GUILD_ID]
        self.assertEqual(list(guild["channels"]), [CHANNEL_ID])
        self.assertIn("${DISCORD_BOT_TOKEN}", rendered)
        self.assertEqual(agents, "agent rules")

    def test_fails_on_empty_variable(self):
        for name in ["DISCORD_CHANNEL_ID", "DISCORD_ROLE_ID"]:
            run, rendered, _ = render((DISCORD / "media/openclaw.json").read_text(), {**self.env, name: ""})
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(name, run.stderr)
            self.assertIsNone(rendered)

    def test_fails_on_non_numeric_id(self):
        run, rendered, _ = render((DISCORD / "media/openclaw.json").read_text(), {**self.env, "DISCORD_GUILD_ID": '1", "x": "'})
        self.assertNotEqual(run.returncode, 0)
        self.assertIsNone(rendered)

    def test_fails_on_leftover_placeholder(self):
        run, rendered, _ = render('{"a": "__DISCORD_GUILD_ID__", "b": "__OTHER__"}', self.env)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("__OTHER__", run.stderr)
        self.assertIsNone(rendered)


if __name__ == "__main__":
    unittest.main()
