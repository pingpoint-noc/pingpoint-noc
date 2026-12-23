"""Periodic alert evaluation engine for Mini-NOC (Phase 4).

Evaluates the rules of notify.KNOWN_RULE_IDS (19) every 30 s across all monitored devices. The original four:
1. interface_down: interface with oper_status != 'up'.
2. high_bandwidth: interface rx_bps or tx_bps above threshold for 2 minutes (120 s).
3. failed_logins: more than 5 failed login syslog events in 1 minute (60 s).
4. stale_source: collector pulse (last_success_utc) older than 5 minutes (300 s).
The others (flows, flapping, errors, DNS, host health, ICMP, Proxmox, syslog burst) are documented in
docs/ajustes-y-notificaciones.md.

Follows the pending -> firing -> resolved state machine without duplicating active alerts.
"""

import argparse
from datetime import datetime, timezone
import ipaddress
import logging
import os
import re
import time

from alerts import digest, guest_power, new_guests
from alerts.holds import HoldContext, dependency_depth
from alerts.notify import build_notifiers
from urllib.parse import quote

from api.services import ALERT_GUIDANCE, STORAGE_STATE_NAMES, compute_rates_from_samples, newest_disk_health_rows
from storage import create_repository


LOGGER = logging.getLogger("mini_noc.alerts")
COLLECTOR_NAME = "alerts"
HOST_DEVICE_ID = "mini-noc-host"

# Optional push channel (ntfy). main() sets it from MININOC_NTFY_URL; None means notifications are off.
NOTIFIER = None

# Address of the web (for example http://noc.example.test), used to put a link to the timeline in a firing
# notification. Empty means no link. refresh_notifier() reads it from the settings (env MININOC_PUBLIC_URL as fallback).
PUBLIC_URL = ""

# Hysteresis when resolving: a firing alert resolves only after this many good evaluation cycles in a row, so a
# problem that comes and goes does not produce a firing/resolved pair (and two messages) every time.
# The library default is 1 (resolve at once, the original behaviour); the service asks for 2 (see main()).
RESOLVE_CYCLES = 1
# Interfaces that exist for plumbing, not as links somebody depends on: loopback, Docker and Kubernetes bridges and
# veth pairs, libvirt and Proxmox firewall bridges, tap devices. They go down and up with their containers and
# VMs, so "down" there is normal. The same idea as LibreNMS's bad_if_regexp; matched against ifDescr/ifName.
DEFAULT_IGNORED_INTERFACES = (
    r"^(lo\d*|docker\d*|br-[0-9a-f]{6,}|veth\w+|virbr\d+|fw(br|pr|ln)\w+|tap\d+i\d+|"
    r"cali\w+|flannel\.\d+|cni\d+|cilium_\w+|lxcbr\d+|lxdbr\d+)$"
)
IGNORED_INTERFACES_RE = re.compile(DEFAULT_IGNORED_INTERFACES, re.IGNORECASE)


