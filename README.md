# Labdash

A lightweight, self-hosted status dashboard for [Proxmox VE](https://www.proxmox.com/en/proxmox-virtual-environment) homelabs.
Labdash gives you a single, fast overview of your nodes, virtual machines and containers, and keeps an eye on your
services, backups and certificates, with optional Discord alerts.

## Features

- **Live overview** of every node, VM and LXC container: status, CPU, memory, storage, uptime and tags.
- **Automatic discovery** of guest IP addresses and open ports, with clickable links to web interfaces.
- **Every machine in one console**: Windows, macOS and Linux machines outside Proxmox report CPU, RAM, disks,
  battery and uptime through a small agent, with the same history and alerts as your nodes.
- **App launcher / home page**: grouped, clickable app tiles with live status, plus optional live statistics
  (Jellyfin, Seerr, Sonarr, Radarr, Lidarr) via `apps:` and `widgets:` in the configuration.
- **Service checks** over HTTP or TCP, with latency and clickable cards.
- **History** of CPU and memory usage per node and guest (SQLite, configurable retention).
- **Discord alerts** through a bot: stopped guests, offline nodes, unreachable services, high RAM or storage usage,
  outdated backups and expiring TLS certificates, with thresholds and cooldowns to prevent spam.
- **Backup awareness**: shows the age of the latest backup for every guest.
- **Certificate monitoring** for any host you list.
- **Export** of the inventory as Markdown or JSON.
- **Optional power actions** (start, shut down, reboot) using a separate write token; disabled by default.
- **Secure by default**: read-only API token, Basic authentication with a hashed password and brute-force limiting,
  refusal to listen on the network without authentication, and strict validation of user-supplied links.

## Quick install on Proxmox VE

Run the following command in the **shell of your Proxmox host** (as root). It creates a small unprivileged Debian
container, installs Labdash, and creates a dedicated read-only API user and token for it.

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Hackercat-git/labdash/main/install/create-lxc.sh)"
```

The script asks for confirmation before it changes anything. When it finishes it prints the dashboard URL and a
generated login (only the password hash is stored). The API token secret is passed directly from Proxmox to the
container and is never displayed.

You can customize the container with environment variables, for example:

```bash
CTID=250 CT_IP=10.0.0.50/24 CT_GW=10.0.0.1 CT_MEMORY=768 \
  bash -c "$(curl -fsSL https://raw.githubusercontent.com/Hackercat-git/labdash/main/install/create-lxc.sh)"
```

Use `--yes` to accept all defaults without prompting, or `--no-token` to skip the API token step. Run
`create-lxc.sh --help` for the full list of options.

> As with any script you pipe into a shell, review it first:
> [`install/create-lxc.sh`](install/create-lxc.sh) and [`install/install.sh`](install/install.sh).

### Install on an existing Debian or Ubuntu machine

As root, on the machine that should host Labdash:

```bash
curl -fsSL https://raw.githubusercontent.com/Hackercat-git/labdash/main/install/install.sh | bash
labdash-setup --output /etc/labdash/config.yaml
chown labdash:labdash /etc/labdash/config.yaml
systemctl start labdash
```

### Upgrading

Inside the container or machine that runs Labdash:

```bash
labdash-update
```

From the Proxmox host: `pct exec <CTID> -- labdash-update`.

## Monitoring Windows, macOS and other machines (agent)

Proxmox only knows its own nodes and guests. To see every other machine in the same dashboard, run the small
**Labdash agent** on it. The agent serves `GET /metrics` (CPU, RAM, disks, uptime, battery, temperature where
available) and protects it with a shared secret; Labdash polls it every `poll_seconds` and adds the machine to the
"Other machines" section, to the history graphs, to the Markdown/JSON export, and to Discord/Telegram alerts
(offline, RAM and storage thresholds).

**Windows** (elevated PowerShell; needs Python 3.9+; installs as a startup task running as SYSTEM):

```powershell
.\install\agent\install-windows.ps1 -AllowFrom 10.0.0.50   # IP of the machine that runs Labdash
```

**macOS and Linux** (installs a launchd daemon or systemd service):

```bash
sudo ./install/agent/install-unix.sh
```

No sudo on the Mac? `./install/agent/install-macos-user.sh` installs a per-user LaunchAgent instead (starts when you are
logged in, and keeps local-network access).

Each script prints a shared secret once. Add the machine to `config.yaml`, keeping the secret in an environment
variable (for the container install: `/etc/labdash/labdash.env`):

```yaml
hosts:
  - {name: "Alex PC", url: "http://10.0.0.60:9100", token_env: "AGENT_TOKEN_PC", note: "Windows desktop"}
