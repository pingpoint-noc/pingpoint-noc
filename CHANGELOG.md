# Changelog

All notable changes to PingPoint NOC. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project uses [Semantic Versioning](https://semver.org/). Schema changes are numbered migrations (see `storage/migrations.py`);
security notes for each release are also in [SECURITY.md](SECURITY.md).

## [Unreleased]

### Added: the Overview works in any window size
- "Board only" (`B`, the "..." menu, the command palette or `#/overview?board=1`): the global status line and the table of machines, fitted to the window. On a narrow window it is a list without the history. The room left under the table shows recent alerts, the busiest machines, the latest logs and shortcuts to the other views.
- Between 701 and 1000 px the Overview keeps the CPU, memory, disk and ping figures (CPU and memory below 850 px).

### Fixed (phone header)
- The status badge starts on the same edge as what is under it, on a phone and in "Board only".
- On a phone the header buttons sit in three aligned rows instead of being scattered, and the "..." menu opens inside the screen.

### Fixed (Proxmox)
- A virtual machine no longer shows more than 100 % of memory: the figure was what its process takes on the hypervisor. It is now the memory the guest reports (balloon driver), and "–" when the guest reports none.

### Changed: the web interface was reorganised
- Four views in the header (Overview, Topology, Logs, Settings; keys 1 to 4) instead of eight, and no global "Target" selector. A machine has its own view with subtabs: Summary, Traffic (was Bandwidth & Interfaces), Flows (was IPFIX & NAT), Logs (was Syslog Stream) and Timeline (was Incident Timeline). Old links still open the same view.
- Overview is the alerts and one table of machines (history, CPU, memory, disk, ping), problems first. The greeting, the machine pills and the repeated indicator cards are gone.
- "Health & Inventory" is now Settings > System. Settings has one row per alert rule (switch and thresholds together) and a save bar that stays in view.
- Topology: one toolbar, the type filter in a menu and the legend folded under the map.
- Less noise everywhere: data freshness only stands out when the data is old, no banner when nothing fires, shorter subtitles.

### Fixed (interface)
- A guest switched off on purpose no longer marks the platform as down, and shows as switched off in the machine table. A machine watched only by ping shows its history there.
- Topology cards no longer overlap.

### Fixed

- Constant disk writes at rest: every storage operation opened its own SQLite connection, so the `-shm` file was rebuilt
  thousands of times per alert cycle. Long-running services now hold one idle connection (`keep_open()`).
- Incident Timeline: stepping forward to the present after having been back for a while now returns to the live window.
- Topology: ignoring a machine forgets its selection, so bringing it back no longer reopens its dialog on a hidden tab, where it
  swallowed the next click.

### Added
- **Memory alert threshold per device** (Settings > Monitored Targets): `memory_threshold_pct`, 10 to 100, replaces the global threshold for that device only, like the per-device bandwidth limit. For a host whose memory is full on purpose, such as a ZFS NAS that caches in RAM. No migration.
- The graphical screen of a VM has a **Paste** button, and Ctrl+V / Ctrl+Shift+V, that type the clipboard into the VM key by key, since the VM's VNC does not share the clipboard; Ctrl+Alt+V sends a real Ctrl+V to the VM. Limit 4096 characters; if the browser refuses to read the clipboard it moves to the Keyboard box, where pasting works.
- Topology cards say DNS, SWITCH or AP when the device has that role.
- The Topology map is locked until "Move & zoom" is pressed, so scrolling the page no longer zooms or drags it; the console button of the list is larger and says what it opens; the page behind the phone's detail sheet no longer scrolls.
- The machine detail is a dialog in the middle of the window (a bottom sheet on a phone), with its own scroll between a fixed
  title and the ways in (terminal, web interfaces, Overview), kept at the top; it closes with a click outside and, on a phone, by pulling it down.
- Incident Timeline: arrows to move the window, click an event to centre on it, the syslog messages in the chart's tooltip, markers grouped with a count, series named as in the legend (no more duplicate "Peak" series there).

### Fixed
- A device with its own memory threshold shows it in the Health view (value, tooltip and colour, from the new `memory_limit_pct` of `/api/host-health`) and on the memory line of its history chart, instead of the global limit.
- Guests deleted in Proxmox are forgotten after the next complete poll (they stayed forever as stopped machines).
- Topology: a silenced alert no longer colours the card or adds to its alert count, and the terminal shortcut sits a few pixels lower so it does not crowd the alert badge on the card's corner.
- Topology places a machine below what it sits behind, so a switch is no longer drawn under the machines that depend on it and the dependency arrows point down. The "Proxmox Hosted Guest" lines get their dashed style (they never did). The map picks the cards per row from the width and height of the panel, is centred on what is drawn and redraws when the window changes.
- The Topology toolbar and legend keep their places at any width; the header's Refresh icon is level with its label below 1101 px; the Save/Remove column of the settings tables stays in view.
- The "Alert fired" line of the Incident Timeline no longer disappears on a window resize.
- A Proxmox guest that is stopped and not set to start with the host raises no ping, stale-source or interface alert and shows as "Switched off in Proxmox" (also in the Overview, where it no longer counts as a device that needs attention). A stopped guest with autostart still alerts.
- `/api/availability-report` is kept in memory for 5 minutes (per `days` value). The Health view asks for it on every refresh and each answer scanned up to 15 days of samples (5-8 s on a 1 GB database), which with one open tab read about 15 GB of disk an hour and kept the container's I/O pressure above 20 %. The report moves by whole outages, so five minutes of memory costs no accuracy; its `generated_utc` shows the age.
- Retention no longer makes the collectors time out every hour. `device_metrics` and `interface_samples` had no index by time, so the hourly purge and the size cap read the whole database inside the write transaction (up to 15 s without a sample). Migration 9 adds the two indexes and old rows now go in batches of 20 000, one transaction each, with a short pause between them.
- `syslog_burst` ignores a package upgrade's `daemon-reload` and the Python fork warning of `unattended-upgrade`, which filled a minute on every Ubuntu guest each morning.

### Changed
- `host_memory_high` fires only after memory stays above the threshold for 5 minutes (a cache-heavy NAS brushes the limit for a minute or two).
- The collectors log a good poll at DEBUG instead of INFO. At INFO they were over half of the host's own syslog and shortened the history kept under the size cap.
- A machine watched only by ping shows its round-trip time and packet loss in the Overview ribbon instead of an empty gap. The link buttons' arrow is an icon centred in its button, and the label and the new-tab arrow highlight separately on hover (they are different actions).
- A machine that only answers ping (a switch, a host with no agent, syslog or flows) no longer shows traffic and log cards full of zeros: they are hidden and a note says why. A machine that normally sends that data keeps them, so a real quiet window still shows 0.
- Terminals: room around the text (it no longer touches the left edge), A−/A+ and Ctrl + wheel change the text size (remembered), a click anywhere in the terminal focuses it, and the "Console controls" help opens only the first time ever; after that every console starts as the person last left it.
- Web link and terminal buttons share one look (the terminal is accent-outlined instead of a solid blue block, a square arrow beside each); suggested links are named after what they open (Router, AdGuard, Pi-hole).
- The suite is checked on Python 3.14 as well as 3.13 (CI matrix; the Docker image is now 3.14). The reference deployment stays on 3.13.
- Phone layout: Overview section headers stack their title, description and buttons instead of squeezing the description into a
  column a few words wide; indicator cards let the small label drop under the value, and an address no longer breaks mid-number.
  Each syslog line is a card on a phone (time and severity, machine, the whole message, the Inspect button) instead of a table that
  scrolled sideways with the message off screen.

### Added
- Resources by Machine shows each machine's web links (saved ones, or the suggested Proxmox/VM console page) next to History and Open.
- The hypervisor's certificate can be verified: name Proxmox's own CA file in `MININOC_PVE_CA_FILE` (or `MININOC_PVE_<DEVICE_ID>_CA_FILE`, `ca_file` in the device's poll config) and the poller and the consoles refuse a machine whose certificate does not chain to it, before sending the API token. `python -m tools.pve_ca` checks a host against a CA file. Verification stays off without a CA file, as before. Python 3.13's strict X.509 mode is relaxed for this check because Proxmox's CA has no key usage extension.
- `python -m tools.scrub_secrets`: removes the Proxmox token secret that a hypervisor left in the database when enrolling, once the environment file holds it (`MININOC_PVE_<DEVICE_ID>_TOKEN_SECRET`); a dry run unless `--apply`, and it never prints a secret. The poller now prefers the environment over the database for the token, so a stale stored one cannot override it.
- A notice when Proxmox shows a machine nothing monitors yet (the NEW cards of Topology): once per machine, to the destinations that have the daily summary on; the first run only learns what is waiting. A switch in Settings (next to the daily summary) turns it off. Machines left out of the list can be brought back in Settings > Targets (*Ignored machines*, `GET /api/guests/ignored`), not only through the API.
- `deploy/openwrt-setup.sh` makes an OpenWrt access point report to the NOC (read-only SNMP for the NOC's address only, syslog, the NOC's SSH key); `install.sh` now also checks that `asyncssh` is installed, and `tools.add_device --type` lists `ap`.
- Copy and paste in the web terminals: Ctrl+C copies a selection (the interrupt key when nothing is selected), Ctrl+Shift+C always copies, Ctrl+V pastes (bracketed paste included), right click copies or pastes; the Paste button uses the same path.
- SSH terminal for machines outside Proxmox (an OpenWrt access point, a switch, any Linux box), per machine in Settings (`ssh_port`,
  `ssh_user`, `ssh_auth`): trust on first use of the machine's host key (shown as a fingerprint, saved, and enforced before any password
  is sent), then a password asked on the page (never stored, logged or audited) or the NOC's own ed25519 key (created on first use,
  mode 600, beside the database; its public half is shown in Settings). Same tickets, limits and audit trail as the Proxmox consoles;
  `asyncssh` is a new dependency. `GET /api/console/status` gains `ssh`, and `GET /api/console/ssh-key` returns the public key.