def device_bandwidth_limit(repo, device_id):
    """The absolute bit/s limit a device has in its settings (key bw_threshold_bps), or None. A bad or non-positive value is
    ignored (the API validates it on save, so this only guards hand-edited rows)."""
    raw = repo.get_device_settings(device_id).get("bw_threshold_bps", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def device_memory_threshold(repo, device_id):
    """The memory percentage a device has in its settings (key memory_threshold_pct), or None. A bad or out-of-range
    value is ignored (the API validates it on save, so this only guards hand-edited rows)."""
    raw = repo.get_device_settings(device_id).get("memory_threshold_pct", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if 10 <= value <= 100 else None


def device_ignored_interfaces(repo, device_id):
    """The compiled "also ignore" pattern a device has in its settings (key ignored_interfaces), or None. An invalid
    pattern is ignored (the API validates it on save, so this only guards hand-edited rows)."""
    extra = repo.get_device_settings(device_id).get("ignored_interfaces", "")
    if not extra:
        return None
    try:
        return re.compile(extra, re.IGNORECASE)
    except re.error:
        return None


INTERFACE_RULE_IDS = ("interface_down", "interface_flapping", "interface_errors", "high_bandwidth", "interface_speed_drop")
# Discards are mostly deliberate drops (multicast and IPv6 noise the host ignores, broadcast filtering on a bridge),
# not a damaged link: every host of a quiet LAN shows about 20 a minute. A discards-only interface needs this many
# times the errors threshold (1000 in 5 minutes by default) before it is reported.
DISCARD_THRESHOLD_FACTOR = 100
DEFAULT_BW_UTILIZATION_PCT = 80  # share of the link speed; the absolute threshold is only the fallback
DEFAULT_SERVICE_RESOLVE_CYCLES = 2
# interface_flapping (K14): starting values from general guides, to be tuned with the lab's own data.
DEFAULT_FLAP_CHANGES = 3
DEFAULT_FLAP_WINDOW_SECONDS = 300
# interface_errors: errors + discards must GROW by at least this much inside the window, over at least this many
# polls. Starting values (the lab counters are all 0, so there is nothing to tune them with yet).
DEFAULT_ERR_WINDOW_SECONDS = 300
DEFAULT_ERR_MIN_INCREASE = 10
DEFAULT_ERR_MIN_INTERVALS = 3
COUNTER32_WRAP = 2 ** 32
DEFAULT_DNS_LATENCY_THRESHOLD_MS = 500.0
DEFAULT_DNS_BLOCKLIST_MIN_QUERIES = 100
# Host health (K78): CPU, memory and disk of a device, read over SNMP HOST-RESOURCES-MIB (K76). 90 % because the
# RouterOS CHR of the lab sits at 83 % memory when healthy. CPU must stay high for a while: a peak is normal.
DEFAULT_HOST_CPU_PCT = 90
DEFAULT_HOST_CPU_HOLD_SECONDS = 300
# Memory above the threshold must last this long: a NAS caches in RAM and brushes the limit for a minute or two (ZFS ARC).
DEFAULT_HOST_MEMORY_HOLD_SECONDS = 300
DEFAULT_HOST_MEMORY_PCT = 90
DEFAULT_HOST_DISK_PCT = 90
# A health sample older than this is not evidence of the present (stale_source reports the silent collector).
HOST_METRIC_MAX_AGE_SECONDS = 600
# Disk health (G20): the agent reads the disks every 10 minutes by default, so a sample stays valid for an hour. A disk that is hot or
# worn is a warning; one that failed its SMART check, or a pool or array that is not healthy, is critical. Sector counters are never judged
# by their value, only by a rise inside this window (an SSD that logged one uncorrectable error last year must not warn forever).
DEFAULT_DISK_TEMP_C = 60
DEFAULT_DISK_WEAR_PCT = 90
DISK_TEMP_CLEAR_MARGIN_C = 3
DISK_BAD_BLOCKS_WINDOW_SECONDS = 86400
# ICMP (K80): loss of the last sample of five pings (two lost packets reach 40 %) and the mean RTT.
DEFAULT_ICMP_LOSS_PCT = 40  # a sample is 5 pings (20 % per ping): 40 % = two lost pings, one is routine ICMP rate limiting
DEFAULT_ICMP_LATENCY_MS = 150
# A breach must last this long before it warns: a Wi-Fi client or a busy host crosses the line for a minute or two all day (98 latency
# warnings in 24 h on a home LAN). A host that is really down is still caught by the loss rule after 2 minutes.
DEFAULT_ICMP_LOSS_HOLD_SECONDS = 120
DEFAULT_ICMP_LATENCY_HOLD_SECONDS = 300
# Proxmox VE storage usage alert threshold (percentage)
DEFAULT_PVE_STORAGE_PCT = 85.0
# Syslog burst alert rule (L2 §10.1): burst threshold and window in seconds
DEFAULT_SYSLOG_BURST_THRESHOLD = 50
DEFAULT_SYSLOG_BURST_WINDOW_SECONDS = 60
DEFAULT_SYSLOG_BURST_FACTOR = 3  # a burst must also be >= factor x the sender's usual rate
SYSLOG_BURST_BASELINE_WINDOWS = 60  # usual rate = average over the 60 windows (1 h) before the current one

RULE_TOGGLE_KEYS = (
    "rule_high_bandwidth_enabled",
    "rule_interface_down_enabled",
    "rule_failed_logins_enabled",
    "rule_stale_source_enabled",
    "rule_flow_port_scan_enabled",
    "rule_interface_flapping_enabled",
    "rule_interface_errors_enabled",
    "rule_flow_new_destination_enabled",
    "rule_dns_service_down_enabled",
    "rule_dns_blocklist_dropped_enabled",
    "rule_host_cpu_high_enabled",
    "rule_host_memory_high_enabled",
    "rule_host_disk_high_enabled",
    "rule_host_service_down_enabled",
    "rule_icmp_loss_high_enabled",
    "rule_icmp_latency_high_enabled",
    "rule_pve_storage_high_enabled",
    "rule_syslog_burst_enabled",
    "rule_disk_full_forecast_enabled",
    "rule_interface_speed_drop_enabled",
    "rule_disk_health_failed_enabled",
    "rule_disk_temperature_high_enabled",
    "rule_disk_wear_high_enabled",
    "rule_disk_bad_blocks_increase_enabled",
)
# Rules that are off until someone turns them on: a new forecast rule must not wake anyone before its limits are reviewed.
DEFAULT_OFF_TOGGLES = frozenset({"rule_disk_full_forecast_enabled"})
# interface_speed_drop: how long the alert stays open after the negotiated speed fell (it closes earlier if the speed comes back).
SPEED_DROP_HOLD_SECONDS = 86400


def format_link_speed(bps):
    """1_000_000_000 -> '1 Gbit/s', 100_000_000 -> '100 Mbit/s'."""
    bps = int(bps)
    if bps >= 1_000_000_000 and bps % 100_000_000 == 0:
        return "%g Gbit/s" % (bps / 1_000_000_000)
    if bps >= 1_000_000:
        return "%g Mbit/s" % (bps / 1_000_000)
    return "%g kbit/s" % (bps / 1000)


# disk_full_forecast: warn when the forecast says the disk of the NOC host fills within this many days; critical within the second.
DISK_FORECAST_WARN_DAYS = 14.0
DISK_FORECAST_CRITICAL_DAYS = 3.0


def load_effective_settings(repo, cli_defaults=None):
    """Load settings from repository, falling back to CLI defaults."""
    saved = {}
    try:
        saved = repo.get_settings()
    except Exception as exc:
        LOGGER.warning("Could not read rule settings from storage: %s", exc)

    def get_val(key, default_val, is_float=False):
        if key in saved:
            raw = str(saved[key]).strip()
            try:
                if is_float:
                    val = float(raw)
                else:
                    val = int(raw)
                if val > 0:
                    return val
            except ValueError:
                pass
        if cli_defaults is not None:
            cli_map = {
                "alert_bw_threshold_bps": "bw_threshold_bps",
                "alert_bw_hold_seconds": "bw_hold_seconds",
                "alert_failed_logins": "failed_logins",
                "alert_stale_seconds": "stale_seconds",
                "alert_port_scan_threshold": "port_scan_threshold",
                "alert_port_scan_window_seconds": "port_scan_window",
                "alert_rare_conn_duration_seconds": "rare_conn_duration",
                "alert_new_dest_learning_hours": "new_dest_learning_hours",
                "alert_new_dest_baseline": "new_dest_baseline",
                "alert_new_dest_burst": "new_dest_burst",
                "alert_new_dest_window_seconds": "new_dest_window",
                "alert_flap_changes": "flap_changes",
                "alert_flap_window_seconds": "flap_window",
                "alert_err_window_seconds": "err_window",
                "alert_err_min_increase": "err_min_increase",
                "alert_err_min_intervals": "err_min_intervals",
                "alert_dns_latency_threshold_ms": "dns_latency_threshold_ms",
                "alert_dns_blocklist_min_queries": "dns_blocklist_min_queries",
                "alert_host_cpu_pct": "host_cpu_pct",
                "alert_host_cpu_hold_seconds": "host_cpu_hold_seconds",
                "alert_host_memory_pct": "host_memory_pct",
                "alert_host_disk_pct": "host_disk_pct",
                "alert_disk_temp_c": "disk_temp_c",
                "alert_disk_wear_pct": "disk_wear_pct",
                "alert_icmp_loss_pct": "icmp_loss_pct",
                "alert_icmp_latency_ms": "icmp_latency_ms",
                "alert_syslog_burst_threshold": "syslog_burst_threshold",
                "alert_syslog_burst_window_seconds": "syslog_burst_window_seconds",
                "alert_syslog_burst_factor": "syslog_burst_factor",
            }
            attr = cli_map.get(key)
            if attr and hasattr(cli_defaults, attr):
                return getattr(cli_defaults, attr)
        return default_val

    toggles = {}
    for r_key in RULE_TOGGLE_KEYS:
        if r_key in saved:
            val_str = str(saved[r_key]).strip().lower()
            if val_str in ("false", "0", "no", "off"):
                toggles[r_key] = False
            else:
                toggles[r_key] = True
        else:
            toggles[r_key] = r_key not in DEFAULT_OFF_TOGGLES

    learning_hours = get_val("alert_new_dest_learning_hours", 24.0, is_float=True)
    return {
        "bw_threshold_bps": get_val("alert_bw_threshold_bps", 10_000_000.0, is_float=True),
        "bw_hold_seconds": get_val("alert_bw_hold_seconds", 120),
        "bw_utilization_pct": get_val("alert_bw_utilization_pct", DEFAULT_BW_UTILIZATION_PCT),
        "failed_logins": get_val("alert_failed_logins", 5),
        "stale_seconds": get_val("alert_stale_seconds", 300),
        "port_scan_threshold": get_val("alert_port_scan_threshold", 15),
        "port_scan_window": get_val("alert_port_scan_window_seconds", 180),
        "rare_conn_duration": get_val("alert_rare_conn_duration_seconds", 120),
        "new_dest_learning_seconds": int(learning_hours * 3600),
        "new_dest_baseline": get_val("alert_new_dest_baseline", 20),
        "new_dest_burst": get_val("alert_new_dest_burst", 10),
        "new_dest_window": get_val("alert_new_dest_window_seconds", 600),
        "flap_changes": get_val("alert_flap_changes", DEFAULT_FLAP_CHANGES),
        "flap_window": get_val("alert_flap_window_seconds", DEFAULT_FLAP_WINDOW_SECONDS),
        "err_window": get_val("alert_err_window_seconds", DEFAULT_ERR_WINDOW_SECONDS),
        "err_min_increase": get_val("alert_err_min_increase", DEFAULT_ERR_MIN_INCREASE),
        "err_min_intervals": get_val("alert_err_min_intervals", DEFAULT_ERR_MIN_INTERVALS),
        "dns_latency_threshold_ms": get_val("alert_dns_latency_threshold_ms", 500.0, is_float=True),
        "dns_blocklist_min_queries": get_val("alert_dns_blocklist_min_queries", 100),
        "host_cpu_pct": get_val("alert_host_cpu_pct", DEFAULT_HOST_CPU_PCT),
        "host_cpu_hold_seconds": get_val("alert_host_cpu_hold_seconds", DEFAULT_HOST_CPU_HOLD_SECONDS),
        "host_memory_pct": get_val("alert_host_memory_pct", DEFAULT_HOST_MEMORY_PCT),
        "host_disk_pct": get_val("alert_host_disk_pct", DEFAULT_HOST_DISK_PCT),
        "disk_temp_c": get_val("alert_disk_temp_c", DEFAULT_DISK_TEMP_C),
        "disk_wear_pct": get_val("alert_disk_wear_pct", DEFAULT_DISK_WEAR_PCT),
        "icmp_loss_pct": get_val("alert_icmp_loss_pct", DEFAULT_ICMP_LOSS_PCT),
        "icmp_latency_ms": get_val("alert_icmp_latency_ms", DEFAULT_ICMP_LATENCY_MS),
        "pve_storage_pct": get_val("alert_pve_storage_pct", DEFAULT_PVE_STORAGE_PCT),
        "syslog_burst_threshold": get_val("alert_syslog_burst_threshold", DEFAULT_SYSLOG_BURST_THRESHOLD),
        "syslog_burst_window_seconds": get_val("alert_syslog_burst_window_seconds", DEFAULT_SYSLOG_BURST_WINDOW_SECONDS),
        "syslog_burst_factor": get_val("alert_syslog_burst_factor", DEFAULT_SYSLOG_BURST_FACTOR),
        "rule_toggles": toggles,
    }


def counter32_increase(previous, current):
    """Growth of a Counter32 between two polls. A lower value that follows a value near the top is a wrap (add 2**32);
    any other drop is a restart of the counter and counts as 0, never as a spike."""
    if previous is None or current is None:
        return 0
    if current >= previous:
        return current - previous
    if previous >= COUNTER32_WRAP // 2:
        return current + COUNTER32_WRAP - previous
    return 0


def error_growth(samples):
    """(errors, discards, growing_intervals) added between consecutive polls. Skips an interval where sysUpTime went
    back (the device rebooted), so counters that restart from 0 are not read as growth."""
    errors = 0
    discards = 0
    growing = 0
    idx = 1
    while idx < len(samples):
        prev = samples[idx - 1]
        cur = samples[idx]
        idx += 1
        prev_up = prev["sys_uptime_ticks"]
        cur_up = cur["sys_uptime_ticks"]
        if prev_up is not None and cur_up is not None and cur_up < prev_up:
            continue
        e = counter32_increase(prev["in_errors"], cur["in_errors"]) + counter32_increase(
            prev["out_errors"], cur["out_errors"]
        )
        d = counter32_increase(prev["in_discards"], cur["in_discards"]) + counter32_increase(
            prev["out_discards"], cur["out_discards"]
        )
        errors += e
        discards += d
        if e + d > 0:
            growing += 1
    return errors, discards, growing


def normalize_resolve_cycles(value):
    """Cycles needed to resolve; anything below 1 means 1 (a value of 0 must not make resolving impossible)."""
    if value < 1:
        return 1
    return int(value)


def build_context(device_id, rule_id, now_ts):
    """Why it matters / check first / link for a firing notification; None when there is nothing real to add."""
    extra = {}
    guidance = ALERT_GUIDANCE.get(rule_id)
    if guidance:
        extra["why"] = guidance["why"]
        extra["check"] = guidance["check"]
    if PUBLIC_URL and now_ts is not None:
        extra["url"] = "%s/#timeline/%s/%d" % (PUBLIC_URL, quote(str(device_id), safe=""), int(now_ts))
    if not extra:
        return None
    return extra


def is_silenced_safe(repo, device_id, rule_id, target, now_ts):
    """True if the operator silenced this alert; on any error say False so a real alert is never hidden."""
    if repo is None or now_ts is None:
        return False
    try:
        return repo.is_silenced(device_id, rule_id, target, now_ts)
    except Exception as exc:
        LOGGER.warning("Could not read the silence of %s %s, notifying anyway: %s", rule_id, target, exc)
        return False


def notification_hold_safe(repo, device_id, rule_id, now_ts, context=None, severity=None):
    """Why the external notice of this alert is held back (maintenance window or failed parent), or None.

    On any error say None: like a silence, a hold must never hide a real alert because the database hiccuped.
    """
    if repo is None or now_ts is None:
        return None
    try:
        if context is None:
            context = HoldContext(repo, now_ts)
        return context.hold(device_id, rule_id, severity)
    except Exception as exc:
        LOGGER.warning("Could not read the holds of %s %s, notifying anyway: %s", rule_id, device_id, exc)
        return None


def mark_notify_held(repo, device_id, rule_id, target, held):
    """Remember (or forget) that the firing notice of an open alert was held back. Never raises."""
    try:
        repo.set_notify_held(device_id, rule_id, target, held)
    except Exception as exc:
        LOGGER.warning("Could not store the held notice of %s %s: %s", rule_id, target, exc)


def release_held_notices(repo, now_ts):
    """Send the firing notice of alerts that were held back and no longer are (window over, parent back).

    An alert that is still firing after its maintenance window ended, or whose parent recovered, was never
    announced: it is announced now, once (K64, K65). A silenced alert is not announced (K9: silence is final).
    """
    try:
        held = repo.list_held_alerts()
    except Exception as exc:
        LOGGER.warning("Could not list the held notices: %s", exc)
        return
    if not held:
        return
    context = None
    try:
        context = HoldContext(repo, now_ts)
    except Exception as exc:
        LOGGER.warning("Could not read the holds, keeping the held notices: %s", exc)
        return
    for alert in held:
        if context.hold(alert["device_id"], alert["rule_id"], alert["severity"]) is not None:
            continue
        mark_notify_held(repo, alert["device_id"], alert["rule_id"], alert["target"], False)
        LOGGER.info("Releasing the held notice of %s %s", alert["rule_id"], alert["target"])
        notify_transition(
            "firing", alert["device_id"], alert["rule_id"], alert["target"],
            alert["severity"], alert["message"], repo, now_ts,
        )


# Firing notices of the running cycle, held until the end of the cycle so many of them can become one summary.
# None means no cycle is collecting (notices are sent at once, as before).
NOTIFY_BATCH = None
DEFAULT_NOTIFY_GROUP_MIN = 3


def notify_group_min():
    """More than this many firing alerts of one device in a cycle are sent as one summary (env, default 3)."""
    raw = os.environ.get("MININOC_NOTIFY_GROUP_MIN")
    if raw is None:
        return DEFAULT_NOTIFY_GROUP_MIN
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_NOTIFY_GROUP_MIN
    if value < 1:
        return DEFAULT_NOTIFY_GROUP_MIN
    return value


def begin_notify_batch():
    global NOTIFY_BATCH
    NOTIFY_BATCH = []


def end_notify_batch():
    """Stop collecting and drop whatever was not flushed."""
    global NOTIFY_BATCH
    NOTIFY_BATCH = None


def flush_notify_batch():
    """Send what the cycle collected: per device, individual notices or one summary. Never raises."""
    global NOTIFY_BATCH
    items = NOTIFY_BATCH
    NOTIFY_BATCH = None
    if not items or NOTIFIER is None:
        return
    by_device = {}
    order = []
    for item in items:
        if item["device_id"] not in by_device:
            by_device[item["device_id"]] = []
            order.append(item["device_id"])
        by_device[item["device_id"]].append(item)
    limit = notify_group_min()
    for device_id in order:
        try:
            if hasattr(NOTIFIER, "send_batch"):
                NOTIFIER.send_batch(device_id, by_device[device_id], limit, PUBLIC_URL)
            else:
                for item in by_device[device_id]:
                    NOTIFIER.send_transition(
                        "firing", item["device_id"], item["rule_id"], item["target"],
                        item["severity"], item["message"], item["extra"],
                    )
        except Exception as exc:
            LOGGER.warning("Grouped notification for %s failed: %s", device_id, exc)


def notify_transition(event, device_id, rule_id, target, severity, message, repo=None, now_ts=None):
    """Tell the notifier about a pending/firing/resolved transition; never let it break the state machine.

    A silenced alert keeps its state (it still fires and resolves in the database); only the message is skipped.
    The same goes for an alert inside a maintenance window or behind a failed parent device, with one difference: its
    firing notice is remembered and sent later if the alert is still firing when the hold ends (K64, K65).
    """
    if NOTIFIER is None:
        return
    if is_silenced_safe(repo, device_id, rule_id, target, now_ts):
        LOGGER.info("Notification for %s %s (%s) skipped: silenced", rule_id, target, event)
        return
    if event == "pending":
        # Optional early warning: only when some destination asked for it, never batched, no context or link.
        if not hasattr(NOTIFIER, "wants_pending") or not NOTIFIER.wants_pending():
            return
    hold = notification_hold_safe(repo, device_id, rule_id, now_ts, severity=severity)
    if hold is not None:
        LOGGER.info("Notification for %s %s (%s) skipped: %s", rule_id, target, event, hold["kind"])
        if event == "firing":
            # Remember it: once the hold ends and the alert is still firing, it is announced (release_held_notices).
            mark_notify_held(repo, device_id, rule_id, target, True)
        return
    extra = None
    if event == "firing":
        extra = build_context(device_id, rule_id, now_ts)
        if NOTIFY_BATCH is not None:
            NOTIFY_BATCH.append(
                {
                    "device_id": device_id, "rule_id": rule_id, "target": target,
                    "severity": severity, "message": message, "extra": extra,
                }
            )
            return
    try:
        NOTIFIER.send_transition(event, device_id, rule_id, target, severity, message, extra)
    except Exception as exc:
        LOGGER.warning("Notification for %s %s failed: %s", rule_id, event, exc)


def refresh_notifier(repo):
    """Rebuild the destinations from the saved settings (panel), with the environment as fallback for ntfy.

    Called every cycle, so a change in the settings panel applies without restarting the service.
    """
    global NOTIFIER, PUBLIC_URL
    try:
        settings = repo.get_settings()
    except Exception as exc:
        LOGGER.warning("Could not read settings, keeping the previous notifier: %s", exc)
        return
    if "public_url" in settings:
        PUBLIC_URL = (settings["public_url"] or "").strip().rstrip("/")
    else:
        PUBLIC_URL = (os.environ.get("MININOC_PUBLIC_URL") or "").strip().rstrip("/")
    previous_names = []
    if NOTIFIER is not None and hasattr(NOTIFIER, "names"):
        previous_names = NOTIFIER.names()
    NOTIFIER = build_notifiers(settings, os.environ)
    names = []
    if NOTIFIER is not None:
        names = NOTIFIER.names()
    if names != previous_names:
        if names:
            LOGGER.info("Notifications enabled for: %s", ", ".join(names))
        else:
            LOGGER.info("Notifications disabled")


def run_daily_digest(repo, now_ts):
    """Send the daily summary when it is due (see alerts/digest.py); never let it stop the evaluation loop."""
    try:
        return digest.maybe_send(repo, NOTIFIER, now_ts, PUBLIC_URL)
    except Exception as exc:
        LOGGER.warning("Daily summary failed: %s", type(exc).__name__)
        return "error"


def run_new_guest_notice(repo, now_ts):
    """Tell the operator about machines Proxmox shows that nothing monitors yet; never let it stop the evaluation loop."""
    try:
        return new_guests.maybe_notify(repo, NOTIFIER, now_ts, PUBLIC_URL)
    except Exception as exc:
        LOGGER.warning("New machine notice failed: %s", type(exc).__name__)
        return "error"


def utc_now():
    """Return current UTC epoch timestamp in seconds."""
    return int(datetime.now(timezone.utc).timestamp())


def reconcile_alert(
    repo,
    device_id,
    rule_id,
    target,
    severity,
    is_triggered,
    now_ts,
    hold_seconds,
    message,
    triggered_since_utc=None,
):
    """Advance the pending -> firing -> resolved state machine for one (device_id, rule_id, target)."""
    existing = repo.get_open_alert(device_id, rule_id, target)

    if is_triggered:
        if existing is not None:
            first_ts = existing["first_triggered_utc"]
            if triggered_since_utc is not None:
                if existing["status"] == "pending" or triggered_since_utc < first_ts:
                    first_ts = int(triggered_since_utc)
        else:
            if triggered_since_utc is not None:
                first_ts = int(triggered_since_utc)
            else:
                first_ts = int(now_ts)

        elapsed = int(now_ts) - first_ts
        if existing is None:
            if elapsed >= hold_seconds:
                repo.create_alert(
                    device_id=device_id,
                    rule_id=rule_id,
                    target=target,
                    severity=severity,
                    status="firing",
                    first_triggered_utc=first_ts,
                    fired_utc=int(now_ts),
                    last_eval_utc=int(now_ts),
                    message=message,
                )
                notify_transition("firing", device_id, rule_id, target, severity, message, repo, now_ts)
            else:
                repo.create_alert(
                    device_id=device_id,
                    rule_id=rule_id,
                    target=target,
                    severity=severity,
                    status="pending",
                    first_triggered_utc=first_ts,
                    fired_utc=None,
                    last_eval_utc=int(now_ts),
                    message=message,
                )
                notify_transition("pending", device_id, rule_id, target, severity, message, repo, now_ts)
        else:
            if existing["status"] == "firing":
                repo.update_alert(
                    alert_id=existing["id"],
                    severity=severity,
                    status="firing",
                    fired_utc=existing["fired_utc"],
                    last_eval_utc=int(now_ts),
                    resolved_utc=None,
                    message=message,
                )
                if severity == "critical" and existing["severity"] != "critical":
                    # Escalation warning -> critical (K109): announce it once; going back down stays silent.
                    notify_transition("firing", device_id, rule_id, target, severity, message, repo, now_ts)
            else:
                if elapsed >= hold_seconds:
                    repo.update_alert(
                        alert_id=existing["id"],
                        severity=severity,
                        status="firing",
                        fired_utc=int(now_ts),
                        last_eval_utc=int(now_ts),
                        resolved_utc=None,
                        message=message,
                        first_triggered_utc=first_ts,
                    )
                    notify_transition("firing", device_id, rule_id, target, severity, message, repo, now_ts)
                else:
                    repo.update_alert(
                        alert_id=existing["id"],
                        severity=severity,
                        status="pending",
                        fired_utc=None,
                        last_eval_utc=int(now_ts),
                        resolved_utc=None,
                        message=message,
                        first_triggered_utc=first_ts,
                    )
    else:
        if existing is not None:
            if existing["status"] == "firing":
                good_cycles = existing.get("clear_cycles", 0) + 1
                if good_cycles < RESOLVE_CYCLES:
                    # Looks fine now, but not for long enough yet: stay firing and keep counting.
                    repo.update_alert(
                        alert_id=existing["id"],
                        severity=existing["severity"],
                        status="firing",
                        fired_utc=existing["fired_utc"],
                        last_eval_utc=int(now_ts),
                        resolved_utc=None,
                        message=existing["message"],
                        clear_cycles=good_cycles,
                    )
                    return
                repo.update_alert(
                    alert_id=existing["id"],
                    severity=existing["severity"],
                    status="resolved",
                    fired_utc=existing["fired_utc"],
                    last_eval_utc=int(now_ts),
                    resolved_utc=int(now_ts),
                    message=existing["message"],
                )
                notify_transition(
                    "resolved",
                    device_id,
                    rule_id,
                    target,
                    existing["severity"],
                    existing["message"],
                    repo,
                    now_ts,
                )
            else:
                repo.delete_alert(existing["id"])


def evaluate_interface_rules(
    repo,
    device_id,
    now_ts,
    bw_threshold_bps,
    bw_hold_seconds,
    flap_changes=DEFAULT_FLAP_CHANGES,
    flap_window_seconds=DEFAULT_FLAP_WINDOW_SECONDS,
    err_window_seconds=DEFAULT_ERR_WINDOW_SECONDS,
    err_min_increase=DEFAULT_ERR_MIN_INCREASE,
    err_min_intervals=DEFAULT_ERR_MIN_INTERVALS,
    rule_toggles=None,
    bw_utilization_pct=0,
):
    """Evaluate interface_down, interface_flapping, interface_errors and high_bandwidth for every interface.

    high_bandwidth: with `bw_utilization_pct` > 0 an interface of known speed alerts above that share of its link
    speed (a gigabit port at 10 Mbit/s is idle); with an unknown speed (virtual interfaces, tunnels) or 0 it uses
    the absolute `bw_threshold_bps`.
    """
    interfaces = repo.get_device_interfaces(device_id)
    lookback = bw_hold_seconds + 45
    if lookback < 90:
        lookback = 90

    latest_poll_utc = None
    for row in interfaces:
        if row.get("updated_utc") is not None:
            ts = int(row["updated_utc"])
            if latest_poll_utc is None or ts > latest_poll_utc:
                latest_poll_utc = ts
    # The last SNMP poll, not the device's last contact of any other kind (an agent or ICMP probe would make every
    # interface look "not seen" and silence the interface rules)
    for status_row in repo.get_collector_statuses(device_id):
        if status_row["collector_name"] == "snmp" and status_row["last_success_utc"] is not None:
            snmp_ok = int(status_row["last_success_utc"])
            if latest_poll_utc is None or snmp_ok > latest_poll_utc:
                latest_poll_utc = snmp_ok

    device_ignore = device_ignored_interfaces(repo, device_id)
    device_bw_limit = device_bandwidth_limit(repo, device_id)
    for row in interfaces:
        if_index = row["if_index"]
        if_descr = row["if_descr"]
        oper_status = row["oper_status"]
        updated_utc = row.get("updated_utc")
        is_seen = (
            updated_utc is not None
            and latest_poll_utc is not None
            and int(updated_utc) >= int(latest_poll_utc)
            and (int(now_ts) - int(updated_utc)) <= 60
        )
        target = "if:%d" % if_index
        if IGNORED_INTERFACES_RE.match(str(if_descr or "")) or (
            device_ignore is not None and device_ignore.search(str(if_descr or ""))
        ):
            # Not a link to watch: close anything an older version opened and move on.
            for ignored_rule in INTERFACE_RULE_IDS:
                reconcile_alert(
                    repo=repo, device_id=device_id, rule_id=ignored_rule, target=target, severity="warning",
                    is_triggered=False, now_ts=now_ts, hold_seconds=0, message="",
                )
            continue
        link_speed = int(row.get("speed_bps") or 0)
        limit_is_share = False
        if device_bw_limit is not None:
            # The device's own absolute limit wins: a NAS on a virtual NIC reports no (or a wrong) speed.
            bw_limit_bps = device_bw_limit
        elif bw_utilization_pct > 0 and link_speed > 0:
            bw_limit_bps = link_speed * bw_utilization_pct / 100.0
            limit_is_share = True
        else:
            bw_limit_bps = float(bw_threshold_bps)

        # Unstable interface (K14): several status changes in a short window raise ONE alert, and while it is
        # firing interface_down stays quiet instead of adding a "down / resolved" pair for every flap.
        changes = repo.get_interface_state_changes(
            device_id, if_index, now_ts - flap_window_seconds, now_ts
        )
        # An inferred change (same status, ifLastChange moved) means it went away and came back: at least 2 transitions.
        change_count = 0
        for change in changes:
            if change["kind"] == "inferred":
                change_count += 2
            else:
                change_count += 1
        is_flapping = is_seen and change_count >= flap_changes
        flap_msg = ""
        if is_flapping:
            flap_msg = "Interface %s (ifIndex %d) changed state %d times in the last %d s" % (
                if_descr,
                if_index,
                change_count,
                flap_window_seconds,
            )
        if rule_toggles is not None and not rule_toggles.get("rule_interface_flapping_enabled", True):
            is_flapping = False
            flap_msg = ""
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="interface_flapping",
            target=target,
            severity="warning",
            is_triggered=is_flapping,
            now_ts=now_ts,
            hold_seconds=0,
            message=flap_msg,
        )

        # Negotiated speed (D2): a link that renegotiated down (1 Gbit/s to 100 Mbit/s: a bad cable pair, a failing port).
        speed_msg = ""
        previous_speed = int(row.get("speed_prev_bps") or 0)
        changed_utc = row.get("speed_changed_utc")
        is_speed_drop = (
            is_seen
            and oper_status == "up"
            and changed_utc is not None
            and (int(now_ts) - int(changed_utc)) <= SPEED_DROP_HOLD_SECONDS
            and 0 < link_speed < previous_speed
        )
        if rule_toggles is not None and not rule_toggles.get("rule_interface_speed_drop_enabled", True):
            is_speed_drop = False
        if is_speed_drop:
            speed_msg = "Interface %s (ifIndex %d) negotiated speed fell from %s to %s" % (
                if_descr, if_index, format_link_speed(previous_speed), format_link_speed(link_speed),
            )
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="interface_speed_drop",
            target=target,
            severity="warning",
            is_triggered=is_speed_drop,
            now_ts=now_ts,
            hold_seconds=0,
            message=speed_msg,
        )

        # Errors and discards (K15): by GROWTH over the window, never by the accumulated Counter32 value.
        error_samples = repo.get_interface_error_samples(
            device_id, if_index, now_ts - err_window_seconds, now_ts
        )
        err_count, discard_count, growing = error_growth(error_samples)
        has_errors = (
            is_seen
            and (err_count >= err_min_increase or discard_count >= DISCARD_THRESHOLD_FACTOR * err_min_increase)
            and growing >= err_min_intervals
        )
        err_msg = ""
        if has_errors:
            err_msg = "Interface %s (ifIndex %d): %d errors and %d discards in the last %d s" % (
                if_descr,
                if_index,
                err_count,
                discard_count,
                err_window_seconds,
            )
        if rule_toggles is not None and not rule_toggles.get("rule_interface_errors_enabled", True):
            has_errors = False
            err_msg = ""
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="interface_errors",
            target=target,
            severity="warning",
            is_triggered=has_errors,
            now_ts=now_ts,
            hold_seconds=0,
            message=err_msg,
        )

        # A1 verifies this rule by disabling a VLAN, which lowers both admin and oper status.
        # Monitor operational state for every currently seen interface; disappeared/unseen rows do not fire.
        # A port that has never been seen up is a NIC still waiting for its cable or its configuration (a spare USB adapter, a
        # bridge for a capture port that is not wired yet), enabled or not: not an outage. A port that worked and was then
        # disabled by the administrator still alerts (A1).
        never_up = row.get("last_up_utc") is None
        is_down = is_seen and oper_status != "up" and not is_flapping and not never_up
        down_msg = "Interface %s (ifIndex %d) operational status is %s" % (
            if_descr,
            if_index,
            oper_status,
        )
        if rule_toggles is not None and not rule_toggles.get("rule_interface_down_enabled", True):
            is_down = False
            down_msg = ""
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="interface_down",
            target=target,
            severity="critical",
            is_triggered=is_down,
            now_ts=now_ts,
            hold_seconds=0,
            message=down_msg,
        )

        samples = repo.get_raw_interface_samples(
            device_id=device_id,
            if_index=if_index,
            start_ts_utc=now_ts - lookback,
            end_ts_utc=now_ts,
        )
        intervals = compute_rates_from_samples(samples)

        is_high = False
        continuous_start = None
        peak_bps = 0.0

        if is_seen and len(intervals) > 0:
            latest = intervals[-1]
            if now_ts - latest["ts_utc"] <= 60:
                idx = len(intervals) - 1
                while idx >= 0:
                    curr = intervals[idx]
                    if curr.get("reset_detected") or curr["rx_bps"] is None or curr["tx_bps"] is None:
                        break
                    max_dir = curr["rx_bps"]
                    if curr["tx_bps"] > max_dir:
                        max_dir = curr["tx_bps"]
                    if max_dir > bw_limit_bps:
                        is_high = True
                        if max_dir > peak_bps:
                            peak_bps = max_dir
                        continuous_start = int(curr["ts_utc"] - curr["dt_seconds"])
                        idx -= 1
                    else:
                        break

        bw_msg = ""
        if is_high:
            bw_msg = "Interface %s (ifIndex %d) rate %.0f bit/s exceeds %.0f bit/s" % (
                if_descr,
                if_index,
                peak_bps,
                bw_limit_bps,
            )
            if limit_is_share:
                bw_msg += " (%.0f %% of the %.0f bit/s link)" % (bw_utilization_pct, link_speed)
        if rule_toggles is not None and not rule_toggles.get("rule_high_bandwidth_enabled", True):
            is_high = False
            bw_msg = ""
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="high_bandwidth",
            target=target,
            severity="warning",
            is_triggered=is_high,
            now_ts=now_ts,
            hold_seconds=bw_hold_seconds,
            message=bw_msg,
            triggered_since_utc=continuous_start,
        )


