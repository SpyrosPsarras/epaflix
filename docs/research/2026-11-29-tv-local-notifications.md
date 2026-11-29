# Local pop-up notifications on a Samsung QE65Q80B (2022, Tizen 6.5)

Goal: Home Assistant on the LAN shows a small text pop-up on the TV over live TV, HDMI, Netflix or YouTube, without stopping playback and without Samsung cloud or SmartThings.

Method: web and source-code research only. Nothing on the LAN was touched. I read the TizenBrew and TizenTube source, Samsung's open-source Tizen web runtime (`wrtjs`) on git.tizen.org, Samsung developer docs, TizenFX, and community repositories. I also did a string search in Samsung's public Tizen 7.0 TV emulator image, without running it. Commits read: TizenBrew `14760a3`, TizenTube `f99945a`, wrtjs `accepted/tizen_6.5_unified` at `d1ebd3f`.

Labels: **Verified** means I read it in the cited source. **Inferred** means my conclusion from verified facts. **Claimed** means a third party says so and I could not check it.

## Tested on the TV, 2026-11-29

The research verdict below did not hold on this TV. On the QE65Q80BATXXC (Tizen 6.5):

- `webapis.postPlainNotification` exists in both service runtimes and returns no error, but it draws nothing. We tried it from a TizenBrew module service (60+ calls) and from `LarsNorgaard/samsung-tv-notify` at commit `18c351a`, a `.wgt` that declares `http://tizen.org/privilege/notification`, installed with Apps2Samsung 3.3.1 and the owner's Samsung public certificate. We sent from the home screen, over a playing Jellyfin video, right after the app opened, and after a TV restart. None of it showed. One early "shown" report turned out to be wrong.
- The TV's notification settings (the cog in the notification list) list only SmartThings and Samsung Promotion as sources, and "Select All" was already on. Apps cannot add themselves to that list.
- This matches the report in [46] of a Samsung monitor where the call returns no error and nothing appears.
- What works locally: the Jellyfin server's `POST /Sessions/{id}/Message` (`Header`, `Text`, `TimeoutMs`) to the "Jellyfin for Tizen" session shows a message over a playing video, and playback continues. It shows only while Jellyfin is in front. Sent from the TV home screen, it does not appear.
- Still open: a native Tizen .NET (NUI) app with a `Notification`-type window (O3, `als7294/overscreen`). It is the only remaining route to pop-ups over every app.

## Verdict

There is a supported-in-practice way to do this, and it is small. Samsung's own Tizen web runtime gives every web app's background service a function `webapis.postPlainNotification(title, message, seconds)`. It posts the TV's native notification banner over whatever is on screen. Samsung added it in November 2020, and it is in the Tizen 6.0, 6.5 and 7.0 source branches. It is not in Samsung's public docs. Two independent community projects use it from Home Assistant and report that playback continues, but both tested on 2023 TVs running Tizen 9, not on a 2022 Tizen 6.5 set.

Routes, best first:

| # | Route | Shows over Netflix/YouTube/HDMI | Effort | Risk |
|---|---|---|---|---|
| O1 | Own `.wgt` with a background service: HTTP listener on the LAN, calls `webapis.postPlainNotification`. HA calls it with `rest_command`, or use the existing `samsung-tv-notify` integration. | Yes (claimed on Tizen 9; code present in Tizen 6.5 source) | Low, a few hours | Low. Text only. The service must be started once after each TV boot by launching the app, which briefly takes the screen. Installing from a PC needs Host PC IP set to the PC, which conflicts with TizenBrew's `127.0.0.1` |
| O2 | Same call from a TizenBrew module service (`serviceFile`), started through TizenBrew's auto-launch service list | Yes, if the call works inside TizenBrew's package | Very low to try | Medium. TizenBrew's `config.xml` lacks the `notification` privilege and I could not see whether the native side checks it. Module code is fetched from jsDelivr at start, so not fully local |
| O3 | Native Tizen .NET (NUI) app that opens a transparent, non-focusable window of type `Notification` (privilege `window.priority.set`) | Yes (claimed on a 2025 Tizen 9 TV) | Medium to high: C#, Tizen .NET workload, `.tpk` signing | Medium. APIs exist in TizenFX API 9 (Tizen 6.5), but nobody reports it on a 2022 TV. Allows images and styling |
| O4 | Own viewer app: live TV or HDMI drawn behind the app's HTML with `tizen.tvwindow` (`BEHIND`), toasts in HTML. For YouTube, a TizenTube toast inside TizenBrew | Only for TV/HDMI watched inside that app, or YouTube inside TizenBrew | Medium | Low, but does not cover native Netflix or the native YouTube app |

