# Servarr

A single-host media stack for Linux. It uses Docker Compose, a Python CLI and a
read-only web dashboard. Run commands from the checkout. The CLI targets
Docker's default context and project **servarr**. Reserve this name for one
checkout per host. If another installation uses this project name, including
stopped containers, resolve the conflict before running Compose commands.

## Quick start

Install Python 3.14 with venv and Docker with the Compose plugin. Run as the
account that should own the configuration and has access to Docker.

```bash
./bootstrap.sh                  # add --interactive to select services on first setup
./servarr validate
./servarr plan
./servarr apply
./servarr doctor
./servarr install-services      # optional, requires systemd --user
```

Bootstrap creates a virtual environment and missing settings. It never starts
containers. Edit `servarr.yaml` for desired settings. See [the example configuration](servarr.example.yaml).
Check the timezone, UID and GID before applying your settings.
Private settings, state, logs and backups belong outside source control.
The default deployment only uses `state/media` and `state/config`. It starts
without a torrent client or VPN. All HTTP ports bind to loopback.

## Services and default ports

| Service | Host port | How to start |
| --- | ---: | --- |
| Dashboard | 23000 | Run `./servarr dashboard` or install the user services |
| Sonarr | 28989 | Enabled by default |
| Radarr | 27878 | Enabled by default |
| Prowlarr | 29696 | Enabled by default |
| Emby | 28096 | Enabled by default |
| qBittorrent | 28080 | Optional |
| Bazarr | 26767 | Optional |
| Cross-Seed API | 22468 | Optional |
| FlareSolverr API | 28191 | Optional |

Complete the applications' first-run prompts and add indexers in Prowlarr.
With the default storage layout, use `/data/tv` in Sonarr and `/data/movies`
in Radarr. In Emby, add the read-only libraries `/movies` and `/tv`.

Set `dashboard_port` and each service's `port` in `servarr.yaml` to change
host ports. Run `./servarr validate`, `./servarr plan` and `./servarr apply`
after editing. If you use the installed dashboard, rerun
`./servarr install-services` after changing `dashboard_port` or `publish_lan`.

## Dashboard access

