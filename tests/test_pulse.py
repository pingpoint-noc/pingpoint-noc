"""Pulse board: cells rebuilt from signs of life and alerts, never invented."""

import unittest

from fastapi.testclient import TestClient

from api import pulse
from api.app import create_app
from tests.test_digest import DAY, NOW, DigestBase

HOUR = 3600


class RealisticSamples(DigestBase):
    """Samples come with the interface row the SNMP poller always creates (the fast liveness read goes through it)."""

    def samples(self, device_id, timestamps):
        conn = self.repo.open_write()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO interfaces (device_id, if_index, if_descr, admin_status, oper_status, speed_bps, updated_utc) "
                "VALUES (?, 1, 'eth0', 'up', 'up', 0, ?);",
                (device_id, NOW),
            )
            conn.commit()
        finally:
            conn.close()
        super().samples(device_id, timestamps)


class PulseTest(RealisticSamples):
    def row(self, range_name="1h", device_id="router"):
        data = pulse.get_fleet_pulse(self.repo, NOW, range_name)
        return [r for r in data["rows"] if r["id"] == device_id][0], data

    def test_a_polled_device_is_ok_in_every_cell(self):
        self.add_router()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 15))
        row, data = self.row("1h")
        self.assertEqual(data["cells"], 60)
        self.assertEqual(row["cells"], "o" * 60)

    def test_a_silence_past_the_limit_is_down_only_where_it_lasted(self):
        self.add_router()
        # Polled except from 40 to 20 minutes ago (the 300 s limit leaves the first 5 minutes of the hole as "ok")
        times = [t for t in range(NOW - 2 * HOUR, NOW, 15) if not (NOW - 2400 <= t < NOW - 1200)]
        self.samples("router", times)
        row, data = self.row("1h")
        cells = row["cells"]
        self.assertEqual(len(cells), 60)
        self.assertIn("d", cells)
        self.assertEqual(cells[:15], "o" * 15, "before the hole nothing is down")
        self.assertEqual(cells[-15:], "o" * 15, "after it the device is back")
        step = data["bucket_seconds"]
        down_minutes = cells.count("d") * step // 60
        self.assertTrue(13 <= down_minutes <= 17, down_minutes)

    def test_an_alert_that_fired_in_the_slice_colours_it_by_severity(self):
        self.add_router()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 15))
        self.alert("high_cpu", "cpu", NOW - 1800, NOW - 900)
        row, data = self.row("1h")
        cells = row["cells"]
        self.assertEqual(set(cells), {"o", "w"})
        self.assertTrue(14 <= cells.count("w") <= 17)

    def test_a_still_firing_critical_alert_runs_to_the_last_cell(self):
        self.add_router()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 15))
        alert_id = self.repo.create_alert("router", "x", "t", "critical", "firing", NOW - 600, NOW - 600, NOW - 600, "m")
        self.assertTrue(alert_id)
        row, _ = self.row("1h")
        self.assertEqual(row["cells"][-1], "c")
        self.assertEqual(row["cells"][0], "o")

    def test_before_the_device_was_first_seen_the_cells_say_no_data(self):
        self.add_router()
        self.set_device("router", first_seen=NOW - 1800, last_ok=NOW - 5, reachable=1)
        self.samples("router", range(NOW - 1800, NOW, 15))
        row, _ = self.row("1h")
        self.assertEqual(row["cells"][:29].strip("n"), "", "the first half hour is 'no data'")
        self.assertEqual(row["cells"][-5:], "ooooo")

    def test_a_device_with_no_history_but_reachable_is_not_painted_ok(self):
        self.add_router()  # reachable, no samples at all
        row, _ = self.row("1h")
        self.assertEqual(set(row["cells"]), {"n"})

    def test_a_down_device_with_no_signs_of_life_goes_down_after_the_limit(self):
        self.add_router()
        self.set_device("router", first_seen=NOW - 3 * DAY, last_ok=NOW - 2 * DAY, reachable=0)
        row, _ = self.row("15m")
        self.assertEqual(row["now"], "down")
        self.assertEqual(row["cells"][-1], "d")

    def test_ranges_and_cell_counts(self):
        self.add_router()
        for name, (seconds, cells) in pulse.PULSE_RANGES.items():
            data = pulse.get_fleet_pulse(self.repo, NOW, name)
            self.assertEqual(data["cells"] * data["bucket_seconds"], seconds)
            self.assertEqual(len(data["rows"][0]["cells"]), cells)
        with self.assertRaises(ValueError):
            pulse.get_fleet_pulse(self.repo, NOW, "7d")