- "Access point" is its own device type (it was lumped with Switch); it sorts after the switch and suggests its web page.
- Disk health (G20), opt-in per host with `MININOC_DISK_HEALTH=yes bash bootstrap.sh` (kept on a re-run, `=no` turns it off): the agent reads
  SMART (overall result, temperature, bad-sector counters; NVMe wear) through `smartctl`, ZFS pool health and `mdadm` state with plain `sh`/`awk`,
  at most every 10 minutes (`DISK_HEALTH_INTERVAL`) and without waking a sleeping disk. `mininoc-agent.sh --disk-health-json` prints what it sees.
  Stored as ordinary device metrics (no migration), shown in a new *Disk health* column of Resources by Machine (hidden until a machine reports
  it; it opens into one line per disk, pool or array with a tap or Enter, and opens by itself when something fails) and judged by four rules, all with a toggle and a guidance entry: `disk_health_failed` (critical: SMART failing, pool or array not
  healthy), `disk_temperature_high` (60 C, settable), `disk_wear_high` (90 %, settable) and `disk_bad_blocks_increase` (a rise in the last
  24 h, never the value itself). The demo NAS has a hot disk and a degraded pool.
- "All machines" entry in the Target list (`device=all` in links): fleet views keep working, Bandwidth, Flows and Timeline ask for a
  machine, and Syslog mixes the newest events of every machine with a Machine column (`GET /api/logs`; Inspect on a line picks its machine).
