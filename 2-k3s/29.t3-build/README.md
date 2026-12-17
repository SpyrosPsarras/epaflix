# t3-build

The homelab T3 pod has no Docker and no route to the owner's desktops. This
namespace lets it build images and run one-shot containers anyway. Owner
decision of 2026-10-23, options A and D. The work pod has no access since
2026-11-17: it is denied the epaflix cluster.

## What is here

`base/` holds the builder namespace; the `homelab/` overlay names it
`t3-build-homelab`. It contains:

- Pod Security `baseline` (enforce, warn and audit), so no privileged,
  hostPath or host-network pods. Kaniko needs none of these.
- ServiceAccount `builder` bound to Role `builder`. It allows only what the
  helpers' kubectl calls need: pods (create, get, list, watch, delete),
  pods/log (get), pods/attach (create), configmaps (create, get, delete),
  secrets (create, delete) and jobs (create, get, delete). It grants nothing
  anywhere else. `tools/rbac.test.py` pins
  the matrix.
- NetworkPolicies `default-deny` and `public-egress`. Pods get DNS and public
  IPv4 only. The LAN and cluster ranges are closed with the same except list as
  `13.t3code-work/network-policy.yaml`. A registry on the LAN is unreachable.
- ResourceQuota `builder` (10 pods, 4 CPU, 8 GiB, 40 GiB ephemeral storage)
  and LimitRange `builder`. A pod that sets no resources gets 1 CPU and 1 GiB.
  A kaniko build takes 2 CPU and 4 GiB, so each pod runs two builds at once.
- ConfigMap `kaniko-job`, a Job template (`base/files/kaniko-job.yaml`), not a
  live Job. The kaniko image is pinned by digest. Renovate's kubernetes
  manager watches the file. The upstream kaniko repository was archived in
  2025 and v1.24.0 is its last release.

Argo CD Application `t3-build` syncs this directory with pruning.

## Private image handoff

`private-build` shares only the namespace security settings, limits and network policies with the original builder. It cannot reach the private registry. `private-build-control/operator` can read the named template and Job, create Jobs and context Secrets, get and list Pods and forward Pod ports in `private-build` only. Keep unrelated Pods out of that namespace. The existing builder gets no new rights.

The suspended `image-build` CronJob supplies a typed template to Kubernetes admission. Do not unsuspend it. Admission checks Jobs and immutable input Secrets only in `private-build`, using the namespace name rather than labels supplied by the caller. One fixed Job and input name serialize builds. An administrator sends build requests as the operator through Kubernetes impersonation, so no operator token is issued. Before a build, and after any change to the policies, verify both policies and bindings match Git and run these server dry runs as an administrator. The operator cannot inspect admission policy or read Secrets:

```sh
python3 2-k3s/29.t3-build/tools/check-admission.py
```

Only reviewed Dockerfiles and source belong here. Public egress still permits uploads. No publishing credential belongs in either namespace. A launcher must verify policy and template revisions, refuse existing inputs and set the Job as owner of its new `image-context` Secret. The Job TTL is five minutes. Verify cleanup before reusing the names.

Kaniko writes an OCI layout without pushing. After Kaniko exits, a capability-free init step runs as the file owner to make its mode-0600 layers readable on the disposable volume. The non-root exporter mounts that volume read-only, verifies the manifest, config and layers, then serves one archive on Pod loopback port 8080. The transfer has 120 seconds, including connection setup. A client must use a loopback-only port forward, read the eight-byte big-endian length and that many tar bytes, and acknowledge receipt with ASCII `1`. Treat the archive as untrusted. Validate paths, file types, sizes and hashes before use. The payload limit is 512 MiB plus tar framing. No publisher or upload runs here.

## Release runner

`release-runner` holds one Forgejo Actions runner that releases a private image after a push to the `main` branch of `vpn-picker`, `homelab-sync`, `bread`, `paperless-ingest` or `proxy-runtime`, with one connection per repository. Its registration and credential Secrets are encrypted in `38.forgejo/runner-*.enc.yaml` and applied by the Forgejo application, so nothing rendered from this directory needs the decryption key.

The runner calls reviewed release tools. Those tools test the commit in `forgejo-checks`, build it in `private-build`, publish the image to the private registry and run it once on a node. Image source code runs only in those two sandboxes. Production changes only when the digest is pinned in this repository.

