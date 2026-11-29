# Samsung and Bosch appliances on the LAN only, controlled from Home Assistant

Research date: 2026-11-29. Sources are project source code, READMEs and GitHub issues read on that date, plus vendor support pages. Each claim cites a number from the [source list](#sources). "Verified" means I read it in the cited source. "Inferred" means my own reasoning, not tested on hardware.

## Verdict

1. **Samsung appliances: mostly yes, with known losses.** LocalThings controls most Samsung appliances from about 2022 on, plus some 2018 to 2022 models on TCP 8888, with no cloud after setup [1]. Blocking their internet works for control. You do lose things: energy totals stop on some laundry boards, some clocks drift, AI Energy Mode turns off, and push updates may fall back to polling. Two owners reported Wi-Fi resets while blocked [7][10][11][12][9]. Never remove an appliance from SmartThings. If you do, it resets its network settings the next time it reaches Samsung [1]. Some models have no local interface at all, or need a pre-shared key that is hard to get [3][15][16][22].
2. **Bosch Home Connect: yes, and it is the cleaner case.** The local WebSocket protocol is fully local after a one-time key download [32][37][38]. The appliance also has a documented "Allow Cloud Connection" setting [37]. Use the vemboy200 fork of Home Connect Local. It is the most actively released HA integration in late 2026 [36].
3. **Samsung TV: use DNS blocking, not an internet block.** Block the ACR, ads and SmartThings domains for the TV only, in a Pi-hole group. Leave the app store, connectivity checks and firmware domains alone [44][45][47][50]. Control it with Home Assistant's core `samsungtv` integration. Since September 2026 that integration no longer sends Wake-on-LAN by itself, so power-on needs your own automation and a WoL path that leaves the pod [60][61].
4. **Your Kubernetes setup is the main risk, not the vendors.** LocalThings' own dev setup requires host networking, because UDP replies from a different source port do not pass a NAT [6][23]. Plan for a LAN-attached interface on the HA pod, such as Multus with macvlan, or accept some setup friction (inferred, see Q1.6).
5. **Router:** the TP-Link Archer's Parental Controls block one device's internet access while LAN traffic keeps flowing [56]. Access Control is the wrong tool, because it blocks the device from the network entirely [57]. I found no DNS-intercept (port 53 redirect) feature in Archer documentation, so you can detect a device that ignores your DNS, but not force it onto Pi-hole [58].

---

## Q1. Samsung appliances through LocalThings

### 1.1 Which models and years work

Verified:

- LocalThings talks OCF over CoAP/DTLS (UDP) to the appliance, using the `smartthings-local` library [1][20]. It covers washers, dryers, fridges, ovens, ranges, cooktops, microwaves, dishwashers, ACs, EHS heat pumps, air purifiers, robot vacuums (early support) and more [1].
- The README says "most Samsung appliances from about 2022 onward work". So do some 2018 to 2022 washers, ACs, ovens, cooktops and one fridge, which use HTTPS on TCP 8888 instead [1].
- The project is active: release v0.40.0 came out on 2026-11-26, and the repository has about 1,440 stars and about 950 issues and PRs [1].
- Models that do not work yet, regardless of cloud:
  - A Family Hub `RF28N9780SR` answers neither DTLS nor 8888 [15].
  - A `DW70HM_65` dishwasher has the same problem [16].
  - A `TP1X_REF_21K` fridge goes silent after the first DTLS flight [17].
  - A `WW11CGC04DAESA` washer drops the certificate handshake [18].
  - The newer OCF-PKI generation, for example the Bespoke AI Laundry Combo `WD53DBA900HZ`, rejects the automatic certificate and needs an owner PSK [22].

### 1.2 What setup needs

Verified:

- **One-time internet call, made by HA and not by the appliance.** For the first appliance, HA opens a TLS connection to `connect-v2.samsungiotcloud.com:443`. It reads a UUID from the server certificate's subject and mints a self-signed client certificate with that UUID [2]. No account is involved. Later appliances reuse it and need no internet [1].
- **Certificate vs PSK.** The default is that self-signed certificate. The appliance checks only the subject UUID against its ACL, not the signer [2]. Appliances that refuse it need an owner or peer pre-shared key. LocalThings imports one but cannot create one [3]. Every reported way to get the key reads it out of the SmartThings phone app's storage: a local iPhone backup, a patched Android app, or rooted Android. Some routes require re-registering the appliance [3]. The `AC14K_M` CA fallback has not worked on any appliance that refused the automatic certificate [1][3].
- **TCP 8888 models.** Setup asks for a device token. If you leave the field empty, the appliance POSTs a token back to HA on port 8889, but only with Remote Control on and the door closed [1]. The appliance calls back to the address in the request's `Host` header. LocalThings fills that in from the routing table, which in a pod is the pod IP [5]. A pasted token is accepted as a fallback [5].
- Some 8888 washers (`WW9000HE`, `LCD_Washer_14K`) refuse to issue a token while they can reach Samsung. Block their internet first [1].
- That interface speaks only TLS 1.0 and presents an unverifiable certificate. LocalThings relaxes TLS for that one connection only [1].

### 1.3 What breaks with no internet at all

Verified:

- **Keep the appliance registered in SmartThings.** "If you remove an appliance from SmartThings, it resets its network settings the next time it reaches Samsung's servers... This happens even if you block its internet access most of the time" [1].
- **Energy counters.** On the `DA_WM_TP2_20_COMMON` board (`WW80T654ALX`, `DV80T6220LX`), the energy total stops increasing while the appliance cannot reach SmartThings. It resumes after reconnecting. The maintainer closed this as a known limitation [1][10].
- **Clock.** One `NX8100D` range (`TP1X_DA-KS-RANGE-0102X`) gets its time from the SmartThings cloud session. It never queried NTP in packet captures, and it has no writable time resource [11]. LocalThings added a clock sync button for ranges that expose one [11].
- **AI Energy Mode** stopped on a `WW11BB534DAES3` washer after its internet was blocked. A user restored it locally by writing the DRLC resource [12].
- **Push vs polling.** The maintainer cites anecdotes that blocked appliances stop answering OBSERVE subscriptions, so LocalThings falls back to 30 s polling [9]. The SmartThings-Local bridge docs say the same: push is opportunistic "when the appliance has internet", and polling carries it when air-gapped [24].
- **Remote control.** This is a local appliance setting, not a cloud feature. A `DV90DB8845GBU3` dryer with internet blocked accepted writes after Remote Control was pressed on the dryer [8]. Many washers turn Remote Control off after a cycle or when the door opens [14]. Some settings exist only in the cloud, for example the global detergent level on one washer [13].
- **Silent when off.** Some washers stop answering on the LAN a few minutes after powering off, until they are switched on at the machine or from SmartThings [1].
- **Wi-Fi resets while blocked.** One owner reported that an AC indoor unit and a dryer each reset their Wi-Fi within a week of blocking. Both needed re-adding in SmartThings, and the dryer only came back with internet [7]. The issue is open with no follow-up.

### 1.4 Does any Samsung appliance refuse local control or reset after N days?

Verified: I found no documented N-day timer. The only documented reset trigger is removal from SmartThings [1]. Issue #355 is the only report of resets while blocked, n=2, cause unknown [7]. The models that refuse local control in 1.1 refuse it whether or not they have internet.

Inferred: #355 and the energy, clock and DRLC findings point the same way. Samsung firmware treats the cloud session as the normal state. A permanent block is supported by LocalThings, but Samsung does not design for it. Expect occasional re-onboarding.

### 1.5 Firmware risk inside LocalThings' own advice

Verified: the dryer owner in #249 blocked internet to stop Samsung pushing an update that could break local control. The maintainer agreed that blocking is the only sure way [9]. Issue #512 links reports of a September 2026 update that stopped some Samsung Bespoke fridges in Korea from cooling [19][33].

### 1.6 Kubernetes without hostNetwork (affects your setup)

Verified:

- LocalThings' dev `docker-compose.yml` says "host networking is required, DTLS runs over UDP and won't traverse Docker's bridge NAT" [6].
- SmartThings-Local explains why. These OCF stacks answer the first DTLS flight, and the 5683 discovery request, from a different source port than the one dialled. NAT conntrack drops that reply. "Symmetric traffic (DTLS to an already-known port) traverses bridge NAT fine" [23][21].

Inferred:

- A pod behind flannel or iptables masquerade behaves like Docker's bridge. Discovery via 5683 and the probe on 5684 can fail. A sweep that dials the appliance's real DTLS port (49152 to 49160) can still succeed. Expect setup to work for some appliances and not others.
- The 8888 token callback goes to the pod IP and fails. Paste a token instead, or run that one step from a host on the LAN.
- One change fixes this, the WoL problem in Q6 and DHCP discovery: a second, LAN-attached interface on the HA pod, for example Multus with macvlan. With hostNetwork off, that is the closest equivalent.

## Q2. Other local routes for Samsung appliances

Verified:

- **Older appliances on TCP 8888.** LocalThings now covers these itself [1]. `brayStorm/samsung-appliance-token` is the older stand-alone token fetcher. It was last pushed in 2023 [26].
- **OCF local control** is what LocalThings and `smartthings-local` already are [1][20]. The library also ships an MQTT bridge demo, which is useful if HA cannot hold the UDP sessions itself [20][24]. It also documents host networking [23].
- **Hardware, ACs and heat pumps only.** `esphome_samsung_hvac_bus` talks to Samsung HVAC units over the F1/F2 wired bus, both NASA and non-NASA protocols. It was active in November 2026 [25]. This route does not depend on Wi-Fi or the cloud at all.

Inferred: I found no maintained ESPHome or hardware mod for Samsung washers, dryers or fridges. For laundry, LocalThings is the only local route I could find.

## Q3. Bosch / Siemens Home Connect locally

### 3.1 Protocol and keys

Verified:

- Appliances expose a local WebSocket. Two transports exist:
  - TLS-PSK with `ECDHE-PSK-CHACHA20-POLY1305` on HTTPS (dishwasher example).
  - Plain HTTP WebSocket on port 80 with AES-CBC frames. The key is derived from `HMAC(PSK,"ENC")` and authenticated with SHA256-HMAC under `HMAC(PSK,"MAC")` (washer example) [38].
- Profiles for AES devices carry an IV as well as the key. The library switches to the AES socket when it finds one [31].
- **Keys need a Home Connect account once.** `homeconnect-profile-downloader` downloads each appliance's key and feature XML from your account into a ZIP [40]. The vemboy fork can also do the sign-in inside HA ("Option A") [33].
- Re-pairing an appliance in the app changes its key, and you then need a new profile [34].

### 3.2 What works without internet, and what the appliance does

Verified:

- The vemboy fork documents day-to-day operation as "entirely local", working without internet once the profile exists [32]. The original maintainer says it should not need internet but was "never tested long term" [29]. A user reported reads and writes kept working during a 10-minute ISP outage [29].
- `BSH.Common.Setting.AllowBackendConnection` turns the cloud off at the appliance [37]. With it off:
  - The official app works only on the same LAN.
  - All cloud partners stop: voice assistants, HA's cloud integration, Homey.
  - Updates stop.
  - It can only be turned back on over the local connection.
  - Some appliances show an X on their Wi-Fi icon [37].
- The docs suggest both the cloud switch and a router block. The router block "doesn't rely on the appliance respecting its own setting" [33].
- **Do not delete the Home Connect account.** The appliance "may disconnect itself from your Wi-Fi" [33].
- **Clock.** A blocked appliance drifts by a few seconds a day. An HA automation can set it nightly [33][35].
- **Websocket shutdown.** Half-dead sessions, for example from unclean HA restarts, can fill the appliance's session slots. It then refuses local connections for up to 24 hours. Fixes are a power cycle, or waiting with the cloud off [34].
- Washers and dryers may drop off Wi-Fi when powered off. Behaviour varies by model [34].
- Robot vacuums appear cloud-only [33][41].
- Setup needs the appliance online and reachable [34]. Zeroconf discovery is optional, and you can type the IP [27][33].

### 3.3 Remote start

Verified: remote start is an appliance state, `remote-control-start-allowed`. You grant it with a Remote Start button on the panel, often before every program on washers, dryers and dishwashers, or set it to "always allowed" in the app on some ovens [41]. The vemboy fork exposes it as a binary sensor [32].

Inferred: it does not depend on the cloud flag. I found no source that tested remote start with `AllowBackendConnection` off, so test it once on your appliance.

### 3.4 Which integration in late 2026

| Project | Type | Latest release | Activity | Notes |
| --- | --- | --- | --- | --- |
| vemboy200/homeconnect_local_hass | HA custom integration | 1.9.0 stable, 2026-10-12; 2.0.0b7 beta, 2026-11-25 [36] | Commits up to 2026-11-25 | Own MIT library `home-disconnect`, cloud-off switch, clock button, sign-in or profile upload [32][37] |
| chris-mc1/homeconnect_local_hass | HA custom integration, the original | 1.0.6, 2026-09-09 [28] | `dev` branch commits on 2026-11-28 | 542 stars, 135 open issues and PRs. In May 2026 users in #390 complained of no stable release for over 9 months [30] |
| hcpy2-0/hcpy | MQTT bridge, HA add-on | v0.4.12, 2026-10-01 [39] | Slower | Needs MQTT. Runs as its own container [38] |
| openHAB Home Connect Direct | openHAB binding | Merged 2026-06-19 [41] | Active | Not for HA. Same profile downloader [41] |
| paviro/homeconnect_local_hass | Fork | none | Last push 2026-08-03 [67] | Stale |

Recommendation: vemboy200 stable. Upload a profile ZIP from the downloader (Option B). The key download then happens on a laptop, and the HA pod never talks to BSH. The fork's own docs say it uses AI assistance in development [32]. That is not a problem, but pin versions and read the changelogs.

## Q4. Firmware updates while blocked

Verified:

- **Samsung TV.** Samsung documents a USB update: download the firmware from the Samsung Download Center for your model code, unzip it to the root of an empty FAT32 stick, then choose Settings > Support > Software Update > Update Now [43]. That is fully offline. Auto Update turns on when you accept the Smart Hub terms [43].
- **Samsung TV OTA domains**, from community reports. Blocking `otn.samsungcloudcdn.com`, `otnprd*.samsungcloudsolution.net` or `www.samsungotn.net` breaks OTA updates [49][50]. One report says `samsungotn.net` broke the update check on a `UE65RU7455` [51].
- **Bosch.** The appliance looks for updates at regular intervals and asks for confirmation on its own panel before installing [42]. With the cloud off it gets none [37]. The vemboy docs suggest re-enabling the cloud, or lifting the router block, for 1 to 2 days every 1 to 3 months [33].
- **Samsung appliances.** I found no Samsung documentation of a local or USB update path for Wi-Fi appliances. The fridge incident reports describe the update arriving through SmartThings [19][33].

Inferred:

- Samsung appliance firmware arrives only through the SmartThings cloud session. A temporary allow window works the same way as for Bosch: lift the router block for a day or two, with the appliance still registered. Updates can also break LocalThings support. Samsung has never documented this local protocol.
- **Safety of never updating.**
  - With no inbound path from the internet, an unpatched appliance is exposed only to LAN devices. The Bosch protocol uses TLS-PSK or AES with HMAC and a per-appliance key [38].
  - The Samsung 8888 interface uses TLS 1.0 [1].
  - The bigger risk for appliances is functional: control-board bug fixes you never get.
  - For the TV, streaming apps can drop support for old firmware. So keep TV updates on (OTA or USB), even though appliances stay frozen.

## Q5. Blocking design

### 5.1 Domains and hosts

Verified:

- **SmartThings and Samsung IoT cloud:** `samsungiotcloud.com`, including `connect-v2.samsungiotcloud.com`, which LocalThings itself contacts [2]; `smartthings.com`; `samsungiots.com` [53][54]. A filter-list issue reports that `samsungiotcloud.com` and `smartthings.com` are needed for remote control of Samsung appliances [53].
- **TV ACR, ads and telemetry** in the Perflyst SmartTV list [44]:
  - `samsungacr.com` and `log-*.samsungacr.com`, `log-ingestion*.samsungacr.com`
  - `samsungads.com`, `ads.samsungads.com`
  - `samsungadhub.com`
  - `prderrordumphsm.samsungcloudsolution.com`
  - `musicid.samsungcloudsolution.com`
  - the `*pu.samsungelectronics.com` hosts
  - `notice*.samsungcloudsolution.com`
  The list's header version is dated July 2023, but the file was last committed in September 2026 [44].
- **Do not block these on the TV.** Each one has community reports of breakage:
  - `osb-apps-v2.samsungqbe.com` and `osb-apps.samsungqbe.com`: blocking breaks the Apps store with "Server down for maintenance", and app updates [45][46].
  - `cdn.samsungcloudsolution.com` and `time.samsungcloudsolution.com`: blocking makes the TV drop Wi-Fi or YouTube hang [47].
  - `gpm.samsungqbe.com`: blocking breaks HbbTV and causes connection problems [48].
  - `osb-ussvc.samsungqbe.com`: blocking breaks the TV Plus app [50].
  - The OTA hosts in Q4, if you want OTA updates [49][50].
  - A bare `samsungcloudsolution.com` entry: blocking it broke YouTube on a Q6F [52]. Pi-hole matches plain entries exactly, so a bare apex entry there blocks only the apex. Resolvers that do suffix matching block every subdomain [47][55].
- **Pi-hole matching.** Plain list entries match exactly. `||example.com^` entries in a subscribed list match the domain and all subdomains [55]. Groups can apply lists to specific clients [55].
- **Bosch.** The account and profile endpoints are `api.home-connect.com`, `*.services.home-connect.com` and `prod.reu.rest.homeconnectegw.com` [38][40]. I did not find a primary source for the hostnames the appliance itself keeps open.

Inferred:

- Blocking `samsungiotcloud.com`, `smartthings.com` and `samsungiots.com` for the TV only stops its SmartThings features. Netflix and YouTube do not use them, and neither does HA's local `samsungtv` WebSocket. I found no test of this exact combination on a 2022 TV. Check the Pi-hole query log for a week.
- For appliances and Bosch, do not rely on DNS at all. Block by device at the router, so unknown or hardcoded hosts do not matter.

### 5.2 Devices that ignore the LAN DNS

Verified:

- TP-Link documents handing out Pi-hole as the DHCP DNS server on Archer routers [58].
- I found no DNS redirect or port 53 NAT feature in TP-Link's Archer FAQs for Access Control, Parental Controls or DNS [56][57][58].

Inferred:

- With a stock Archer you cannot force a hardcoded-DNS or DoH client onto Pi-hole. You can only detect it: the TV gets no entries in the Pi-hole query log, yet streams fine. For appliances and Bosch this does not matter, because their internet is cut entirely.
- If the TV turns out to bypass DNS, the fixes are:
  - OpenWrt on a supported Archer model.
  - A separate firewall in front of the TV.
  - Accept the TV's own privacy switches as the remaining control. Samsung calls ACR "Viewing Information Services", under Settings > Support > Terms & Privacy [69, secondary source].

### 5.3 TP-Link Archer features

Verified:

- **Parental Controls** restrict internet access per profile. Pause cuts internet access for every device in the profile immediately, until you un-pause it. Devices are picked by MAC, so private (randomised) MAC must be off on that client [56].
- **Access Control** lets you "choose which devices can and cannot connect to your network", wired and wireless. Deny List blocks the device from your network [57]. That would also cut HA's access to it, so it is the wrong tool here.
- **IoT Network.** A TP-Link Archer AX55 firmware note says "Added IoT network feature". I saw it only in a search-result snippet of the download page [70]. It is a separate SSID for smart devices. I did not find TP-Link documentation saying it blocks internet. Not needed for this design.

Inferred:

- Parental Controls act on WAN-bound traffic. LAN traffic between the appliance and the HA node does not pass that filter. Verify once by pausing a device and checking that HA still reads it.
- If IPv6 is enabled on the LAN, test that a paused device has no IPv6 internet path either.

## Q6. Samsung TV power-on from a pod without hostNetwork

Verified:

- Home Assistant's `samsungtv` no longer sends Wake-on-LAN by itself. It was deprecated in January 2026 and removed in PR #182771, merged 2026-09-22 [60][61]. Power-on now comes only from a "Device is requested to turn on" automation, for example one that calls `wake_on_lan.send_magic_packet` [59].
- `wake_on_lan` accepts `broadcast_address` and `broadcast_port`. The default is `255.255.255.255` [62].
- Linux forwards a directed broadcast only when `net.ipv4.conf.all.bc_forwarding` and the input interface's `bc_forwarding` are both 1. The default is 0 [63].
- Wi-Fi wake needs the TV's "Power On with Mobile" setting [4].
- ESPHome has a `wake_on_lan` button that sends the magic packet from the ESP on the LAN [64].
- HA's `hdmi_cec` can reach a pyCEC TCP server on a Pi through `host:` [65].

Options, all inferred unless marked:

| Code | Option | Effort | Notes |
| --- | --- | --- | --- |
| W1 | Small relay with hostNetwork, for example `socat -u UDP-RECV:9999 UDP-DATAGRAM:<lan-broadcast>:9,broadcast`, pinned to one node. HA sends `wake_on_lan` with `broadcast_address` set to that node's IP and port 9999. | Low | Keeps HA's pod unprivileged. One extra Deployment. Untested. |
| W2 | ESPHome board with a `wake_on_lan` button [64]. HA presses it over the ESPHome API by IP. | Low | No cluster changes. Needs a spare ESP. |
| W3 | Directed broadcast from the pod (`broadcast_address: <lan>.255`) with `bc_forwarding=1` on the node [63]. | Medium | A node sysctl. Depends on the CNI path, so test it. |
| W4 | Multus with macvlan, giving the HA pod a LAN interface. | Medium | Also fixes the UDP NAT problem in Q1.6. Most change. |
| W5 | CEC over pyCEC on a Pi connected to the TV [65]. | Medium | Works with the TV fully off and with Wi-Fi standby off. Extra hardware. |

Wire the TV with Ethernet if you can. Turn on "Power On with Mobile" in any case [4].

---

## Recommended setup

**A1. Inventory before committing.** For each Samsung appliance, add it in LocalThings and note which interface it uses: certificate, PSK, 8888 or none [1][21]. Models with none or PSK-only stay on SmartThings or stay dumb. Do not remove them from SmartThings to "start fresh" [1].

**A2. Router.**
1. Give every appliance, the Bosch, the TV, the HA nodes and the Pi-hole a fixed IP through DHCP address reservation.
2. Hand out Pi-hole as the DHCP DNS [58].
3. Create one Parental Controls profile, "No internet", holding all Samsung appliances and the Bosch, and set it to Pause [56].
4. Do not use Access Control for this [57].
5. Check that HA still reaches a paused device. If IPv6 is on, check there is no IPv6 internet path.

**A3. Samsung appliances.**
1. Install LocalThings.
2. Allow one egress from the HA pod to `connect-v2.samsungiotcloud.com:443` for the first setup only [2].
3. Add appliances by IP while they still have internet, then pause them.
4. Keep them registered in SmartThings [1].
5. Accept the losses: energy totals on some laundry boards, cloud-set clocks, AI Energy Mode (DRLC workaround in [12]), and polling instead of push [10][11][9].
6. For 8888 models, block internet first if it is a `WW9000HE` [1], and paste the token if the callback cannot reach the pod [5].

**A4. Bosch.**
1. Run `homeconnect-profile-downloader` once on a laptop [40].
2. Install the vemboy200 fork's stable release and upload the ZIP. Enter the IP by hand [33].
3. Turn off "Allow Cloud Connection" in HA [37], then pause the device at the router [33].
4. Add the nightly clock automation [35].
5. Do not delete the Home Connect account [33].
6. Test remote start once with the cloud off.

**A5. TV.**
1. Use HA core `samsungtv` for control.
2. In Pi-hole, create a "tv" group for the TV's IP only [55]. Subscribe it to a short list:
   - `||samsungacr.com^`
   - `||samsungads.com^`
   - `||samsungadhub.com^`
   - `||samsungiotcloud.com^`
   - `||smartthings.com^`
   - `||samsungiots.com^`
   - the Perflyst telemetry hosts from 5.1 [44]
3. Add allowlist entries for `osb-apps*.samsungqbe.com`, `osb-*svc.samsungqbe.com`, `gpm.samsungqbe.com`, `cdn.samsungcloudsolution.com`, `time.samsungcloudsolution.com` and the OTA hosts [45][46][47][48][49][50].
4. Turn off Viewing Information Services and the ad options on the TV as well [69].
5. Watch the query log for a week to confirm the TV uses Pi-hole.

**A6. TV power-on.** Create the turn-on automation [59]. Use W1, the hostNetwork socat relay, or W2, the ESPHome button. Turn on "Power On with Mobile" [4].

**A7. Updates.**
1. TV: leave OTA on, or update by USB from the Samsung Download Center every few months [43].
2. Bosch: lift the router pause and enable the cloud for 1 to 2 days per quarter, and confirm the install on the panel [33][42].
3. Samsung appliances: update only on purpose, with the same short window, and only after the LocalThings issue tracker shows no breakage for that firmware. A window also lets energy and clocks catch up [10][11].

**A8. If LocalThings setup fails from the pod** because of UDP replies on a different source port [23], move to W4: Multus with macvlan on the HA pod. That also solves the TV wake. Do this before you consider hostNetwork.

### Risks

- **R1.** A Samsung appliance resets Wi-Fi while blocked [7]. You then re-onboard it in SmartThings with internet allowed, and maybe re-add it in LocalThings.
- **R2.** A Samsung firmware update, during an allow window, removes or changes the local OCF interface. Nothing promises it stays.
- **R3.** A Bosch websocket shutdown after unclean HA restarts. Use graceful pod termination and fix it with a power cycle [34].
- **R4.** The TV bypasses Pi-hole and the Archer cannot force it [58].
- **R5.** Assigning the wrong MAC in Parental Controls blocks a phone instead of an appliance [56].

---

## Sources

1. LocalThings README, commit `d2d8339`, 2026-11-26. https://github.com/mbillow/localthings/blob/main/README.md
2. LocalThings `config_flow.py`, `_fetch_samsung_uuid`, `_mint_self_signed`. https://github.com/mbillow/localthings/blob/main/custom_components/localthings/config_flow.py
3. LocalThings credential acquisition. https://github.com/mbillow/localthings/blob/main/docs/credential-acquisition.md
4. LocalThings Samsung TV notes. https://github.com/mbillow/localthings/blob/main/docs/samsung-tv.md
5. LocalThings `legacy_http_token.py`. https://github.com/mbillow/localthings/blob/main/custom_components/localthings/legacy_http_token.py
6. LocalThings `docker-compose.yml`. https://github.com/mbillow/localthings/blob/main/docker-compose.yml
7. LocalThings #355, devices reset when blocked. https://github.com/mbillow/localthings/issues/355
8. LocalThings #484, dryer local control with internet blocked. https://github.com/mbillow/localthings/issues/484
9. LocalThings #249, blocking web access, OBSERVE fallback. https://github.com/mbillow/localthings/issues/249
10. LocalThings #668, energy stuck without SmartThings. https://github.com/mbillow/localthings/issues/668
11. LocalThings #470, range clock from the cloud session. https://github.com/mbillow/localthings/issues/470
12. LocalThings #946, AI Energy Mode via DRLC. https://github.com/mbillow/localthings/issues/946
13. LocalThings #54, cloud-only washer settings. https://github.com/mbillow/localthings/issues/54
14. LocalThings #645, remote control turns itself off. https://github.com/mbillow/localthings/issues/645
15. LocalThings #887, Family Hub with no local interface. https://github.com/mbillow/localthings/issues/887
16. LocalThings #864, dishwasher with no local interface. https://github.com/mbillow/localthings/issues/864
17. LocalThings #944, TP1X_REF_21K silent after HelloVerifyRequest. https://github.com/mbillow/localthings/issues/944
18. LocalThings #852, washer drops the certificate handshake. https://github.com/mbillow/localthings/issues/852
19. LocalThings #512, faulty fridge firmware in Korea. https://github.com/mbillow/localthings/issues/512
20. SmartThings-Local README, commit `37a2035`, 2026-11-13. https://github.com/QuiteYellow/SmartThings-Local
21. SmartThings-Local appliance compatibility. https://github.com/QuiteYellow/SmartThings-Local/blob/main/docs/appliance-compatibility.md
22. SmartThings-Local OCF-PKI laundry findings. https://github.com/QuiteYellow/SmartThings-Local/blob/main/docs/ocf-pki-laundry.md
23. SmartThings-Local `mqtt_demo/docker-compose.yml`, NAT and host networking notes. https://github.com/QuiteYellow/SmartThings-Local/blob/main/mqtt_demo/docker-compose.yml
24. SmartThings-Local bridge demo. https://github.com/QuiteYellow/SmartThings-Local/blob/main/docs/bridge-demo.md
25. esphome_samsung_hvac_bus. https://github.com/omerfaruk-aran/esphome_samsung_hvac_bus
26. samsung-appliance-token. https://github.com/brayStorm/samsung-appliance-token
27. chris-mc1/homeconnect_local_hass README and manifest. https://github.com/chris-mc1/homeconnect_local_hass
28. chris-mc1 releases. https://github.com/chris-mc1/homeconnect_local_hass/releases
29. chris-mc1 #470, blocking internet after adoption. https://github.com/chris-mc1/homeconnect_local_hass/issues/470
30. chris-mc1 #390, maintenance status. https://github.com/chris-mc1/homeconnect_local_hass/issues/390
31. chris-mc1 #502, AES appliance handshake log. https://github.com/chris-mc1/homeconnect_local_hass/issues/502
32. vemboy200/homeconnect_local_hass README. https://github.com/vemboy200/homeconnect_local_hass
33. vemboy200 getting started. https://github.com/vemboy200/homeconnect_local_hass/blob/main/docs/integration/getting-started.md
34. vemboy200 support and troubleshooting. https://github.com/vemboy200/homeconnect_local_hass/blob/main/docs/integration/support-and-troubleshooting.md
35. vemboy200 automation examples, clock without internet. https://github.com/vemboy200/homeconnect_local_hass/blob/main/docs/integration/use-cases-and-automation-examples.md
36. vemboy200 releases. https://github.com/vemboy200/homeconnect_local_hass/releases
37. home-disconnect README, "Disconnecting from the cloud". https://github.com/vemboy200/home-disconnect
38. hcpy README. https://github.com/hcpy2-0/hcpy
39. hcpy releases. https://github.com/hcpy2-0/hcpy/releases
40. homeconnect-profile-downloader README. https://github.com/bruestel/homeconnect-profile-downloader
41. openHAB Home Connect Direct binding README. https://github.com/openhab/openhab-addons/blob/main/bundles/org.openhab.binding.homeconnectdirect/README.md
42. Bosch manual, installing the Home Connect software update. https://media3.bosch-home.com/Documents/9001556820/en-GB/436022667.html
43. Samsung US support, update the software on your Samsung smart TV. https://www.samsung.com/us/support/answer/ANS00062224/
44. Perflyst SmartTV.txt. https://github.com/Perflyst/PiHoleBlocklist/blob/master/SmartTV.txt
45. Perflyst #150, `osb-apps-v2.samsungqbe.com`. https://github.com/Perflyst/PiHoleBlocklist/issues/150
46. Perflyst #144, Apps menu. https://github.com/Perflyst/PiHoleBlocklist/issues/144
47. Perflyst #142, loss of network, Pi-hole exact matching. https://github.com/Perflyst/PiHoleBlocklist/issues/142
48. Perflyst #82, app support, `gpm.samsungqbe.com`. https://github.com/Perflyst/PiHoleBlocklist/issues/82
49. Perflyst #60, `otn.samsungcloudcdn.com`. https://github.com/Perflyst/PiHoleBlocklist/issues/60
50. Perflyst #49, TV Plus and OTA domains. https://github.com/Perflyst/PiHoleBlocklist/issues/49
51. Perflyst #27, entries that break updates. https://github.com/Perflyst/PiHoleBlocklist/issues/27
52. Perflyst #42, YouTube on Q6F. https://github.com/Perflyst/PiHoleBlocklist/issues/42
53. Re-filter-lists #353, Samsung remote control domains. https://github.com/1andrevich/Re-filter-lists/issues/353
54. v2fly domain-list-community, Samsung. https://github.com/v2fly/domain-list-community/blob/master/data/samsung
55. Pi-hole domain database, ABP entries, priorities and groups. https://docs.pi-hole.net/database/domain-database/
56. TP-Link FAQ 1531, Parental Controls. https://www.tp-link.com/us/support/faq/1531/
57. TP-Link FAQ 1535, Access Control. https://www.tp-link.com/us/support/faq/1535/
58. TP-Link FAQ 3230, Pi-hole DNS on TP-Link routers. https://www.tp-link.com/us/support/faq/3230/
59. Home Assistant Samsung Smart TV docs, turn on action. https://www.home-assistant.io/integrations/samsungtv/
60. Home Assistant core PR #158740, deprecate implicit WoL. https://github.com/home-assistant/core/pull/158740
61. Home Assistant core PR #182771, remove deprecated WoL. https://github.com/home-assistant/core/pull/182771
62. Home Assistant Wake on LAN docs. https://www.home-assistant.io/integrations/wake_on_lan/
63. Linux kernel ip-sysctl, `bc_forwarding`. https://docs.kernel.org/networking/ip-sysctl.html
64. ESPHome Wake-on-LAN button. https://esphome.io/components/button/wake_on_lan/
65. Home Assistant HDMI-CEC docs, pyCEC over TCP. https://www.home-assistant.io/integrations/hdmi_cec/
66. vemboy200 emulated cloud setup idea, not used for recommendations. https://github.com/vemboy200/homeconnect_local_hass/blob/main/docs/development/emulated-cloud-setup.md
67. paviro/homeconnect_local_hass, repository metadata. https://github.com/paviro/homeconnect_local_hass
68. Ars Technica report linked from LocalThings #512, not read directly. https://arstechnica.com/gadgets/2026/09/owners-mourn-spoiled-food-after-firmware-update-bricks-samsung-smart-fridges/
69. Proton VPN, disabling smart TV ACR. Secondary source, used only for menu names. https://protonvpn.com/blog/automatic-content-recognition
70. TP-Link Archer AX55 download page, firmware notes. Seen as a search snippet only, not read in full. https://www.omadanetworks.com/th/support/download/archer-ax55/
