# Tailscale private access

Tailscale replaces NetBird on spylinux and the Pixel 8. The homelab subnet router advertises `192.168.10.0/24` and `10.0.0.0/24`. Pi-hole `192.168.10.30` is the sole global DNS upstream, with DNS override enabled and MagicDNS disabled. Internet traffic stays on the local connection; no exit node is configured.

Cloudflare public ingress remains in place. The NetBird client profiles and the existing `pihole-hop` container remain available for rollback.

## Deploy and enroll

Argo CD Application `tailscale` deploys this directory. Check the router with:

```sh
kubectl --context epaflix -n tailscale exec deploy/subnet-router -- tailscale status
```

On first deployment, open the login URL from `tailscale status` and enroll under the same account as the clients. The one-hour boot timeout allows time for this step. In the Tailscale admin console:

- D1. Apply `policy.json` as the access policy for this dedicated personal tailnet. It replaces the policy; merge it if the tailnet later has other users or services.
- D1a. `policy.json` also lets the T3 pods' `tag:t3code` reach only `spylinux` on TCP 3773, and the homelab pod reach the work pod on TCP 3773 for a [temporary work link](../13.t3code/env/client-access.md#temporary-work-link). Enrollment of those pods is in the [T3 client access guide](../13.t3code/env/client-access.md#tailscale).
- D1b. `policy.json` gives the owner's devices the undocumented `silent-disco` attribute, which stops 3-second disco heartbeats. With Pi-hole on a tailnet route, every background DNS lookup otherwise keeps those heartbeats running and drains the phone battery ([tailscale#21974](https://github.com/tailscale/tailscale/issues/21974), [tailscale#20983](https://github.com/tailscale/tailscale/issues/20983)). Policy `nodeAttrs` can only target users, groups, tags or `*`, so it also applies to spylinux and the subnet router; the router needs it, because it sends heartbeats back to the phone after each reply. Compare overnight battery use before and after, and rerun the roaming test (switch the phone between Wi-Fi and cellular ten times). To roll back, remove the `nodeAttrs` block and apply the policy again.
- D2. Approve both advertised routes on `epaflix-subnet-router` and disable that device's key expiry.
- D3. Configure DNS from `dns.json`: sole nameserver `192.168.10.30`, override local DNS, no split DNS, and MagicDNS off. These JSON files are admin/API inputs, not Kubernetes resources.

The equivalent API endpoints are `POST /api/v2/tailnet/-/acl`, `POST /api/v2/tailnet/-/dns/configuration`, `POST /api/v2/device/DEVICE_ID/routes` with `{"routes":["192.168.10.0/24","10.0.0.0/24"]}`, and `POST /api/v2/device/DEVICE_ID/key` with `{"keyExpiryDisabled":true}`. Read the API credential from Vaultwarden; do not put it in manifests or shell history.

The router uses Tailscale's userspace forwarding for TCP, UDP and ping. It needs no privileged container, host networking or kernel forwarding changes. It stores its enrolled identity in the `subnet-router-state` Secret. Tailscaled writes it through the `subnet-router` ServiceAccount, which may only get, update and patch that one Secret. The Secret is not in git. Do not delete it. The router can move to any node, so a single worker loss no longer strands it, but it is still one replica. This is not a highly available deployment.

Readiness and metrics are available inside the cluster on pod port 9002 at `/healthz` and `/metrics`. Pi-hole query logs show the worker's LAN address after source NAT, so use unique test domains to attribute queries. They do not identify the original client by source IP.

## Clients