```

Run the agent by hand instead with `pip install "labdash[agent]"`, set `LABDASH_AGENT_TOKEN` (at least 16
characters) and start `labdash-agent --port 9100`. Use `--uninstall` (unix) or `-Uninstall` (Windows) to remove it.

To update an agent, run the same install script again: it upgrades the package, keeps the existing secret and
restarts the service. The agent version is shown on the machine's card.

Each host accepts an optional `alerts: {ram_percent: 95, disk_percent: 95}` to override the global thresholds.

The agent is read-only and has no commands, only metrics. Traffic is plain HTTP, so keep it on your LAN or
Tailscale and restrict the firewall to the Labdash server (the Windows script does this with `-AllowFrom`).

## Creating the API token manually

Labdash only needs read access. On the Proxmox host:

```bash
pveum user add labdash@pve
pveum acl modify / --users labdash@pve --roles PVEAuditor
pveum user token add labdash@pve dash --privsep 0
```

Copy the token secret that is displayed; Proxmox shows it only once. Use `labdash@pve!dash` as the token ID.

If you create the token with privilege separation enabled (`--privsep 1`), grant the `PVEAuditor` role to the
token as well as to the user, because the effective permissions are the intersection of both.

## Configuration

Configuration lives in a YAML file (default `config.yaml`, or the path given with `--config` or `LABDASH_CONFIG`).
Generate one with `labdash-setup`, or copy [`config.example.yaml`](config.example.yaml), which documents every option:
services, bookmarks, port scanning, per-guest notes and links, certificate checks, alert thresholds and more.

### Discord alerts

1. Create a bot in the [Discord developer portal](https://discord.com/developers/applications) and invite it to your
   server with permission to view and send messages in the target channel.
2. Set `discord.enabled: true`, `guild_id` and `channel_id` in the configuration.
3. Provide the bot token through the `DISCORD_BOT_TOKEN` environment variable. In the container installation, add it to
   `/etc/labdash/labdash.env` and run `systemctl restart labdash`.

Labdash verifies that the channel belongs to the configured server before it posts, and disables alerts otherwise.

## Running from source

```bash
python3 -m venv venv
. venv/bin/activate
pip install -e .
cp config.example.yaml config.yaml   # then edit it
labdash --config config.yaml
```

With the default `listen.host` of `127.0.0.1`, the dashboard is available at http://127.0.0.1:8080.
To listen on the network, set `listen.host: "0.0.0.0"` and configure `auth` (create a hash with `labdash-hashpw`).

### Docker

```bash
docker build -t labdash .
docker run -d --name labdash -p 8080:8080 -v "$PWD/data:/data" labdash
```

Place your `config.yaml` in `./data` and set `listen.host: "0.0.0.0"` with `auth` enabled.

## Development

```bash
pip install -e .
python -m unittest discover -s tests -v
```

Optional browser smoke test (opens every tab and fails on a JavaScript error):

```bash
pip install playwright && playwright install chromium
python -m unittest tests.test_ui_smoke -v
```

## Security notes

- Agents require a bearer token (compared in constant time), expose metrics only, and the Windows installer limits
  the firewall rule to private networks and one allowed address.
- Prefer the read-only `PVEAuditor` token. Power actions require a separate token, authentication, and are off by default.
- Keep Labdash behind your LAN or a VPN. Do not expose it directly to the internet.
- The configuration file contains the API token secret and is created with owner-only permissions.
- Never commit `config.yaml` or `labdash.env`; both are ignored by git.

## License

[MIT](LICENSE) © Hackercat

## v1.3
- Search box and edit mode (add and hide apps in the UI, stored in `apps_store`).
- Automatic import of reverse-proxy hosts (`npm_hosts_file`).
- Widgets: Transmission, Pi-hole, items with progress bars, quick action (Jellyfin library scan).
- Login page with a 30 day session cookie; Basic authentication still works for scripts.
- Installable on a phone (manifest and icons), mobile layout, storage and memory overview.

## v1.4
- Tabs: Home, Server and Alerts.
- Outage and recovery messages for app tiles, with a 30 day alert history.
- Start, restart and shut down from an app tile (when power actions are enabled; protected guests are excluded).
- Favorites at the top of the Home tab.
- Interface is fully English.

## v1.5
- Alerts tab: quiet hours, morning summary, bundling of large outages, list of muted items.
- Mute an app for 1 or 8 hours, or put its container in maintenance mode, from the tile menu.
- Failed backup tasks are reported with the error lines from the task log.
- Storage forecast per node (needs two days of data).
- Optional Telegram buttons to start or restart a guest: set `buttons: true` under `telegram`. Only the configured chat
  is accepted, protected guests are excluded, and the bot must not be polled by another program.

## v1.6
- Uptime over 7 and 30 days with a 30 day bar on every app tile, and a 24 h response time graph in the tile menu.
- Server tab: all storages (including shared storage of other nodes), physical disks with SMART health and remaining
  life, busiest guests by network traffic.
- Processor temperature and pending apt updates per container, exported by `install/pve-host-facts.sh` on the host.
- Optional internet speed test with history (Cloudflare endpoint).
- Alerts for failing or worn disks and a hot processor.

## v1.7
- Backups tab: advice, state per guest, recent runs with duration, largest archives and totals per storage.
- Optional "Back up now" button (`backup_now: {enabled, storage}`, needs actions and `VM.Backup` plus
  `Datastore.AllocateSpace` for the action token). It never prunes older archives.
- Monthly reminder to test a restore.
- File copies listed in `/etc/labdash-copies.conf` on the host are checked and reported when they fall behind.

## v1.8
- Control tab: services and logs per container, restart a service, update a container (snapshot, or a backup when
  the storage cannot snapshot), Wake-on-LAN, planned reboots and an action log.
- Logs, restarts and updates need `install/labdash-host-helper.py` on the Proxmox host, used through an SSH key whose
  forced command only accepts the fixed requests documented in that file. Protected guests cannot be changed.

## v1.9
- Media tab, filled from the jellyfin, seerr and sonarr widgets: now watching, requests to approve or decline,
  recently added with posters, upcoming episodes, long unwatched films, duplicates and missing subtitles.
- Nothing on the Media tab deletes files.

## v1.10
- Ctrl+K searches apps, containers and pages. In edit mode tiles can be dragged or moved, widgets moved and hidden.
- Tiles show the app's own favicon when it has one (`app_icons: false` switches that off).
- Family page (`/family`) with chosen apps and new films, for an optional second account (`auth.guest`) that can
  reach nothing else.
- Wall display (`?wall=1`), a QR code to open the dashboard on a phone, and optional web push
  (`push: {enabled: true}`, needs `pip install pywebpush` and a certificate the device trusts).

## v1.11
- Two-step sign-in with an authenticator app (`auth.totp_secret`). Password-only HTTP Basic is then refused.
- `auth.trusted_proxies` makes the sign-in limiter see real client addresses behind a reverse proxy; five failed
  attempts raise an alert.
- `auth.tailscale_users`: sign-in through Tailscale Serve running on the same machine (loopback only).
- Edit harmless settings in the browser, download and restore a backup (without secrets).
- Optional check for a newer version (`update: {check: true, repo: "owner/name"}`) and one-click update through the
  host helper, with roll back.

## v1.12
- **TLS per service**: `tls:` on a service or widget. Omit it for no check (as before), `true` for the system
  certificate store, a path to a CA file, or a SHA-256 fingerprint to accept only that exact certificate.
- **Off on purpose**: `alerts.expected_stopped: [108, 113]` marks guests that are meant to be off. No stop alert, shown
  as "off on purpose".
- **Backup jobs**: the Backups tab shows each scheduled job, which guests it covers, which guests have no recent
  archive, and which guests are in no enabled job at all (needs the token to read `/cluster/backup`).
- **Storage forecast**: storages, including a backup target on another node, show "full in ~N d" from the last 14 days.
- **Pending updates** now include the host and a total; **failed services in containers** are listed on the Server
  tab. Both come from `pve-host-facts.sh` (`--updates` daily, `--failed` every 30 minutes).
- `/api/status` answers `304` when nothing changed, and a hidden browser tab stops polling.
- The page is now `static/labdash.css` and `static/labdash.js` (cacheable). The theme follows the system setting until
  you pick one; tabs, search fields and status dots have accessible names.


## v2.1 (website checks)
- New `site_checks:` setting for public websites: reachable (with response time), certificate days left, `sitemap.xml` (URL count, or the number of sitemaps in an index), `robots.txt`, an expected text on the home page, indexing (`indexable: true|false`) and, with `dns: true`, MX and SPF records through Cloudflare DNS-over-HTTPS.
- A "Websites" card on the Home tab shows every check per site. A failing check twice in a row sends an alert and a recovery message; warnings (for example a certificate that expires soon) are sent at most once per cooldown.
- A site with `indexable: false` (test or staging sites) may block search engines in `robots.txt`; the dashboard warns when it does not.

## v2.3 (status page)
- `/status` is one board with every website, app and device: websites with their failing checks, apps (from the tiles that have a health check), Proxmox nodes, agent hosts, containers and VMs (off-on-purpose guests are shown muted), certificates. A banner says "All systems operational", the number of warnings, or the number of problems; the tab title follows it. Refreshes every 15 seconds; `/status?wall=1` makes it larger for a wall display.
- It reads `/api/status`, so it needs the same login as the dashboard (a family guest cannot open it). There is a Status button in the dashboard header.

## v2.4 (reliability)
- **Heartbeats (dead-man's switch).** Add `heartbeats: [{name, every_minutes, grace_minutes}]` and put a token in the environment variable `LABDASH_HEARTBEAT_TOKEN` (`/etc/labdash/labdash.env`). A job reports with `curl -fsS -X POST -H "X-Token: $TOKEN" https://dashboard.pve.lan/api/heartbeat/<name>` (add `?status=fail&msg=...` when it failed). The token is only accepted in the header. Silence longer than every + grace, or a failure report, raises an alert; a recovery is announced. Shown on the dashboard ("Scheduled jobs") and on `/status`.
- **Maintenance mode.** The Maintenance button holds back all alerts for 60 minutes (messages are still logged, banner on both pages); press again to end it.
- **Swap alert.** `alerts.swap_percent` (default 70): swap of a node above the limit for 3 polls names the biggest guests.
- **Uptime for sites and hosts** (30 days) and a "Recent incidents" list on `/status`.