- Migration 6: index `idx_syslog_ts` on syslog events by time, for the stream of every machine.
- The card of the selected machine pulses for a second when Topology opens.
- The last machine picked is remembered in the browser.

### Fixed
- The agent no longer reports a socket-activated service (`ssh` on Debian 13 and Ubuntu) as inactive while its socket is listening; that raised a false `host_service_down` warning.
- `dns_service_down` raised two false critical alerts: a single slow answer (1031 ms between samples of 0.3 ms) and the collector's own
  `Storage error: database is locked` while the hourly retention held the write lock. Latency now has to stay over the threshold in 3
  consecutive samples (about 90 s); a storage error of the collector no longer counts as a DNS outage (a probe timeout or SERVFAIL still
  fires at once). SQLite `busy_timeout` goes from 5 s to 30 s so the retention no longer drops syslog, ICMP and DNS writes.
- The indicator cards of the selected machine have one width whatever the machine: four fixed slots per ribbon (a free slot stays empty), both
  ribbons the same width, side by side from 1280 px as before (stacked below). A DNS machine with four cards used to squeeze the last two to 58 px and cut
  their text, and picking another machine moved everything. The small print of a card now wraps instead of being cut.
- The service pills of Device Health keep a gap between them and between lines when they wrap.
- The alert engine no longer measures every table of the database (row counts and `dbstat`) in each cycle just to read the disk forecast
  (`get_capacity_view(..., include_sources=False)`): with `disk_full_forecast` on, that was 5-20 s of CPU every 30 s on a database of a gigabyte.
- Resources by Machine reduces the history of its miniatures inside SQLite (`get_device_metrics_buckets`, at most 48 averaged slices) instead of
  building a Python row for every sample: the 7 day range took 8 s for nine machines, mostly Python. A series with fewer samples than slices is kept as it is.
- `get_latest_metric_rows` (used by the alert engine every cycle and by the Health, Overview and fleet views) now seeks the newest sample of
  each metric by index instead of joining the names with the table, which made SQLite read every row of the device: 0.4-0.9 s per call on a
  6-million-row table, enough to keep a small container at 100 % CPU and raise `host_cpu_high` on the NOC itself. The cost no longer grows
  with the amount of history.
