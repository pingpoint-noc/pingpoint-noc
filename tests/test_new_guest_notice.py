"""The notice about machines Proxmox shows that nothing monitors yet: learned silently once, then each new one announced once."""

import tempfile
import unittest
from pathlib import Path

from alerts import new_guests
from storage import create_repository

NOW = 1_800_000_000


class FakeGroup:
    def __init__(self, names=("ntfy",)):
        self._names = list(names)
        self.sent = []

    def names(self):
        return list(self._names)

    def send_digest(self, title, body, names=None, wait=False, url=""):
        self.sent.append((title, body, names))
        return {}


class NewGuestNoticeTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.repo = create_repository("sqlite", Path(self.temp_dir.name) / "t.db")
        self.repo.init_storage()
        self.repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox")
        self.group = FakeGroup()
        self.add(100, "Web Server")

    def add(self, vmid, name, ips=""):
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=vmid, guest_type="qemu", name=name, status="running", cpus=1,
                                       maxmem_bytes=1 << 30, updated_utc=NOW, ip_addresses=ips)

    def run_once(self):
        return new_guests.maybe_notify(self.repo, self.group, NOW)

    def test_the_first_run_only_learns_what_is_waiting(self):
        self.assertEqual(self.run_once(), "learned")
        self.assertEqual(self.group.sent, [])
        self.assertEqual(self.run_once(), "nothing_new")

    def test_a_new_machine_is_announced_once(self):
        self.run_once()
        self.add(101, "Sensor", "192.0.2.77")
        self.assertEqual(self.run_once(), "sent")
        title, body, names = self.group.sent[0]
        self.assertEqual((title, names), ("New machine in Proxmox", ["ntfy"]))
        self.assertIn("Sensor", body)
        self.assertIn("192.0.2.77", body)
        self.assertEqual(self.run_once(), "nothing_new")
        self.assertEqual(len(self.group.sent), 1)

    def test_no_destination_still_remembers_it_so_it_is_not_sent_later_in_a_burst(self):
        self.run_once()
        self.group = FakeGroup(names=())
        self.add(101, "Sensor")
        self.assertEqual(self.run_once(), "no_destination")
        self.group = FakeGroup()
        self.assertEqual(self.run_once(), "nothing_new")

    def test_it_can_be_turned_off(self):
        self.repo.set_settings({"notify_new_guests": "false"}, NOW)
        self.assertEqual(self.run_once(), "disabled")

    def test_a_machine_that_is_adopted_and_comes_back_is_announced_again(self):
        self.run_once()
        self.add(101, "Sensor")
        self.run_once()
        from api import services
        services.dismiss_guest(self.repo, "hv", 101, NOW)
        self.assertEqual(self.run_once(), "nothing_new")  # forgets it
        services.dismiss_guest(self.repo, "hv", 101, NOW, restore=True)
        self.assertEqual(self.run_once(), "sent")


if __name__ == "__main__":
    unittest.main()
