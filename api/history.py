"""History of one machine for the Resources by Machine drill-down (G21): CPU, memory, disk use per mount and the temperature of
each disk, with the alert threshold of each so the chart can draw the line the alert uses.

Series are thinned in SQLite (`get_device_metrics_buckets`), never read row by row into Python. Nothing is invented: a chart
with no points says so (`points` empty) and the page explains why.
"""

from api import services

# key -> (metric_name, label shown on the chart, unit, threshold key in the effective settings)
HISTORY_CHARTS = (
    ("cpu", "cpu_load_pct", "CPU", "%", "host_cpu_pct"),
    ("memory", "memory_used_pct", "Memory", "%", "host_memory_pct"),
    ("disk", "disk_used_pct", "Disk use", "%", "host_disk_pct"),
    ("disk_temp", "disk_temp_c", "Disk temperature", "°C", "disk_temp_c"),
)
HISTORY_POINTS = 120
MAX_SERIES_PER_CHART = 6


def _by_label(rows):
    series = {}
    for row in rows:
        series.setdefault(str(row["label"] or ""), []).append({"ts_utc": int(row["ts_utc"]), "value": float(row["value"])})
    return series


def get_device_history_view(repo, device_id, now_ts, range_name, thresholds):
    """None for an unknown device. `thresholds` maps the threshold keys above to numbers (a missing key draws no line)."""
    if range_name not in services.RESOURCE_RANGES:
        raise ValueError("range must be one of: " + ", ".join(sorted(services.RESOURCE_RANGES)))
    device = repo.get_device_status(device_id)
    if device is None:
        return None
    now_ts = int(now_ts)
    start = now_ts - services.RESOURCE_RANGES[range_name]
    charts = {}
    newest = None
    for key, metric, title, unit, threshold_key in HISTORY_CHARTS:
        grouped = _by_label(repo.get_device_metrics_buckets(device_id, metric, start, now_ts, HISTORY_POINTS))
        if key == "disk":
            grouped = {label: pts for label, pts in grouped.items() if not services.is_pseudo_mount(label)}
        labels = sorted(grouped)[:MAX_SERIES_PER_CHART]
        series = [{"label": label or title, "points": grouped[label]} for label in labels]
        for item in series:
            if item["points"] and (newest is None or item["points"][-1]["ts_utc"] > newest):
                newest = item["points"][-1]["ts_utc"]
        threshold = thresholds.get(threshold_key)
        charts[key] = {
            "title": title,
            "unit": unit,
            "threshold": None if threshold is None else float(threshold),
            "series": series,
        }
    has_source = bool(device.get("has_snmp")) or bool(device.get("has_telemetry"))
    if newest is not None:
        status = "ok"
    else:
        status = "no_data" if has_source else "not_collected"
    return {
        "device_id": device_id,
        "name": device.get("name") or device_id,
        "range": range_name,
        "generated_utc": now_ts,
        "start_utc": start,
        "as_of_utc": newest,
        "source_status": status,
        "charts": charts,
    }