## v2.5 (updates and checks)
- **Update radar.** `update_checks: [{name, repo, current_url, current_path}]` compares the running version (JSON without login: Vaultwarden `/api/version` (path left empty), Jellyfin `/System/Info/Public` → `Version`, Immich `/api/server/version`, NPM `/api/` → `version`) with the latest GitHub release, every `update_check_hours` (default 6). A new release raises one info alert; the list is on the dashboard and `/status` (API field `app_updates`; `updates` is the apt-update count per guest).
- **DNS check.** `dns_checks: [{name, server, host, expect}]` asks one DNS server (for example the Pi-hole) directly over UDP whether `host` resolves, optionally to `expect`. Two failures in a row alert.
- **Cluster quorum** from Proxmox (`/cluster/status`): an alert when the cluster is not quorate. The QDevice itself is not visible to the API; its effect (quorum with one node down) is.
- **Widgets** `vaultwarden` (version, latest, status; `url` only) and `tailscale` (`url: https://api.tailscale.com`, `key_env` with an API access token: devices, online, silent > 30 days, keys expiring within 14 days).

## v2.6 (reminders, sites from the UI, optional Proxmox)
- **Reminders.** Dashboard section "Reminders" (add, done, delete). A reminder is due from its date and raises one alert; due ones also show on `/status`. Stored in `reminders.json` (`reminders_file`).
- **Sites from the UI.** "Add site" on the Websites section adds a check without editing YAML (stored in `sites_extra.json`, `sites_extra_file`; at most 20; sites from `config.yaml` stay there and cannot be removed from the UI).
- **Proxmox is optional.** Without a `proxmox:` block Labdash runs for apps, sites, hosts, heartbeats and checks only; the chip shows "Apps only" and power actions are off.
- **Structure.** PWA/QR routes moved to `labdash/pwa.py`, the operations routes to `labdash/routes_ops.py` (`register(app, ...)` with explicit dependencies; the pattern for further splitting of `app.py`).
- **CI.** A `ui` job installs Playwright and runs the browser smoke test (every tab opens without JavaScript errors).