class PulseEndpointTest(RealisticSamples):
    def client(self):
        return TestClient(create_app(str(self.repo.db_path), clock=lambda: NOW))

    def test_the_endpoint_answers_with_one_row_per_device(self):
        self.add_router()
        self.add_host()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 15))
        response = self.client().get("/api/fleet/pulse?range=15m")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["range"], "15m")
        self.assertEqual([r["id"] for r in data["rows"]], ["router", "host1"])
        self.assertTrue(all(len(r["cells"]) == data["cells"] for r in data["rows"]))

    def test_a_bad_range_is_a_400(self):
        self.assertEqual(self.client().get("/api/fleet/pulse?range=7d").status_code, 400)


if __name__ == "__main__":
    unittest.main()


class FastLivenessTest(RealisticSamples):
    """The pulse reads signs of life through the existing indexes only (the full read scans every metric of the device)."""

    def metric(self, device, name, ts, value=1.0):
        self.repo.record_device_metrics(device, ts, [{"metric_name": name, "label": "", "value": value}])

    def test_fast_gives_the_same_timestamps_as_the_full_read_for_the_usual_sources(self):
        self.add_router()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 60))
        for ts in range(NOW - 2 * HOUR, NOW, 90):
            self.metric("router", "cpu_load_pct", ts, 12.0)
        for ts in range(NOW - 2 * HOUR, NOW, 120):
            self.metric("router", "icmp_rtt_avg_ms", ts, 3.0)
        self.syslog("router", range(NOW - HOUR, NOW, 300))
        since = NOW - HOUR
        full = self.repo.get_liveness_timestamps("router", since)
        fast = self.repo.get_liveness_timestamps("router", since, fast=True)
        self.assertEqual(fast, full)

    def test_fast_ignores_metrics_that_are_not_a_heartbeat_and_full_counts_them(self):
        self.add_router()
        self.metric("router", "some_rare_metric", NOW - 600)
        self.assertEqual(self.repo.get_liveness_timestamps("router", NOW - HOUR, fast=True), [])
        self.assertEqual(self.repo.get_liveness_timestamps("router", NOW - HOUR), [NOW - 600])

    def test_a_total_icmp_loss_is_not_a_sign_of_life(self):
        self.add_router()
        self.metric("router", "icmp_rtt_avg_ms", NOW - 120, 4.0)
        self.metric("router", "icmp_loss_pct", NOW - 60, 100.0)
        self.assertEqual(self.repo.get_liveness_timestamps("router", NOW - HOUR, fast=True), [NOW - 120])

    def test_the_endpoint_reuses_a_fresh_answer_instead_of_asking_the_database_again(self):
        self.add_router()
        self.samples("router", range(NOW - 2 * HOUR, NOW, 15))
        calls = []
        original = pulse.get_fleet_pulse

        def counting(repo, now_ts, range_name="1h"):
            calls.append(range_name)
            return original(repo, now_ts, range_name)

        pulse.get_fleet_pulse = counting
        try:
            client = TestClient(create_app(str(self.repo.db_path), clock=lambda: NOW))
            first = client.get("/api/fleet/pulse?range=1h").json()
            second = client.get("/api/fleet/pulse?range=1h").json()
            client.get("/api/fleet/pulse?range=15m")
        finally:
            pulse.get_fleet_pulse = original
        self.assertEqual(first, second)
        self.assertEqual(calls, ["1h", "15m"], "the second 1h request must come from the cache")
