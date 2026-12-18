"""Per-machine history for the Resources by Machine drill-down (G21): series, thresholds, filters and the endpoint."""

import unittest

from fastapi.testclient import TestClient

from api import history
from api.app import create_app
from tests.test_digest import NOW, DigestBase

HOUR = 3600
THRESHOLDS = {"host_cpu_pct": 85, "host_memory_pct": 90, "host_disk_pct": 90, "disk_temp_c": 60}


class HistoryTest(DigestBase):
    def metrics(self, device, name, label, values, step=60):
        """values are written oldest first, ending `step` seconds before NOW."""
        start = NOW - len(values) * step
        for i, value in enumerate(values):
            self.repo.record_device_metrics(device, start + i * step, [{"metric_name": name, "label": label, "value": value}])

    def view(self, range_name="1h", device="router"):
        return history.get_device_history_view(self.repo, device, NOW, range_name, THRESHOLDS)

    def test_each_chart_carries_its_series_and_the_threshold_the_alert_uses(self):
        self.add_router()
        self.metrics("router", "cpu_load_pct", "", [10.0, 20.0, 30.0])
        self.metrics("router", "memory_used_pct", "", [40.0, 41.0])
        view = self.view()
        self.assertEqual(view["source_status"], "ok")
        self.assertEqual([p["value"] for p in view["charts"]["cpu"]["series"][0]["points"]], [10.0, 20.0, 30.0])
        self.assertEqual(view["charts"]["cpu"]["threshold"], 85.0)
        self.assertEqual(view["charts"]["memory"]["threshold"], 90.0)
        self.assertEqual(view["charts"]["disk_temp"]["unit"], "°C")
        self.assertEqual(view["charts"]["disk"]["series"], [])

    def test_disks_get_one_series_per_mount_and_pseudo_mounts_are_left_out(self):
        self.add_router()
        self.metrics("router", "disk_used_pct", "/", [50.0, 51.0])
        self.metrics("router", "disk_used_pct", "/data", [70.0, 71.0])
        self.metrics("router", "disk_used_pct", "/run/user/1000", [1.0, 1.0])
        labels = [s["label"] for s in self.view()["charts"]["disk"]["series"]]
        self.assertEqual(labels, ["/", "/data"])

    def test_the_temperature_of_each_disk_is_its_own_series(self):
        self.add_router()
        self.metrics("router", "disk_temp_c", "sda", [40.0, 41.0])
        self.metrics("router", "disk_temp_c", "nvme0", [55.0, 58.0])
        series = self.view()["charts"]["disk_temp"]["series"]
        self.assertEqual(sorted(s["label"] for s in series), ["nvme0", "sda"])

    def test_a_long_range_is_thinned_in_sqlite_to_the_chart_size(self):
        self.add_router()
        self.metrics("router", "cpu_load_pct", "", [float(i % 100) for i in range(1000)], step=30)
        points = self.view("24h")["charts"]["cpu"]["series"][0]["points"]
        self.assertLessEqual(len(points), history.HISTORY_POINTS)
        self.assertGreater(len(points), 20)

    def test_a_machine_with_no_data_says_so_and_a_missing_threshold_draws_no_line(self):
        self.add_router()
        view = history.get_device_history_view(self.repo, "router", NOW, "1h", {})
        self.assertIn(view["source_status"], ("no_data", "not_collected"))
        self.assertIsNone(view["as_of_utc"])
        self.assertIsNone(view["charts"]["cpu"]["threshold"])

    def test_unknown_device_and_bad_range(self):
        self.assertIsNone(history.get_device_history_view(self.repo, "nope", NOW, "1h", THRESHOLDS))
        self.add_router()
        with self.assertRaises(ValueError):
            self.view("30d")


class HistoryEndpointTest(DigestBase):
    def client(self):
        return TestClient(create_app(str(self.repo.db_path), clock=lambda: NOW))

    def test_the_endpoint_returns_series_and_thresholds_from_the_settings(self):
        self.add_router()
        self.repo.record_device_metrics("router", NOW - 120, [{"metric_name": "cpu_load_pct", "label": "", "value": 12.0}])
        response = self.client().get("/api/devices/router/history?range=1h")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["device_id"], "router")
        self.assertEqual(data["charts"]["cpu"]["series"][0]["points"][0]["value"], 12.0)
        self.assertIsNotNone(data["charts"]["cpu"]["threshold"])

    def test_the_memory_line_is_the_devices_own_threshold_when_it_has_one(self):
        self.add_router()
        client = self.client()
        self.assertEqual(client.get("/api/devices/router/history?range=1h").json()["charts"]["memory"]["threshold"], 90.0)
        self.repo.set_device_settings("router", {"memory_threshold_pct": "99"}, NOW)
        data = client.get("/api/devices/router/history?range=1h").json()
        self.assertEqual(data["charts"]["memory"]["threshold"], 99.0)
        self.assertEqual(data["charts"]["cpu"]["threshold"], 90.0)  # only memory is overridden

    def test_404_and_400(self):
        self.add_router()
        client = self.client()
        self.assertEqual(client.get("/api/devices/nope/history").status_code, 404)
        self.assertEqual(client.get("/api/devices/router/history?range=1y").status_code, 400)


if __name__ == "__main__":
    unittest.main()