## v2.8.2
`/api/status` is built once per `status_cache_seconds` (default 2, `0` = off) however many tabs or wall displays ask at once, and waitress runs `listen.threads` threads (default 12, was 8). This removes the "Task queue depth" warnings seen when several pages poll together.

## v2.8.1
`site_checks` entries accept `sitemap: false` and `robots: false` for sites without a sitemap or robots.txt, so a small project page is not reported as a problem.

## v2.8 (design refresh)
- **Header:** Search, Status and Theme stay visible; Maintenance, Wall, QR, exports, Notify and Sign out moved into a "⋯" menu (Esc or click outside closes it). Accent colour picker in that menu.
- **Health line** at the top of Home: "All systems operational" or "N problems and M warnings", with one chip per problem that jumps to the right section (apps, sites, jobs, DNS, quorum, certificates, reminders).
- **Sections fold** (click a heading; the choice is remembered per browser) and show a pill with their problems or warnings.
- **Status is never colour alone:** circle = ok, triangle = warning, diamond = problem, everywhere (also on `/status`).
- **One card component** for jobs, checks, reminders and sites, with a coloured edge, actions on the right and a 30-day uptime strip for sites.
- **Dialogs** (a real `<dialog>`) replace the browser input boxes for adding a site or a reminder, removing items and choosing the maintenance duration (30 min to 8 h).
- **Themes:** auto (follows the system), light, dark and high contrast; `/status` follows the same choice.
- **Mobile:** tabs as a bottom bar, secondary pills hidden, cards wrap. **Loading:** skeleton cards; empty grids say "Nothing to show yet."
- **Wall display** (`/status?wall=1`): clock, problems first and large, everything healthy folded into one line, dimmed between 22:00 and 07:00.

## v2.8.4 (watchdog)
`install/labdash-watchdog.sh` runs from cron on the Proxmox host, outside the container, and asks `/healthz` every minute. After 3 failed checks in a row it sends one "down" message (Discord webhook and/or Telegram, optional; otherwise the system log) and one when Labdash answers again. `touch /run/labdash-maintenance` silences it during work. Install with `pve-watchdog-installeren.sh` (see Projecten/Homelab); settings live in `/root/.labdash-watchdog.env`.

## v2.8.3 (safer updates)
`labdash-update` now remembers the running commit (git tag `previous-release`), and after installing waits up to 30 s for `/healthz` (address taken from `listen:` in the config). When Labdash does not answer, it goes back to the previous release automatically and exits with an error; `labdash-update --no-rollback` only warns. `labdash-rollback` goes back by hand. The first update that brings this version runs the old script; the check is active from the update after that.

## v2.9.0 (map, search, timeline)
- **Map tab ("what runs where"):** every node, container, VM and other machine with its IP, ports and the proxy names (from the NPM export) that point at it. Filter on name, IP, domain, port or id. Proxy rules that point at an address no machine uses are listed separately; these are usually old rules.
- **Ctrl+K searches everything:** apps, containers (also by IP or id), proxy names, machines, websites, widgets, scheduled jobs, open reminders, and actions such as maintenance mode, wall display and theme.
- **Timeline** (Alerts tab) replaces the alert history: alerts, power actions and system changes in one stream, grouped by day, with filters. New system entries: Labdash updated (old to new version), maintenance mode on/off, reminder done.
- Container start/stop/restart already exist as power actions: switch them on with an `actions:` block (separate write token); see the configuration example.

## v2.10.0 (escalation, weekly report, dependencies)
- **Escalation:** a "bad" alert whose problem is still open is repeated as "Still unresolved: ..." after `alerts.escalate_minutes` (default 30), then every `escalate_repeat_minutes` (default 120), at most `escalate_max` (default 3) times. It stops at the recovery message, during maintenance mode and in quiet hours. One-off failures (a failed backup task) are not escalated.
- **Weekly report:** `weekly_report: {enabled: true, day: monday, time: "08:00"}` sends one message with uptime below 100%, alert counts, dashboard actions, available updates, silent jobs, backups and storage.
- **Dependencies:** `dependencies: [{root: 112, dependents: ["*"]}]` (root = guest id). While the root guest is stopped, alerts for the dependents (app or service names; `"*"` = every app and service) are held back and named in the one "Stopped: ..." message; their recovery messages are skipped too. Everything is still written to the timeline, marked "because ... is down".

## v2.11.0 (history per service, capacity planner, offsite copies)
- **History per service:** a "History" button on every container, VM and machine in the Map tab shows what the timeline recorded about that name (alerts, actions, updates) in the last 30 days. API: `/api/timeline?about=<name>`.
- **Does a new guest fit?** (Map tab, `/api/capacity?ram=4&disk=8`): per online node a verdict from what is really in use: RAM after adding (limit 85%), swap already above 50% means full, storage (limit 90%) and the memory promised to guests.
- **Offsite copies:** `backups: {offsite_storages: [backupnode-backup]}` shows per guest whether and how old its newest copy on those storages is, and adds advice for running guests without a recent copy there (older than 8 days or none).
- Storage and node growth forecasts ("full in N days") already existed on the Server tab and in the alerts.

