#!/usr/bin/env bash
# move-local-pv.sh - move every local-path claim of one workload to another node.
#
# Runs steps 2-5 of "Method: move a local-path volume" in
# docs/superpowers/specs/2026-12-07-one-worker-per-host-design.md. Steps 1 (pause Argo
# and rollouts), 6 (pin, restart, restore) and 7 (delete the old PV) stay with the
# operator. Owner-run: it reads and copies the volume directories on the nodes.
#
#   move-local-pv.sh --ns <ns> --kind <deployment|statefulset> --name <workload> \
#       --target-node <node> --claims <c1,c2,...>
#
# Each claim must be Bound to a PV whose claimRef points back at it. The replacement
# claim is the live claim without its binding fields, plus spec.volumeName; all of them
# are built before anything is deleted. Then, per claim: source PV to Retain (read back)
# before anything stops; the writer is scaled to 0 once; the directory is copied host to
# host into the empty /var/lib/rancher/k3s/moved/<ns>_<claim>; type/mode/owner/link and
# content manifests must match; a static PV moved-<ns>-<claim> with claimRef is created;
# the old claim is deleted and the replacement created (kubectl create, not apply); it
# must be Bound to the new PV. Any failure stops with the writer at 0 and the source PV
# on Retain with its data untouched. On success it prints replicas=<n>, the count to
# restore in step 6.
set -euo pipefail

MOVED_ROOT="${MOVE_LOCAL_PV_ROOT:-/var/lib/rancher/k3s/moved}"
die() { echo "move-local-pv: $*" >&2; exit 1; }
ns="" kind="" name="" target="" claims_csv=""
while [ $# -gt 0 ]; do
    case "$1" in
    --ns) ns=$2 ;; --kind) kind=$2 ;; --name) name=$2 ;; --target-node) target=$2 ;; --claims) claims_csv=$2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
    esac
    shift 2
done
case "$ns" in
t3code-work | mcp-hub-work) echo "move-local-pv: refusing namespace $ns" >&2; exit 2 ;;
"") echo "move-local-pv: --ns is required" >&2; exit 2 ;;
esac
case "$kind" in deployment | statefulset) ;; *) echo "move-local-pv: --kind must be deployment or statefulset" >&2; exit 2 ;; esac
[ -n "$name" ] && [ -n "$target" ] && [ -n "$claims_csv" ] || { echo "move-local-pv: missing argument" >&2; exit 2; }
IFS=, read -ra claims <<<"$claims_csv"

# Reads a claim and its PV as JSON on stdin (one object each), checks they belong
# together and prints: pv node path size mode, then the replacement claim on line 2.
inspect=$(cat <<'PY'
import json, sys
dec, text, objs, i = json.JSONDecoder(), sys.stdin.read(), [], 0
while i < len(text):
    if text[i].isspace(): i += 1; continue
    o, i = dec.raw_decode(text, i); objs.append(o)
pvc, pv, ns, claim, newpv = objs[0], objs[1], sys.argv[1], sys.argv[2], sys.argv[3]
def die(m): sys.exit(f"{claim}: {m}")
if pvc["status"].get("phase") != "Bound": die("claim is not Bound")
if pvc["spec"].get("storageClassName") != "local-path": die("claim is not local-path")
ref = pv["spec"].get("claimRef") or {}
if (ref.get("namespace"), ref.get("name"), ref.get("uid")) != (ns, claim, pvc["metadata"]["uid"]):
    die(f"PV {pv['metadata']['name']} is not bound to this claim")
spec = pv["spec"]
path = (spec.get("local") or spec.get("hostPath") or {}).get("path")
terms = spec["nodeAffinity"]["required"]["nodeSelectorTerms"]
node = terms[0]["matchExpressions"][0]["values"][0]
modes = pvc["spec"]["accessModes"]
if not path or len(modes) != 1: die("unexpected PV path or access modes")
drop = {"pv.kubernetes.io/bind-completed", "pv.kubernetes.io/bound-by-controller",
        "volume.kubernetes.io/selected-node", "volume.beta.kubernetes.io/storage-provisioner",
        "volume.kubernetes.io/storage-provisioner"}
meta = {k: v for k, v in pvc["metadata"].items() if k in ("name", "namespace", "labels", "annotations")}
meta["annotations"] = {k: v for k, v in (meta.get("annotations") or {}).items() if k not in drop}
new = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": meta,
       "spec": {"accessModes": modes, "resources": pvc["spec"]["resources"], "storageClassName": "local-path",
                "volumeMode": pvc["spec"].get("volumeMode", "Filesystem"), "volumeName": newpv}}
print(pv["metadata"]["name"], node, path, pvc["spec"]["resources"]["requests"]["storage"], modes[0], pvc["metadata"]["uid"])
print(json.dumps(new))
PY
)

declare -A pv src path size mode uid dst newclaim
for c in "${claims[@]}"; do
    pvc_json=$(kubectl -n "$ns" get pvc "$c" -o json) || die "cannot read claim $c"
    vol=$(kubectl -n "$ns" get pvc "$c" -o jsonpath='{.spec.volumeName}') || die "cannot read claim $c"
    [ -n "$vol" ] || die "claim $c has no volume"
    pv_json=$(kubectl get pv "$vol" -o json) || die "cannot read PV $vol"
    out=$(printf '%s\n%s\n' "$pvc_json" "$pv_json" | python3 -c "$inspect" "$ns" "$c" "moved-$ns-$c") || die "claim $c failed its checks"
    read -r pv[$c] src[$c] path[$c] size[$c] mode[$c] uid[$c] <<<"${out%%$'\n'*}"
    newclaim[$c]=${out#*$'\n'}
    [ "${src[$c]}" != "$target" ] || die "$c is already on $target"
    dst[$c]=$MOVED_ROOT/${ns}_$c
done

# Step 2: Retain before any scale-down.
for c in "${claims[@]}"; do
    kubectl patch pv "${pv[$c]}" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}' >/dev/null
    policy=$(kubectl get pv "${pv[$c]}" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}') || die "cannot read ${pv[$c]}"
    [ "$policy" = Retain ] || die "${pv[$c]} is not Retain"
