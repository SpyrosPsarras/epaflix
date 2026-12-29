# HolyArrs

HolyArrs replaced Sonarr, Radarr, Bazarr, Seerr, Cleanuparr, Unpackerr, Rangarr, Jellysweep and bazarr-autotranslate on 2026-12-06, and was adopted after a trial on 2026-12-11, when those apps were removed. Prowlarr, qBittorrent and Jellyfin keep running. HolyArrs took over the music library from Lidarr on 2026-12-22, and Lidarr, Soularr, Digarr and Configarr were removed on 2026-12-23. Lingarr was removed on 2026-12-20, when `mt-translate` took over subtitle translation.

## Access

HolyArrs answers on `https://holyarrs.epaflix.com` (`_shared/ingress/public-routes.yaml`). Seerr's old address `https://seerr.epaflix.com` redirects there, because single sign-on has one callback address. People sign in with Authentik through the OAuth2 provider and application `holyarrs` in `07.authentik-deployment/authentik-iac-blueprint.enc.yaml`, which admits `Servarr users` and `authentik Admins`. Joining is on: a new person in those groups gets a member account, and members of `authentik Admins` or `HolyArrs admins` get the admin role. Each sign-in resets the role from these groups, so promote someone by adding them to `HolyArrs admins` in Authentik, not in HolyArrs's Settings. `HolyArrs admins` grants no access by itself: its members must also be in `Servarr users`. The local owner `owner` has its password in the vault and in `_shared/secrets/holyarrs.enc.yaml`.

HolyArrs matches a returning person by the Authentik user UUID (`sub_mode: user_uuid`), never by email. All 9 imported Seerr people and the owner were linked to their UUIDs before the cutover, so they land in their imported accounts with their requests. Keep `sub_mode` at `user_uuid`, or those links stop matching.

## State

`holyarrs-config-pithari` names by `volumeName` the iSCSI volume the import was staged on (`Retain`). Before the first sync that volume must be free: the staging claim deleted and the volume's `claimRef` pointed at `servarr/holyarrs-config-pithari`, or the claim stays Pending. A revert prunes the claim but keeps the volume, so re-applying needs the same `claimRef` step. It holds the SQLite databases and the master key `/config/holyarrs.key`, which opens the stored passwords and keys and is not in backups. HolyArrs mounts `servarr-media` at `/media`, the same single mount Sonarr used, so imports hardlink. Copies across separate mounts hung on the TrueNAS NFS 4.2 export during the trial.

## Safety settings

- Remove failed downloads is off, because HolyArrs removes a failed torrent with no private-tracker check.
- After seeding, downloader `qBittorrent` removes a torrent and its download files at ratio 5.0 or 90 days (`after_seeding`: `remove`, `ratio` 5.0, `minutes` 129600, `delete_files`), set on 2026-12-13. It acts only when a new download finishes, so torrents that finished before then stay until someone removes them. The delete removes only the download link: the imported library file is a hardlink and stays, as tested on 2026-12-13 (inode 3006 kept, links 2 to 1). Ratio 5 is above every hit-and-run ratio in `qbittorrent/tracker-rules.json`, but a private tracker missing from that file has a time-only rule (1440 hours) that ratio 5 can reach first.
- The qBittorrent Downloader only sees its own category (`own_only`), with every per-type category set to `holyarrs` so it never adopts the old apps' categories.
- `HOLYARRS_TRACKER_CHECK=off`: the seeder check would scrape trackers from the home address, outside qBittorrent's VPN.
- Every Jellyfin notification ends in a full library refresh.

## Subtitles

Greek titles want no Greek subtitles (owner decision 2026-12-19): the Whisper plugin would otherwise write Greek subtitles from the Greek audio, and HolyArrs stops searching for person-made ones there. Each Greek title carries its own subtitle wish without `el`, keeping the rest of the default list (`en`, `no`, `ru` translated from `en`):

- shows: Μπαμπά, σ'αγαπώ!, Camping, Greece’s Next Top Model, Murders on the Belfry, First Dates Greece, MasterChef Greece, Black Paintings;
- movies: Kapodistrias: The Governor, Sweet Bunch, A Hail of Bullets, In the Nick of Time - 20 Years Later, What Soul Will You Surrender, Child? — Part One.

The settings before the change are in `/media/backups/holyarrs-settings-2026-12-19/pre-greek-wishes/`.