## v2.12.0 (more widgets)
New widget types (same `widgets:` block, secrets via `key_env`):
- `immich`: photos, videos, library size and disk use per user (admin API key).
- `homeassistant`: entity count, entities that are `unavailable` (listed), lights on (long-lived access token).
- `github`: open pull requests and the latest CI result per repository; repositories in `user: "owner/a, owner/b"`, token in `key_env` (the search API allows too few anonymous calls). Cached for 4 minutes.
- `minecraft`: players online and version through the server list ping, no login; `url: http://host:25565`.
Jellyfin, Seerr, Sonarr, Radarr, Lidarr, Transmission, Pi-hole, Vaultwarden, Tailscale already existed.

## v2.13.0 (restore test, maintenance window)
- **Restore test** (`install/restore-test.sh`, run from cron on the Proxmox host, for example monthly): restores the newest backup of one container (rotating through all of them) into a throw-away container without a network, starts it, checks that it responds and deletes it again. Result goes to Labdash as heartbeat `restore-test`: success resets the "time to test a restore" reminder and writes "Restore test passed" to the timeline; a failure raises a job alert. The temporary container id (default 9990) is only ever destroyed when its description carries the script's marker, so a real guest on that id is never touched.
- **`install/labdash-ping.sh`** (`labdash-ping NAME [fail] [message]`): the heartbeat client for any cron job, with an optional note or failure text.
- **Maintenance window** (Control tab, needs power actions): choose containers and a duration; alerts are held back and the containers restart one after another through the normal power-action path (protected guests excluded). Each must come back (running, uptime reset) before the next; the first failure stops the rest. Progress is shown live and written to the timeline.

## v2.14.0 (sign-ins and dependency audit)
- **Sign-in log** (Alerts tab): the last attempts to the login form (success or failure, name, address, browser, time), kept 90 days. The first successful sign-in from a new address raises an info alert ("New sign-in address"); the very first sign-in ever does not.
- **Sign out everywhere:** one button ends every browser session, this one included. Sessions carry an epoch number that is stored in `.session_epoch` (`auth.session_epoch_file`), so it also holds after a restart. Basic-auth scripts and the Tailscale login are separate and not affected.
- **Dependency audit:** `.github/workflows/audit.yml` runs `pip-audit` weekly and when `pyproject.toml` changes (a new advisory becomes a failing run, without blocking unrelated PRs); `.github/dependabot.yml` proposes weekly updates for pip and GitHub Actions (at most 3 open).

## v2.14.1
- `labdash-update` only moves the `previous-release` tag when the update really changed the installed commit, so running it twice no longer makes `labdash-rollback` point at the current version.
- Minecraft widget: MOTD lines that proxies such as Velocity put in the player sample (they contain colour codes) are no longer listed as players.

## v2.15.0 (security feed)
Section "Security" on the Alerts tab. Everything uses public sources without an account.
- **Vulnerabilities in your software:** for each `security.watch` entry the NVD is asked which CVEs affect the *installed* version (read from the update radar, or `version:` in the entry). CVEs that CISA lists as actively exploited (KEV) are marked, and the exploit probability (EPSS) is added. A new important CVE (`min_severity`, default high) or any exploited one raises an alert (exploited = critical, pings); the first check after a start only records what is known; a CVE disappears when you update. `ignore: [CVE-...]` hides accepted ones. Optional `NVD_API_KEY` (`nvd_key_env`) speeds up lookups; without it the feed waits 7 s between apps.
- **Certificate watch:** Certificate Transparency (crt.sh) lists every certificate for your `domains`. The first run is a silent baseline; a new name raises a warning ("new site of yours, or a certificate you did not ask for?") and is marked "new" for 14 days. `cert_ignore: [substring]` skips names.
- **Debian security updates:** `pve-host-facts.sh --updates` now also counts the pending updates that come from the security archive per container and the host; a container that starts having some is reported once. Re-run the cron/`--updates` once after updating the script.
- **Release notes:** an app that is behind shows an excerpt of the release notes, a link, and a flag when the release mentions a security fix or CVE.
- The weekly report gets a line with the number of important and exploited vulnerabilities.


## v2.15.1
- config.example.yaml: the real NVD names are `dani-garcia:vaultwarden` and `jc21:nginx_proxy_manager`. Install the facts script for a Labdash container as its own cron job (`labdash-host-facts.sh <ctid>`) so it never overwrites the Purrmox one.

## v2.16.0 (hardware health)
Section "Hardware health" on the Server tab; the data comes from the daily `pve-host-facts.sh --updates` run (or `--health`).
- **SMART detail** per disk: temperature, power-on days, reallocated and unreadable (pending) sectors, NVMe media errors. Unreadable sectors raise a problem; more reallocated sectors than last time raise a warning; a disk above `alerts.disk_temp_celsius` (60) is reported daily.
- **Temperature trend:** the CPU temperature is stored every five minutes. Now, 24 h average and maximum and the 7-day average are shown; "runs hotter than usual" (3 checks in a row) fires when the temperature is `alerts.temp_rise_celsius` (10) above the week and the last hour is clearly up too.
- **Restart needed:** per container (and host) the number of processes that still use libraries replaced by an update, and a host that runs an older kernel than the installed one. Reported once a week as info; this is what makes a security update actually active.
- **Old snapshots** (older than `alerts.snapshot_days`, 30) and the disk space reserved by stopped containers are listed so they can be cleaned up.