def evaluate_failed_logins_rule(
    repo,
    device_id,
    now_ts,
    threshold_count,
    window_seconds,
    rule_toggles=None,
):
    """Evaluate failed_logins (> threshold_count failed logins in window_seconds)."""
    events = repo.get_syslog_events_in_window(
        device_id=device_id,
        start_ts_utc=now_ts - window_seconds,
        end_ts_utc=now_ts,
        query_text="login failure",
        limit=500,
    )
    count = len(events)
    is_triggered = count > threshold_count
    if rule_toggles is not None and not rule_toggles.get("rule_failed_logins_enabled", True):
        is_triggered = False
    msg = "%d failed logins in the last %d s (threshold > %d)" % (
        count,
        window_seconds,
        threshold_count,
    )
    reconcile_alert(
        repo=repo,
        device_id=device_id,
        rule_id="failed_logins",
        target="syslog",
        severity="critical",
        is_triggered=is_triggered,
        now_ts=now_ts,
        hold_seconds=0,
        message=msg,
    )


# Session housekeeping every Linux host writes whenever someone logs in or a job runs (ssh, sudo, cron, `pct exec` on a hypervisor):
# opening and closing a session says nothing about the host's health, and a login burst from an administrator or a script must
# not look like a flood. One ssh login of root is about 35 lines (pam, logind, the systemd user manager and its sockets, the
# accepted key, the disconnect), so four in a minute reached 130. Failed logins, invalid users and pre-authentication closes are NOT
# here: those still count (and have their own rule).
DEFAULT_SYSLOG_BURST_IGNORE = re.compile(
    # pam, logind and session scopes
    r"pam_unix\([^)]*:session\): session (?:opened|closed) for user"
    r"|pam_systemd\([^)]*:session\)"
    r"|systemd-logind\b.*\b(?:new session|removed session|session \d+ logged out)"
    r"|\bsession-\d+\.scope\b"
    r"|^session \d+ logged out"
    r"|^(?:new|removed) session \d+"
    # the systemd user manager that a login starts and stops
    r"|\buser@\d+\.service\b|\buser-runtime-dir@\d+\.service\b|\buser-\d+\.slice\b|\brun-user-\d+\.mount\b|\bapp\.slice\b"
    r"|\b(?:ssh-agent|gpg-agent[\w-]*|keyboxd|dirmngr)\.socket\b"
    r"|^queued start job for default target"
    r"|^reached target (?:default|basic|sockets|timers|paths)\.target"
    r"|^startup finished in \d+ms"
    # ... and what it writes when the last session ends
    r"|^stopped target (?:default|basic|paths|sockets|timers)\.target"
    r"|^activating special unit exit\.target|^reached target (?:shutdown|exit)\.target|^finished systemd-exit\.service"
    # ssh after a successful authentication
    r"|^accepted (?:publickey|password|keyboard-interactive/pam) for \S+ from"
    r"|^disconnected from user \S+"
    r"|^received disconnect from \S+ port \d+:\d+: disconnected by user"
    # container lifecycle on a Docker host or in a guest that runs Docker: every `docker run`, `docker build` step or redeploy
    # writes dozens of these (bridge and veth plumbing, mounts, scopes, shims). Docker warnings and errors are NOT here.
    r"|\bport \d+\(veth\w+\) entered (?:blocking|forwarding|disabled) state"
    r"|^veth\w*(?: \(unregistering\))?: (?:entered|left) (?:allmulticast|promiscuous) mode"
    r"|^\w+: renamed from veth\w+|^veth\w+: renamed from \w+"
    r"|^(?:veth\w+|docker\d+|br-[0-9a-f]+): (?:link up|link down|gained carrier|lost carrier|gained ipv6ll)"
    r"|interface \"veth\w+\" (?:not found|status)|failed to get interface \"veth\w+\" status"
    r"|unknown index \d+ seen, reloading interface list"
    r"|^(?:var-lib-docker|var-lib-containerd|tmp-containerd|run-docker|run-containerd)\S*\.mount: deactivated successfully"
    r"|\bdocker-[0-9a-f]{12,}\.scope\b"
    r"|^overlayfs: fs on '[^']*' does not support file handles"
    r"|level=info msg=\"(?:shim disconnected|connecting to shim|cleaning up (?:dead shim|after shim disconnected)"
    r"|received task-delete event|stopping restart-manager|sbjoin)"
    # informational systemd lines that appear every time a unit is skipped or notifies from a child process
    r"|\bwas skipped because of an unmet condition check\b"
    r"|got notification message from pid \d+, but reception only permitted for main pid"
    # a daemon-reload (every package upgrade that touches a unit writes three of these) and the Python fork warning that
    # unattended-upgrade prints, with its second line: the nightly apt run fills a minute with them on every Ubuntu guest
    r"|^reloading(?:\.\.\.$| finished in \d+ ms| requested from client pid \d+)"
    r"|deprecationwarning: this process \(pid=\d+\) is multi-threaded, use of fork\(\)"
    r"|^\s*pid = os\.fork\(\)$",
    re.IGNORECASE,
)


