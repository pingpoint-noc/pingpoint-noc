"""A notice when Proxmox shows a machine that nothing monitors yet (the NEW cards of Topology).

It goes to the destinations that have the daily summary switched on (the same choice, no second list to keep), once per
machine: the ids already announced are kept in the settings. The first run only learns what is there, so switching this on
on a site with machines already waiting does not send a flood. `notify_new_guests = false` turns it off.
"""

import json
import logging

from alerts import digest
from alerts.notify import parse_bool

LOGGER = logging.getLogger("mini_noc.new_guests")
KEY_ENABLED = "notify_new_guests"
KEY_SEEN = "new_guests_seen"
MAX_LISTED = 5


def _key(guest):
    return "%s:%d" % (guest["hypervisor_id"], guest["vmid"])


def _describe(guest):
    kind = "container" if guest["guest_type"] == "lxc" else "VM"
    return "%s %s (id %d, %s%s)" % (kind, guest["name"], guest["vmid"], guest["status"], ", " + guest["ips"][0] if guest["ips"] else "")


def maybe_notify(repo, group, now_ts, public_url=""):
    """Called every engine cycle. Returns 'disabled', 'learned', 'nothing_new', 'no_destination' or 'sent'."""
    from api import services  # imported here: api.services itself imports the alerts package

    settings = repo.get_settings()
    if not parse_bool(settings.get(KEY_ENABLED), True):
        return "disabled"
    current = {_key(g): g for g in services.list_new_guests(repo, now_ts)}
    raw = settings.get(KEY_SEEN)
    try:
        seen = set(json.loads(raw)) if raw else None
    except ValueError:
        seen = None
    if seen is None:
        repo.set_settings({KEY_SEEN: json.dumps(sorted(current))}, now_ts)
        return "learned"
    fresh = [current[k] for k in sorted(current) if k not in seen]
    if not fresh:
        if seen - set(current):  # forget what was adopted or dismissed, so that it can be announced again if it comes back
            repo.set_settings({KEY_SEEN: json.dumps(sorted(set(current) & seen))}, now_ts)
        return "nothing_new"
    # Recorded BEFORE sending, like the daily summary: at most once, never twice
    repo.set_settings({KEY_SEEN: json.dumps(sorted(seen | set(current)))}, now_ts)
    names = digest.chosen_destinations(group, settings)
    if not names:
        LOGGER.info("%d new machine(s) in Proxmox but no destination has the daily summary on", len(fresh))
        return "no_destination"
    shown = "; ".join(_describe(g) for g in fresh[:MAX_LISTED])
    more = len(fresh) - MAX_LISTED
    body = "Proxmox shows %d machine(s) nothing monitors yet: %s%s. Add them to monitoring or ignore them in Topology." % (
        len(fresh), shown, " and %d more" % more if more > 0 else "")
    title = "New machine in Proxmox" if len(fresh) == 1 else "New machines in Proxmox"
    group.send_digest(title, body, names=names, wait=False, url=public_url)
    LOGGER.info("New Proxmox machines announced (%d) to: %s", len(fresh), ", ".join(names))
    return "sent"