done

# Step 3: stop the writer once.
replicas=$(kubectl -n "$ns" get "$kind" "$name" -o jsonpath='{.spec.replicas}') || die "cannot read $kind/$name"
selector=$(kubectl -n "$ns" get "$kind" "$name" -o go-template='{{range $k, $v := .spec.selector.matchLabels}}{{$k}}={{$v}},{{end}}') || die "cannot read $kind/$name"
selector=${selector%,}
[ -n "$selector" ] || die "$kind/$name has no selector"
kubectl -n "$ns" scale "$kind" "$name" --replicas=0 >/dev/null
stopped=""
for _ in $(seq 120); do
    if pods=$(kubectl -n "$ns" get pods -l "$selector" -o name) && [ -z "$pods" ]; then stopped=1; break; fi
    sleep 5
done
[ -n "$stopped" ] || die "pods of $kind/$name not confirmed gone after 10 minutes"

# Step 4: copy and compare.
manifest_cmd='set -euo pipefail; cd "$1"; find . ! -type s -printf "%y %m %U:%G %l %p\n" | LC_ALL=C sort | sha256sum; find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum'
# Exit 0 only when the target is absent or an empty real directory; then it exists.
prepare_cmd='set -euo pipefail; d=$1; if [ -e "$d" ] || [ -L "$d" ]; then [ -d "$d" ] && [ ! -L "$d" ] || exit 3; n=$(find "$d" -mindepth 1 -maxdepth 1 -printf x -quit); [ -z "$n" ] || exit 4; fi; mkdir -p "$d"'
remote() { local host=$1 cmd=$2; shift 2; ssh "$host" "sudo bash -c $(printf %q "$cmd") _ $(printf '%q ' "$@")"; }
for c in "${claims[@]}"; do
    remote "$target" "$prepare_cmd" "${dst[$c]}" || die "${dst[$c]} on $target is not an empty directory"
    ssh "${src[$c]}" "sudo tar -C $(printf %q "${path[$c]}") --sparse --numeric-owner --xattrs --xattrs-include='*' --acls -cf - ." |
        ssh "$target" "sudo tar -C $(printf %q "${dst[$c]}") --numeric-owner --xattrs --xattrs-include='*' --acls -xpf -" ||
        die "copy of $c failed"
    from=$(remote "${src[$c]}" "$manifest_cmd" "${path[$c]}") || die "manifest of $c on ${src[$c]} failed"
    to=$(remote "$target" "$manifest_cmd" "${dst[$c]}") || die "manifest of $c on $target failed"
    [ "$from" = "$to" ] || die "copy of $c does not match its source"
    echo "copied $c: ${src[$c]}:${path[$c]} -> $target:${dst[$c]}" >&2
done

# Step 5: bind each claim to a static PV on the target. Replacements are saved first, so
# a failure after a delete always leaves the file to resume with.
state=$(mktemp -d "${TMPDIR:-/tmp}/move-local-pv.XXXXXX")
echo "replacement claims are saved in $state" >&2
for c in "${claims[@]}"; do
    new=moved-$ns-$c
    kubectl create -f - >/dev/null <<EOF || die "cannot create PV $new; claim $c is untouched"
{"apiVersion": "v1", "kind": "PersistentVolume",
 "metadata": {"name": "$new"},
 "spec": {"capacity": {"storage": "${size[$c]}"}, "accessModes": ["${mode[$c]}"],
  "persistentVolumeReclaimPolicy": "Retain", "storageClassName": "local-path",
  "local": {"path": "${dst[$c]}"},
  "claimRef": {"namespace": "$ns", "name": "$c"},
  "nodeAffinity": {"required": {"nodeSelectorTerms": [{"matchExpressions": [
   {"key": "kubernetes.io/hostname", "operator": "In", "values": ["$target"]}]}]}}}}
EOF
    saved=$state/$c.json
    resume="kubectl create -f $(printf %q "$saved")"
    printf '%s\n' "${newclaim[$c]}" >"$saved"
    printf '{"kind":"DeleteOptions","apiVersion":"v1","preconditions":{"uid":"%s"}}' "${uid[$c]}" >"$state/$c.delete.json"
    kubectl delete --raw "/api/v1/namespaces/$ns/persistentvolumeclaims/$c" -f "$state/$c.delete.json" >/dev/null ||
        die "cannot delete claim $c (uid ${uid[$c]}); if it is gone, create the replacement with: $resume"
    gone=""
    for _ in $(seq 24); do
        if left=$(kubectl -n "$ns" get pvc "$c" --ignore-not-found --request-timeout=10s -o name) && [ -z "$left" ]; then gone=1; break; fi
        sleep 5
    done
    [ -n "$gone" ] || die "claim $c is not gone after 2 minutes; once it is, create the replacement with: $resume"
    kubectl create -f "$saved" >/dev/null ||
        die "claim $c is deleted but its replacement was not created; create it with: $resume"
    kubectl -n "$ns" wait --for=jsonpath='{.status.phase}'=Bound "pvc/$c" --timeout=120s >/dev/null || die "claim $c did not bind"
    bound=$(kubectl -n "$ns" get pvc "$c" -o jsonpath='{.spec.volumeName}') || die "cannot read claim $c"
    [ "$bound" = "$new" ] || die "$c is bound to '$bound', not $new"
    echo "bound $c -> $new" >&2
done

echo "replicas=$replicas"
