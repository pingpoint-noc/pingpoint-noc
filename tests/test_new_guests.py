"""New machines on a hypervisor: listed when the poller sees them, added to monitoring or ignored by an administrator."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from api import services, setup
from api.app import create_app
from collectors.proxmox.poller import correlate_guest_device
from storage import create_repository

NOW = 1_800_000_000
TOKEN = "tok-new-guests"


def seed(repo):
    repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox")
    guest = dict(hypervisor_id="hv", status="running", cpus=2, maxmem_bytes=2 << 30, updated_utc=NOW)
    repo.upsert_proxmox_guest(vmid=100, guest_type="lxc", name="Web Server", ip_addresses="192.0.2.50", **guest)
    repo.upsert_proxmox_guest(vmid=101, guest_type="qemu", name="Home Assistant", ip_addresses="", **guest)
    # one that is gone from the hypervisor (the poller stopped refreshing it) and one that is already monitored
    repo.upsert_proxmox_guest(vmid=102, guest_type="lxc", name="Deleted", ip_addresses="192.0.2.52",
                              **dict(guest, updated_utc=NOW - 3600))
    repo.ensure_device("known", "Known", "192.0.2.60", device_type="linux")
    repo.upsert_proxmox_guest(vmid=103, guest_type="lxc", name="Known", ip_addresses="192.0.2.60",
                              matched_device_id="known", **guest)


class NewGuestsServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.repo = create_repository("sqlite", Path(self.temp_dir.name) / "t.db")
        self.repo.init_storage()
        seed(self.repo)

    def names(self):
        return sorted(g["name"] for g in services.list_new_guests(self.repo, NOW))

    def test_only_fresh_unmatched_guests_are_listed(self):
        self.assertEqual(self.names(), ["Home Assistant", "Web Server"])

    def test_the_listing_carries_what_the_form_needs(self):
        web = next(g for g in services.list_new_guests(self.repo, NOW) if g["vmid"] == 100)
        self.assertEqual((web["hypervisor_id"], web["guest_type"], web["ips"]), ("hv", "lxc", ["192.0.2.50"]))
        self.assertEqual(web["node_id"], "pvguest:hv:100")

    def test_dismissing_hides_a_guest_and_restoring_brings_it_back(self):
        self.assertTrue(services.dismiss_guest(self.repo, "hv", 100, NOW))
        self.assertEqual(self.names(), ["Home Assistant"])
        self.assertTrue(services.dismiss_guest(self.repo, "hv", 100, NOW, restore=True))
        self.assertEqual(self.names(), ["Home Assistant", "Web Server"])
        self.assertFalse(services.dismiss_guest(self.repo, "known", 100, NOW))  # not a hypervisor

    def test_the_ignored_ones_are_listed_to_be_brought_back(self):
        self.assertEqual(services.list_new_guests(self.repo, NOW, ignored=True), [])
        services.dismiss_guest(self.repo, "hv", 100, NOW)
        ignored = services.list_new_guests(self.repo, NOW, ignored=True)
        self.assertEqual([g["name"] for g in ignored], ["Web Server"])
        self.assertEqual(self.names(), ["Home Assistant"])  # and it is not in the new list at the same time

    def test_adding_an_lxc_uses_the_ip_the_hypervisor_reported(self):
        result = services.adopt_guest(self.repo, "hv", 100, NOW)
        self.assertEqual(result, {"device_id": "web-server", "created": True, "name": "Web Server", "ip": "192.0.2.50"})
        device = self.repo.get_device_status("web-server")
        self.assertEqual((device["ip"], device["parent_device_id"], device["has_snmp"], device["device_type"]), ("192.0.2.50", "hv", 0, "linux"))
        self.assertEqual(self.repo.find_proxmox_guest_by_matched_device("web-server")["vmid"], 100)
        self.assertEqual(self.names(), ["Home Assistant"])

    def test_a_vm_without_an_address_needs_one_typed(self):
        with self.assertRaises(ValueError) as caught:
            services.adopt_guest(self.repo, "hv", 101, NOW)
        self.assertIn("IP", str(caught.exception))
        result = services.adopt_guest(self.repo, "hv", 101, NOW, name="haos", ip="192.0.2.81", device_type="server")
        self.assertEqual(result["device_id"], "haos")
        self.assertEqual(self.repo.get_device_status("haos")["device_type"], "server")

    def test_bad_requests_are_refused(self):
        for kwargs in ({"ip": "not-an-ip"}, {"ip": "192.0.2.50", "device_type": "router"}, {"ip": "192.0.2.50", "name": "x" * 65},
                       {"ip": "192.0.2.50", "device_type": "proxmox"}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                services.adopt_guest(self.repo, "hv", 100, NOW, **kwargs)
        self.assertIsNone(services.adopt_guest(self.repo, "hv", 999, NOW))
        with self.assertRaises(ValueError):
            services.adopt_guest(self.repo, "hv", 103, NOW)  # already monitored

    def test_a_device_that_already_has_that_address_is_linked_not_duplicated(self):
        self.repo.ensure_device("node-192-0-2-50", "found by syslog", "192.0.2.50", device_type="unknown", has_snmp=0)
        result = services.adopt_guest(self.repo, "hv", 100, NOW)
        self.assertEqual((result["device_id"], result["created"]), ("node-192-0-2-50", False))
        self.assertEqual(self.repo.find_proxmox_guest_by_matched_device("node-192-0-2-50")["vmid"], 100)

    def test_two_machines_with_the_same_name_get_different_ids(self):
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=110, guest_type="lxc", name="Web Server", status="running",
                                       ip_addresses="192.0.2.70", updated_utc=NOW)
        first = services.adopt_guest(self.repo, "hv", 100, NOW)
        second = services.adopt_guest(self.repo, "hv", 110, NOW)
        self.assertEqual((first["device_id"], second["device_id"]), ("web-server", "web-server-2"))

    def test_the_link_survives_a_rename_when_the_poller_correlates_again(self):
        services.adopt_guest(self.repo, "hv", 101, NOW, ip="192.0.2.81")
        conn = self.repo.open_write()
        conn.execute("UPDATE devices SET name = 'Casa', hostname = 'Casa' WHERE id = 'home-assistant';")
        conn.close()
        # the name no longer matches the guest's ("Home Assistant"), and a VM carries no address: only the link is left
        self.assertEqual(correlate_guest_device(self.repo, "hv", [], [], "Home Assistant", vmid=101), "home-assistant")
        self.assertIsNone(correlate_guest_device(self.repo, "hv", [], [], "Home Assistant", vmid=555))

    def test_the_getting_started_guide_gains_a_step_only_where_there_is_a_hypervisor(self):
        suggestions = {"configured": {}, "suggestions": {}, "effective": {}}
        steps = {s["id"]: s for s in setup.status(self.repo, NOW, suggestions=suggestions)["steps"]}
        self.assertEqual(steps["guests"]["state"], "attention")
        self.assertEqual(steps["guests"]["total"], 2)
        services.dismiss_guest(self.repo, "hv", 100, NOW)
        services.dismiss_guest(self.repo, "hv", 101, NOW)
        steps = {s["id"]: s for s in setup.status(self.repo, NOW, suggestions=suggestions)["steps"]}
        self.assertEqual(steps["guests"]["state"], "done")

    def test_no_hypervisor_no_step(self):
        other = create_repository("sqlite", Path(self.temp_dir.name) / "o.db")
        other.init_storage()
        other.ensure_device("a", "A", "192.0.2.1", device_type="linux")
        steps = setup.status(other, NOW, suggestions={"configured": {}, "suggestions": {}, "effective": {}})["steps"]
        self.assertNotIn("guests", [s["id"] for s in steps])


class NewGuestsApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "t.db"
        self.repo = create_repository("sqlite", db_path)
        self.repo.init_storage()
        seed(self.repo)
        patcher = mock.patch.dict(os.environ, {"MININOC_ADMIN_TOKEN": TOKEN}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(db_path, clock=lambda: NOW))
        self.admin = {"X-Admin-Token": TOKEN}

    def test_an_ignored_machine_can_be_listed_and_brought_back_through_the_api(self):
        self.assertEqual(self.client.get("/api/guests/ignored").json(), {"guests": []})
        self.assertEqual(self.client.post("/api/guests/hv/100/dismiss", json={}, headers=self.admin).status_code, 200)
        self.assertEqual([g["vmid"] for g in self.client.get("/api/guests/ignored").json()["guests"]], [100])
        self.assertEqual(self.client.post("/api/guests/hv/100/dismiss", json={"restore": True}, headers=self.admin).status_code, 200)
        self.assertEqual(self.client.get("/api/guests/ignored").json(), {"guests": []})

    def test_the_new_machine_notice_switch_is_saved_and_defaults_to_on(self):
        self.assertTrue(self.client.get("/api/settings").json()["digest"]["new_guests"])
        saved = self.client.put("/api/settings", json={"notify_new_guests": False}, headers=self.admin)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertFalse(self.client.get("/api/settings").json()["digest"]["new_guests"])
        self.assertEqual(self.repo.get_settings()["notify_new_guests"], "false")

    def test_anyone_can_read_the_list(self):
        names = sorted(g["name"] for g in self.client.get("/api/guests/new").json()["guests"])
        self.assertEqual(names, ["Home Assistant", "Web Server"])

    def test_adding_and_ignoring_need_an_administrator(self):
        self.assertIn(self.client.post("/api/guests/hv/100/adopt", json={}).status_code, (401, 403))
        self.assertIn(self.client.post("/api/guests/hv/100/dismiss", json={}).status_code, (401, 403))
        self.assertEqual(len(self.client.get("/api/guests/new").json()["guests"]), 2)

    def test_adding_a_machine_creates_the_device_and_audits_it(self):
        response = self.client.post("/api/guests/hv/100/adopt", json={"name": "Web"}, headers=self.admin)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["device_id"], "web")
        self.assertEqual([g["vmid"] for g in self.client.get("/api/guests/new").json()["guests"]], [101])
        actions = [e["action"] for e in self.repo.list_settings_audit(10)]
        self.assertIn("guest.adopt", actions)

    def test_errors_come_back_as_messages(self):
        self.assertEqual(self.client.post("/api/guests/hv/101/adopt", json={}, headers=self.admin).status_code, 400)
        self.assertEqual(self.client.post("/api/guests/hv/999/adopt", json={}, headers=self.admin).status_code, 404)
        self.assertEqual(self.client.post("/api/guests/nope/1/dismiss", json={}, headers=self.admin).status_code, 404)

    def test_ignore_and_restore(self):
        self.assertEqual(self.client.post("/api/guests/hv/101/dismiss", json={}, headers=self.admin).status_code, 200)
        self.assertEqual([g["vmid"] for g in self.client.get("/api/guests/new").json()["guests"]], [100])
        self.client.post("/api/guests/hv/101/dismiss", json={"restore": True}, headers=self.admin)
        self.assertEqual(len(self.client.get("/api/guests/new").json()["guests"]), 2)

    def test_topology_draws_new_machines_under_their_hypervisor_until_they_are_added(self):
        topology = self.client.get("/api/topology").json()
        nodes = {n["id"]: n for n in topology["nodes"]}
        new = nodes["pvguest:hv:100"]
        self.assertTrue(new["unmonitored"])
        self.assertEqual((new["type"], new["status"], new["parent_id"]), ("guest", "unmonitored", "hv"))
        self.assertTrue(any(l["source"] == "hv" and l["target"] == "pvguest:hv:100" for l in topology["links"]))
        self.assertNotIn("pvguest:hv:103", nodes)  # the monitored one is its own card
        self.client.post("/api/guests/hv/100/adopt", json={}, headers=self.admin)
        after = {n["id"]: n for n in self.client.get("/api/topology").json()["nodes"]}
        self.assertNotIn("pvguest:hv:100", after)
        self.assertEqual(after["web-server"]["parent_id"], "hv")
        self.assertNotIn("unmonitored", after["web-server"])


if __name__ == "__main__":
    unittest.main()