## v2.17.0 (own back-up, snooze links, "what now" hints)
- **Back-up of Labdash itself** (`install/labdash-backup.sh`, on the Proxmox host, daily cron): config (with its tokens), alert settings, heartbeat state, host key and a consistent copy of the history database, encrypted with AES-256 (`/root/.labdash-backup-key`) onto `backupnode-backup`. The archive is decrypted and listed before it counts; the newest 14 are kept; the result is heartbeat `labdash-backup`. Restore command is in the script header. Keep the key in the password manager: without it the archives cannot be opened.
- **Snooze link in alerts:** with `public_url: https://dashboard.pve.lan` in the config, warnings and problems about an app, guest or service end with "Snooze 4 h: <link>". The signed link (valid 24 h) opens a confirmation page behind the normal login; only the confirmation mutes the alert. Discord cannot show buttons without a permanent gateway connection, so a link is the safe equivalent; Telegram keeps its buttons.
- **"What now" hints:** warnings and problems get one line with the first thing to check (built-in for the common alert types). Add or override with `runbooks: [{match: "text in the title", text: "..."}]`.

## v2.18.0 (configuration editor, /metrics, response-time trend)
- **Configuration editor** (Control tab, opt-in: `config_editor: {enabled: true}`, needs `auth`): edit `config.yaml` in the browser. Every secret (tokens, hashes, keys, webhooks) is shown as `«hidden:N»` and keeps its value; comments and layout stay because the text itself is edited. "Check" parses the text, runs the start-up validation, builds the whole app once in memory and shows a diff; nothing is written until "Save and restart". The previous file is kept as `config.yaml.bak-ui-<time>` (newest 5) and "Restore previous" puts it back. If Labdash ever fails to start after a save: `cp /etc/labdash/config.yaml.bak-ui-<newest> /etc/labdash/config.yaml && systemctl restart labdash`.
- **`GET /metrics`** (Prometheus text format, behind the normal login; Basic auth works for a scraper): nodes, guests, apps and sites, certificates, temperatures, pending (security) updates, storages, heartbeats, known vulnerabilities, quorum.
- **Response-time trend:** apps show a 24-hour sparkline next to their response time; an app or site that stays far above its own week average (3 checks in a row, needs ~8 hours of history) raises "Slower than usual" (muted by the usual app/site mutes).

## v2.19.0 (docker, devices on the LAN, probing)
Section "Network and containers" on the Server tab, fed by `pve-host-facts.sh <ctid> --net` (add a cron line every 30 minutes, for example `*/30 * * * * root /usr/local/bin/labdash-host-facts.sh 133 --net`). Settings for the script: `LABDASH_LAN` (default 10.0.0.0/24) and `LABDASH_NPM_CT` (112).
- **Docker containers** in every running guest that has docker: state, health, restarts and image. A container that is restarting, unhealthy, or restarted since the last check raises a warning (6 h cool-down); stopped containers are listed without alarm.
- **Devices on the network:** a ping sweep plus the ARP table. The first scan is the baseline; a MAC address that shows up later raises "New device on your network" once and stays flagged with an Accept button until accepted (`lan.names: {mac: name}` and `lan.ignore: [mac]` in the config). Phones with a random MAC per network will show up once per network.
- **Probing of your sites:** the last hour of the Nginx Proxy Manager access logs: requests, client/server errors, and the addresses that ask for things like `/.env`, `wp-login` or `../`. A public address with 10 or more such requests raises "Probing from <ip>" (once a day per address). Labdash only reports; it does not block anything.

## v2.19.1
- Docker: an exited container no longer counts as "unhealthy" because of a health state it had before it stopped.
- LAN watch: devices with a random (locally administered) MAC address are listed but never reported as new; they change per network and phone.

## v2.20.0 (domains, mail DNS, public address)
Rows in the Security section (Alerts tab), configured with `domain_watch` (see `config.example.yaml`); every 12 hours.
- **Domain expiry** via RDAP: warnings at 60, 30 and 7 days (7 = problem). Registries that do not publish an expiry date (.nl) are shown as "expiry not published", not as an error.
- **Mail DNS** via DNS-over-HTTPS (Cloudflare): SPF, DMARC, MX and optional DKIM selectors. A change of those records is reported with old and new value; a missing or lax SPF/DMARC (`+all`, `p=none`) is reported once. A domain without MX and SPF is considered mail-free.
- **Public address:** the public IP and what Shodan's free InternetDB knows about it. A changed IP, a newly visible port or CVEs linked to your address raise an alert; "no open ports seen" is the good answer. Only the IP address is sent to those services.

## v2.21.0 (log errors, monthly report, auto-heal)
- **Log errors:** the half-hourly `--net` facts run counts error-level journal lines per running guest and on the host, and failed SSH logins on the host. Listed in "Network and containers". A guest that writes at least `alerts.log_errors_per_hour` (100) lines and 5 times its own norm raises "Many errors in the log of <guest>" (once a day); `alerts.ssh_failed_per_hour` (20) raises "Many failed SSH logins". The first run only sets the norm.
- **Monthly report:** `monthly_report: {enabled: true, day: 1, time: "08:00"}`. Lowest uptimes, outages with the longest duration, the noisiest alerts, actions, Labdash updates and the current vulnerability count. Events are kept for 30 days, so it covers that.
- **Auto-heal (opt-in):** `autoheal: {enabled: true}`. When an app with a guest fails `after_failures` (3) checks in a row, its guest is restarted through the normal power action (so `actions`, `allowed` and `protected_guests` apply), at most `max_per_hour` (2) times per guest, never within 10 minutes of the previous one. After the limit a "gave up" problem is sent. **`dry_run` is true by default**: it only reports "Auto-heal would restart <guest>". Set `dry_run: false` after you trust it. Restarts appear in the action history as source `auto-heal`.

