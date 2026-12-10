"""A machine its hypervisor reports as switched off on purpose.

Only when all three hold: Proxmox says it is stopped, it is not set to start with the host (a machine meant to be up that
stops is an outage and must alert), and the report is recent (a poller that went quiet must not silence anything).
"""

MAX_REPORT_AGE_SECONDS = 900
SILENCED_RULES = ("rule_icmp_loss_high_enabled", "rule_icmp_latency_high_enabled", "rule_stale_source_enabled",
                  "rule_interface_down_enabled")


def powered_off(repo, device_id, now_ts):
    guest = repo.find_proxmox_guest_by_matched_device(device_id)
    return bool(guest and guest["status"] == "stopped" and guest["onboot"] == 0
                and now_ts - guest["updated_utc"] <= MAX_REPORT_AGE_SECONDS)
