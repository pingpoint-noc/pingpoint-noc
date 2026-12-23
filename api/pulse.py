"""Pulse board: one row per monitored device and one cell per slice of the window, rebuilt from data the NOC already keeps.

Like the availability report, there is no stored up/down history, so each cell is derived: a stretch with no sign of life
longer than the freshness limit is "down" (the same limits as `availability`), and an alert that was firing during the slice
makes it "crit" or "warn". A machine its hypervisor reports as switched off on purpose is "off", not "down". Nothing here is invented: before a device was first seen the cell is "none" (no data), never "ok".

Cells are one character each, worst state wins: d down, f switched off, c critical alert, w warning alert, o ok, n no data.
"""

from alerts import guest_power
from api import availability, services

# seconds an answer may be reused by the endpoint, per range (about a third of a cell)
PULSE_CACHE_SECONDS = {"15m": 10, "1h": 20, "24h": 120}

# range name -> (seconds, cells); the slice is a whole number of seconds (30 s, 60 s, 15 min)
PULSE_RANGES = {"15m": (900, 30), "1h": (3600, 60), "24h": (86400, 96)}


def _down_intervals(stamps, start, end, limit):
    """[(from, to)] stretches of [start, end] where the silence was past `limit` (the part over the limit only)."""
    intervals = []
    previous = start
    for ts in list(stamps) + [end]:
        ts = min(ts, end)
        if ts - previous > limit:
            intervals.append((previous + limit, ts))
        if ts > previous:
            previous = ts
    return intervals


def _overlaps(a0, a1, b0, b1):
    return a0 < b1 and a1 > b0


def _alert_spans(alerts, now_ts):
    """[(from, to, is_critical)] for the alerts that fired (a pending one has not)."""
    spans = []
    for al in alerts:
        fired = al.get("fired_utc")
        if fired is None or al.get("status") not in ("firing", "resolved"):
            continue
        end = al.get("resolved_utc")
        spans.append((int(fired), int(end) if end is not None else now_ts + 1, str(al.get("severity")).lower() == "critical"))
    return spans


def device_pulse(repo, device, alerts, now_ts, start, step, cells):
    """One row: id, name, now ('ok', 'down', 'off' or 'unknown') and `cells`, a string of `cells` characters."""
    collectors = services.collector_views(repo, device["id"], now_ts)
    summary = services.device_summary(device, collectors, now_ts)
    row = {"id": device["id"], "name": device["name"], "now": "ok", "cells": ""}
    if summary["source_status"] == "indeterminate":
        row["now"] = "unknown"
    elif not (bool(summary["reachable"]) and summary["source_status"] != "down"):
        row["now"] = "off" if guest_power.powered_off(repo, device["id"], now_ts) else "down"

    first_seen = device.get("first_seen_utc")
    begin = start
    if first_seen is not None and int(first_seen) > begin:
        begin = int(first_seen)
    has_snmp = bool(device.get("has_snmp", 0))
    limit = availability.SNMP_DOWN_AFTER if has_snmp else availability.PASSIVE_DOWN_AFTER
    # fast: the pulse runs on every refresh of the Overview, so it reads through the existing indexes only
    stamps = repo.get_liveness_timestamps(device["id"], begin, None if has_snmp else device.get("ip"), fast=True)
    if stamps:
        down = _down_intervals(stamps, begin, now_ts, limit)
    elif row["now"] in ("down", "off"):
        down = [(begin + limit, now_ts)]
    else:
        down = None  # alive only by a ping answer, which leaves no history: say "no data", do not invent "ok"
    spans = _alert_spans(alerts, now_ts)

    out = []
    for i in range(cells):
        b0 = start + i * step
        b1 = b0 + step
        if first_seen is None or int(first_seen) >= b1 or down is None:
            state = "n"
        else:
            state = "o"
            for a0, a1, critical in spans:
                if _overlaps(a0, a1, b0, b1):
                    if critical:
                        state = "c"
                    elif state == "o":
                        state = "w"
            for d0, d1 in down:
                if _overlaps(d0, d1, b0, b1):
                    # The silence that reaches the present is the time it has been switched off
                    state = "f" if row["now"] == "off" and d1 >= now_ts else "d"
                    break
        out.append(state)
    row["cells"] = "".join(out)
    return row


def get_fleet_pulse(repo, now_ts, range_name="1h"):
    if range_name not in PULSE_RANGES:
        raise ValueError("range must be one of: " + ", ".join(sorted(PULSE_RANGES)))
    span, cells = PULSE_RANGES[range_name]
    now_ts = int(now_ts)
    start = now_ts - span
    step = span // cells
    by_device = {}
    for al in repo.list_alerts_since(start):
        by_device.setdefault(al["device_id"], []).append(al)
    rows = []
    for device in repo.list_monitored_devices():
        rows.append(device_pulse(repo, device, by_device.get(device["id"], []), now_ts, start, step, cells))
    return {
        "range": range_name,
        "generated_utc": now_ts,
        "start_utc": start,
        "bucket_seconds": step,
        "cells": cells,
        "rows": rows,
    }