def device_syslog_ignore(repo, device_id):
    """The compiled pattern of syslog lines a device's burst rule must not count: the session housekeeping above plus the
    device's own key syslog_burst_ignore. An invalid own pattern is ignored (the API validates it on save)."""
    raw = repo.get_device_settings(device_id).get("syslog_burst_ignore", "")
    if not raw:
        return DEFAULT_SYSLOG_BURST_IGNORE
    try:
        own = re.compile(raw, re.IGNORECASE)
    except re.error:
        return DEFAULT_SYSLOG_BURST_IGNORE
    return re.compile("(?:%s)|(?:%s)" % (DEFAULT_SYSLOG_BURST_IGNORE.pattern, raw), re.IGNORECASE)


def _syslog_baseline_per_window(repo, device_id, window_start_ts, window_seconds, ignore=None):
    """Usual events per window: one bounded COUNT(*) over the SYSLOG_BURST_BASELINE_WINDOWS windows that end right
    before the current one (uses idx_syslog_dev_ts), divided by the number of windows. 0 when there is no history."""
    base_start = int(window_start_ts) - SYSLOG_BURST_BASELINE_WINDOWS * int(window_seconds)
    conn = repo.open_read()
    try:
        sql = "SELECT COUNT(*) FROM syslog_events WHERE device_id = ? AND ts_utc >= ? AND ts_utc < ?"
        params = [device_id, base_start, int(window_start_ts)]
        if ignore is not None:
            conn.create_function("ignored", 1, lambda message: 1 if ignore.search(message or "") else 0)
            sql += " AND NOT ignored(message)"
        row = conn.execute(sql + ";", params).fetchone()
    finally:
        conn.close()
    return (row[0] if row else 0) / float(SYSLOG_BURST_BASELINE_WINDOWS)


# A source that only just started sending has no "usual rate" yet: its first minutes (the whole startup flood of a host
# whose forwarding was just switched on) are not a burst. The rule starts judging once an hour of its history exists.
SYSLOG_BURST_LEARNING_SECONDS = 3600


def top_syslog_pattern(events, min_count=3, min_share=0.25):
    """The message most events repeat, with numbers replaced by N so "pid=123" and "pid=456" count as one: (text, count) or None.
    Shown in a burst alert so the person reading it knows what is flooding without opening the log."""
    counts = {}
    for event in events:
        text = re.sub(r"\d+", "N", " ".join(str(event.get("message") or "").split()))[:90]
        if text:
            counts[text] = counts.get(text, 0) + 1
    if not counts:
        return None
    text, count = max(counts.items(), key=lambda item: item[1])
    if count < min_count or count < min_share * len(events):
        return None
    return text, count


def evaluate_syslog_burst_rule(
    repo,
    device_id,
    now_ts,
    burst_threshold=DEFAULT_SYSLOG_BURST_THRESHOLD,
    burst_window_seconds=DEFAULT_SYSLOG_BURST_WINDOW_SECONDS,
    rule_toggles=None,
    burst_factor=DEFAULT_SYSLOG_BURST_FACTOR,
):
    """Evaluate syslog_burst: a PEAK over the sender's own usual rate (L2 §10.1).

    Fires when count >= burst_threshold AND count >= burst_factor * max(base, 1), where base is the average number of
    events per window over the SYSLOG_BURST_BASELINE_WINDOWS windows before the current one. Critical from 4x threshold."""
    start_ts = now_ts - burst_window_seconds
    events = repo.get_syslog_events_in_window(
        device_id=device_id,
        start_ts_utc=start_ts,
        end_ts_utc=now_ts,
        limit=2000,
    )
    ignore = device_syslog_ignore(repo, device_id)
    if ignore is not None:
        events = [event for event in events if not ignore.search(str(event.get("message") or ""))]
    count = len(events)
    base = _syslog_baseline_per_window(repo, device_id, start_ts, burst_window_seconds, ignore)
    above_usual = count >= burst_factor * max(base, 1)
    first_event = repo.first_syslog_ts(device_id)
    learning = first_event is None or (now_ts - first_event) < SYSLOG_BURST_LEARNING_SECONDS
    is_triggered = count >= burst_threshold and above_usual and not learning
    if rule_toggles is not None and not rule_toggles.get("rule_syslog_burst_enabled", True):
        is_triggered = False

    severity = "critical" if (count >= (4 * burst_threshold) and above_usual) else "warning"
    msg = "Syslog burst detected: %d events in %d s (threshold >= %d) vs ~%d/min usual" % (
        count,
        burst_window_seconds,
        burst_threshold,
        round(base * 60.0 / burst_window_seconds),
    )
    if is_triggered:
        top = top_syslog_pattern(events)
        if top is not None:
            msg += '. Most repeated (%d of %d, %d%%): "%s"' % (top[1], count, round(100.0 * top[1] / count), top[0])
    reconcile_alert(
        repo=repo,
        device_id=device_id,
        rule_id="syslog_burst",
        target="syslog",
        severity=severity,
        is_triggered=is_triggered,
        now_ts=now_ts,
        hold_seconds=0,
        message=msg,
    )


def evaluate_stale_sources_rule(repo, device_id, now_ts, stale_seconds, rule_toggles=None):
    """Evaluate stale_source for each collector of a device using collector_status.last_success_utc (decision S5)."""
    device = repo.get_device_status(device_id) or {}
    statuses = repo.get_collector_statuses(device_id)
    # A stale alert whose collector no longer has a status row (the source was removed from the device) would never be
    # looked at again: close it here.
    known_targets = {"collector:" + row["collector_name"] for row in statuses}
    for open_alert in repo.list_alerts(device_id=device_id, status="firing"):
        if open_alert["rule_id"] == "stale_source" and open_alert["target"] not in known_targets:
            reconcile_alert(
                repo=repo, device_id=device_id, rule_id="stale_source", target=open_alert["target"], severity="warning",
                is_triggered=False, now_ts=now_ts, hold_seconds=0, message="",
            )
    for row in statuses:
        cname = row["collector_name"]
        target = "collector:" + cname
        last_ok = row["last_success_utc"]

        is_stale = False
        msg = ""
        if cname == "snmp" and not device.get("has_snmp", 1):
            # SNMP was switched off for this device: its old status row must not keep a "stale" alert open for ever
            pass
        elif last_ok is None:
            is_stale = True
            msg = "Collector %s for %s has no recorded successful run" % (cname, device_id)
        else:
            age = int(now_ts) - int(last_ok)
            if age > stale_seconds:
                is_stale = True
                msg = "Collector %s for %s has not reported for %d s (> %d s)" % (
                    cname,
                    device_id,
                    age,
                    stale_seconds,
                )

        if rule_toggles is not None and not rule_toggles.get("rule_stale_source_enabled", True):
            is_stale = False
            msg = ""

        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="stale_source",
            target=target,
            severity="warning",
            is_triggered=is_stale,
            now_ts=now_ts,
            hold_seconds=0,
            message=msg,
        )


STANDARD_FLOW_PORTS = {
    80,     # HTTP
    443,    # HTTPS
    53,     # DNS
    123,    # NTP
    22,     # SSH
    161,    # SNMP
    514,    # Syslog
    2055,   # NetFlow / IPFIX
    8080,   # Mini-NOC Web
}