- **Pins.** `runner/bootstrap.sh` downloads `kubectl`, `kustomize` and `crane` and checks each against a SHA-256. It checks out this repository at `EPAFLIX_COMMIT` and the release tools at `TOOLS_COMMIT`. Jobs see all of that read-only. After a change to the sandbox manifests, move `EPAFLIX_COMMIT` to a merged commit that contains it, or the tools will stop on the difference.
- **Identity.** Service account `release-runner/runner`. Only the runner container gets its token. Its rights are `release-runner` Roles in `private-build` and `forgejo-checks` (in `38.forgejo/checks`) and a ClusterRole that reads the two admission policies by name. `tools/rbac.test.py` pins them. Admission still limits what it can create in `private-build`. In `forgejo-checks` it can start any Job the restricted pod security level allows.
- **Credentials.** Nine Secrets, mounted as files: the runner's registration, six read-only source accounts (the tools and each released repository), the registry publisher and the pull-only registry account. To rotate one, re-encrypt it there and restart the Deployment. The workflow on the private `main` branch runs next to the publisher account. Protect that branch. Anyone who can push a branch there can target this runner.
- **Network.** DNS, Traefik's internal entrypoint for Forgejo and its registry, the Kubernetes API, and public HTTPS for the pinned downloads. Nothing else on the LAN.
- **One at a time.** One replica, strategy `Recreate`, runner capacity 1, and `release.py` holds one lock for the whole pipeline across all repository connections. Builds use fixed names in the sandbox, so do not run the release tools by hand while the runner is enabled.

To stop it, set `replicas: 0` by pull request. Queued jobs wait. Do not delete credentials or images as cleanup.

`servarr/vpn-picker` runs the private image, pinned by digest in `08.servarr/kustomization.yaml` and pulled with the read-only Secret `vpn-picker-registry-pull`. Renovate proposes each new `latest` and merges it after checks, like the other images. To roll back, revert that pull request.

## How the pods use it

The homelab pod mounts Secret `t3-build-kubeconfig` at `/run/t3-build/kubeconfig`
(`optional: true`) and sets `T3_BUILD_KUBECONFIG` to that path. `KUBECONFIG`
is untouched. The kubeconfig's context names the builder namespace, and
the helpers use it; they never pass `-n`. The homelab pod is cluster-admin but
builds through the same scoped path.

Two helpers ship in `/scripts` (sources in `13.t3code/env/files/`):

```sh
/scripts/t3-build <context-dir> --destination <registry/repo:tag> [--dockerfile path] [--docker-config file]
/scripts/t3-run <image> [-- cmd...]
```

`t3-build` packs the context (without `.git`) into a gzipped tar. It creates
a Job from the `kaniko-job` template, then the docker config Secret, if
given, and the context ConfigMap, both owned by the Job, so the Job's TTL
collects them. It streams the logs and stops on the Job's `Complete` or
`Failed` condition, or after 32 minutes. It deletes the Job, ConfigMap and
Secret on every exit path and retries the delete once. Exit 0: pushed. 1:
failed. 2: pushed, but the delete failed (reported on stderr). `t3-run` is
`kubectl run --rm -i --restart=Never` with stdin and stdout attached and a
`t3-run-<random>` pod name. It deletes the pod on exit, Ctrl-C or SIGTERM and
returns the container's exit code (130 on interrupt). Both refuse to run
without the kubeconfig.

Registry credentials come from the pod's vault. `vault run` hides the child's
output, so send the build log to a private file:

```sh
log=$(mktemp -d)/build.log
vault run --name '<registry item>' --password-env VAULT_REGISTRY_TOKEN -- bash -c \
  'auth=$(printf "%s:%s" "<user>" "$VAULT_REGISTRY_TOKEN" | base64 -w0)
   /scripts/t3-build . --destination ghcr.io/<owner>/<repo>:<tag> \
     --docker-config <(printf "{\"auths\":{\"ghcr.io\":{\"auth\":\"%s\"}}}" "$auth") >'"$log"' 2>&1'
cat "$log"
```

## Handoffs

Files meant for the owner's desktops go in `~/handoffs/` in the pod. The
desktops already SSH into the pods through the `t3code-ssh` LoadBalancer and
pull from there. The pods never push files out, and there is no new transport.

## Owner steps

Once Argo CD has synced `t3-build`, run this from a desktop with an admin
context:

```sh
python3 2-k3s/29.t3-build/tools/build-kubeconfig.py --context epaflix --pod homelab
```

The run creates `builder-token` in `t3-build-homelab` and writes
`t3-build-kubeconfig` into `t3code-homelab`, with `t3-build-homelab` as the
context's namespace. It prints only
`t3-build kubeconfig prepared for homelab.` The pod picks the Secret up at its
next restart. Re-running is a no-op. A differing existing grant stops the
script; delete it by hand first.

To revoke, delete `builder-token` in `t3-build-homelab`.

Argo prunes the former `t3-build-work` namespace with its `builder-token`. The
work pod's leftover grant is removed in
[K2](../13.t3code-work/README.md#moving-from-pinned-contexts).

## Limits

- The gzipped context must stay under 1 MB (one ConfigMap). Larger contexts
  need a different upload path.
- Within one namespace the ServiceAccount can still mount its own registry
  Secret into a pod it creates. Use short-lived, push-only registry tokens.
- A build ends after 30 minutes (`activeDeadlineSeconds`). A finished Job that
  the helper could not delete is removed after 10 minutes, with its
  ConfigMap and Secret.
- Kaniko runs as root inside its pod, which `baseline` allows.