Recommendation: try O1 first. Before writing anything, O2 is the quickest test of whether `postPlainNotification` works on this firmware. Keep O3 as the upgrade if you want styled pop-ups with icons.

Dead ends for this TV: `tizen.notification`, the 8001/8002 remote API, Smart View channels, the port 1516 JSON-RPC, CEC OSD strings, AirPlay, and Matter. Details are in Q3.

## Q1. Can a user-installed app draw over other apps?

### Web apps (`.wgt`)

- **Verified.** When the user switches to another app or source, a TV web app's JavaScript is paused and the app hides [18]. A foreground web page cannot stay on top of Netflix.
- **Verified.** The TV list of Tizen Web Device APIs has no Notification API [19]. Samsung's own commit adding `postPlainNotification` says: "Global notification webapis is not included in TV platform" [13]. The Samsung Product API list (`webapis.*`) has no toast or popup API [20].
- **Verified.** `webapis.postPlainNotification(title, message, timeout)` exists in the background service runtime, not in the page. Commit `4f25f94b` (26 Nov 2020, "[Service] Support simple notification popup") adds it to `wrt_app/service/device_api_router.ts`, with a default timeout of 10 s [13]. It is present in the `accepted/tizen_6.0_unified`, `accepted/tizen_6.5_unified` and `accepted/tizen_7.0_unified` branches [14]. The service runner builds this object before it `require`s the app's service file and calls `onStart` [15]. Samsung's own "device home" service in the same repo calls it to show a PIN code [16].
- **Verified.** The public Tizen 7.0 TV emulator image contains the same `postPlainNotification` wiring in its runtime [17]. A third-party static analysis of the Tizen 10 emulator image lists it too [51].
- **Inferred.** A 2022 TV runs the 6.5 branch, so the function should exist there. Whether the native side draws the banner on this exact firmware is untested.
- **Claimed.** Two projects call it from a service and report a banner top right, over the running app, with playback continuing: `LarsNorgaard/samsung-tv-notify` on an S95C (2023) with Tizen 9.0 [45], and `mclaudiopt/tv-notification-center` on a Q70C with Tizen 9.0 [46]. The second notes that on one Samsung monitor the call returned no error but nothing appeared [46]. Both declare `http://tizen.org/privilege/notification` [45][46].
- **Verified.** A web service can listen on the LAN. TizenTube's service calls `app.listen(8085)` without a host, so it binds all interfaces [11]. The `samsung-tv-notify` service binds `0.0.0.0:8099` [45].
- **Claimed.** A service starts only when its app is launched. `samsung-tv-notify` launches the app through `POST http://<tv>:8001/api/v2/applications/<appId>`, which shows a dark screen for about half a second [45]. If that happens during Netflix, Netflix loses focus (inferred). Start it right after the TV turns on instead.
- **Verified.** Smart Hub Preview content appears only when the user hovers the app tile in the launcher [57]. It is not an overlay.

### Privilege levels and certificates

- **Verified.** Tizen has public, partner and platform levels. Partner needs a partner-signed certificate, platform needs a vendor certificate [23].
- **Verified.** Samsung says you can test partner-level privileges by creating a partner-level distributor certificate tied to the device DUID. Publishing needs Seller Office partner membership [22][24]. A Stack Overflow answer describes selecting "Partner" in Certificate Manager for one's own TV [25].
- **Verified.** The TV privileges Samsung documents for web apps (`tv.window`, `tv.display`, `tv.inputdevice`, `productinfo`, `network.public` and others) include none that draws over other apps [21].
- **Inferred.** A partner certificate does not unlock a documented overlay for web apps. `postPlainNotification` and `window.priority.set` are not partner-level in the sources I found.