def evaluate_flow_rules(
    repo,
    device_id,
    now_ts,
    port_scan_threshold=15,
    port_scan_window_seconds=180,
    rare_conn_duration_seconds=120,
    rare_conn_window_seconds=300,
    rule_toggles=None,
):
    """Evaluate flow-based anomaly alerts (port scans and long rare connections)."""
    # 1. Port scan detection: count distinct destination ports contacted per host in the window.
    # Note: Window is 180s by default to accommodate IPFIX batching and nfcapd file rotation lag.
    scan_flows = repo.get_flows_in_window(
        device_id=device_id,
        start_ts_utc=now_ts - port_scan_window_seconds,
        end_ts_utc=now_ts,
        limit=2000,
    )

    ip_to_dev = {}
    for dev in repo.list_monitored_devices():
        dev_ip = dev.get("ip")
        if dev_ip:
            ip_to_dev[dev_ip] = dev["id"]

    # A scan is many ports of ONE destination. Counting ports over every destination of a host would flag
    # any busy client or monitoring host (it talks to many services on many servers).
    # The mirror image of an exported request (same addresses and ports, swapped) is its reply, not a second scan:
    # the RST or ICMP-driven answers of a scanned host would otherwise make it look like the scanner of the real one.
    first_seen = {}
    for fl in scan_flows:
        key = (fl.get("src_ip"), fl.get("src_port"), fl.get("dst_ip"), fl.get("dst_port"))
        ts = fl.get("ts_start_utc") or 0
        if key not in first_seen or ts < first_seen[key]:
            first_seen[key] = ts

    def is_reply(fl):
        sport, dport = fl.get("src_port"), fl.get("dst_port")
        if sport is None or dport is None:
            return False
        mirror_ts = first_seen.get((fl.get("dst_ip"), dport, fl.get("src_ip"), sport))
        if mirror_ts is None:
            return False
        own_ts = fl.get("ts_start_utc") or 0
        if mirror_ts != own_ts:
            return mirror_ts < own_ts
        # Same second: the initiator is the side using the ephemeral (higher) port.
        return sport < dport

    ports_by_pair = {}
    for fl in scan_flows:
        if is_reply(fl):
            continue
        # A port scan is initiated by the sender: only count destination ports when host is src_ip.
        # Skip NAT return flows where dst_port is merely the client's ephemeral listening port.
        ihost = fl.get("internal_host")
        src = fl.get("src_ip")
        if ihost and src != ihost:
            continue
        # Also skip server response traffic from service ports (HTTP, SSH, DNS, Proxmox) responding to client ephemeral ports
        sport = fl.get("src_port")
        dport = fl.get("dst_port")
        if sport is not None and sport in (22, 53, 80, 443, 8006, 8080) and dport is not None and dport >= 1024:
            continue
        if src:
            if dport is not None:
                pair = (src, fl.get("dst_ip") or "")
                if pair not in ports_by_pair:
                    ports_by_pair[pair] = set()
                ports_by_pair[pair].add(dport)

    # For each source keep the destination that received the most distinct ports.
    ports_by_host = {}
    scanned_dst = {}
    for pair in ports_by_pair:
        src_ip = pair[0]
        count = len(ports_by_pair[pair])
        if src_ip not in ports_by_host or count > len(ports_by_host[src_ip]):
            ports_by_host[src_ip] = ports_by_pair[pair]
            scanned_dst[src_ip] = pair[1]

    active_scan_alerts = set()
    scan_enabled = True
    if rule_toggles is not None and not rule_toggles.get("rule_flow_port_scan_enabled", True):
        scan_enabled = False

    if scan_enabled:
        for host_ip, ports in ports_by_host.items():
            if len(ports) >= port_scan_threshold:
                target = "scan:" + host_ip
                target_device_id = device_id
                if host_ip in ip_to_dev:
                    target_device_id = ip_to_dev[host_ip]
                active_scan_alerts.add((target_device_id, target))
                severity = "warning"
                if len(ports) >= 30:
                    severity = "critical"
                msg = "Port scan detected: host %s contacted %d distinct destination ports on %s in the last %d s (threshold >= %d)" % (
                    host_ip,
                    len(ports),
                    scanned_dst.get(host_ip) or "one destination",
                    port_scan_window_seconds,
                    port_scan_threshold,
                )
                reconcile_alert(
                    repo=repo,
                    device_id=target_device_id,
                    rule_id="flow_port_scan",
                    target=target,
                    severity=severity,
                    is_triggered=True,
                    now_ts=now_ts,
                    hold_seconds=0,
                    message=msg,
                )

    # Reconcile any open port scan alerts that are no longer active
    for open_al in repo.list_alerts(status="firing"):
        if open_al["rule_id"] == "flow_port_scan":
            al_dev = open_al["device_id"]
            al_target = open_al["target"]
            if (al_dev, al_target) not in active_scan_alerts:
                reconcile_alert(
                    repo=repo,
                    device_id=al_dev,
                    rule_id="flow_port_scan",
                    target=al_target,
                    severity=open_al["severity"],
                    is_triggered=False,
                    now_ts=now_ts,
                    hold_seconds=0,
                    message="",
                )

    # 2. Long connection to rare / non-standard port
    rare_flows = repo.get_flows_in_window(
        device_id=device_id,
        start_ts_utc=now_ts - rare_conn_window_seconds,
        end_ts_utc=now_ts,
        limit=2000,
    )

    active_rare_alerts = set()
    for fl in rare_flows:
        ihost = fl.get("internal_host")
        src_ip = fl.get("src_ip")
        dport = fl.get("dst_port")
        dst_ip = fl.get("dst_ip")
        proto = fl.get("proto", "TCP")
        ts_start = fl.get("ts_start_utc", 0)
        ts_end = fl.get("ts_end_utc", 0)
        duration = int(ts_end - ts_start)

        if ihost and src_ip == ihost and dport not in STANDARD_FLOW_PORTS and duration >= rare_conn_duration_seconds:
            target = "rare:%s:%s:%d" % (ihost, dst_ip, dport)
            target_device_id = device_id
            if ihost in ip_to_dev:
                target_device_id = ip_to_dev[ihost]
            active_rare_alerts.add((target_device_id, target))
            nbytes = fl.get("bytes", 0)
            msg = "Long connection to non-standard port: host %s to %s:%d (%s) lasted %d s (%d bytes)" % (
                ihost,
                dst_ip,
                dport,
                proto,
                duration,
                nbytes,
            )
            reconcile_alert(
                repo=repo,
                device_id=target_device_id,
                rule_id="flow_rare_connection",
                target=target,
                severity="warning",
                is_triggered=True,
                now_ts=now_ts,
                hold_seconds=0,
                message=msg,
            )

    # Reconcile any open rare connection alerts that are no longer active
    for open_al in repo.list_alerts(status="firing"):
        if open_al["rule_id"] == "flow_rare_connection":
            al_dev = open_al["device_id"]
            al_target = open_al["target"]
            if (al_dev, al_target) not in active_rare_alerts:
                reconcile_alert(
                    repo=repo,
                    device_id=al_dev,
                    rule_id="flow_rare_connection",
                    target=al_target,
                    severity=open_al["severity"],
                    is_triggered=False,
                    now_ts=now_ts,
                    hold_seconds=0,
                    message="",
                )


def is_external_address(text):
    """True for a public unicast address: the only kind a 'new destination' can be.

    Private, loopback, link-local, multicast, reserved and unspecified addresses are not (this also
    leaves out the documentation ranges, which Python treats as private).
    """
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.is_private or address.is_loopback or address.is_link_local:
        return False
    if address.is_multicast or address.is_reserved or address.is_unspecified:
        return False
    return True


def outbound_pairs(flows):
    """(internal_host, external destination) pairs from flows the internal host started.

    Each connection shows up twice (outbound and the NAT return). Only the outbound record, where the
    source is the internal host, says which external address the host chose to talk to. Flows with no
    internal host attributed cannot be assigned to anyone and are skipped.
    """
    pairs = set()
    for fl in flows:
        host = fl.get("internal_host")
        if not host:
            continue
        if fl.get("src_ip") != host:
            continue
        dst_ip = fl.get("dst_ip")
        if dst_ip and is_external_address(dst_ip):
            pairs.add((host, dst_ip))
    return sorted(pairs)