A new Greek title needs the same wish: TMDB original language `el`, or Greek audio under another or no original language, as with First Dates Greece (English at TMDB, none at TVMaze). Set it with `PUT /api/v1/titles/{id}/subtitle-wish` and this body:

```json
{"inherit":false,"languages":[
  {"language":"en","hearing_impaired":"normal","forced":false},
  {"language":"no","hearing_impaired":"normal","forced":false},
  {"language":"ru","hearing_impaired":"normal","forced":false,"translate_from":"en"}]}
```

Then check in `GET /api/v1/titles/{id}/subtitles` that every file shows `"from":"title"` and no `el` in `wish.languages`. A title wish replaces the whole default list, so a change to the default list must be repeated on these titles. The weekly HolyArrs subtitle report lists Greek titles that still want `el` and any machine-made Greek subtitle.

Greek, Russian and Swedish subtitles are translated from English by `mt-translate` in this namespace, local MT models on CPU (README of the private Forgejo repository `homelab/mt-translate`). HolyArrs reaches it with its `openai` translator: address `http://mt-translate.servarr.svc.cluster.local:8000/v1`, model `mt`, no key. Its NetworkPolicy admits only HolyArrs, and `MtTranslateDown` fires after 15 minutes without a replica. HolyArrs's translator Test button asks for English to Spanish, so against `mt-translate` it always reports a refusal; real Greek, Russian and Swedish jobs are not affected. To switch it off, point the translator elsewhere with `PUT /api/v1/settings/subtitles/translator`; with `mt-translate` down, HolyArrs fails each translation and tries that file again a day later.

## Plugins

HolyArrs 1.4.12 saves the device and inode number of each folder chosen for a plugin and refuses to start the plugin when either changes (`openFolder` in `app/backend/internal/plugins/folders_linux.go`). The inodes come from TrueNAS and stay the same, but each worker gives `/mnt/k3s-media` a device number when it mounts the share. On 2026-12-22 it was 48 on workers 61 and 62 and 49 on 63 and 64, so a move switched the Whisper Subtitles plugin off. Pinning HolyArrs to one worker doesn't help: worker-61 itself went from 49 to 48 when it rebooted that day.

