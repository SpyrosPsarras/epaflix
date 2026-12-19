"""Guards for the descheduler opt-in label rebalance.epaflix.com/movable.

Only the workloads in MOVABLE may carry the label, none of them in an infra, database, agent or work namespace,
and none with a host-spread rule or a local-path/gpu-local volume (those pods only run on one node).
Run: python3 2-k3s/42.descheduler/movable.test.py
"""
import pathlib, sys, yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
KEY = "rebalance.epaflix.com/movable"
NODE_BOUND = {"local-path", "gpu-local", None}  # no storageClassName means the k3s default, local-path
FORBIDDEN_NS = {
    "kube-system", "postgres-system", "cnpg-system", "argocd", "cert-manager", "arc-systems", "observability",
    "traefik-system", "democratic-csi", "tailscale", "t3code-homelab", "t3code-work", "t3-build-homelab",
    "mcp-hub-homelab", "mcp-hub-work",
}
# Plain manifests: file -> (namespace, Deployment name)
RAW = {
    "2-k3s/35.discord/windmill/deployment.yaml": ("discord-windmill", "openclaw"),
    "2-k3s/35.discord/media/deployment.yaml": ("discord-media", "openclaw"),
    "2-k3s/33.paperless/paperless.yaml": ("paperless", "paperless"),
    "2-k3s/33.paperless/embed.yaml": ("paperless", "paperless-embed"),
    "2-k3s/33.paperless/converters.yaml": ("paperless", "paperless-converters"),
    "2-k3s/08.servarr/slskd/slskd.yaml": ("servarr", "slskd"),
    "2-k3s/08.servarr/qbittorrent/qbittorrent.yaml": ("servarr", "qbittorrent"),
    "2-k3s/08.servarr/tdarr/tdarr.yaml": ("servarr", "tdarr"),
    "2-k3s/08.servarr/holyarrs/holyarrs.yaml": ("servarr", "holyarrs"),
    "2-k3s/14.searxng/deployment.yaml": ("searxng", "searxng"),
    "2-k3s/36.home-assistant/esphome.yaml": ("home-assistant", "esphome"),
    "2-k3s/32.ai/open-webui.yaml": ("ai", "open-webui"),
}
# Helm values: file -> (namespace, path to the workload's section, path of the pod labels inside it)
HELM = {
    "2-k3s/07.authentik-deployment/helm-values.yaml": ("app-authentik", ["worker"], ["podLabels"]),
    "2-k3s/12.renovate/values.yaml": ("renovate", [], ["labels", "pods"]),
    "2-k3s/34.windmill/values.yaml": ("windmill", ["windmill", "workerGroups", "default"], ["labels"]),
    "2-k3s/39.immich/values.yaml": ("immich", ["server", "controllers", "main"], ["pod", "labels"]),
}
ALLOWED_FILES = set(RAW) | set(HELM) | {"2-k3s/42.descheduler/values.yaml"}
fail = []


def dig(node, path):
    for p in path:
        node = (node or {}).get(p)
    return node


def has_spread(spec):
    aff = (spec or {}).get("affinity") or {}
    return bool((spec or {}).get("topologySpreadConstraints") or aff.get("podAntiAffinity"))


def claim_storage(app_dir):
    """claim name -> storage class; a claim with storageClassName "" binds a static PV, reported as "static:<pin>"."""
    pvcs, pvs = {}, {}
    for f in app_dir.rglob("*.yaml"):
        if f.name.endswith(".enc.yaml"):
            continue
        for d in yaml.safe_load_all(f.read_text()):
            if isinstance(d, dict) and d.get("kind") == "PersistentVolumeClaim":
                pvcs.setdefault(d["metadata"]["name"], d["spec"])
            elif isinstance(d, dict) and d.get("kind") == "PersistentVolume":
                pvs[d["metadata"]["name"]] = d["spec"]
    out = {}
    for name, spec in pvcs.items():
        cls = spec.get("storageClassName")
        if cls == "":
            pv = pvs.get(spec.get("volumeName"), {})
            pinned = bool(pv.get("local") or pv.get("hostPath") or pv.get("nodeAffinity")) or not pv
            cls = "local-path" if pinned else "static"
        out[name] = cls
    return out