def destination_prefix(address):
    """The /24 (IPv4) or /48 (IPv6) an address belongs to, as a string; the address itself if unparsable.

    CDNs such as Google, Cloudflare or Akamai rotate addresses inside the same block all day, so a new
    address in a block the host already talks to is not a new destination.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    bits = 24 if ip.version == 4 else 48
    return str(ipaddress.ip_network("%s/%d" % (ip, bits), strict=False))


def new_dest_last_resolved(repo, device_id, target):
    """resolved_utc of the latest resolved flow_new_destination alert of (device_id, target), or None."""
    latest = None
    for row in repo.list_alerts(device_id=device_id, status="resolved", limit=200):
        if row["rule_id"] == "flow_new_destination" and row["target"] == target and row["resolved_utc"]:
            if latest is None or row["resolved_utc"] > latest:
                latest = row["resolved_utc"]
    return latest


# After a host's alert resolves, the same host stays quiet this long (new destinations are still learned).
NEW_DEST_COOLDOWN_SECONDS = 6 * 3600


def evaluate_new_destination_rule(
    repo,
    device_id,
    now_ts,
    learning_seconds=86400,
    baseline_size=20,
    burst_size=10,
    window_seconds=600,
    lookback_seconds=180,
    rule_toggles=None,
    cooldown_seconds=NEW_DEST_COOLDOWN_SECONDS,
):
    """flow_new_destination: an internal host talks to an external address it never talked to before.

    Design: docs/diseno-destino-externo-nuevo.md. Three guards keep it from being noise:
    - learning period: until the oldest remembered destination is `learning_seconds` old, it only learns;
    - a host with no earlier baseline is itself being learned (a new device must not alert on day one);
    - the unit is the destination block (/24, or /48 for IPv6): a new address in a block the host already
      talked to is the same destination (CDN and cloud providers rotate addresses inside their blocks);
    - a host is judged only once it has itself been observed for `learning_seconds` (a laptop that appears
      on the network is learned, not reported), not just the device that exports the flows;
    - the threshold depends on the host's baseline in blocks: a quiet host (fewer than `baseline_size`
      known blocks) alerts on any new block, one that browses only on a burst of `burst_size` blocks;
    - after an alert resolves the same host stays quiet for `cooldown_seconds`, so a host cannot raise more
      than a few notices a day however its traffic wanders.
    """
    flows = repo.get_flows_in_window(
        device_id=device_id,
        start_ts_utc=now_ts - lookback_seconds,
        end_ts_utc=now_ts,
        limit=2000,
    )
    oldest = repo.oldest_known_destination_utc(device_id)
    repo.learn_destinations(device_id, outbound_pairs(flows), now_ts)

    if oldest is None or now_ts - oldest < learning_seconds:
        return

    since = now_ts - window_seconds
    new_by_host = {}
    for row in repo.list_new_destinations(device_id, since):
        host = row["internal_host"]
        if host not in new_by_host:
            new_by_host[host] = []
        new_by_host[host].append(row["dst_ip"])

    ip_to_dev = {}
    for dev in repo.list_monitored_devices():
        dev_ip = dev.get("ip")
        if dev_ip:
            ip_to_dev[dev_ip] = dev["id"]

    active_new_dest_alerts = set()
    dest_enabled = True
    if rule_toggles is not None and not rule_toggles.get("rule_flow_new_destination_enabled", True):
        dest_enabled = False

    firing_targets = set()
    for open_al in repo.list_alerts(status="firing"):
        if open_al["rule_id"] == "flow_new_destination":
            firing_targets.add((open_al["device_id"], open_al["target"]))

    if dest_enabled:
        for host, destinations in new_by_host.items():
            known = repo.list_known_destinations(device_id, host, since)
            if not known:
                continue
            # The host itself must have been observed for the learning period before it is judged.
            if now_ts - min(first_seen for _, first_seen in known) < learning_seconds:
                continue
            # A new address inside a block the host already knew is CDN rotation, not a new destination.
            known_blocks = {destination_prefix(addr) for addr, _ in known}
            blocks = {}
            for dst in destinations:
                blocks.setdefault(destination_prefix(dst), []).append(dst)
            fresh_blocks = [b for b in blocks if b not in known_blocks]
            if not fresh_blocks:
                continue
            destinations = [dst for b in fresh_blocks for dst in blocks[b]]
            threshold = burst_size
            if len(known_blocks) < baseline_size:
                threshold = 1
            if len(fresh_blocks) < threshold:
                continue
            target = "newdst:" + host
            target_device_id = device_id
            if host in ip_to_dev:
                target_device_id = ip_to_dev[host]
            if (target_device_id, target) not in firing_targets and cooldown_seconds > 0:
                last = new_dest_last_resolved(repo, target_device_id, target)
                if last is not None and now_ts - last < cooldown_seconds:
                    continue
            active_new_dest_alerts.add((target_device_id, target))
            shown = ", ".join(destinations[:5])
            if len(destinations) > 5:
                shown = shown + " (+%d more)" % (len(destinations) - 5)
            msg = "New external destination: host %s contacted %d address(es) it had never talked to in the last %d s: %s" % (
                host,
                len(destinations),
                window_seconds,
                shown,
            )
            reconcile_alert(
                repo=repo,
                device_id=target_device_id,
                rule_id="flow_new_destination",
                target=target,
                severity="warning",
                is_triggered=True,
                now_ts=now_ts,
                hold_seconds=0,
                message=msg,
            )

    for open_al in repo.list_alerts(status="firing"):
        if open_al["rule_id"] == "flow_new_destination":
            al_dev = open_al["device_id"]
            al_target = open_al["target"]
            if (al_dev, al_target) not in active_new_dest_alerts:
                reconcile_alert(
                    repo=repo,
                    device_id=al_dev,
                    rule_id="flow_new_destination",
                    target=al_target,
                    severity=open_al["severity"],
                    is_triggered=False,
                    now_ts=now_ts,
                    hold_seconds=0,
                    message="",
                )


DNS_FILTER_HISTORY_SECONDS = 15 * 86400


def dns_filter_was_working(repo, device_id, now_ts):
    """True if an earlier sample of this DNS server shows a loaded blocklist or blocked queries (metrics keep 15 days)."""
    start = int(now_ts) - DNS_FILTER_HISTORY_SECONDS
    for metric in ("dns_blocklist_domains", "dns_blocked_pct"):
        for row in repo.get_device_metrics_series(device_id, metric, start, int(now_ts)):
            value = row.get("value")
            if value is not None and value > 0:
                return True
    return False


# One slow answer is not an outage (a cache miss that goes upstream can take 1 s): the latency must stay above the
# threshold in this many consecutive samples (the DNS probe runs every ~30 s) before the rule fires.
DNS_LATENCY_CONFIRM_SAMPLES = 3
DNS_LATENCY_CONFIRM_WINDOW_SECONDS = 300
# The collector also records its own failures to write to the database ("Storage error: database is locked"
# while the hourly retention runs). That says nothing about the DNS server.
DNS_STORAGE_ERROR_PREFIX = "Storage error"


def dns_latency_sustained(repo, device_id, now_ts, threshold_ms):
    """True if the last DNS_LATENCY_CONFIRM_SAMPLES latency samples are all above the threshold."""
    start = int(now_ts) - DNS_LATENCY_CONFIRM_WINDOW_SECONDS
    rows = repo.get_device_metrics_series(device_id, "dns_latency_ms", start, int(now_ts))
    values = [row.get("value") for row in rows][-DNS_LATENCY_CONFIRM_SAMPLES:]
    return len(values) >= DNS_LATENCY_CONFIRM_SAMPLES and all(v is not None and v > threshold_ms for v in values)


def evaluate_dns_rules(
    repo,
    device_id,
    now_ts,
    latency_threshold_ms=DEFAULT_DNS_LATENCY_THRESHOLD_MS,
    min_queries=DEFAULT_DNS_BLOCKLIST_MIN_QUERIES,
    rule_toggles=None,
    device=None,
):
    """Evaluate dns_service_down and dns_blocklist_dropped on DNS nodes."""
    metrics_map = repo.get_latest_device_metrics(device_id)

    # Determine if this device is subject to DNS rules
    is_dns_node = False
    if "dns_latency_ms" in metrics_map or "dns_queries_total" in metrics_map:
        is_dns_node = True
    else:
        dev = device
        if dev is None and hasattr(repo, "get_device_status"):
            dev = repo.get_device_status(device_id)
        if dev is not None:
            dev_type = str(dev.get("device_type", "")).lower()
            dev_id_str = str(dev.get("id", "")).lower()
            if dev_type == "dns" or "dns" in dev_id_str or "pihole" in dev_id_str:
                is_dns_node = True

    if not is_dns_node:
        return

    # Extract metric scalar values (get_latest_device_metrics returns dict with 'value')
    def get_metric_val(key):
        item = metrics_map.get(key)
        if item is None:
            return None
        if isinstance(item, dict):
            return item.get("value")
        return float(item)

    latency_ms = get_metric_val("dns_latency_ms")
    queries_total = get_metric_val("dns_queries_total")
    blocked_pct = get_metric_val("dns_blocked_pct")
    blocklist_domains = get_metric_val("dns_blocklist_domains")

    # 1. Evaluate dns_service_down
    dns_status = None
    for row in repo.get_collector_statuses(device_id):
        if row.get("collector_name") == "dns":
            dns_status = row
            break

    is_down = False
    down_msg = ""

    last_err_utc = 0
    last_ok_utc = 0
    if dns_status is not None:
        last_err_utc = dns_status.get("last_error_utc") or 0
        last_ok_utc = dns_status.get("last_success_utc") or 0

    err_msg = ""
    if dns_status is not None:
        err_msg = dns_status.get("last_error_msg") or dns_status.get("last_error_message") or ""

    storage_error = err_msg.startswith(DNS_STORAGE_ERROR_PREFIX)
    if dns_status is not None and err_msg != "" and last_err_utc > last_ok_utc and not storage_error:
        is_down = True
        down_msg = "DNS resolution error on %s: %s" % (device_id, err_msg)
    elif latency_ms is None or latency_ms < 0:
        is_down = True
        down_msg = "DNS resolution service unreachable or returning SERVFAIL on %s" % device_id
    elif latency_ms > latency_threshold_ms and dns_latency_sustained(repo, device_id, now_ts, latency_threshold_ms):
        is_down = True
        down_msg = "DNS resolution latency of %.1f ms exceeds threshold of %.1f ms on %s" % (
            latency_ms,
            latency_threshold_ms,
            device_id,
        )

    if rule_toggles is not None:
        if not rule_toggles.get("rule_dns_service_down_enabled", True):
            is_down = False
            down_msg = ""

    reconcile_alert(
        repo=repo,
        device_id=device_id,
        rule_id="dns_service_down",
        target="dns:resolution",
        severity="critical",
        is_triggered=is_down,
        now_ts=now_ts,
        hold_seconds=0,
        message=down_msg,
    )

    # 2. Evaluate dns_blocklist_dropped
    is_blocklist_dropped = False
    blocklist_msg = ""

    # "Dropped" means it used to work: a resolver that never had a list (or a Pi-hole just set up, or a clean day)
    # has nothing to lose. Needs an earlier sample with domains or blocked queries, within the metrics retention.
    if queries_total is not None and queries_total >= min_queries and dns_filter_was_working(repo, device_id, now_ts):
        if blocklist_domains is not None and blocklist_domains == 0:
            is_blocklist_dropped = True
            blocklist_msg = "DNS filtering blocklist dropped to 0 domains after %d queries on %s" % (
                int(queries_total),
                device_id,
            )
        elif blocklist_domains is None and blocked_pct is not None and blocked_pct == 0.0:
            # Only when the server does not report its list size. With a list loaded, 0 % blocked just means no client
            # asked for a listed domain (normal in a lab): that is not a failure, so it does not alert.
            is_blocklist_dropped = True
            blocklist_msg = "DNS filtering blocked 0%% of queries after %d queries on %s" % (
                int(queries_total),
                device_id,
            )

    if rule_toggles is not None:
        if not rule_toggles.get("rule_dns_blocklist_dropped_enabled", True):
            is_blocklist_dropped = False
            blocklist_msg = ""

    reconcile_alert(
        repo=repo,
        device_id=device_id,
        rule_id="dns_blocklist_dropped",
        target="dns:blocklist",
        severity="warning",
        is_triggered=is_blocklist_dropped,
        now_ts=now_ts,
        hold_seconds=0,
        message=blocklist_msg,
    )


def evaluate_host_health_rules(
    repo,
    device_id,
    now_ts,
    cpu_pct=DEFAULT_HOST_CPU_PCT,
    cpu_hold_seconds=DEFAULT_HOST_CPU_HOLD_SECONDS,
    memory_pct=DEFAULT_HOST_MEMORY_PCT,
    disk_pct=DEFAULT_HOST_DISK_PCT,
    rule_toggles=None,
    memory_hold_seconds=None,
):
    """Evaluate host_cpu_high, host_memory_high and host_disk_high from the metrics of K76.

    Disk fires at once when the newest sample is above the threshold; memory and CPU only when every sample of the last
    cpu_hold_seconds is above it (same continuous-run logic as high_bandwidth). Samples older than
    HOST_METRIC_MAX_AGE_SECONDS count as no data, so the alert resolves instead of firing on a value nobody refreshes.
    """

    def enabled(key):
        return rule_toggles is None or rule_toggles.get(key, True)

    def fresh(ts_utc):
        return now_ts - ts_utc <= HOST_METRIC_MAX_AGE_SECONDS

    rows = repo.get_latest_metric_rows(device_id, ("memory_used_pct", "disk_used_pct"))
    memory_row = None
    disk_state = {}
    for row in rows:
        if not fresh(row["ts_utc"]):
            continue
        if row["metric_name"] == "memory_used_pct":
            memory_row = row
        elif row["metric_name"] == "disk_used_pct":
            label = row["label"] or "disk"
            disk_state["disk:%s" % label] = (label, row["value"])

    # Memory: the device's own threshold (a NAS that caches in RAM on purpose) replaces the global one.
    device_memory_pct = device_memory_threshold(repo, device_id)
    if device_memory_pct is not None:
        memory_pct = device_memory_pct
    memory_high = (
        memory_row is not None and memory_row["value"] > memory_pct and enabled("rule_host_memory_high_enabled")
    )
    memory_hold = DEFAULT_HOST_MEMORY_HOLD_SECONDS if memory_hold_seconds is None else memory_hold_seconds
    memory_run_start = None
    if memory_high:
        # The newest samples form a run above the threshold; the hold counts from where that run began.
        mem_series = repo.get_device_metrics_series(device_id, "memory_used_pct", now_ts - memory_hold - 120, now_ts)
        idx = len(mem_series) - 1
        while idx >= 0 and mem_series[idx]["value"] > memory_pct:
            memory_run_start = mem_series[idx]["ts_utc"]
            idx -= 1
    memory_msg = ""
    if memory_high:
        memory_msg = "Memory used %.1f %% exceeds the %.0f %% threshold" % (memory_row["value"], float(memory_pct))
    reconcile_alert(
        repo=repo, device_id=device_id, rule_id="host_memory_high", target="memory", severity="warning",
        is_triggered=memory_high, now_ts=now_ts, hold_seconds=memory_hold, message=memory_msg,
        triggered_since_utc=memory_run_start,
    )

    # Disks: one alert per disk; a disk that is no longer reported resolves.
    open_targets = set()
    for status in ("firing", "pending"):
        for alert in repo.list_alerts(device_id=device_id, status=status):
            if alert["rule_id"] == "host_disk_high":
                open_targets.add(alert["target"])
    for target in sorted(set(disk_state) | open_targets):
        label, value = disk_state.get(target, (target[len("disk:"):], None))
        is_high = value is not None and value > disk_pct and enabled("rule_host_disk_high_enabled")
        disk_msg = ""
        if is_high:
            disk_msg = "Disk %s used %.1f %% exceeds the %.0f %% threshold" % (label, value, float(disk_pct))
        reconcile_alert(
            repo=repo, device_id=device_id, rule_id="host_disk_high", target=target, severity="warning",
            is_triggered=is_high, now_ts=now_ts, hold_seconds=0, message=disk_msg,
        )

    # CPU: the newest samples form a run above the threshold; the run must last cpu_hold_seconds.
    series = repo.get_device_metrics_series(device_id, "cpu_load_pct", now_ts - cpu_hold_seconds - 120, now_ts)
    cpu_high = False
    run_start = None
    if series and fresh(series[-1]["ts_utc"]) and enabled("rule_host_cpu_high_enabled"):
        idx = len(series) - 1
        while idx >= 0 and series[idx]["value"] > cpu_pct:
            cpu_high = True
            run_start = series[idx]["ts_utc"]
            idx -= 1
    cpu_msg = ""
    if cpu_high:
        cpu_msg = "CPU load %.1f %% exceeds the %.0f %% threshold for at least %d s" % (
            series[-1]["value"], float(cpu_pct), cpu_hold_seconds,
        )
    reconcile_alert(
        repo=repo, device_id=device_id, rule_id="host_cpu_high", target="cpu", severity="warning",
        is_triggered=cpu_high, now_ts=now_ts, hold_seconds=cpu_hold_seconds, message=cpu_msg,
        triggered_since_utc=run_start,
    )

    # Services: one alert per service that is failed or inactive (K87)
    open_service_targets = set()
    for status in ("firing", "pending"):
        for alert in repo.list_alerts(device_id=device_id, status=status):
            if alert["rule_id"] == "host_service_down":
                open_service_targets.add(alert["target"])

    host_services = repo.list_host_services(device_id)
    service_state = {}
    for svc in host_services:
        if fresh(svc["last_seen_utc"]):
            target = "service:%s" % svc["service_name"]
            service_state[target] = svc

    for target in sorted(set(service_state) | open_service_targets):
        svc_record = service_state.get(target)
        svc_name = target[len("service:"):]
        is_down = False
        sev = "critical"
        msg = ""
        if svc_record is not None:
            st = str(svc_record.get("status", "")).strip().lower()
            if st == "failed":
                is_down = True
                sev = "critical"
                msg = "Service %s is failed on %s: service crashed or failed to start" % (svc_name, device_id)
            elif st == "inactive":
                is_down = True
                sev = "warning"
                msg = "Service %s is inactive on %s: service is stopped" % (svc_name, device_id)

        is_triggered = is_down and enabled("rule_host_service_down_enabled")
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="host_service_down",
            target=target,
            severity=sev,
            is_triggered=is_triggered,
            now_ts=now_ts,
            hold_seconds=0,
            message=msg,
        )


def _reconcile_target_family(repo, device_id, rule_id, severity, wanted, now_ts):
    """Reconcile every target of one rule: those in `wanted` ({target: message}) fire, and any open alert whose target is not
    in it (a disk that was removed, a value that came back) resolves."""
    open_targets = set()
    for status in ("firing", "pending"):
        for alert in repo.list_alerts(device_id=device_id, status=status):
            if alert["rule_id"] == rule_id:
                open_targets.add(alert["target"])
    for target in sorted(set(wanted) | open_targets):
        message = wanted.get(target, "")
        reconcile_alert(
            repo=repo, device_id=device_id, rule_id=rule_id, target=target, severity=severity,
            is_triggered=bool(message), now_ts=now_ts, hold_seconds=0, message=message,
        )
    return open_targets


def evaluate_disk_health_rules(
    repo,
    device_id,
    now_ts,
    temp_c=DEFAULT_DISK_TEMP_C,
    wear_pct=DEFAULT_DISK_WEAR_PCT,
    rule_toggles=None,
):
    """Evaluate disk_health_failed, disk_temperature_high, disk_wear_high and disk_bad_blocks_increase (G20).

    The values come from the telemetry agent of a host that opted in; a host that never reports them has nothing to evaluate.
    Samples older than DISK_HEALTH_MAX_AGE_SECONDS (api.services) count as no data and a disk that is no longer reported resolves."""

    def enabled(key):
        return rule_toggles is None or rule_toggles.get(key, True)

    # Only the newest push counts, and only while it is recent: a disk that was removed or a silent agent resolves its alerts.
    values = {}
    for row in newest_disk_health_rows(repo, device_id, now_ts):
        values.setdefault(row["metric_name"], {})[row["label"]] = row["value"]

    # Failed SMART check (critical), or a ZFS pool / md array that is not healthy (critical)
    wanted = {}
    if enabled("rule_disk_health_failed_enabled"):
        for label, ok in values.get("disk_health_ok", {}).items():
            if ok < 1:
                wanted["disk:" + label] = "Disk %s reports a failing health status (SMART)" % label
        for label, code in values.get("storage_pool_state", {}).items():
            if code != 0:
                kind, _, name = label.partition(":")
                state = STORAGE_STATE_NAMES.get(int(code), "faulted")
                wanted["pool:" + label] = "%s %s is %s" % ("ZFS pool" if kind == "zfs" else "RAID array", name or label, state)
    _reconcile_target_family(repo, device_id, "disk_health_failed", "critical", wanted, now_ts)

    # Temperature: it stays open until the disk is a few degrees below the line, so one that hovers around it does not flap.
    open_hot = set()
    for status in ("firing", "pending"):
        for alert in repo.list_alerts(device_id=device_id, status=status):
            if alert["rule_id"] == "disk_temperature_high":
                open_hot.add(alert["target"])
    wanted = {}
    if enabled("rule_disk_temperature_high_enabled"):
        for label, temp in values.get("disk_temp_c", {}).items():
            line = temp_c - (DISK_TEMP_CLEAR_MARGIN_C if ("disk:" + label) in open_hot else 0)
            if temp >= line:
                wanted["disk:" + label] = "Disk %s is at %d °C (threshold %d °C)" % (label, temp, temp_c)
    _reconcile_target_family(repo, device_id, "disk_temperature_high", "warning", wanted, now_ts)

    # Wear (NVMe "percentage used")
    wanted = {}
    if enabled("rule_disk_wear_high_enabled"):
        for label, wear in values.get("disk_wear_pct", {}).items():
            if wear >= wear_pct:
                wanted["disk:" + label] = "Disk %s has used %d %% of its rated life (threshold %d %%)" % (label, wear, wear_pct)
    _reconcile_target_family(repo, device_id, "disk_wear_high", "warning", wanted, now_ts)

    # Bad sectors: a RISE in the last day, never the value itself
    wanted = {}
    if enabled("rule_disk_bad_blocks_increase_enabled") and "disk_bad_blocks" in values:
        readings = {}
        for row in repo.get_device_metrics_series(device_id, "disk_bad_blocks", now_ts - DISK_BAD_BLOCKS_WINDOW_SECONDS, now_ts):
            readings.setdefault(row["label"], []).append(row["value"])
        for label, latest in values["disk_bad_blocks"].items():
            history = readings.get(label, [])
            if history and latest > min(history):
                wanted["disk:" + label] = "Disk %s: bad sector count rose from %d to %d in the last 24 h" % (label, min(history), latest)
    _reconcile_target_family(repo, device_id, "disk_bad_blocks_increase", "warning", wanted, now_ts)


def icmp_hold_seconds(variable, default):
    """Seconds a breach must persist (MININOC_ALERT_ICMP_LOSS_HOLD_SECONDS / MININOC_ALERT_ICMP_LATENCY_HOLD_SECONDS; 0 = at once)."""
    try:
        return max(0, int(os.environ.get(variable, str(default))))
    except ValueError:
        return default


def evaluate_icmp_rules(
    repo,
    device_id,
    now_ts,
    loss_pct=DEFAULT_ICMP_LOSS_PCT,
    latency_ms=DEFAULT_ICMP_LATENCY_MS,
    rule_toggles=None,
):
    """Evaluate icmp_loss_high and icmp_latency_high from the samples of the ICMP collector (K80).

    Loss fires when the newest sample is at or above loss_pct; latency when the mean RTT of that same cycle is above
    latency_ms (a cycle with total loss stores no RTT, and an RTT of an earlier cycle is not the present). Samples
    older than HOST_METRIC_MAX_AGE_SECONDS count as no data, so the alert resolves; a silent probe is reported by
    stale_source. Silence, maintenance and dependencies work through reconcile_alert and DEPENDENT_RULES.
    """

    def enabled(key):
        return rule_toggles is None or rule_toggles.get(key, True)

    # A per-device latency limit beats the global one: a LAN switch and an overseas host cannot share a number.
    try:
        latency_ms = float(repo.get_device_settings(device_id).get("icmp_latency_ms", latency_ms))
    except ValueError:
        pass

    loss_row = None
    rtt_row = None
    for row in repo.get_latest_metric_rows(device_id, ("icmp_loss_pct", "icmp_rtt_avg_ms")):
        if now_ts - row["ts_utc"] > HOST_METRIC_MAX_AGE_SECONDS:
            continue
        if row["metric_name"] == "icmp_loss_pct":
            loss_row = row
        else:
            rtt_row = row
    if rtt_row is not None and loss_row is not None and rtt_row["ts_utc"] != loss_row["ts_utc"]:
        rtt_row = None

    loss_high = loss_row is not None and loss_row["value"] >= loss_pct and enabled("rule_icmp_loss_high_enabled")
    loss_msg = ""
    if loss_high:
        loss_msg = "ICMP packet loss %.1f %% reaches the %.0f %% threshold on %s" % (
            loss_row["value"], float(loss_pct), device_id,
        )
    reconcile_alert(
        repo=repo, device_id=device_id, rule_id="icmp_loss_high", target="icmp", severity="warning",
        is_triggered=loss_high, now_ts=now_ts, message=loss_msg,
        hold_seconds=icmp_hold_seconds("MININOC_ALERT_ICMP_LOSS_HOLD_SECONDS", DEFAULT_ICMP_LOSS_HOLD_SECONDS),
    )

    latency_high = (
        rtt_row is not None and rtt_row["value"] > latency_ms and enabled("rule_icmp_latency_high_enabled")
    )
    latency_msg = ""
    if latency_high:
        latency_msg = "ICMP round-trip time %.1f ms exceeds the %.0f ms threshold on %s" % (
            rtt_row["value"], float(latency_ms), device_id,
        )
    reconcile_alert(
        repo=repo, device_id=device_id, rule_id="icmp_latency_high", target="icmp", severity="warning",
        is_triggered=latency_high, now_ts=now_ts, message=latency_msg,
        hold_seconds=icmp_hold_seconds("MININOC_ALERT_ICMP_LATENCY_HOLD_SECONDS", DEFAULT_ICMP_LATENCY_HOLD_SECONDS),
    )


def evaluate_proxmox_rules(
    repo,
    device_id,
    now_ts,
    storage_pct=DEFAULT_PVE_STORAGE_PCT,
    rule_toggles=None,
    device=None,
):
    """Evaluate Proxmox-specific alert rules: storage pool capacity and exhaustion."""
    if device is None:
        device = repo.get_device_status(device_id)
    if device is None or device.get("device_type") != "proxmox":
        return

    def enabled(key):
        return rule_toggles is None or rule_toggles.get(key, True)

    storages = repo.list_proxmox_storages(device_id)
    open_targets = set()
    for status in ("firing", "pending"):
        for alert in repo.list_alerts(device_id=device_id, status=status):
            if alert["rule_id"] == "pve_storage_high":
                open_targets.add(alert["target"])

    storage_state = {}
    for st in storages:
        if st.get("total_bytes") and st["total_bytes"] > 0:
            used_pct = (st["used_bytes"] / st["total_bytes"]) * 100.0
            storage_state["storage:" + st["storage_name"]] = (st["storage_name"], used_pct)

    for target in sorted(set(storage_state) | open_targets):
        st_name, val = storage_state.get(target, (target[len("storage:"):], None))
        is_high = val is not None and val >= storage_pct and enabled("rule_pve_storage_high_enabled")
        msg = ""
        if is_high:
            msg = "Proxmox storage pool %s is %.1f %% full (threshold: %.0f %%)" % (st_name, val, float(storage_pct))
        severity = "critical" if val is not None and val >= 95.0 else "warning"
        reconcile_alert(
            repo=repo,
            device_id=device_id,
            rule_id="pve_storage_high",
            target=target,
            severity=severity,
            is_triggered=is_high,
            now_ts=now_ts,
            hold_seconds=0,
            message=msg,
        )


def evaluate_disk_forecast_rule(repo, now_ts, rule_toggles=None):
    """disk_full_forecast: the disk that holds the NOC database will fill within DISK_FORECAST_WARN_DAYS.

    Uses the capacity view's forecast with a recent-growth check. A noisy forecast or too little data
    keeps the rule quiet unless the latest storage measurement already reports a full disk. Off by default."""
    from api import services  # local: services imports this module

    toggle = "rule_disk_full_forecast_enabled"
    enabled = rule_toggles is not None and rule_toggles.get(toggle, False)
    is_triggered = False
    severity = "warning"
    message = ""
    if enabled:
        try:
            disk = services.get_capacity_view(repo, now_ts, include_sources=False)["disk"]
        except Exception as exc:  # a failed read must not stop the other rules
            LOGGER.warning("disk_full_forecast skipped: %s", exc)
            return
        forecast = disk["forecast"]
        days = forecast.get("days_to_target")
        reached = disk["total_bytes"] > 0 and disk["free_bytes"] <= 0
        if reached or (days is not None and days < DISK_FORECAST_WARN_DAYS and forecast.get("confidence") == "clear"):
            is_triggered = True
            if reached or days < DISK_FORECAST_CRITICAL_DAYS:
                severity = "critical"
            message = "The disk of the NOC host is full" if reached else "About %.0f days of NOC disk space remain if the observed growth continues" % days
    reconcile_alert(
        repo=repo, device_id=HOST_DEVICE_ID, rule_id="disk_full_forecast", target="disk", severity=severity,
        is_triggered=is_triggered, now_ts=now_ts, hold_seconds=0, message=message,
    )


def evaluate_once(
    repo,
    now_ts=None,
    bw_threshold_bps=10_000_000,
    bw_hold_seconds=120,
    failed_login_threshold=5,
    failed_login_window_seconds=60,
    stale_seconds=300,
    port_scan_threshold=15,
    port_scan_window_seconds=180,
    rare_conn_duration_seconds=120,
    new_dest_learning_seconds=86400,
    new_dest_baseline=20,
    new_dest_burst=10,
    new_dest_window_seconds=600,
    flap_changes=DEFAULT_FLAP_CHANGES,
    flap_window_seconds=DEFAULT_FLAP_WINDOW_SECONDS,
    err_window_seconds=DEFAULT_ERR_WINDOW_SECONDS,
    err_min_increase=DEFAULT_ERR_MIN_INCREASE,
    err_min_intervals=DEFAULT_ERR_MIN_INTERVALS,
    dns_latency_threshold_ms=DEFAULT_DNS_LATENCY_THRESHOLD_MS,
    dns_blocklist_min_queries=DEFAULT_DNS_BLOCKLIST_MIN_QUERIES,
    rule_toggles=None,
    host_cpu_pct=DEFAULT_HOST_CPU_PCT,
    host_cpu_hold_seconds=DEFAULT_HOST_CPU_HOLD_SECONDS,
    host_memory_pct=DEFAULT_HOST_MEMORY_PCT,
    host_disk_pct=DEFAULT_HOST_DISK_PCT,
    icmp_loss_pct=DEFAULT_ICMP_LOSS_PCT,
    icmp_latency_ms=DEFAULT_ICMP_LATENCY_MS,
    pve_storage_pct=DEFAULT_PVE_STORAGE_PCT,
    syslog_burst_threshold=DEFAULT_SYSLOG_BURST_THRESHOLD,
    syslog_burst_window_seconds=DEFAULT_SYSLOG_BURST_WINDOW_SECONDS,
    syslog_burst_factor=DEFAULT_SYSLOG_BURST_FACTOR,
    bw_utilization_pct=0,
    disk_temp_c=DEFAULT_DISK_TEMP_C,
    disk_wear_pct=DEFAULT_DISK_WEAR_PCT,
):
    """Run all alert rules across all monitored devices at now_ts."""
    if now_ts is None:
        now_ts = utc_now()

    begin_notify_batch()
    try:
        evaluate_all_devices(
            repo, now_ts, bw_threshold_bps, bw_hold_seconds, failed_login_threshold, failed_login_window_seconds,
            stale_seconds, port_scan_threshold, port_scan_window_seconds, rare_conn_duration_seconds,
            new_dest_learning_seconds, new_dest_baseline, new_dest_burst, new_dest_window_seconds,
            flap_changes, flap_window_seconds, err_window_seconds, err_min_increase, err_min_intervals,
            dns_latency_threshold_ms, dns_blocklist_min_queries, rule_toggles,
            host_cpu_pct, host_cpu_hold_seconds, host_memory_pct, host_disk_pct,
            icmp_loss_pct, icmp_latency_ms, pve_storage_pct,
            syslog_burst_threshold, syslog_burst_window_seconds, syslog_burst_factor,
            bw_utilization_pct, disk_temp_c, disk_wear_pct,
        )
        release_held_notices(repo, now_ts)
    finally:
        flush_notify_batch()


def evaluate_all_devices(
    repo, now_ts, bw_threshold_bps, bw_hold_seconds, failed_login_threshold, failed_login_window_seconds,
    stale_seconds, port_scan_threshold, port_scan_window_seconds, rare_conn_duration_seconds,
    new_dest_learning_seconds, new_dest_baseline, new_dest_burst, new_dest_window_seconds,
    flap_changes, flap_window_seconds, err_window_seconds, err_min_increase, err_min_intervals,
    dns_latency_threshold_ms=DEFAULT_DNS_LATENCY_THRESHOLD_MS,
    dns_blocklist_min_queries=DEFAULT_DNS_BLOCKLIST_MIN_QUERIES,
    rule_toggles=None,
    host_cpu_pct=DEFAULT_HOST_CPU_PCT,
    host_cpu_hold_seconds=DEFAULT_HOST_CPU_HOLD_SECONDS,
    host_memory_pct=DEFAULT_HOST_MEMORY_PCT,
    host_disk_pct=DEFAULT_HOST_DISK_PCT,
    icmp_loss_pct=DEFAULT_ICMP_LOSS_PCT,
    icmp_latency_ms=DEFAULT_ICMP_LATENCY_MS,
    pve_storage_pct=DEFAULT_PVE_STORAGE_PCT,
    syslog_burst_threshold=DEFAULT_SYSLOG_BURST_THRESHOLD,
    syslog_burst_window_seconds=DEFAULT_SYSLOG_BURST_WINDOW_SECONDS,
    syslog_burst_factor=DEFAULT_SYSLOG_BURST_FACTOR,
    bw_utilization_pct=0,
    disk_temp_c=DEFAULT_DISK_TEMP_C,
    disk_wear_pct=DEFAULT_DISK_WEAR_PCT,
):
    """The body of one evaluation cycle (split out so evaluate_once can flush the grouped notices after it)."""
    devices = repo.list_monitored_devices()
    # Parents first: when a router and the hosts behind it all go silent in the same cycle, the router's alert must
    # exist before the hosts' notices are decided, or they would be sent as if the hosts failed on their own (K65).
    by_id = {}
    for entry in devices:
        by_id[entry["id"]] = entry
    devices = sorted(devices, key=lambda entry: dependency_depth(by_id, entry["id"]))
    configured_toggles = rule_toggles
    for device in devices:
        device_id = device["id"]
        # A guest switched off on purpose is not an outage: its "cannot reach it" rules count as off, which resolves them too
        rule_toggles = configured_toggles
        if guest_power.powered_off(repo, device_id, now_ts):
            rule_toggles = dict(configured_toggles or {}, **{key: False for key in guest_power.SILENCED_RULES})
        evaluate_interface_rules(
            repo,
            device_id,
            now_ts,
            bw_threshold_bps,
            bw_hold_seconds,
            flap_changes=flap_changes,
            flap_window_seconds=flap_window_seconds,
            err_window_seconds=err_window_seconds,
            err_min_increase=err_min_increase,
            err_min_intervals=err_min_intervals,
            rule_toggles=rule_toggles,
            bw_utilization_pct=bw_utilization_pct,
        )
        evaluate_failed_logins_rule(
            repo,
            device_id,
            now_ts,
            failed_login_threshold,
            failed_login_window_seconds,
            rule_toggles=rule_toggles,
        )
        evaluate_syslog_burst_rule(
            repo,
            device_id,
            now_ts,
            burst_threshold=syslog_burst_threshold,
            burst_window_seconds=syslog_burst_window_seconds,
            burst_factor=syslog_burst_factor,
            rule_toggles=rule_toggles,
        )
        evaluate_stale_sources_rule(
            repo,
            device_id,
            now_ts,
            stale_seconds,
            rule_toggles=rule_toggles,
        )
        evaluate_host_health_rules(
            repo,
            device_id,
            now_ts,
            cpu_pct=host_cpu_pct,
            cpu_hold_seconds=host_cpu_hold_seconds,
            memory_pct=host_memory_pct,
            disk_pct=host_disk_pct,
            rule_toggles=rule_toggles,
        )
        evaluate_disk_health_rules(
            repo,
            device_id,
            now_ts,
            temp_c=disk_temp_c,
            wear_pct=disk_wear_pct,
            rule_toggles=rule_toggles,
        )
        evaluate_icmp_rules(
            repo,
            device_id,
            now_ts,
            loss_pct=icmp_loss_pct,
            latency_ms=icmp_latency_ms,
            rule_toggles=rule_toggles,
        )
        evaluate_dns_rules(
            repo,
            device_id,
            now_ts,
            latency_threshold_ms=dns_latency_threshold_ms,
            min_queries=dns_blocklist_min_queries,
            rule_toggles=rule_toggles,
            device=device,
        )
        evaluate_proxmox_rules(
            repo,
            device_id,
            now_ts,
            storage_pct=pve_storage_pct,
            rule_toggles=rule_toggles,
            device=device,
        )

        # Flow rules are network-wide and evaluated once on the flow probe router
        dev_type = device.get("device_type")
        if dev_type == "router":
            evaluate_flow_rules(
                repo,
                device_id,
                now_ts,
                port_scan_threshold=port_scan_threshold,
                port_scan_window_seconds=port_scan_window_seconds,
                rare_conn_duration_seconds=rare_conn_duration_seconds,
                rule_toggles=rule_toggles,
            )
            evaluate_new_destination_rule(
                repo,
                device_id,
                now_ts,
                learning_seconds=new_dest_learning_seconds,
                baseline_size=new_dest_baseline,
                burst_size=new_dest_burst,
                window_seconds=new_dest_window_seconds,
                rule_toggles=rule_toggles,
            )

    # Host-wide: the disk of the machine that runs the NOC (not one device's)
    evaluate_disk_forecast_rule(repo, now_ts, rule_toggles=configured_toggles)


def evaluate_once_guarded(
    repo,
    now_ts=None,
    bw_threshold_bps=10_000_000,
    bw_hold_seconds=120,
    failed_login_threshold=5,
    failed_login_window_seconds=60,
    stale_seconds=300,
    port_scan_threshold=15,
    port_scan_window_seconds=180,
    rare_conn_duration_seconds=120,
    new_dest_learning_seconds=86400,
    new_dest_baseline=20,
    new_dest_burst=10,
    new_dest_window_seconds=600,
    flap_changes=DEFAULT_FLAP_CHANGES,
    flap_window_seconds=DEFAULT_FLAP_WINDOW_SECONDS,
    err_window_seconds=DEFAULT_ERR_WINDOW_SECONDS,
    err_min_increase=DEFAULT_ERR_MIN_INCREASE,
    err_min_intervals=DEFAULT_ERR_MIN_INTERVALS,
    dns_latency_threshold_ms=DEFAULT_DNS_LATENCY_THRESHOLD_MS,
    dns_blocklist_min_queries=DEFAULT_DNS_BLOCKLIST_MIN_QUERIES,
    rule_toggles=None,
    host_cpu_pct=DEFAULT_HOST_CPU_PCT,
    host_cpu_hold_seconds=DEFAULT_HOST_CPU_HOLD_SECONDS,
    host_memory_pct=DEFAULT_HOST_MEMORY_PCT,
    host_disk_pct=DEFAULT_HOST_DISK_PCT,
    icmp_loss_pct=DEFAULT_ICMP_LOSS_PCT,
    icmp_latency_ms=DEFAULT_ICMP_LATENCY_MS,
    pve_storage_pct=DEFAULT_PVE_STORAGE_PCT,
    syslog_burst_threshold=DEFAULT_SYSLOG_BURST_THRESHOLD,
    syslog_burst_window_seconds=DEFAULT_SYSLOG_BURST_WINDOW_SECONDS,
    syslog_burst_factor=DEFAULT_SYSLOG_BURST_FACTOR,
    bw_utilization_pct=0,
    disk_temp_c=DEFAULT_DISK_TEMP_C,
    disk_wear_pct=DEFAULT_DISK_WEAR_PCT,
):
    """Run evaluate_once and catch any database lock or runtime error so the daemon never dies."""
    if now_ts is None:
        now_ts = utc_now()
    try:
        evaluate_once(
            repo,
            now_ts=now_ts,
            bw_threshold_bps=bw_threshold_bps,
            bw_hold_seconds=bw_hold_seconds,
            failed_login_threshold=failed_login_threshold,
            failed_login_window_seconds=failed_login_window_seconds,
            stale_seconds=stale_seconds,
            port_scan_threshold=port_scan_threshold,
            port_scan_window_seconds=port_scan_window_seconds,
            rare_conn_duration_seconds=rare_conn_duration_seconds,
            new_dest_learning_seconds=new_dest_learning_seconds,
            new_dest_baseline=new_dest_baseline,
            new_dest_burst=new_dest_burst,
            new_dest_window_seconds=new_dest_window_seconds,
            flap_changes=flap_changes,
            flap_window_seconds=flap_window_seconds,
            err_window_seconds=err_window_seconds,
            err_min_increase=err_min_increase,
            err_min_intervals=err_min_intervals,
            dns_latency_threshold_ms=dns_latency_threshold_ms,
            dns_blocklist_min_queries=dns_blocklist_min_queries,
            rule_toggles=rule_toggles,
            host_cpu_pct=host_cpu_pct,
            host_cpu_hold_seconds=host_cpu_hold_seconds,
            host_memory_pct=host_memory_pct,
            host_disk_pct=host_disk_pct,
            icmp_loss_pct=icmp_loss_pct,
            icmp_latency_ms=icmp_latency_ms,
            pve_storage_pct=pve_storage_pct,
            syslog_burst_threshold=syslog_burst_threshold,
            syslog_burst_window_seconds=syslog_burst_window_seconds,
            syslog_burst_factor=syslog_burst_factor,
            bw_utilization_pct=bw_utilization_pct,
            disk_temp_c=disk_temp_c,
            disk_wear_pct=disk_wear_pct,
        )
        return True
    except Exception as exc:
        LOGGER.error("Alert evaluation cycle failed: %s", exc)
        return False


def main(argv=None):
    """CLI entry point for the Mini-NOC alert engine service."""
    parser = argparse.ArgumentParser(description="Mini-NOC Alert Engine Service")
    parser.add_argument("--db-path", default=os.environ.get("MININOC_DB_PATH", "data/mini_noc.db"))
    parser.add_argument(
        "--interval",
        type=float,
        default=float(os.environ.get("MININOC_ALERT_INTERVAL", "30")),
    )
    parser.add_argument(
        "--bw-threshold-bps",
        type=float,
        default=float(os.environ.get("MININOC_ALERT_BW_BPS", "10000000")),
    )
    parser.add_argument(
        "--bw-hold-seconds",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_BW_HOLD_SECONDS", "120")),
    )
    parser.add_argument(
        "--failed-logins",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_FAILED_LOGINS", "5")),
    )
    parser.add_argument(
        "--stale-seconds",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_STALE_SECONDS", "300")),
    )
    parser.add_argument(
        "--port-scan-threshold",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_PORT_SCAN_PORTS", "15")),
    )
    parser.add_argument(
        "--port-scan-window",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_PORT_SCAN_WINDOW_SECONDS", "180")),
    )
    parser.add_argument(
        "--rare-conn-duration",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_RARE_CONN_DURATION_SECONDS", "120")),
    )
    parser.add_argument(
        "--new-dest-learning-hours",
        type=float,
        default=float(os.environ.get("MININOC_NEWDST_LEARNING_HOURS", "24")),
        help="Hours spent only learning external destinations before flow_new_destination may alert",
    )
    parser.add_argument(
        "--new-dest-baseline",
        type=int,
        default=int(os.environ.get("MININOC_NEWDST_BASELINE", "20")),
        help="Known destinations from which a host counts as 'browsing' (alerts on a burst only)",
    )
    parser.add_argument(
        "--new-dest-burst",
        type=int,
        default=int(os.environ.get("MININOC_NEWDST_BURST", "10")),
        help="New destinations in the window that make a browsing host alert",
    )
    parser.add_argument(
        "--new-dest-window",
        type=int,
        default=int(os.environ.get("MININOC_NEWDST_WINDOW_SECONDS", "600")),
        help="Seconds a destination counts as new",
    )
    parser.add_argument(
        "--flap-changes",
        type=int,
        default=int(os.environ.get("MININOC_FLAP_CHANGES", str(DEFAULT_FLAP_CHANGES))),
        help="Status changes of one interface within the window that raise interface_flapping",
    )
    parser.add_argument(
        "--flap-window",
        type=int,
        default=int(os.environ.get("MININOC_FLAP_WINDOW_SECONDS", str(DEFAULT_FLAP_WINDOW_SECONDS))),
        help="Seconds in which the status changes are counted",
    )
    parser.add_argument(
        "--err-window",
        type=int,
        default=int(os.environ.get("MININOC_ERR_WINDOW_SECONDS", str(DEFAULT_ERR_WINDOW_SECONDS))),
        help="Seconds in which the growth of errors and discards is measured",
    )
    parser.add_argument(
        "--err-min-increase",
        type=int,
        default=int(os.environ.get("MININOC_ERR_MIN_INCREASE", str(DEFAULT_ERR_MIN_INCREASE))),
        help="Errors plus discards that must be added inside the window to raise interface_errors",
    )
    parser.add_argument(
        "--err-min-intervals",
        type=int,
        default=int(os.environ.get("MININOC_ERR_MIN_INTERVALS", str(DEFAULT_ERR_MIN_INTERVALS))),
        help="Polls in the window in which the counters grew (growth must be sustained, not one burst)",
    )
    parser.add_argument(
        "--dns-latency-threshold-ms",
        type=float,
        default=float(os.environ.get("MININOC_ALERT_DNS_LATENCY_MS", str(DEFAULT_DNS_LATENCY_THRESHOLD_MS))),
        help="DNS resolution latency threshold in milliseconds to raise dns_service_down",
    )
    parser.add_argument(
        "--dns-blocklist-min-queries",
        type=int,
        default=int(os.environ.get("MININOC_ALERT_DNS_BLOCKLIST_MIN_QUERIES", str(DEFAULT_DNS_BLOCKLIST_MIN_QUERIES))),
        help="Minimum total queries before dns_blocklist_dropped can trigger",
    )
    parser.add_argument(
        "--resolve-cycles",
        type=int,
        default=int(os.environ.get("MININOC_RESOLVE_CYCLES", str(DEFAULT_SERVICE_RESOLVE_CYCLES))),
        help="Good evaluation cycles in a row before a firing alert resolves (1 = resolve at once)",
    )
    parser.add_argument("--once", action="store_true", help="Run one evaluation cycle and exit")
    args = parser.parse_args(argv)

    global RESOLVE_CYCLES
    RESOLVE_CYCLES = normalize_resolve_cycles(args.resolve_cycles)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    repo = create_repository("sqlite", args.db_path)
    repo.init_storage()
    repo.keep_open()
    repo.ensure_device(HOST_DEVICE_ID, "Mini-NOC Host", "127.0.0.1", device_type="platform")

    while True:
        refresh_notifier(repo)
        now_ts = utc_now()
        eff = load_effective_settings(repo, args)
        ok = evaluate_once_guarded(
            repo,
            now_ts=now_ts,
            bw_threshold_bps=eff["bw_threshold_bps"],
            bw_hold_seconds=eff["bw_hold_seconds"],
            failed_login_threshold=eff["failed_logins"],
            stale_seconds=eff["stale_seconds"],
            port_scan_threshold=eff["port_scan_threshold"],
            port_scan_window_seconds=eff["port_scan_window"],
            rare_conn_duration_seconds=eff["rare_conn_duration"],
            new_dest_learning_seconds=eff["new_dest_learning_seconds"],
            new_dest_baseline=eff["new_dest_baseline"],
            new_dest_burst=eff["new_dest_burst"],
            new_dest_window_seconds=eff["new_dest_window"],
            flap_changes=eff["flap_changes"],
            flap_window_seconds=eff["flap_window"],
            err_window_seconds=eff["err_window"],
            err_min_increase=eff["err_min_increase"],
            err_min_intervals=eff["err_min_intervals"],
            dns_latency_threshold_ms=eff["dns_latency_threshold_ms"],
            dns_blocklist_min_queries=eff["dns_blocklist_min_queries"],
            rule_toggles=eff["rule_toggles"],
            host_cpu_pct=eff["host_cpu_pct"],
            host_cpu_hold_seconds=eff["host_cpu_hold_seconds"],
            host_memory_pct=eff["host_memory_pct"],
            host_disk_pct=eff["host_disk_pct"],
            icmp_loss_pct=eff["icmp_loss_pct"],
            icmp_latency_ms=eff["icmp_latency_ms"],
            pve_storage_pct=eff["pve_storage_pct"],
            syslog_burst_threshold=eff["syslog_burst_threshold"],
            syslog_burst_window_seconds=eff["syslog_burst_window_seconds"],
            syslog_burst_factor=eff["syslog_burst_factor"],
            bw_utilization_pct=eff["bw_utilization_pct"],
            disk_temp_c=eff["disk_temp_c"],
            disk_wear_pct=eff["disk_wear_pct"],
        )
        try:
            if ok:
                repo.record_collector_success(COLLECTOR_NAME, HOST_DEVICE_ID, now_ts)
            else:
                repo.record_collector_error(COLLECTOR_NAME, HOST_DEVICE_ID, now_ts, "evaluation failed")
        except Exception as exc:
            LOGGER.error("Could not record alert engine status: %s", exc)

        run_daily_digest(repo, now_ts)
        run_new_guest_notice(repo, now_ts)

        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()