On Arch, install the official `tailscale` package. Install `10-no-portmapper.conf` under `/etc/systemd/system/tailscaled.service.d/` before starting the daemon, then:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now tailscaled
sudo tailscale up --accept-routes=false --accept-dns=false
# Complete browser enrollment before switching routes and DNS.
netbird down
sudo systemctl disable --now netbird@default.service
sudo tailscale set --accept-routes=true --accept-dns=true
```

On Android, keep JetBird disconnected, install the official Tailscale app, approve VPN access, and enroll under the same account. Enable Tailscale DNS and select no exit node. Enable Android's Always-on VPN for Tailscale and allow it through battery optimization. Leave Android's "Block connections without VPN" off because ordinary internet traffic uses split routing. Disable Android Private DNS and Chrome Secure DNS. Other apps with their own DNS-over-HTTPS settings must also use the system resolver.

For Android 1.102.3, open App split tunneling, open its menu, choose "Switch to including", and leave the selection empty. Despite the "Included apps (0)" label, this version routes every app through the VPN's configured routes and DNS. Android reports the complete primary-user UID range `0-99999`. The default exclusion mode instead bypasses Messages, Android Auto, Google Home, Sonos and Adaptive Connectivity Services on this phone, including their DNS. The empty inclusion behavior follows [the installed version's VPN builder](https://github.com/tailscale/tailscale-android/blob/aea8f60c0/android/src/main/java/com/tailscale/ipn/IPNService.kt#L185). It is version-dependent and contradicts the UI wording, so verify the UID range after upgrades. Selecting even one app changes this to an allowlist and excludes every unselected app. The completed regression test checked the complete UID range on every probe. The upstream exclusions address app compatibility problems; RCS, casting, Sonos and Android Auto functionality still need normal-use validation.

Linux and the subnet router have `TS_DISABLE_PORTMAPPER=true`. The home Archer AX90 already had UPnP off, and its NAT-PMP/PCP port refused discovery probes. No router settings or port forwards were changed. Android has no configured equivalent of that environment flag: the attempted `only-tcp-443` tailnet attribute was rejected by this account and is not deployed. Automatic mappings are prevented at the home router, not proven disabled inside Android on arbitrary Wi-Fi networks. Keep automatic mappings disabled on any other router you administer.

## Wake-on-LAN for homePC

Moonlight's "Wake PC" sends a unicast magic packet to homePC's LAN IP `192.168.10.177`. The router forwards it from whichever worker runs it, but a sleeping PC answers no ARP, so the node dropped the packet. `wol-neigh.yaml` runs on every node and pins a permanent neighbour entry for that IP to homePC's MAC every 60 seconds, so the frame reaches the network card. It runs everywhere because the router's state lives in a Kubernetes Secret and the router can run on any node. homePC must keep the IP: reserve it for `d8:43:ae:20:7d:23` in the Archer's DHCP. The pin also applies while homePC is awake, so if it joins the LAN with another network card, update `WOL_MAC` or no node can reach it. Each pod logs `pinned ...` once; check one node with `kubectl -n tailscale logs $(kubectl -n tailscale get pod -l app=homepc-wol-neigh --field-selector spec.nodeName=k3s-worker-61 -o name)`.

## Limits

A single Pi-hole or home outage intentionally prevents uncached system DNS resolution. This config does not enforce DNS for arbitrary applications that bypass the system resolver, or while the VPN is disconnected. Ten Wi-Fi to cellular cycles passed on the Pixel 8 on 2026-09-09; Wi-Fi to hotspot was not tested, and no several-day soak is recorded, so keep NetBird deployed until one passes.

## Rollback

On the phone, turn off Tailscale Always-on VPN, disconnect Tailscale and open JetBird to reconnect its saved profile. On spylinux, run `sudo tailscale down`, `sudo systemctl enable --now netbird@default.service`, then `netbird up`. Confirm DNS and private access before disabling the Tailscale service. Do not run both clients' private routes and DNS together. The NetBird service is disabled during the migration because its saved profile still permits automatic connection after boot.

The cluster router can stay deployed while clients roll back. If it must be stopped, scale the deployment to zero and retain the `subnet-router-state` Secret. Do not delete NetBird, change Cloudflare public ingress, or retire the old WireGuard forwards as part of this rollback.
