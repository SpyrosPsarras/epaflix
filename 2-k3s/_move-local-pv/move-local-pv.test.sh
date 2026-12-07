#!/usr/bin/env bash
# Checks move-local-pv.sh with stubbed kubectl, ssh and sleep. No cluster or node is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

cat >"$work/manifest.yaml" <<'EOF'
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: home}
spec: {accessModes: [ReadWriteOnce], storageClassName: local-path, resources: {requests: {storage: 40Gi}}}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: vault}
spec: {accessModes: [ReadWriteOnce], storageClassName: local-path, resources: {requests: {storage: 1Gi}}}
EOF

mkdir "$work/bin"
cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "kubectl $*" >>"$WORK/calls"
args="$*"
case "$args" in
"create --dry-run=client -o json -f "*)
    python3 -c 'import json,sys,yaml' 2>/dev/null && exec python3 -c 'import json,sys,yaml; print(json.dumps({"kind":"List","items":list(yaml.safe_load_all(open(sys.argv[1])))}))' "${@: -1}"
    printf '{"kind":"List","items":[{"kind":"PersistentVolumeClaim","metadata":{"name":"home"},"spec":{}},{"kind":"PersistentVolumeClaim","metadata":{"name":"vault"},"spec":{}}]}' ;;
"create -f -")
    body=$(cat); n=$(ls "$WORK"/created-* 2>/dev/null | wc -l); echo "$body" >"$WORK/created-$n.json"
    claim=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["metadata"]["name"] if d["kind"]=="PersistentVolumeClaim" else "")' "$body")
    if [ -n "$claim" ]; then touch "$WORK/bound-$claim"; fi ;;
*"get pvc "*"{.spec.volumeName} {.spec.resources"*)
    c=$(sed 's/.*get pvc \([^ ]*\).*/\1/' <<<"$args"); echo "pv-$c 40Gi ReadWriteOnce" ;;
*"get pvc "*"{.spec.volumeName}")
    c=$(sed 's/.*get pvc \([^ ]*\).*/\1/' <<<"$args"); [ -e "$WORK/bound-$c" ] && echo "moved-apps-$c" || echo "pv-$c" ;;
"get pv "*"nodeSelectorTerms"*)
    pv=$(awk '{print $3}' <<<"$args"); echo "k3s-worker-65 /var/lib/rancher/k3s/storage/${pv}_apps" ;;
"patch pv "*) touch "$WORK/retain-$(awk '{print $3}' <<<"$args")" ;;
"get pv "*"persistentVolumeReclaimPolicy"*)
    [ -e "$WORK/retain-$(awk '{print $3}' <<<"$args")" ] && echo Retain || echo Delete ;;
*"-o jsonpath={.spec.replicas}") echo 1 ;;
*"-o go-template="*) echo "app=web," ;;
*" scale "*) touch "$WORK/scaled" ;;
*"get pods -l app=web -o name") [ -e "$WORK/scaled" ] || echo pod/web-0 ;;
*) : ;;
esac
STUB
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
host=$1; shift
echo "ssh $host $*" >>"$WORK/calls"
case "$*" in
*"ls -A"*) [ "${NONEMPTY:-}" = 1 ] && exit 1; exit 0 ;;
*"-cf -"*) echo TARDATA ;;
*"-xpf -"*) cat >/dev/null ;;
*sha256sum*) if [ "${MISMATCH:-}" = 1 ] && [ "$host" = k3s-worker-63 ]; then echo different; else echo same; fi ;;
esac
STUB
printf '#!/usr/bin/env bash\n:\n' >"$work/bin/sleep"
chmod +x "$work/bin/"*

run() {
    : >"$work/calls"; rm -f "$work"/created-* "$work"/bound-* "$work"/retain-* "$work/scaled"
    rc=0
    env WORK="$work" PATH="$work/bin:$PATH" "$@" bash "$dir/move-local-pv.sh" --ns "${NS:-apps}" --kind statefulset --name web \
        --target-node k3s-worker-63 --claims home,vault --manifest "$work/manifest.yaml" >"$work/out" 2>"$work/err" || rc=$?
}
line() { grep -n -- "$1" "$work/calls" | head -1 | cut -d: -f1; }

for bad in t3code-work mcp-hub-work; do
    NS=$bad run
    [ "$rc" = 2 ] && [ ! -s "$work/calls" ] || fail "refuses_work_namespaces: $bad rc=$rc"
done

run
[ "$rc" = 0 ] || { tail -15 "$work/err"; fail "happy path failed: rc=$rc"; }
grep -qx 'replicas=1' "$work/out" || fail "must print replicas=1"
[ "$(line 'patch pv pv-home')" -lt "$(line ' scale ')" ] && [ "$(line 'patch pv pv-vault')" -lt "$(line ' scale ')" ] \
    || fail "retain_before_scale: both PVs must be Retain before the scale-down"
[ "$(grep -c ' scale ' "$work/calls")" = 1 ] || fail "the writer must be scaled once"
! grep -q 'kubectl apply' "$work/calls" || fail "binds_with_create_not_apply: kubectl apply used"
python3 - "$work" <<'EOF' || fail "binds_with_create_not_apply: wrong PV or claim"
import glob, json, sys
docs = [json.load(open(f)) for f in sorted(glob.glob(sys.argv[1] + "/created-*.json"))]
pvs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "PersistentVolume"}
pvcs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "PersistentVolumeClaim"}
for c in ("home", "vault"):
    pv = pvs[f"moved-apps-{c}"]["spec"]
    assert pv["claimRef"] == {"namespace": "apps", "name": c}, pv
    assert pv["storageClassName"] == "local-path" and pv["persistentVolumeReclaimPolicy"] == "Retain", pv
    assert pv["local"]["path"] == f"/var/lib/rancher/k3s/moved/apps_{c}", pv
    assert pv["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] == ["k3s-worker-63"], pv
    assert pvcs[c]["spec"]["volumeName"] == f"moved-apps-{c}", pvcs[c]
    assert pvcs[c]["metadata"]["namespace"] == "apps", pvcs[c]
EOF
grep -q "wait --for=jsonpath={.status.phase}=Bound pvc/home" "$work/calls" || fail "must wait for Bound"
grep -- '-cf -' "$work/calls" | grep -q -- '--sparse' || fail "sparse_and_locale: source tar needs --sparse"
[ "$(grep 'sha256sum' "$work/calls" | grep -o 'LC_ALL=C' | wc -l)" = 8 ] || fail "sparse_and_locale: both manifests need LC_ALL=C sort on both nodes"
[ "$(grep 'sha256sum' "$work/calls" | grep -c 'pipefail')" = 4 ] || fail "sparse_and_locale: remote manifests need pipefail"

run NONEMPTY=1
[ "$rc" = 1 ] && ! grep -q -- '-cf -' "$work/calls" || fail "nonempty_target_aborts_before_copy: rc=$rc"

run MISMATCH=1
[ "$rc" = 1 ] || fail "mismatch_leaves_source_alone: rc=$rc"
! grep -qE 'delete pvc|create -f -|--replicas=1' "$work/calls" || fail "mismatch_leaves_source_alone: claims or replicas touched"
grep -q 'patch pv pv-home' "$work/calls" || fail "mismatch_leaves_source_alone: the source must already be Retain"

echo "ok: move-local-pv refuses work namespaces, retains before scaling, stops on mismatch or a used target, binds with create"
