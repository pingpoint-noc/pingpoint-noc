"""A guest switched off on purpose raises no "cannot reach it" alert; one that should be running still does."""

import tempfile
import unittest
from pathlib import Path

from alerts import guest_power
from api.pulse import get_fleet_pulse
from api.services import get_health, get_network_topology, get_overview
from storage import create_repository

NOW = 1_800_000_000


class GuestPowerTest(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.repo = create_repository("sqlite", Path(temp_dir.name) / "t.db")
        self.repo.init_storage()
        self.repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox")
        self.repo.ensure_device("vm", "Test VM", "192.0.2.11", device_type="linux")

    def report(self, status="stopped", onboot=0, updated=NOW):
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=100, guest_type="qemu", name="vm", status=status,
                                       matched_device_id="vm", onboot=onboot, updated_utc=updated)

    def test_only_a_recent_report_of_a_stopped_machine_without_autostart_counts(self):
        self.assertFalse(guest_power.powered_off(self.repo, "vm", NOW))
        for case, expected in (({}, True), ({"status": "running"}, False), ({"onboot": 1}, False),
                               ({"updated": NOW - 3600}, False)):
            self.report(**case)
            self.assertEqual(guest_power.powered_off(self.repo, "vm", NOW), expected, case)

    def test_the_overview_says_it_is_off_so_it_is_not_counted_as_needing_attention(self):
        self.report()
        flags = {d["id"]: d["powered_off"] for d in get_overview(self.repo, NOW)["devices"]}
        self.assertEqual((flags["vm"], flags["hv"]), (True, False))

    def test_the_topology_shows_it_as_stopped(self):
        self.report()
        node = next(n for n in get_network_topology(self.repo, NOW)["nodes"] if n["id"] == "vm")
        self.assertEqual(node["status"], "stopped")

    def test_the_platform_is_not_down_because_a_switched_off_machine_stopped_answering(self):
        self.repo.record_collector_success("icmp", "hv", NOW)
        self.repo.record_collector_success("icmp", "vm", NOW - 3600)
        self.assertEqual(get_health(self.repo, NOW)["status"], "down")
        self.report()
        health = get_health(self.repo, NOW)
        self.assertEqual(health["status"], "ok")
        self.assertEqual({c["device_id"]: c["status"] for c in health["collectors"]}, {"hv": "ok", "vm": "off"})

    def test_the_pulse_board_says_off_instead_of_down(self):
        self.repo.record_device_metrics("vm", NOW - 3000, [{"metric_name": "icmp_rtt_avg_ms", "label": "", "value": 1.0}])
        self.report()
        row = next(r for r in get_fleet_pulse(self.repo, NOW)["rows"] if r["id"] == "vm")
        self.assertEqual(row["now"], "off")
        self.assertEqual(row["cells"][-1], "f")
        self.assertNotIn("d", row["cells"])


if __name__ == "__main__":
    unittest.main()