## v2.22.0 (updating with a safety net)
`install/labdash-safe-update.sh` runs on the Proxmox host and upgrades the packages of containers you list in `/etc/labdash-safe-update.conf` (`<ctid>|<health url or ->|<reboot yes|no>`, one per line).
- **Dry run by default:** without `--apply` it only lists what would be upgraded per container. `--only <ctid>` limits it to one.
- **The way back:** containers on plain directory storage cannot be snapshotted, so it stops the container, makes a sparse copy of its disk in `/var/lib/vz/labdash-preupdate/`, starts it, runs `apt-get upgrade` (optionally rebooting the container), and checks: the container runs, no more failed systemd units than before, and the optional URL answers. Fine: the copy is deleted. Not fine: the container is stopped, the old disk is moved back and the container started again ("rolled back"). Needs free space for one copy; one container at a time.
- **Reporting:** results go to `/var/lib/labdash-facts/safe-update.jsonl`, the facts run hands them to Labdash: "Updated <name>: N packages", "Update of <name> rolled back" (problem) and a critical alert if the rollback itself fails. Last five also in the Hardware section. While it runs `/run/labdash-maintenance` exists so the watchdog stays quiet.
- Tested on a disposable container: a failing health URL rolled back to the old package versions and files; a normal run upgraded 89 packages, removed the copy and reported ok.
- Suggested cron once you trust it: `0 4 * * 0 root /usr/local/bin/labdash-safe-update.sh --apply >> /var/log/labdash-safe-update.log 2>&1`. Leave the containers whose downtime hurts (112, 133, 118) out of the config, or update them by hand.

## v2.22.1
- While `labdash-safe-update.sh` works on a container, Labdash does not alert about that container's stop and start (the script leaves `safe-update-active.json` in the Labdash data folder; ignored after 40 minutes). Set `LABDASH_CT` if Labdash does not run in CT 133.
- Auto-heal dry runs no longer count towards the hourly limit, so they cannot report "gave up" for a restart that never happened; a dry run reports once an hour per guest.

## v2.22.2
- `labdash-safe-update.sh` also checks docker containers: it notes which ones ran before the update and, after the reboot, starts the missing ones once (`docker start`). If any still does not run, the update counts as failed and is rolled back. Found on the Minecraft test container: after a reboot two containers stayed down although their restart policy said otherwise, and the old health check did not notice. A started-again container is mentioned in the "Updated <name>" message.
- After a Labdash update, pull the script to the Proxmox host again: `pct pull 133 /opt/labdash/install/labdash-safe-update.sh /usr/local/bin/labdash-safe-update.sh` (same for `pve-host-facts.sh`, see the facts section).

## v2.23.0
- **Bug fix:** the facts cron runs with a short `PATH` without `/usr/sbin`, so `smartctl` was never found and the SMART facts (temperature, hours, bad sectors) in the Hardware section had been empty since they were added. `pve-host-facts.sh` now sets its own `PATH`. Pull the new script to the host (`pct pull 133 /opt/labdash/install/pve-host-facts.sh /usr/local/bin/labdash-host-facts.sh`).
- **SSD wear:** per disk the life left (SMART wear-levelling / NVMe percentage used) and the terabytes written, in the Hardware section. At 20% left or less Labdash warns (once a month), at 10% or less it is a bad alert with a ping.
- **CPU use per container:** the facts script reads the cgroup counters and reports the cores each container used since the previous run; the five busiest show in the Hardware section. Useful to see what keeps the host load up (for instance a fuzzing run).

## v2.24.0 (SOC row)
- **Security (SOC) section:** if you run Wazuh in a container, the dashboard shows what it saw today: alerts by level, agents connected, honeypot and Suricata counts and the latest high-level alerts. `pve-host-facts.sh <ctid> --soc` reads the manager's `alerts.json` inside the container (default CT 134, set `LABDASH_SOC_CT`), without a password or API key. Cron: `*/5 * * * * root /usr/local/bin/labdash-host-facts.sh 133 --soc`. Pull the new script to the host (`pct pull 133 /opt/labdash/install/pve-host-facts.sh /usr/local/bin/labdash-host-facts.sh`). Without the cron the section stays hidden.

## v2.25.0
- **SOC agent alert:** when a Wazuh agent stays disconnected for 20 minutes the dashboard warns (once every 6 hours per machine); short gaps from reboots and a running safe update are ignored. Needs the `--soc` facts cron from v2.24.0.

## v2.25.1
- **Bug fix:** the SOC agent alert also warned about containers that are off on purpose (`alerts.expected_stopped`), for instance the Minecraft test container. Their agents are now ignored.

