# Isolated runtime input contract

The homelab and work overlays use `env/files/isolated-config.py` to validate
private inputs before installing agent configuration. Each home has its own
environment marker, state and checkout. First boot requires a clean home.
Cloud caches, legacy vault or SSH-agent environment variables, mismatched
input digests and credential-bearing endpoint URLs fail validation.

## Private input files

`runtime.json` selects the environment, its exact in-cluster hub URL, approved
model endpoint, GitHub HTTPS project and Git authentication mode. Its `sha256`
map binds every projected input file. `grantSha256` binds every selected grant.
The homelab provisioner computes these fields rather than requiring manual
fingerprint copying. The namespace's ordinary client hub token must have its
own environment prefix. `public` Git mode rejects a supplied GitHub token.

`bundle.json` contains `sourceHome` and a `files` map. Each entry is
`{"data":"<base64>","executable":false}`. The installer rewrites source-home
references in Markdown. Required entries are `instructions.md` and at least
one `skills/.../SKILL.md`. Other home files, histories, T3 state and login
credentials are not bundle entries.

`services.json` follows the [hub inventory contract](../../23.mcp-hub/instances/README.md).
Startup replaces managed MCP lists with that environment's allowlist and
clears unrelated project MCP entries and cached auto-enable choices. A hub
configuration is an application boundary, not a network firewall.

## Forgejo grant

The optional `forgejo-token` grant signs `tea` and `fj` in to `https://git.epaflix.com` as bot
`skills-homelab-bot` or `skills-work-bot`. T3 Code's Forgejo source control provider reads the
`fj` login; `tea` sends Git credentials for that host through `tea login helper`. Startup writes
`~/.config/tea/config.yml` and `~/.local/share/forgejo-cli/keys.json` with mode 0600. Without
the grant, startup removes both files and the helper.