**The dashboard has no login.** Keep it on a trusted network. By default,
open [the local dashboard](http://127.0.0.1:23000) on the server. For remote
access with the default settings, run the following command on your workstation.
Replace `user@server.example.com` with your SSH destination.

```bash
ssh -N -L 23000:127.0.0.1:23000 -L 28989:127.0.0.1:28989 \
  -L 27878:127.0.0.1:27878 -L 29696:127.0.0.1:29696 \
  -L 28096:127.0.0.1:28096 user@server.example.com
```

Open the same local URL on the workstation. Forward each application on
its configured host port so the dashboard links work.

### Optional LAN access

Setting `publish_lan: true` publishes application ports on the host's network
interfaces. The installed dashboard uses a Docker-published nginx proxy and
a private Unix socket. The proxy accepts private IPv4, loopback and shared
address space (100.64.0.0/10). Use the server hostname, its `.local` name or
a local IPv4 address.

If only the dashboard is unreachable, check both user services on the server.
They run separately from the Compose project.

```bash
systemctl --user status servarr-dashboard.service servarr-dashboard-proxy.service
journalctl --user -u servarr-dashboard -u servarr-dashboard-proxy -n 40
```

From another device, test `http://server.example.com:23000/api/health`
with your own hostname and dashboard port. For Cross-Seed, check
`/api/ping`. Its root URL can return 404 even when the API is healthy.

## Operate

- `enable NAME` and `disable NAME` edit desired settings. Run `plan` then
  `apply` to deploy. Prefix commands with `./servarr`.
- `plan` compares Compose settings to the last successful deployment. Live
  API changes, secrets, build files and remote images are evaluated separately.
- `up` and `apply` prepare directories, build local images, remove obsolete
  project containers and reconcile API settings unless `preserve_integrations` is enabled.
- `status`, `doctor` and `logs NAME` show runtime information. `down` stops
  the Compose project and retains data. The dashboard runs independently.
- `low_power: true` caps optional background services at half a CPU each.
  Polling is every minute, or 20 seconds with low power disabled. Samples
  are stored at one-minute resolution in SQLite for up to 24 hours.
- `emby_cpus` defaults to one. The custom image blocks FFmpeg playback
  video encoding and allows stream copies and still images. Audio conversion
  is off by default. For clients without support for the source audio codec,
  set `emby_audio_transcoding: true` and apply. This enables audio conversion
  for all existing accounts at startup. Video encoding, sync transcoding and
  media conversion remain disabled. Check playback permissions for new users.
  Incompatible codecs or subtitle burn-in can prevent playback. The wrapper
  filters command arguments, so retest after server upgrades. To enable
  stream counts, put an Emby API key in `state/emby.token` with mode 600.
- `install-services` installs the dashboard and nightly maintenance under
  ~/.config/systemd/user. For boot before login the user manager needs
  lingering enabled. To disable the installed units, run the following
  command. Omit the proxy unit on loopback-only installations.

```bash
systemctl --user disable --now servarr-dashboard-proxy.service servarr-dashboard.service servarr-maintenance.timer
```

### Downloads and automation

By default, the CLI configures the integrations below. Set
`preserve_integrations: true` to manage connections, categories and custom
settings in the applications yourself. In this mode, supply the existing
qBittorrent password in `state/config/qbittorrent.password` if enabled.

For VPN mode enable qbittorrent and set `vpn: true` together in the YAML.
Set VPN_SERVICE_PROVIDER, WIREGUARD_PRIVATE_KEY and WIREGUARD_ADDRESSES in
`secrets.env`. This file goes to Gluetun only. Set `port_forwarding: true`
for a supported provider. An authenticated sidecar checks the forwarded port
every minute. With VPN false downloads go directly through the host.

Other containers use service DNS names and internal ports. qBittorrent uses
the selected UI port on both sides to satisfy Host header checking. Its
peer address is gluetun in VPN mode and qbittorrent otherwise. The client
handles both older and [new login responses](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29).
The generated password is in `state/config/qbittorrent.password`. The user
defaults to admin. The CLI sets download paths, categories, hardlink imports,
Arr clients, Prowlarr applications and the optional FlareSolverr proxy.
Bazarr integration requires both libraries. Reapply after rotating keys.
To force a Prowlarr key refresh after manual edits, move the corresponding
`state/config/prowlarr-*.sha256` file aside first.

- Recyclarr schedules [quality definition](https://recyclarr.dev/reference/configuration/quality-definition/)
  updates for enabled libraries. It changes size limits. No custom formats
  are added.
- Cross-Seed injects matches into qBittorrent. Enable only after adding
  a private or semi-private torrent indexer in Prowlarr. The
  cross-seed-link category and [flat hardlink layout](https://www.cross-seed.org/docs/v6-migration#new-folder-structure-for-links)
  share downloads/cross-seeds. Reapply when changing indexers.
- Both services start after their dependencies. Generated files under
  state/config contain credentials. The CLI refuses to overwrite manually
  changed files. Move them aside to regenerate. Run the CLI with the UID
  and GID configured for the services.

## Maintenance and recovery

Nightly maintenance runs at 03:15 local host time with up to 15 minutes of
jitter. Settings come from the last successful apply. It scans at low priority.
Optional cleanup, registry requests and weekly downtime are off by default.

| Command | Behavior |
| --- | --- |
| scan | Count hardlinks and flag size plus first/last block matches |
| scan --thorough | Hash full same-size files. Paths go to state/duplicates.json |
| audit | Report old cross-seed files absent from qBittorrent |
| audit --quarantine-stale | Recheck inventory and move candidates aged at least 24 hours to .servarr-quarantine-* under media |
| check-updates | Compare image digests against registries without pulling layers. Custom builds require separate review |
| checkpoint | Stop Servarr briefly, save a verified local backup, resume Servarr |
| backup | Back up an already stopped installation |
| snapshots | List available local snapshots |
| restore ID | Restore data and settings while stopped. Then plan and apply |
| rollback ID | Replace Servarr with a previous deployment and its pinned local images |
| update | Stop Servarr, back up, pull and rebuild, then apply. Failed deployment attempts trigger rollback when image records are available |

To schedule quarantine set `quarantine_after_hours` to at least 24. Recover
files by moving them back to their relative paths under downloads/cross-seeds.
No quarantine files are automatically deleted. `weekly_backup: true` enables
Sunday checkpoints with a service interruption. `check_updates: true` enables
nightly registry comparisons. Review available space regularly.

Backups include service credentials. Protect them and keep an off-host copy.
They exclude media, VPN secrets, dashboard state and image layers. Preserve
secrets.env separately. The inventory detects accidental changes. Restore
only trusted snapshots. The previous config is retained under state/previous-*.
Rollback relies on local Docker image tags and the original checkout path.
Do not prune these images. Review the plan before applying again following
rollback, since apply returns to configured tags. It cannot reverse media
changes or operations performed by remote services.

## Migration from v1

Replace `/path/to/v1` with the directory containing the old checkout.
The standard importer offsets ports and leaves optional services disabled.
To reuse old ports, edit the restored `servarr.yaml` before applying. Set
`dashboard_port` separately. The `--attach-media` option only changes media
mounts.

1. While v1 is live, run `./servarr import-env /path/to/v1/.env` for a
   read-only preview. It imports IDs, timezone and published ports offset by
   20000. Adjust unusually high ports in an offline copy before importing.
2. Arrange downtime for v1 or use a consistent offline copy with config and
   .env. Keep a separate backup. Never run two writers against the same
   library. The migrator rejects active Docker writers.
3. Run `./servarr migrate /path/to/v1` to stage a private snapshot. This does
   not activate it. For an actual cutover, add `--attach-media` to preserve
   the existing MEDIA_DIR on the host and inside Arr containers. This gives
   Arr write access when applied. The default sandbox excludes the old media.
   Avoid scanning an imported library with its media disconnected.
4. Review the staged YAML. Migration copies application state including
   databases, validates SQLite files and saves custom Recyclarr and Cross-Seed
   settings with .v1 suffixes. Review these and any inherited remote clients,
   path mappings and scheduled tasks. VPN secrets remain separate. Downloads
   and other optional services stay disabled until explicitly enabled.
5. Run `./servarr checkpoint` on the running Servarr stack, then `./servarr down`,
   `./servarr restore ID`, `./servarr validate`, `./servarr plan`. Set up VPN
   and any required application settings before `./servarr apply`. Verify
   library paths, credentials, permissions and jobs before resuming downloads.
   Run `./servarr install-services` to apply the dashboard settings.

### Returning to v1

The stopped v1 databases do not include changes made since migration. Take
a Servarr checkpoint first. Stop the dashboard proxy, dashboard and maintenance
timer as described above, then run `./servarr down`. Only then start the
original stack with the profile you used in v1. Do not mix the two projects'
application databases.

## Tests

```bash
.venv/bin/python -m pytest -q
SERVARR_DOCKER_TEST=1 .venv/bin/python -m pytest -q
```

The optional Docker tests require cached LinuxServer Sonarr, Radarr,
Prowlarr, qBittorrent and Recyclarr 8 images. They use unique Compose
projects and temporary storage. The qBittorrent test uses an empty client.
No live VPN, real tracker, production library or production credentials are
required. CI runs unit tests and supports manual Docker verification.