- Half-screen layout (701-1000 px): the Health tables (collectors, device health, Resources by Machine, coverage) and the Syslog console no
  longer scroll sideways. The Facility column of the console gives way to the message, which breaks long unbroken text instead of widening the page.
- `tools.preflight` on a fresh install: "Health" no longer fails because `/api/health` needs a session (it warns and takes
  `--token` or `MININOC_PREFLIGHT_TOKEN`); "ICMP data" warns instead of failing while no device is monitored; with the native flow
  receiver and no nfdump the flow-expiry checks give way to one "Flows" line instead of two warnings.

### Changed
- `syslog_burst` and the learned burst threshold no longer count session housekeeping (pam session opened/closed, logind sessions,
  systemd session scopes and user manager, the accepted key and the disconnect of an ssh login): logging in many times, by hand or from
  a script, is not a flood (one root login writes about 35 lines). Failed logins and pre-authentication closes still count. The
  per-device `syslog_burst_ignore` pattern adds to this filter.
- The same filter now also skips what the end of a login session writes (the user manager stopping) and the normal container
  lifecycle on a Docker host or in a guest that runs Docker (bridge and veth plumbing, container mounts and scopes, containerd
  shim messages, the overlayfs file-handle notice) plus two informational systemd lines. A build or a redeploy of a few
  containers is not a flood; Docker warnings and errors, forced kills and everything else still count. The alert text says
  "usual" instead of the Spanish "habituales".
- A browser that never picked a machine (or whose remembered machine is gone) opens on "All machines" when there is more than one;
  a machine picked by hand is still remembered and wins.
- No fade of the main area on first paint (the fade stays on view switches).
- Picking a machine refetches only what depends on it (about half the requests, in parallel); the Target list lets go of the focus after a pointer pick.

## [0.1.0] - 2026-11-15

First tagged release.

### Added
- Collectors: ICMP (latency, jitter, loss, p95), SNMP v1/v2c/v3, native syslog receiver (UDP 514), native NetFlow v5/v9 and
  IPFIX receiver (UDP 2055; `nfcapd` is still used when installed), Proxmox VE poller (hosts, VMs and containers), DNS poller
  (Pi-hole, AdGuard Home or a probe), and a telemetry agent for Linux hosts reporting `virt` (VM, container or physical).
- Alert engine with per-device tuning, learned thresholds, ICMP loss and latency that must last before they fire (120 s and
  300 s), `interface_speed_drop`, disk-full forecast and a daily digest.
- Web interface: overview, topology, health and inventory, capacity and trends (including *Resources by Machine*), bandwidth,
  flows, syslog and timeline; a first-run "Getting started" guide in Settings.
- One-command onboarding scripts for Linux hosts and containers, Proxmox VE and MikroTik routers; the syslog forwarding goes
  through a bounded, validated rsyslog queue and works around the AppArmor profile of `rsyslogd` in Ubuntu 24.04 containers.
- `GET /api/metrics` (Prometheus), `GET /api/setup/status`, `GET /api/resources/fleet`.
- `pyproject.toml` (editable install and console scripts such as `pingpoint-api`) and hashed lockfiles
  (`requirements.txt`, `requirements-dev.txt`) compiled from it with `uv pip compile`.

### Changed
- `scenario.py` is neutral: no addresses, UTC by default; new devices take the zone from `MININOC_TZ`.
- Which devices cannot be removed now comes from the server (`protected` in `/api/nodes`).
- The installer keeps the native syslog and flow receivers on update.

### Security
- Host enrolment always needs `MININOC_ENROLL_TOKEN`; the first administrator over HTTP needs `MININOC_ADMIN_TOKEN`.
- Proxy headers are honoured only from `FORWARDED_ALLOW_IPS`; strict CSP, HSTS over https and other security headers;
  `/docs` off unless `MININOC_API_DOCS=1`; failed sign-ins are logged.
- Limits on what a sender chooses (field lengths, timestamps), a list of allowed syslog senders and bounded device creation
  from unknown ones.
- Per-address rate limits on enrolment, script downloads and telemetry (429 with `Retry-After`).
- `POST /api/logout` ends the session on the server (schema version 5).
- Every systemd unit is sandboxed (`ProtectHome`, `PrivateDevices`, `SystemCallFilter`, `RestrictAddressFamilies`, ...),
  tried first in an unprivileged LXC container.
- CI runs with a read-only token.

[Unreleased]: https://github.com/pingpoint-noc/pingpoint-noc/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/pingpoint-noc/pingpoint-noc/releases/tag/v0.1.0