Add the grant in step A3 of a full [input rotation](#input-rotation), from the
desktop:

```sh
python3 2-k3s/13.t3code/env/tools/forgejo-grant.py --context epaflix --environment homelab
```

The helper requires the stopped backend and checks the existing grants against
their reviewed digests. It requires the existing bot and mints a token
with `write:repository`, `write:issue`, `read:user` and `read:organization`.
Then it adds the token to `t3-runtime-grants` and its digest to `runtime.json`.
It prints neither. After a partial failure, a rerun finishes the digest without
minting again. It refuses a stored token that differs from its reviewed digest.
To revoke the grant, delete the token in Forgejo, then remove the Secret key and
its `grantSha256` entry in the same rotation.

Each bot has write access to one repository, `spypsarras/skills` or
`spypsarras/skills-work`. The hubs' git-sync tokens on the same bots keep
`read:repository` and cannot push. T3's Publish to Forgejo, which creates a
repository, is not supported: it would need `write:user` and leave the
repository owned by the bot.

## Image-shipped runtime facts

Both isolated images ship `env/files/isolated-guidance.md` of
[SpyrosPsarras/t3-runtime](https://github.com/SpyrosPsarras/t3-runtime) at
`/opt/t3/isolated-guidance.md`. Startup appends it to the installed private
instructions shared by `~/.claude/AGENTS.md` and `~/.codex/AGENTS.md`.
Pi copies those instructions to `~/.pi/agent/AGENTS.md` and adds its SSH guide.
Codex's override includes the same instructions plus the variant's SSH guide.
The installed cache includes the guidance in its content hash, so image updates
replace the block rather than repeat it. Private bundles stay unchanged;
updating these runtime facts needs no private-input rotation.

The block covers the stock vault client's syntax, `VAULT_` target-variable
restriction, exact item-name matching, discarded child output, unavailable agent
`bw` and Vaultwarden MCP tools, the work pod's `keeper` client (`KEEPER_`
target variables, exact titles, its not-logged-in message), work's rule to screenshot web pages behind a company
login through a `skills` hub skill instead of the preview browser, and model routing. Non-secret results must be
written by the child to a file in a private temp directory and read afterwards.
Personal instructions and skills remain private bundle inputs. SSH guidance
stays in each variant's own guide, with access determined by its generated SSH
config rather than image-baked approval state. Homelab keeps its existing guide;
work's placeholder points to its work guide and host approval procedure.

## Instructions from Forgejo

Pi's `~/.pi/agent/AGENTS.md` starts with `AGENTS.md` from `main` of the
owner's private Forgejo repo, `spypsarras/skills` for homelab and
`spypsarras/skills-work` for work. `env/files/instructions-sync.py` fetches it
over `https://git.epaflix.com` with the pod's `tea` login and writes that text,
then this image's runtime facts, then the variant's SSH guide. It does not use
the in-cluster Forgejo service, whose ingress policy admits only Traefik
and the hubs' skills pods.

Startup runs the script once after `isolated-config.py apply`. The
`instructions` sidecar runs it every 60 seconds and logs a line when the
result changes: `instructions: updated <sha>`, `instructions: unchanged`,
`... last good copy in use` or `... bundle instructions in use`. Read it with
`kubectl -n t3code-homelab logs homelab-0 -c instructions`. A push reaches new
Pi sessions within about a minute. Open sessions keep their text, because Pi
reads `AGENTS.md` only when a session starts or on `/reload`.

Each run holds a file lock on the cache, so before it fetches it deletes any
git `*.lock` file there: one left by a fetch killed at its 30 s timeout would
block every later fetch.

The script reads only `refs/heads/main`, so a tag named `main` cannot replace
the protected branch. A file that is missing, blank, not UTF-8, over 64 KiB or
a directory is ignored. The last file that passed those checks stays in
`~/.local/share/t3-instructions` as ref `good`, and every run installs it. A
restart while Forgejo is unreachable therefore restores the last good copy
over the bundle text that `pi-setup.py` writes at boot. The script waits for
the home marker that `isolated-config.py prepare` writes, so a first boot
still starts from an empty home. Only a pod that never had a good copy, for
example one without a Forgejo grant, uses the bundle's `instructions.md`. That
fallback still changes only through input rotation. Codex and Claude direct instances are disabled
here, and their `AGENTS.md` files stay bundle-based.

Each pod's bot pushes `AGENTS.md` changes to its own repo directly, so an agent
can change the rules of every new session. Forgejo's commit history and the
sidecar's `updated <sha>` lines record each change. To require owner review
instead, see [Forgejo agent instructions](../../38.forgejo/README.md#agent-instructions).

## Personal instructions and skills

`env/files/private-config.py` `bundle(home)` reads `agent/AGENTS.md` and
`.agents/skills/` below a home. `sourceHome` records the source home;
installation rewrites its absolute Markdown references for the destination home.

The homelab provisioner supplies tracked instructions and ponytail for first
provisioning; the work provisioner accepts a complete private input directory.
Neither needs a new bundle format for additional personal skills. Use the
shared `private-config.py` `bundle(home)` function with a private staged home
containing `agent/AGENTS.md` and `.agents/skills/`, not an imported backend home.
Preserve executable flags and set `sourceHome` to the home referenced by the
staged Markdown. Keep all private staging and backups outside the repository.

Keep environment instructions first, unchanged, with personal preferences
appended. Organizational and environment rules override personal preferences
and skills. Homelab instructions retain the personal-only GitHub and data
boundaries and inventory-only SSH agent. Work instructions retain all
organizational rules and must not add outbound SSH access. Exclude remote-thread
handoff skills and replace legacy vault integrations with this environment's
scoped `vault run` client. Read exact-name and environment-variable rules in
`env/files/vault-client.py` of SpyrosPsarras/t3-runtime, and write rules in [vault-writes.md](vault-writes.md).

For an existing backend, use [skills-only rotation](#skills-only-rotation)
when only bundle skills change. Agent instructions change in Forgejo, see
[Instructions from Forgejo](#instructions-from-forgejo). Changes to the fallback
`instructions.md`, `sourceHome`,
grants, policies or any other input still require the full
[input rotation](#input-rotation). For full bundle changes, rotate only
`bundle.json` and its `runtime.json` sha256 entry. Preserve every unrelated
input, approval and grant digest. Run the real `isolated-config.py` validation
against the complete proposed inputs with that backend's grants, capturing
private diagnostics. During the stopped window, take a private mode-0600
Secret backup, recheck parent and child automation and pod absence, and use
a resourceVersion-tested JSON patch. Advance the tracked input revision for
each changed backend. A validation-only run must never patch resources,
pause Applications or scale a workload.

### Skills-only rotation

This exception applies only to skills in `bundle.json`, for either isolated
backend. Argo does not manage `t3-runtime-inputs`. One atomic Secret patch
updates `bundle.json` and its `runtime.json` digest. Grants remain untouched
in `t3-runtime-grants`. Skills are installed at startup. This path needs no
Argo pause or scale-down.

1. S1: Stage one directory per changed skill, each with `SKILL.md`, outside
   the repository. Each directory replaces that whole skill, including removal
   of old files. Symlinks are rejected. From an authorized desktop, select an
   explicit admin context and `homelab` or `work`, then validate:

   ```sh
   context=epaflix
   environment=homelab
   python3 2-k3s/13.t3code/env/tools/rotate-skills.py \
     --context "$context" --environment "$environment" \
     --skills "$HOME/private/staged-skills" --check
   ```

   Add `--remove NAME` for each skill to delete, in both commands. Check the
   added, replaced and removed names and unchanged count. The helper uses the
   startup bundle validator. It preserves either backend's `runtime.json`
   serialization, with insertion-order or sorted keys and default JSON spacing.
   Other formats are refused rather than reformatted. It does not read grants.
2. S2: Apply with a new backup path outside the repository:

   ```sh
   python3 2-k3s/13.t3code/env/tools/rotate-skills.py \
     --context "$context" --environment "$environment" \
     --skills "$HOME/private/staged-skills" \
     --backup "$HOME/private/t3-runtime-inputs-backup.json"
   ```

   The backup contains the full current Secret, with mode 0600. Keep it private.
   The patch tests `metadata.resourceVersion` and changes only the two input
   keys. A conflict fails without retrying or overwriting the backup.
3. S3: Complete S1 and S2 before merging the revision-bump PR. The merge
   triggers the idle-rollout restart. Advance
   `t3code.epaflix.com/inputs-grants-revision` in the selected StatefulSet
   through a reviewed PR and merge. Leave replicas at one. After Argo syncs,
   let `t3code-idle-rollout` replace the `OnDelete` pod after 30
   idle minutes, or obtain approval for a pod delete. Do not hand-patch the
   annotation or restart from an unmerged revision.
4. S4: Confirm the replacement pod is Ready, runs the expected revision and
   has the changed skills. Check names and executable modes, not private file
   contents. Work checks require an authorized work operator.

For rollback, confirm all other input bytes still match the backup. Restore
its `bundle.json` and `runtime.json` with one resourceVersion-tested JSON
patch, advance the tracked revision again and repeat the restart and Ready
checks. Pass patch values through stdin or a private file and capture command
output. If any other input changed, use the full rotation instead.

## Policy input

`policies.json` has `environment`, `files` and nonempty `checks` fields.
Files use the bundle's base64 entry shape. Required targets are
`.cc-safety-net/policy.json` and `.claude/settings.json`. Additional hook files
may live under `.config/t3-policy/`. Secret-protection overrides cannot disable
checks. Claude hooks must remain enabled and cannot add or auto-enable project
MCP servers.

The homelab safety check includes its installed CLI path:

```json
{
  "argv": ["python3", "${HOME}/.config/t3-policy/check.py",
           ".local/share/pi/cc-safety-net/2.6.4/dist/bin/cc-safety-net.js"],
  "exit": 0
}
```

Checks must exercise the required policy with harmless allow/deny payloads.
Startup runs them with a credential-free environment and a 30-second limit;
child diagnostics are captured rather than printed. A failed check stops startup.
Legacy pi-permission-system inputs remain accepted but are not installed.
Their acceptance checks are still run and cannot be silently removed.
See [the shared safety layers](pi-safety.md) for the rules the installed
extensions do and do not enforce.

## Homelab kubeconfig

The homelab kubeconfig must contain exactly one context, cluster and user,
with consistent references, an HTTPS API URL, an inline trusted CA and an
inline token or client certificate/key. Exec plugins, cloud auth providers,
external credential files and insecure TLS are rejected. `KUBECONFIG` selects
the read-only Secret projection. Actual resource permissions come from the
separately tracked homelab RBAC, not the file's mount mode.

## Provider preferences and Codex requirements

Startup retains Pi and Codex display names and Pi's enabled preference.
Custom model IDs use `cliproxy/` for Pi and bare IDs for Codex. Only Pi selections
are retained. Text generation always uses `cliproxy/claude-sonnet-5-6` and keeps
only its thinking level. Startup resets
driver identities, executable paths and launch arguments. Extra provider
instances, legacy provider maps and unsupported selections are removed.
Endpoint and credential configuration comes from private inputs, not application
preferences.

Pi caps `cliproxy/claude-haiku-5-5` at 100K tokens to avoid the
[price step above 100,000 prompt tokens](https://platform.claude.com/docs/en/about-claude/pricing#long-context-pricing).
With the default 16,384-token reserve, Pi auto-compacts near 84K tokens.

The Codex and Claude direct instances stay disabled in isolated runtimes.
Startup disables the Codex instance and resets its selections to Pi. Use T3
`delegate_task` with instance `pi` and `cliproxy/<model>`.

Codex retains unmanaged TOML values and trust entries confined to this
environment's project and subdirectories. Startup replaces its provider and
MCP maps, removes alternate profiles, and atomically writes the result.
`/etc/codex/requirements.toml` enforces the approved provider definition and
exact allowed hub server URLs, including in trusted project directories and
T3 worktrees. Preferences cannot bypass those managed requirements.

## Input rotation

[Skills-only rotation](#skills-only-rotation) is the only exception to the
pause and scale-down below. Fallback instructions, grants, policies and all other
input changes use this full procedure.

The homelab and work Applications automatically sync merged revisions with
pruning, but without self-healing. Their StatefulSets use `OnDelete`; the
namespace's `t3code-idle-rollout` CronJob replaces a pending runtime pod after
30 idle minutes. Automatic sync can still restore a scaled-down StatefulSet
on a new Git revision, so pause it for the entire rotation.

`app-of-apps` renders `2-k3s/11.argocd/apps`, including itself and both runtime
Applications, with self-healing enabled. It would undo a child-only pause.
The `argocd` Application renders `2-k3s/11.argocd`, whose kustomization does
not include `apps/`, so pause `app-of-apps` first. This temporarily stops
reconciliation of all Application definitions, not the other children's own
automatic sync. Both hubs continue their own automated sync and self-healing.
Coordinate this window with other operators.

1. A1: Check active sessions and arrange maintenance. Select `t3code-homelab`
   or `t3code-work`, then disable the parent's and selected child's automation:

   ```sh
   app=t3code-homelab
   namespace=$app
   statefulset=${app#t3code-}
   kubectl --context epaflix -n argocd patch application app-of-apps --type json \
     -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
   kubectl --context epaflix -n argocd patch application "$app" --type json \
     -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
   ```

   Confirm both policies remain disabled and any in-flight sync has completed
   before scaling. Do not manually sync either Application during rotation.
2. A2: Scale down and wait for the pod to disappear before changing Secrets:

   ```sh
   kubectl --context epaflix -n "$namespace" scale statefulset "$statefulset" --replicas=0
   kubectl --context epaflix -n "$namespace" wait --for=delete "pod/$statefulset-0" --timeout=300s
   ```

3. A3: Update inputs, grants and their digests together. Advance the tracked
   input revision, review and merge, keeping the tracked replica count at one.
   Keep both Applications paused until all private inputs are consistent and
   the merged runtime image is published. Otherwise an old grant environment
   can run against newly projected input files.
4. A4: Sync `app-of-apps` to the merged revision. Its manifests restore its own
   self-healing policy and the child's automated pruning policy. The child's
   automatic sync applies the merged runtime revision and restores one replica:

   ```sh
   revision=MERGED_COMMIT_SHA
   argocd app sync app-of-apps --revision "$revision"
   argocd app wait "$app" --sync --health --timeout 1200
   kubectl --context epaflix -n "$namespace" wait --for=condition=Ready "pod/$statefulset-0" --timeout=300s
   ```

   Verify both automation policies are restored, runtime self-healing remains
   off, and the expected input revision is running. If rotation fails, leave
   both Applications paused and the pod stopped until inputs are consistent.