## v2.26.0
- **Back-ups and operations section:** age, size and encryption of the daily database dumps (`/mnt/pve/backupnode-backup/db-dumps`), how full the back-up disk is with a growth forecast ("full in ~N d", measured after a week), the size of the to-be-deleted folder and the fail2ban bans of the Proxmox host. Needs `*/30 * * * * root /usr/local/bin/labdash-host-facts.sh <ctid> --ops`.
- **Dump alert:** a database dump that is missing or older than 26 hours warns (once a day); a back-up disk with less than 10% free or full within 14 days warns every 3 days.
- **SOC:** a status line on top ("all quiet", "check", "attention") and the top 5 source IPs of the honeypot and Suricata alerts today.

## v2.26.1
- **Bug fix:** the size of a database dump in the Back-ups and operations section showed "0 GB" for small files; it now shows kB or MB.

## v2.27.0
- **Noisy Suricata rules:** the Security section lists the four rules that fired most today with their sid and the exact line to silence one (`echo <sid> >> /etc/suricata/disable.conf`). Nothing is changed from the dashboard.
- **Wazuh queue:** agents that report "event queue is full" are shown, and 50 or more of them in a day trigger one warning per agent per day.
- **Security status** no longer counts agents of containers that are off on purpose (`alerts.expected_stopped`).
- **To-be-deleted folder:** the largest items with size and age.
- **Vaultwarden failed sign-ins** of the last 24 hours (count and top addresses, no user names); 5 or more trigger a warning once a day.
- **New open ports:** the facts run records which ports each container listens on; a port that appears later shows up for a week and sends one notice (the first run only builds the baseline).
- **Container back-ups on backupnode:** how many dumps exist, their total size and the biggest per container.

## v2.28.0
- **Outside tab:** information from outside your network, from public sources that need no account or key. Weather for your place (now, 7 days, rain in the next 2 hours, UV, sunrise and sunset), air quality and pollen (Open-Meteo), moon phase, the next Dutch public holidays and your own countdowns, exchange rates (Frankfurter), the status of GitHub, Discord and Cloudflare (their status pages), news (NOS, Tweakers) and security news (Security.nl, BleepingComputer, The Hacker News). Only the coordinates you configure leave your network; feeds are parsed without entity expansion and only `http(s)` links become links.
- Off by default. Add to `config.yaml`:

```yaml
outside:
  enabled: true
  place: Amsterdam
  lat: 52.37
  lon: 4.90
  interval_minutes: 15          # 5 or more
  # optional: news / security / status are lists of {name, url, limit}; currencies are ISO codes; countdowns are {name, date}
  currencies: [USD, GBP]
  countdowns:
    - {name: Summer holiday, date: "2027-07-10"}
```

## v2.28.1
- **Polish after a full check in the browser:** links on the Outside tab use the theme colour instead of default blue; the action buttons of widget cards wrap instead of making the Home page scroll sideways; a card with many figures is twice as wide; the Tweakers feed is the live one (the old default had not been updated since April 2025); the noisy Suricata rules that are already switched off in `disable.conf` are marked as such instead of being suggested again.

## v2.29.0
- **Since yesterday** (Home): alerts and actions of the last 24 hours at a glance.
- **RAM advice** (Server): containers that never come near their memory, and containers that are tight, from the stored samples.
- **Forgotten back-ups:** a running guest that no enabled job includes warns after six hours (once a week).
- **Tailscale keys:** a key that expires within seven days warns.
- **Home Assistant widget** also shows who is home, waiting updates, low batteries and temperatures.
- **`expected_off: true`** on a widget shows "off on purpose" instead of a problem.
- **App badge:** the installed app shows the number of problems on its icon.
- **Outside tab:** weather warnings (`warnings_area: Noord-Brabant`, MeteoAlarm), emergency calls (`incidents: [{name, url}]`, any RSS feed) and an agenda from iCalendar addresses (`calendars: [{name, url}]`: family calendar, waste collection).

## v2.29.1
- **Widget cards:** a card with many figures takes its own full row with compact figures, so it no longer stretches the cards next to it; long item names are cut off instead of running outside the card.

## v2.33.0

- Hardware box: a 24 hour temperature graph per sensor.

## v2.32.1

- Minecraft world facts: container, world folders and backup folder can be set in `/etc/labdash-facts.env`
  (`LABDASH_MC_CT`, `LABDASH_MC_WORLDS`, `LABDASH_MC_BACKUPS`).

## v2.32.0

- Minecraft world: age of the last backup, and a warning when the world changed long after it.
- Back-ups: size of the latest archive and the change since the one before.
- SSD: estimated time left, once the wear has moved over at least two weeks.
- GitHub card: open Dependabot alerts (the token needs "Dependabot alerts: read").

## v2.31.0

- Host scripts set their own `PATH`, so they work from cron; a test guards this.
- `labdash-safe-update.sh` waits up to about three minutes for a health address and reports the heartbeat `safe-update`.
- New host jobs: `labdash-bootcheck` (all guests up after a restart) and `labdash-ports` (new listening ports).
- Minecraft: `labdash-mc-backup` (hourly) and `labdash-mc-restore` for inside the server container.
- Warnings for a nearly empty battery, an open door or window before rain, and a backup that suddenly grows.

## v2.30.0
- **Usage section** (Server): internet outages of the last 30 days, traffic per guest (today and 7 days), disk growth per guest over the week and Minecraft playtime.
- **Cron jobs:** start a job as `labdash-run NAME command` (install/labdash-run.sh) and the dashboard shows how it ended and warns when it failed. Only the exit code and duration are kept.
- **Minecraft world size** in Back-ups and operations (`LABDASH_MC_CT`, default 136).
- **Widgets:** Pi-hole shows the most blocked domains and busiest clients, Transmission the total downloaded and ratio, Home Assistant open doors and windows, motion and energy meters.

