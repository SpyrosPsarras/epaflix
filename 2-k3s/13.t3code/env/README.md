# T3 pod runtime

Both T3 pods (`../../13.t3code-homelab/`, `../../13.t3code-work/`) and their runners (`../runner/`) run releases of [SpyrosPsarras/t3-runtime](https://github.com/SpyrosPsarras/t3-runtime). Change the image there. This directory holds what runs on top of it: the startup scripts mounted at `/scripts`, the shared manifests and their tests.

Each manifest pins `<variant>-latest@sha256:<digest>`. Renovate moves the digests and auto-merges after CI, which boots exactly those images with the scripts from this directory. `../safety-net-version` names the Safety Net version that the policy hook path uses; the smoke test fails when an image has another one. To go back to an older image, put its tag and digest in that line, for example `work-inputs-<hash>@sha256:<digest>`. Renovate leaves such a pin alone. Images from before 2026-12-23 no longer start, because the entrypoint needs `/opt/cc-safety-net/install.py`.

What the image contains, in `t3-runtime`:

- Debian packages: `env/tools/os-packages.txt`.
- Pi, Claude Code, Codex, T3 and Pi extension pins: `env/tools/package.json` and its npm lockfile.
- Helm, Kustomize, Argo CD, SOPS, GitHub CLI, Gitea CLI (`tea`, for Forgejo Git credentials), Forgejo CLI (`fj`, for T3 Code's Forgejo provider) and kubelogin versions: `versions.env`.

Homelab omits Azure CLI. Work includes Azure CLI and kubelogin. Both keep the pinned T3, Pi, Claude Code, Codex and cluster tools and provide `/etc/codex` for enforced requirements. See the [homelab backend](../../13.t3code-homelab/README.md) and [work backend](../../13.t3code-work/README.md) for required private inputs and remaining live acceptance.

The PreSync image-prepull Job pulls the pinned image before ArgoCD updates the StatefulSet. The StatefulSet uses `OnDelete`, so the running pod keeps serving: the `t3code-idle-rollout` CronJob deletes its runtime pod, `homelab-0` in `t3code-homelab` or `work-0` in `t3code-work`, once T3 and terminal input have been idle for 30 minutes, or sooner if it is crash-looping, and the StatefulSet recreates it on the new image. Deleting the pod by hand, after checking for active sessions, applies the update immediately. The pod has no self-update path, and manual package installs do not survive a restart.

Build and test runners for both pods live in [`../runner/`](../runner/README.md).

The [isolated runtime contract](isolated-runtime.md) defines private policy inputs, homelab kubeconfig constraints, provider retention, Codex requirements and stopped input rotation.

The isolated clients also support [scoped item writes and attachment replacement](vault-writes.md), with synthetic post-merge canaries for both orgs.

Credentials arrive at runtime and are never baked into the image. MCP servers come from `2-k3s/23.mcp-hub`; the pod entrypoint registers Pi, Claude Code and Codex against the hub using environment references.

## Pi

T3 launches Pi through `/scripts/pi.sh`. `t3-pi-settings.py` registers that binary and selects Pi for migrated default and text-generation settings. `pi-setup.py` writes the package list, the CLIProxyAPI provider config and agent instructions. The provider config names the two OpenRouter `or-*` aliases; other models are looked up in models.dev by ID and owner. The provider uses the proxy URL and key forwarded by `pi.sh`.

Context window, output limit and image input come from the proxy, not from the provider or models.dev. The provider guesses Codex context windows from the model name and only knows the models.dev snapshot bundled in its release, so a new model got wrong limits until a provider update. CLIProxyAPI's OpenAI-format `/v1/models` has no limits, but its Gemini-format `/v1beta/models` lists `inputTokenLimit`, `outputTokenLimit` and `supportedInputModalities` from its model registry. On every start `pi-setup.py` copies them into `modelOverrides` in `~/.pi/agent/models.json`, for every model the proxy lists. Haiku's 100K and the local model's 204800 still win. If the proxy does not answer, the previous values stay. A model added while the pod runs gets its limits at the next restart.

Thinking support, effort levels and pricing still come from models.dev. The provider never fetches models.dev at startup and falls back to the snapshot bundled in its release, so a new model showed no thinking until someone ran `/cliproxyapi refresh metadata`. On every start `pi-setup.py` downloads `https://models.dev/api.json` into `~/.cache/pi-cliproxyapi-provider/models-dev-api.json`, the file that command writes. If models.dev does not answer, the previous snapshot stays.

T3 Code's model picker shows the proxy's model list as last saved in `~/.cache/pi-cliproxyapi-provider/<key>/cpa-models.json`, where `<key>` encodes the provider name and proxy URL. T3 Code's provider check reads that file without refreshing it, so a new model stayed hidden after a restart. On every start `pi-setup.py` writes the proxy's `/v1/models` answer there. If the proxy does not answer or lists no models, the previous file stays.

When every CLIProxyAPI account for a model is out of quota, the proxy answers 429 with `Retry-After`: the account's reset from CLIProxyAPI itself, or a recheck interval from the Team Routing plugin, usually 30 to 300 seconds. `pi-setup.py` sets `retry.provider.maxRetries: 100` and `retry.provider.maxRetryDelayMs: 0`, so Pi waits and sends the request again instead of failing the turn. With Pi's 8 agent retries on top, a 30-second recheck covers about 7.5 hours. The same 100 retries apply to 5xx and network errors, so a lasting outage takes about 2 hours to fail a turn, longer when each attempt is slow to fail. A model with an account prefix, such as `<account>/claude-opus-5-5`, waits for that account and does not move to another one. The thread shows as working while it waits, and stopping it cancels the wait.

On work, Pi sessions load skills from `~/work/ai-skills/plugins`. If there is no clone at `~/work/ai-skills` and exactly one at `~/*/ai-skills` that is not reached through a symlink, startup moves it into place and logs the move. Startup pulls from an existing clone's origin with `git pull --ff-only`. It uses `skillsUrl` from the work `runtime.json` only to create a missing clone. With no clone and no URL, startup logs a skip. A failed move, pull or clone does not block startup. A manual `git pull` updates the skills for new sessions without a restart.

Both backends also load [tstack](https://github.com/t3dotgg/tstack) skills from `~/tstack`. Startup clones it when missing and otherwise fast-forwards the checkout with `git pull --ff-only`, so every restart takes the latest `main`. A failed clone or pull does not block startup. Homelab loads all tstack skills. Work loads only `council`, `modernize` and `sol-loop`; the others open, merge or comment on PRs, which the work organization's own PR skills own.

The packages supply CLIProxyAPI integration, output redaction, rpiv-todo, rpiv-ask-user-question, superpowers, ponytail, retry of transient provider errors, keeping a parent model's account prefix for T3 delegate_task children, and skills from the hub's `skills` route over the MCP Skills extension (`@jangmanj/pi-mcp-ext`). Until upstream ships our two skills PRs, `@jangmanj/pi-mcp-ext` is pinned to fork commit `926ae3d`. It lists hub skills in the system prompt, adds `/mcp-skill:<server>:<name>` commands, and loads skills from the server named in `PI_MCP_EXT_SKILL_AUTO_APPROVE` without the approval prompt. `pi.sh` sets that to `skills`. `upstream-release-watch.yml` reopens [#2507](https://github.com/SpyrosPsarras/epaflix/issues/2507) when it is time to switch back or keep the fork. The image builds the pinned, reviewed cc-safety-net artifact at `/opt/cc-safety-net/2.6.4`. At startup, `cc-safety-net-install.py` verifies it and copies it into a fresh home without network access, or verifies the existing home copy. Missing, changed, unexpected or untrusted artifacts stop startup before T3 launches. The package's ponytail skill takes precedence over the private bundle copy. Safety layers are described in `pi-safety.md`.

T3 shows the select title twice and without line breaks, tracked in [T3 issue #17895](https://github.com/pingdotgg/t3code/issues/17895), which needs no change here.

Startup runs `pi list` through `pi-setup.py check-packages` and aborts if a registered package is missing. CI runs `pi-setup.test.py`, `t3-pi-settings.test.py` and the other runtime Python tests.

`tools/smoke.sh` boots the built image through the deployed startup scripts with networking disabled and no production credentials, using synthetic runtime inputs and hub service lists. It runs each backend through first boot and restart with its own writable home, and runs the offline Safety Net installer tests. `pi-parity.mjs` runs `/scripts/pi.sh --mode rpc --no-session` to check extension commands, a superpowers skill, package ponytail skill resolution and absence of extension load errors. It also rejects any installed or registered pi-permission-system package or loaded permission-system command. `pi-models.mjs` checks `/scripts/pi.sh --list-models` against mock cliproxy, requiring only `cliproxy` rows plus `cliproxy-textgen` rows for exactly `claude-sonnet-5-5` and `claude-haiku-5-5` and both mock model IDs, and that `gpt-6-sol` shows the mock proxy's limits. rpiv-ask-user-question has no registered command, so its startup coverage is package registration, its extension file and absence of load errors. These checks do not exercise model calls.

Pods and smoke start through `files/isolated-entrypoint.sh`. `files/selftest.sh` checks the credential helper and lock pins for CI. Refresh the files copied from `23.mcp-hub` and `1-proxmox/ssh` with `tools/sync-shared.sh`; CI checks for drift.