The init container `key-permissions` works around this at every pod start. In `/config/plugins/state.json` it refreshes the saved device number of a folder under `/media` on NFS whose path and inode are unchanged. HolyArrs still refuses any other change. It logs one line, `plugin folders: ...`, and never blocks the start. The workaround goes once a release fixes [HolyArrs#2742](https://github.com/HolyArrs/HolyArrs/issues/2742).

`HolyArrsPluginOff` fires when HolyArrs switched a plugin off and it has not run for 30 minutes since, across restarts. It clears a day after the switch-off even if the plugin is still off. The init container never turns a plugin back on, so as a last resort the owner opens it on the Plugins page, checks its folders and presses Save once.

## Shows on TVMaze and split shows

New shows take their episodes from TMDB. Three shows were switched to TVMaze on 2026-12-22 (`PUT /api/v1/titles/{id}` with `details_source`), because TMDB does not list episodes that are on disk:

- First Dates Greece: TMDB stops at S05E09. S05E10 to S05E17 are matched by hand; the files named by date wait until TVMaze lists their episodes.
- Bloody Game: TMDB lists season 4 as a separate show, Bloody Game X. TVMaze calls the show Game of Blood, so the title has the custom name Bloody Game. Keep up to date is off for season 4 only, so HolyArrs does not replace those 1080p files.
- Mushi-Shi: TMDB lists Drops of Bells as a movie, TVMaze as the special Bell Droplets.

Before a switch, run it with `?dry_run=1` and check that `changes.slot_changes` is there and empty. Set `new_seasons` to `none` in the same call, or the seasons it adds start as wanted, and set it back after matching the files. Specials can get new numbers, which leaves their files on the wrong episode, so check season 0 and match those again by hand.

Neither source lists three seasons that Sonarr kept inside older shows, so on 2026-12-23 their files moved into shows of their own, all with Keep up to date off:

- The Grand Tour (2016) S07 is The Grand Tour (2026).
- Monster (2022) S03 is Monster: The Ed Gein Story, and S04 is Monster: The Lizzie Borden Story. Monster (2022) itself is DAHMER in HolyArrs.

To split a season, add the new show, then import its files with `POST /api/v1/manual-import` in `move` mode. The import keeps the old file names, so rename the new show afterwards (`POST /api/v1/rename/preview`, then `POST /api/v1/rename` with its `plan_hash`), or Jellyfin reads the old season number. Three things need work by hand. Subtitles stay behind as second hardlinks in the old folder. A `.fil.srt` loses its language code. Jellyfin finds watched marks by show ID, season and episode, so save them before the move and set them again on the new show, as was done for the 16 marks on Monster.

## Clean-up rules

These replace Jellysweep (60 days since added and since last played, 60 days in "Leaving soon"), set on 2026-12-20 under Library > Clean-up rules:

| Rule | Folder | Condition | State |
| --- | --- | --- | --- |
| 1 Jellysweep Movies: last watched 60d | Movies | `last_watched_days` 60 | on |
| 3 Jellysweep TV: last watched 60d | TV | `last_watched_days` 60 | on |
| 5 Jellysweep Anime: last watched 120d | Anime | `last_watched_days` 120 | on |
| 2, 4, 6 Jellysweep …: added 60d, unwatched | Movies, TV, Anime | `added_unwatched_days` 60 | preview; owner decides after a preview around 2027-02-01 |

Each rule has `grace_days` 60: a picked title shows under Leaving soon for 60 days, then its files go to the holding folder (`holding_days` 7) before they are deleted. HolyArrs makes no Jellyfin collection for Leaving soon. Conditions in one rule must all hold, and `added_unwatched_days` (never watched) and `last_watched_days` exclude each other, so Jellysweep's single rule became two per folder. The "last watched" rules don't check when a title was added; a title last played 60 days ago was in the library then, but HolyArrs doesn't enforce Jellysweep's separate added-age check. `added_at` is the import date, 2026-12-06 for most titles, so those imported titles can't match the "added 60d, unwatched" rules before about 2027-02-04. HolyArrs holds back a rule that picks too large a share of its folder, and the API has no per-rule override. At 60 days the Anime rule picked 15 of 49 titles and was held back, so on 2026-12-20 it was narrowed to 120 days (10 of 49).

To save a title, mark it Keep on its page (`PUT /api/v1/titles/{id}/keep {"keep": true}`). Keep takes it off Leaving soon at once. Kept on 2026-12-20: the nine movies tagged `jellysweep-ignore` in Radarr (seven Harry Potter films, Home Alone and In the Nick of Time), plus Harry Potter and the Prisoner of Azkaban, every show with status running (Jellysweep's `ongoing` exclusion; a new running show is not kept by itself), and five titles requested less than 180 days ago (Seven Deadly Sins: Four Knights of the Apocalypse, Shelter, In the Grey, Triangle of Sadness, The End of Oak Street).

HolyArrs only spares a requested title until it is available. It has no equivalent of Jellysweep's 180-day protection after a request, so mark recent requests Keep by hand.

One person's requests are always kept (owner decision 2026-12-26). The daily CronJob `holyarrs-keep-requests` (`2-k3s/maintenance/`) marks every movie and show that HolyArrs user `KEEP_USER_ID` requested as Keep, because a clean-up rule cannot leave out a person. If you clear Keep on one of them by hand, the next run sets it again. A request made through the Discord bot counts as the owner's, so the job does not see it. Keep does not stop a delete by hand. Music has no clean-up rules.

## Pick rules

Movies, shows and anime each use one rule, filled by HolyArrs's own TRaSH Guides import on 2026-12-26. They replaced the rules that came from Configarr. The owner's three changes to them are listed below.

| Folder | Pick rule | App | TRaSH profile ID | Stops at |
| --- | --- | --- | --- | --- |
| Movies | `Remux 2160p (Alternative)` | `radarr` | `dd3cd75deb9645bae838d1c5da6388d5` | 2160p remux |
| TV | `Remux 2160p (Alternative) - Shows` | `sonarr` | `361717d531db5a6002e0f547ace46551` | 2160p remux |
| Anime | `[Anime] Remux-1080p` | `sonarr` | `20e0fc959f1f1704bed501f23bdae76f` | 1080p Bluray or remux |

The import sets only the scores and the point thresholds. The allowed qualities, their order and the quality to stop at were copied once from the TRaSH profile, and the size limits from the old rules.

The owner's changes:

- Movies refuse DTS, because Tdarr has to convert it for the LG C1. The trait `No DTS (ours)` gives -10000 points to any release with DTS in its name. A movie that exists only with DTS stays missing until someone picks a release by hand.
- Shows rank remux, then Bluray, then WEB within 2160p and within 1080p. TRaSH ranks WEB above Bluray encodes.
- Anime accepts releases from 0 points instead of TRaSH's 100, so rare anime can still be found.

To update the scores, press Sync again in the rule, or send `POST /api/v1/pick-rules/{id}/trash` with `app` and `profile_id`. Nothing does this on a schedule. A sync keeps the qualities, the size limits and the DTS trait, but sets the anime minimum back to 100. **After every anime sync, set the fewest points to 0 again.**

Almost every file shows as below good enough. TRaSH asks for 10000 points, which in practice means "keep looking for better". It says nothing about whether a file is bad.

Music uses `Music: keep what's there`: it accepts anything from medium-bitrate lossy up, takes the best release found for a new album, and stops looking for upgrades once a file is medium-bitrate lossy or better.

HolyArrs searches Soulseek through the slskd plugin, source `Soulseek (slskd)`, with **Only when the others find nothing** on. Automatic searches and Discord requests ask the torrent indexers first, and Soulseek only when none of them has a release that passes. A list opened to choose a release by hand also asks Soulseek, even when another source has results. The release feed is off for this source. Its limits are a 55 s timeout, which the plugin needs, and 30 s between calls: one call can start several Soulseek searches, and too many in a short time can get the account banned for a while. The settings live in HolyArrs, not in Git.

Known limit: HolyArrs reads the audio format from the release name, and it does not recognise `ak320`. It refuses such a release with "the name gives no audio format or bit rate" even when the files are 320 kbps. Choose it by hand if it is the only one; no custom rule covers it. After such an import the quality stays unknown, so HolyArrs keeps looking for a better copy of those tracks.

Known limit: in 1.4.12 a bonus track whose name contains another track's name, such as a remix, can take that track's place when its file is bigger. The import then reports the album as complete. This applies to every music download, including albums requested through the Discord `#media` bot, which cannot see the mistake either. After an import, look in `GET /api/v1/imports` for "a bigger file in the same download holds the same track". To fix it, import the right file by hand with `"replace": true` (`POST /api/v1/manual-import`).

HolyArrs extracts RAR-packed torrents into the library itself (an extracted copy, not a hardlink), so it covers Unpackerr's job.

## Prowlarr

Prowlarr syncs indexers to three HolyArrs apps, set in Prowlarr's UI: `HolyArrs Movies` and `HolyArrs TV shows` are untagged, and `HolyArrs Music` carries the `music` tag. They reach HolyArrs at `http://holyarrs:6262`, not the public address, which redirects. HolyArrs reads only IPTorrents, Nyaa, Knaben, TorrentsCSV, YTS and SubsPlease by itself, so the other sites keep coming through Prowlarr. Prowlarr skips an indexer whose categories do not overlap the app's sync categories, and the `prowlarr-appsync-drift` check cannot see categories. An untagged music app made the check fail from 2026-12-06 on AvistaZ, which offers only movie and TV categories. Tag a new indexer `music` only if it carries audio categories. The old `Sonarr` and `Radarr` Prowlarr apps were deleted on 2026-12-11, and `Lidarr` on 2026-12-23.

## Callers

The Discord media agent and the Tdarr notify proxy use HolyArrs's own API with the owner key, and Overlook no longer reads Sonarr, Radarr or Seerr. Tdarr's flow calls HolyArrs's `/sonarr` compatibility API.

The star.gr and MEGA downloaders in `maintenance/star-gr-download-cronjob.yaml` call HolyArrs. They read episodes from `/api/v1/titles/{id}/episodes` and ask for `/api/v1/titles/{id}/rescan` with the owner key from the `holyarrs` Secret. `gntm-star-download`, `camping-megatv-download` and `first-dates-star-download` run. `first-dates-star-download` was suspended until 2026-12-23. Both star.gr jobs save an episode under its date until HolyArrs lists it. A later run then gives the file and its subtitles the episode number, and HolyArrs links it on the rescan. It leaves the file alone when HolyArrs lists two episodes on that date, or when the numbered name is already on disk.

## Retired apps' data

The retired apps' data is kept until 2027-01-10 and deleted only with the owner's yes: their PersistentVolumes (reclaim `Retain`) with zvol snapshots `@retired-2026-12-10`, their CNPG roles and databases in `06.postgres/databases/servarr.yaml`, and their Secrets, which carry `Prune=false` and are no longer in Git. The CronJobs that only served them are removed.