### Native apps (Tizen .NET, NUI)

- **Verified.** Upstream Tizen lists `http://tizen.org/privilege/window.priority.set` as **public**: "The application can appear on top of other windows and screens" [29]. The NUI guide shows a `Notification` window posted for a set time with that privilege [30].
- **Verified.** TizenFX API 9 is Tizen 6.5 [31]. Its `Window` class already has `Type`, `SetNotificationLevel`, `SetAcceptFocus`, `SetOpaqueState` and `SetTransparency` [32].
- **Claimed.** `als7294/overscreen` draws image pop-ups over Hulu and the native YouTube app with a NUI window of type `Notification`, transparent, non-focusable, notification level `Base`. It reports video, audio and remote control keep working. Tested on a UN50U8000F (2025, Tizen 9.0). Its manifest targets API 9.0 with `net6.0-tizen8.0` [47].
- **Claimed.** On a rooted Tizen 9 TV, Samsung's own notification UI `com.samsung.tv.notification-app` is a .NET app with privileges `notification` and `window.priority.set` [46].
- **Unknown.** Whether a 2022 TV accepts a self-signed `.tpk` with `window.priority.set`, and which .NET runtime it ships. Samsung's .NET TV page still describes Xamarin.Forms and TizenFX, nothing about NUI windows [33].

### TV window (PiP) inside your own app

- **Verified.** `tizen.tvwindow.show(..., 'MAIN', 'BEHIND')` puts TV or HDMI video behind the app's HTML, so HTML can overlay it. Privilege `tv.window` is public. Samsung says all TVs since 2016 support PiP overlays [26][27][28].
- **Claimed.** `antblu/tizen-overlay` uses this for a text overlay over a live input on a Samsung monitor [48]. Vetro's TV tuner draws its own banners this way [49].
- **Inferred.** This only works while the user watches TV or HDMI inside your app. It cannot sit over native Netflix or YouTube.

## Q2. TizenBrew