files_with_key = sorted(
    str(f.relative_to(ROOT)) for f in (ROOT / "2-k3s").rglob("*.yaml")
    if not f.name.endswith(".enc.yaml") and KEY in f.read_text()
)
for f in files_with_key:
    if f not in ALLOWED_FILES:
        fail.append(f"{f} carries {KEY} but is not in the opt-in allowlist of movable.test.py")
for f in sorted(ALLOWED_FILES - set(files_with_key)):
    fail.append(f"{f} is in the allowlist but no longer carries {KEY}")

for rel, (ns, name) in RAW.items():
    if ns in FORBIDDEN_NS:
        fail.append(f"{rel}: namespace {ns} must never be movable")
    docs = [d for d in yaml.safe_load_all((ROOT / rel).read_text()) if isinstance(d, dict)]
    for d in docs:
        labels = dig(d, ["spec", "template", "metadata", "labels"]) or {}
        if KEY in labels and not (d.get("kind") == "Deployment" and d["metadata"]["name"] == name):
            fail.append(f"{rel}: only Deployment {name} may carry {KEY}, not {d.get('kind')} {d['metadata']['name']}")
    deps = [d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"] == name]
    if len(deps) != 1:
        fail.append(f"{rel}: expected one Deployment {name}")
        continue
    dep = deps[0]
    spec = dep["spec"]["template"]["spec"]
    if (dep["spec"]["template"]["metadata"].get("labels") or {}).get(KEY) != "true":
        fail.append(f"{rel}: Deployment {name} must carry {KEY}: \"true\" on its pod template")
    if KEY in (dep["spec"].get("selector", {}).get("matchLabels") or {}):
        fail.append(f"{rel}: {KEY} must not be in the selector (selectors are immutable)")
    if has_spread(spec):
        fail.append(f"{rel}: {name} has a host-spread rule, so an eviction would put it back on the same node")
    classes = claim_storage(ROOT / "/".join(rel.split("/")[:2]))  # the app's top folder, e.g. 2-k3s/08.servarr
    for v in spec.get("volumes", []):
        claim = (v.get("persistentVolumeClaim") or {}).get("claimName")
        if claim and claim not in classes:
            fail.append(f"{rel}: {name} mounts {claim}, but no manifest defines that claim, so its node binding is unknown")
        elif claim and classes[claim] in NODE_BOUND:
            fail.append(f"{rel}: {name} mounts {claim} ({classes[claim]!r}), which pins it to one node")

for rel, (ns, section, label_path) in HELM.items():
    if ns in FORBIDDEN_NS:
        fail.append(f"{rel}: namespace {ns} must never be movable")
    values = yaml.safe_load((ROOT / rel).read_text())
    part = dig(values, section) if section else values
    if (dig(part, label_path) or {}).get(KEY) != "true":
        fail.append(f"{rel}: {'.'.join(section + label_path)} must carry {KEY}: \"true\"")
    text = yaml.safe_dump(part)
    if "topologySpreadConstraints" in text or "podAntiAffinity" in text:
        fail.append(f"{rel}: the movable workload in {'.'.join(section) or 'values'} has a host-spread rule")
    if KEY in yaml.safe_dump({k: v for k, v in (values or {}).items() if not section or k != section[0]}) and section:
        fail.append(f"{rel}: {KEY} appears outside {'.'.join(section)}")

if fail:
    print("\n".join("FAIL: " + f for f in fail), file=sys.stderr)
    sys.exit(1)
print(f"movable tests OK: {len(RAW) + len(HELM)} opt-in workloads")
