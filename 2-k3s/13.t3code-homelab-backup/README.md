# Backup of the homelab T3 home

The nightly restic backup of PVC `t3code-homelab/t3code-home`, rendered by `2-k3s/_volume-backup/render.py` from its row in `volumes.yaml`. It lives outside `13.t3code-homelab` so the runtime overlay and its tests stay unchanged, and Argo CD syncs it as its own Application, `t3code-homelab-backup`.

The row is `live`: the home is copied while the agent runs, so a database it writes during the copy can be caught mid-write. Caches, package stores, virtualenvs, toolchains and the T3 runtime downloads are excluded (see the row). The home holds private inputs and secrets; restic encrypts them with the volume-backup password before they leave the cluster.