- **Verified.** Modules are npm packages or GitHub repos. TizenBrew fetches `package.json`, the injected script and the service file from `https://cdn.jsdelivr.net/<npm|gh>/<name>/...` [4][3][5]. The module manager adds `npm/<name>` or `gh/<user>/<repo>` [6].
- **Verified.** Package types: `app` (a page served through TizenBrew's proxy on `127.0.0.1:8081`) and `mods` (a `websiteURL` plus a script to inject). Either can have a `serviceFile` [8][4].
- **Verified.** A module service runs in TizenBrew's own Node service through `vm.runInContext`. The sandbox copies every property of `global` except a short deny list, then adds `require` and `tizen` [3]. So a service can `require('http')` or `express` and do what any service of the TizenBrew package can.
- **Verified.** A module service can expose a LAN port. TizenTube's service is a DIAL server on port 8085, Express with CORS `*` [11]. TizenTube's `websiteURL` points YouTube at `http://localhost:8085/dial/apps/YouTube` [10].
- **Inferred.** Because the runtime sets `global.webapis` before the service file loads [15], and the sandbox copies `global`, a TizenBrew module service should see `webapis.postPlainNotification`. TizenBrew's package declares `internet`, `network.public`, `tv.inputdevice`, `recorder`, `mediacapture`, `unlimitedstorage` and `application.launch`, but not `notification` [7]. If the native side checks that privilege, the call fails inside TizenBrew. Then O1 with your own package is needed, or a TizenBrew fork with the privilege added.
- **Verified.** TizenBrew auto-starts listed module services when its own service starts (`autoLaunchServiceList`) [2].
- **Verified.** Script injection only reaches TizenBrew's own window. The service relaunches TizenBrew in debug mode over sdb (`shell:0 debug <pkg>.TizenBrewStandalone`) and attaches the Chrome DevTools protocol to it [2][5]. The UI then sets `location.href` to the module's page [6]. It cannot inject into an app that is already in the foreground.
- **Verified.** Before the "nextgen" rewrite (merged 3 Feb 2025), a `mods` module could set `tizenAppId`, and TizenBrew debug-launched that other app to inject into it [9]. The current code stores `tizenAppId` but never uses it, and `isAnotherApp` is always false [2][5]. Even the old feature launched the app; it did not attach to a running one.
- **Verified.** TizenTube can show a YouTube toast with `openPopupAction` and `overlayToastRenderer` [12]. That works only while YouTube runs inside TizenBrew.
- **Verified.** In the npm `keywords:tizenbrew` list (75 packages) I found no module that shows notifications over other apps [55]. `JoeConyers/tizenbrew-homeassistant` opens a Home Assistant page inside TizenBrew, not an overlay [56].

## Q3. Other local routes

- **8001/8002 remote API. Verified.** Three widely used libraries use these method names: `ms.remote.control`, `ms.channel.emit`, `ms.channel.connect`, `ms.application.start/get`, `ed.apps.launch`, `ed.installedApp.get`, `ed.edenTV.update`, `ms.remote.imeStart/imeEnd`, `ms.remote.touchEnable/touchDisable`, `ms.voiceApp.hide` [35]. None displays text. I found no evidence of a hidden message method.
- **Smart View / multiscreen channels. Verified.** Messages on `ws://tv:8001/api/v2/channels/<id>` go to a TV receiver app that called `msf.local()` and `channel.connect()` [34]. That page must be running, and a hidden page is paused [18]. Inferred: no gain over O1.
- **Port 1516 JSON-RPC. Verified.** The clean-room `py-samsungtv` client implements power, input, volume, picture, sound, channel, remote keys and art mode, with no message or OSD method [36].
- **SmartThings notification on TV. Verified.** Samsung documents TV notifications for SmartThings devices, configured in the TV's SmartThings app [42]. Claimed: a rooted Tizen 9 TV shows `com.samsung.tv.notification-app` and `com.samsung.tv.notification-serviceapp` as the renderer, with `webappservice` posting on behalf of web apps [46]. So O1 likely ends up in the same banner. The SmartThings trigger path is out of scope here. An HA integration issue found no SmartThings API to send TV text [43].
- **Legacy MessageBox. Verified.** The UPnP MessageBoxService was reported working on a B-series TV [44]. You already confirmed it is absent.
- **HDMI-CEC `<Set OSD String>` (0x64). Verified.** The opcode exists, and CEC 2.0 has a feature flag `CEC_OP_FEAT_DEV_HAS_SET_OSD_STRING` (0x20) that a TV can report [37][38]. libcec sends it unless the target reported it unsupported [39]. I found no source showing Samsung TVs display it. It would also need a CEC device on an HDMI port. A cheap check with a Raspberry Pi: read the TV's reported features with `cec-ctl`.
- **AirPlay (7000). Verified.** AirPlay photos are JPEGs sent with a PUT and shown at once [40]. Inferred: on the TV this is a full-screen photo in the AirPlay player, the same problem as the rejected DLNA image.
- **Matter. Verified.** Matter has a `Messages` cluster (0x0097) for showing messages on a device [41]. I found no evidence a 2022 Samsung TV exposes it. Its built-in hub acts as a controller.
- **Bixby and voice.** I found no local interface for it.
- **Root. Claimed.** Vetro uses `chris-ritsen/samsung-tv-root` and reports root on 2022 models on firmware 1720.7, with failures on 1722.0 and 1722.1 [49][50]. Root removes all limits but depends on firmware and is the highest risk. Root is not needed for O1 to O3.

## Q4. Community projects with a local toast on 2018+ Tizen TVs

| Project | How | Tested on | Source |
|---|---|---|---|
| `LarsNorgaard/samsung-tv-notify` | `.wgt` service on port 8099 calls `webapis.postPlainNotification`. HA custom integration with a `notify` entity. No auth on the TV endpoint | S95C (2023), Tizen 9.0 firmware 2220, HA 2026.10 | [45] |
| `mclaudiopt/tv-notification-center` | Native banner through the same call from a companion `.wgt` service, plus a glass bar overlay drawn by a Vetro plugin with root | Q70C, Tizen 9.0. Tizen 6.5 untested | [46] |
| `als7294/overscreen` | Native .NET NUI `Notification` window, UDP trigger, image pop-ups. Falls back to the text banner | UN50U8000F (2025), Tizen 9.0 | [47] |
| `antblu/tizen-overlay` | `tvwindow` `BEHIND` plus HTML, only inside its own app | Odyssey G65B monitor | [48] |
| Android TV tools (PiPup, TvOverlay, HA `nfandroidtv`) | Android overlay apps | Android TV only, not Tizen | [54] |

All four Tizen projects date from October to November 2026 and have 0 to 1 GitHub stars. The `samsung-tv-notify` README says it was built with AI. Read their code before installing.

## Q5. Guesses for unknown ports (all guesses)

| Port | Guess | Basis |
|---|---|---|
| 8085 | TizenTube's DIAL server, running in TizenBrew's service | TizenTube `PORT = 8085`, Express with CORS `*`, DIAL under `/dial`, so `/` returns 404 [11]. Strong match |
| 8123 | Background service of a Jellyfin build patched by Apps2Samsung (YouTube trailer fix) | Apps2Samsung's patch listens on `0.0.0.0:8123` and sends `text/plain` "Not Found" with CORS `*` and `Access-Control-Allow-Private-Network: true` [52]. Strong match if Jellyfin was installed with Apps2Samsung |
| 1516 | Samsung "IP control" HTTPS JSON-RPC | `py-samsungtv` defaults to 1516 [36] |
| 9999, 15500 | Long-standing Samsung services, purpose unknown | Seen open on a 2014 H-series and a 2016 KU-series TV [53] |
| 9012 | A native C++ service on the TV | WebSocket++ is a C++ library. The string was not in the 7.0 emulator image, so likely tied to real hardware (inferred) |
| 4335, 8765, 9495 | Unknown | No source found |

To check the 8085 and 8123 guesses, compare them with the list of installed apps on the TV.

## Notes for building O1

- The service needs `<tizen:service>` in `config.xml`, `<feature name="http://tizen.org/feature/web.service"/>`, and privileges `internet`, `network.public` and `notification` [45].
- Add a shared-secret header and only accept the HA node or pod egress IPs. Both reference projects ship without auth [45][46].
- Installing with sdb from a PC needs the TV's Host PC IP set to that PC [45]. TizenBrew needs `127.0.0.1` there [2]. Switch, install, switch back and restart the TV. Or package the service as a TizenBrew module (O2).
- To start the service after boot, HA can call `POST http://<tv>:8001/api/v2/applications/<appId>` when the TV turns on, before anything plays [45].

## Sources

1. TizenBrew repository, commit 14760a3. https://github.com/reisxd/TizenBrew/tree/14760a371fa5132e6f93200f3045c5bbc5a9d1ca
2. TizenBrew `service-nextgen/service/index.js`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/service-nextgen/service/index.js
3. TizenBrew `utils/serviceLauncher.js`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/service-nextgen/service/utils/serviceLauncher.js
4. TizenBrew `utils/moduleLoader.js`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/service-nextgen/service/utils/moduleLoader.js
5. TizenBrew `utils/debugger.js`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/service-nextgen/service/utils/debugger.js
6. TizenBrew UI `WebSocketClient.js` and `ModuleManager.jsx`. https://github.com/reisxd/TizenBrew/tree/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/tizenbrew-ui/src
7. TizenBrew `config.xml`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/tizenbrew-app/TizenBrew/config.xml
8. TizenBrew `docs/MODULES.md`. https://github.com/reisxd/TizenBrew/blob/14760a371fa5132e6f93200f3045c5bbc5a9d1ca/docs/MODULES.md
9. TizenBrew commits 5643fd8 (`tizenAppId`) and b1a50d8 (nextgen). https://github.com/reisxd/TizenBrew/commit/5643fd8c0f128c97d59e174bf1eae9fc3544cd04 and https://github.com/reisxd/TizenBrew/commit/b1a50d8a073919aebba1193d9007184398837cb1
10. TizenTube `package.json`. https://github.com/reisxd/TizenTube/blob/f99945a84ff767bf14ad8c1146e8e3fd49a3d628/package.json
11. TizenTube `service/service.js`. https://github.com/reisxd/TizenTube/blob/f99945a84ff767bf14ad8c1146e8e3fd49a3d628/service/service.js
12. TizenTube `mods/ui/ytUI.js`. https://github.com/reisxd/TizenTube/blob/f99945a84ff767bf14ad8c1146e8e3fd49a3d628/mods/ui/ytUI.js
13. wrtjs commit 4f25f94b, "[Service] Support simple notification popup". https://git.tizen.org/cgit/platform/framework/web/wrtjs/commit/?id=4f25f94b6fa9d38a10ac26494a8e64f443a2d589
14. wrtjs `device_api_router.ts`, Tizen 6.5 branch (also check `h=accepted/tizen_6.0_unified` and `h=accepted/tizen_7.0_unified`). https://git.tizen.org/cgit/platform/framework/web/wrtjs/tree/wrt_app/service/device_api_router.ts?h=accepted/tizen_6.5_unified
15. wrtjs `service_runner.ts`, Tizen 6.5 branch. https://git.tizen.org/cgit/platform/framework/web/wrtjs/tree/wrt_app/service/service_runner.ts?h=accepted/tizen_6.5_unified
16. wrtjs `device_home/service/service.js`, Tizen 6.5 branch, line 334. https://git.tizen.org/cgit/platform/framework/web/wrtjs/tree/device_home/service/service.js?h=accepted/tizen_6.5_unified
17. Samsung TV 7.0 public emulator image (searched for strings, not run). https://download.tizen.org/sdk/extensions/tv_extensions/binary/tv-samsung-public-emulator-image-x86_7.0.11_ubuntu-64.zip
18. Samsung, Multitasking. https://developer.samsung.com/smarttv/develop/guides/fundamentals/multitasking.html
19. Samsung, Tizen Web Device API References. https://developer.samsung.com/smarttv/develop/api-references/tizen-web-device-api-references.html
20. Samsung, Samsung Product API References. https://developer.samsung.com/smarttv/develop/api-references/samsung-product-api-references.html
21. Samsung, Configuring Web Applications (privileges). https://developer.samsung.com/smarttv/develop/guides/fundamentals/configuring-tv-applications.html
22. Samsung, Privileges Q&A. https://developer.samsung.com/smarttv/develop/faq/privileges.html
23. Samsung, Adding Privileges and Permissions (privilege levels). https://developer.samsung.com/smarttv/develop/extension-libraries/nacl/managing-nacl-projects/adding-privileges-and-permissions.html
24. Samsung, Creating Certificates. https://developer.samsung.com/smarttv/develop/getting-started/setting-up-sdk/creating-certificates.html
25. Stack Overflow, Installing App to Samsung Tizen TV with Partner Level Certificate. https://stackoverflow.com/questions/52984854
26. Samsung, TVWindow API. https://developer.samsung.com/smarttv/develop/api-references/tizen-web-device-api-references/tvwindow-api.html
27. Samsung, Managing PiP Windows. https://developer.samsung.com/smarttv/develop/guides/pip-picture-in-picture/managing-pip-windows.html
28. Samsung, Showing PiP Overlays. https://developer.samsung.com/smarttv/develop/guides/pip-picture-in-picture/showing-pip-overlays.html
29. Tizen docs, native privilege list (`window.priority.set`). https://github.com/Samsung/tizen-docs/blob/master/docs/application/native/reference/security-privileges.md
30. Tizen docs, NUI Notification. https://github.com/Samsung/tizen-docs/blob/master/docs/application/dotnet/guides/user-interface/nui/nui-components/notification.md
31. TizenFX README, API levels. https://github.com/Samsung/TizenFX/blob/main/README.md
32. TizenFX API9 `Window.cs`. https://github.com/Samsung/TizenFX/blob/API9/src/Tizen.NUI/src/public/Window/Window.cs
33. Samsung, Tizen .NET TV Framework. https://developer.samsung.com/smarttv/develop/tizen-net-tv.html
34. Samsung, Smart View SDK receiver apps. https://developer.samsung.com/smarttv/develop/extension-libraries/smart-view-sdk/receiver-apps.html
35. Remote API method names: https://github.com/xchwarze/samsung-tv-ws-api (ced0db8), https://github.com/ollo69/ha-samsungtv-smart (0fd29c4), https://github.com/tavicu/homebridge-samsung-tizen (f1885c8)
36. `py-samsungtv` 1.0.2. https://pypi.org/project/py-samsungtv/
37. CEC-O-MATIC, Set OSD String. https://www.cec-o-matic.com/
38. Linux kernel CEC header (`CEC_MSG_SET_OSD_STRING`, `CEC_OP_FEAT_DEV_HAS_SET_OSD_STRING`). https://www.kernel.org/doc/html/v4.11/media/uapi/cec/cec-header.html
39. libcec `CECBusDevice.cpp`. https://github.com/Pulse-Eight/libcec/blob/master/src/libcec/devices/CECBusDevice.cpp
40. Unofficial AirPlay specification, Photos. https://openairplay.github.io/airplay-spec/photos/index.html
41. connectedhomeip, Messages cluster. https://github.com/project-chip/connectedhomeip/blob/master/src/app/zap-templates/zcl/data-model/chip/messages-cluster.xml
42. Samsung support, SmartThings app on your TV. https://www.samsung.com/latin_en/support/tv-audio-video/how-to-use-the-smartthings-app-on-your-samsung-smart-tv/
43. ha-samsungtv-smart issue 106. https://github.com/ollo69/ha-samsungtv-smart/issues/106
44. samsungctl issue 37 (MessageBox). https://github.com/Ape/samsungctl/issues/37
45. LarsNorgaard/samsung-tv-notify (README, `tv-app/app/service/service.js`, `tv-app/app/config.xml`). https://github.com/LarsNorgaard/samsung-tv-notify
46. mclaudiopt/tv-notification-center (README, `docs/NATIVE-NOTIFICATIONS.md`). https://github.com/mclaudiopt/tv-notification-center
47. als7294/overscreen (README, `tvoverlay/Program.cs`, `tvoverlay/tizen-manifest.xml`). https://github.com/als7294/overscreen
48. antblu/tizen-overlay. https://github.com/antblu/tizen-overlay
49. andrearicci93/vetro README. https://github.com/andrearicci93/vetro
50. chris-ritsen/samsung-tv-root. https://github.com/chris-ritsen/samsung-tv-root
51. jaimeneto85/tizen-tv-emulator-mac, `docs/re/07-tv-image-web-runtime.md`. https://github.com/jaimeneto85/tizen-tv-emulator-mac/blob/main/docs/re/07-tv-image-web-runtime.md
52. Apps2Samsung `FixYouTube.cs`. https://github.com/Apps2Samsung/Apps2Samsung/blob/main/Apps2Samsung.Core/Jellyfin/Patches/FixYouTube.cs
53. Port lists: https://forum.samygo.tv/viewtopic.php?t=11584 and https://github.com/Ape/samsungctl/issues/38
54. Home Assistant, Notifications for Android TV / Fire TV. https://www.home-assistant.io/integrations/nfandroidtv/ and https://github.com/gugutab/TvOverlay
55. npm search `keywords:tizenbrew`. https://www.npmjs.com/search?q=keywords:tizenbrew
56. JoeConyers/tizenbrew-homeassistant. https://github.com/JoeConyers/tizenbrew-homeassistant
57. Samsung, Smart Hub Preview. https://developer.samsung.com/smarttv/develop/guides/smart-hub-preview/smart-hub-preview.html
