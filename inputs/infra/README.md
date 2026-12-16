# Host inputs from homelab-infra

Host provisioning lives in the private `homelab/homelab-infra` repository. This folder and two runtime copies hold the parts of it this repo tests against or deploys:

- `dns.json`: the approved DNS records the app tests assert on.
- `2-k3s/13.t3code-homelab/files/homelab-ssh.conf`: the SSH inventory of the homelab T3 pod.
- `2-k3s/maintenance/files/aaaa-tripwire.sh`: the script of the nightly AAAA tripwire and the `dns-tripwire` workflow.
- `release.json`: the source commit, the Silo image the Drive restore uses, and a SHA-256 for each file above.

Do not edit them here. Change homelab-infra, then run its `release/promote_inputs.py` against a checkout of this repo and open a pull request. Before merging it, run `release/promote_inputs.py --verify` on the pull request head and merge by hand. `test_inputs.py` checks the files against `release.json` in CI.
