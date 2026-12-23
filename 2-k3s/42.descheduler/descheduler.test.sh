#!/usr/bin/env bash
# Renders the descheduler and checks the dry-run policy from docs/superpowers/specs/2026-12-12-compute-layout-design.md.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$dir/../.." && pwd)
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT

for attempt in 1 2 3; do kustomize build --enable-helm "$dir" >"$out/rendered.yaml" && break; [[ $attempt == 3 ]] && exit 1; sleep $((attempt * 10)); done

python3 - "$out/rendered.yaml" "$root" <<'PY'
import sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
root = sys.argv[2]
fail = []

deployments = [d for d in docs if d["kind"] == "Deployment"]
if len(deployments) != 1 or any(d["kind"] == "CronJob" for d in docs):
    sys.exit("FAIL: expected exactly one descheduler Deployment and no CronJob")
args = deployments[0]["spec"]["template"]["spec"]["containers"][0]["args"]
if "--dry-run=true" not in args:
    fail.append("the descheduler must stay in dry run until Spyros approves real evictions")
if "--descheduling-interval=1h" not in args:
    fail.append("the dry run must cycle hourly, because its first cycle after a pod start sees only part of the pods")

policy = yaml.safe_load([d for d in docs if d["kind"] == "ConfigMap"][0]["data"]["policy.yaml"])
workers = "kubernetes.io/hostname in (k3s-worker-61,k3s-worker-62,k3s-worker-63)"
if policy.get("nodeSelector") != workers:
    fail.append("the policy must select only workers 61 to 63")
[profile] = policy["profiles"]
if profile["plugins"] != {"balance": {"enabled": ["LowNodeUtilization"]}}:
    fail.append("LowNodeUtilization must be the only enabled plugin")
config = {p["name"]: p.get("args", {}) for p in profile["pluginConfig"]}

evictor = config["DefaultEvictor"]
if evictor.get("nodeSelector") != workers or evictor.get("nodeFit") is not True:
    fail.append("nodeFit must check only workers 61 to 63")
selector = evictor.get("labelSelector", {}).get("matchExpressions", [])
if {"key": "app.kubernetes.io/component", "operator": "NotIn", "values": ["volume-backup"]} not in selector:
    fail.append("volume-backup Job pods must not be evictable")
if {"key": "rebalance.epaflix.com/movable", "operator": "In", "values": ["true"]} not in selector or evictor.get("labelSelector", {}).get("matchLabels"):
    fail.append("only pods labeled rebalance.epaflix.com/movable=true may be evictable")
for key, value, app in (("app.kubernetes.io/name", "mend-renovate-ce", "renovate"), ("app", "holyarrs", "HolyArrs")):
    if {"key": key, "operator": "NotIn", "values": [value]} not in selector:
        fail.append(f"{app} must not be evictable, because an eviction would cut off its work")
if evictor.get("minPodAge") != "1h":
    fail.append("minPodAge must be 1h, so a pod that just moved is not moved again")
protections = evictor.get("podProtections", {})
classes = {c["name"] for c in protections.get("config", {}).get("PodsWithPVC", {}).get("protectedStorageClasses", [])}
if "PodsWithPVC" not in protections.get("extraEnabled", []) or not {"local-path", "gpu-local"} <= classes:
    fail.append("pods on local-path and gpu-local volumes must be protected")

lnu = config["LowNodeUtilization"]
if lnu.get("useDeviationThresholds") is not True or lnu.get("thresholds") != {"cpu": 3, "memory": 3} or lnu.get("targetThresholds") != {"cpu": 7, "memory": 7}:
    fail.append("LowNodeUtilization must use deviation thresholds of 3 points below and 7 above the average on cpu and memory")
if lnu.get("evictionLimits") != {"node": 12}:
    fail.append("evictionLimits must cap evictions at 12 per node per run")
excluded = set(lnu.get("evictableNamespaces", {}).get("exclude", []))
for ns in ("kube-system", "postgres-system", "t3code-homelab", "t3code-work", "t3-build-homelab", "mcp-hub-homelab", "mcp-hub-work"):
    if ns not in excluded:
        fail.append(f"namespace {ns} must be excluded from eviction")

app = yaml.safe_load(open(f"{root}/2-k3s/11.argocd/apps/app-descheduler.yaml"))
if app["spec"]["source"]["path"] != "2-k3s/42.descheduler":
    fail.append("app-descheduler.yaml must point at 2-k3s/42.descheduler")
if "app-descheduler.yaml" not in yaml.safe_load(open(f"{root}/2-k3s/11.argocd/apps/kustomization.yaml"))["resources"]:
    fail.append("app-descheduler.yaml is not listed in the apps kustomization")

if fail:
    print("\n".join("FAIL: " + f for f in fail), file=sys.stderr)
    sys.exit(1)
print("descheduler tests OK")
PY
