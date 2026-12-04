"""Links to a machine's own web interface: what is accepted, what is refused, and where they show up."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from api import services
from api.app import create_app
from storage import create_repository

NOW = 1_800_000_000
TOKEN = "tok-web-links"


class NormalizeTest(unittest.TestCase):
    def test_a_bare_address_gets_the_default_label(self):
        self.assertEqual(services.normalize_web_urls("https://192.0.2.10:8006"), "Web UI|https://192.0.2.10:8006")

    def test_label_and_address_are_kept_and_blank_lines_dropped(self):
        text = "Proxmox|https://192.0.2.10:8006\n\n  Router | http://192.0.2.1/admin  \n"
        self.assertEqual(
            services.normalize_web_urls(text), "Proxmox|https://192.0.2.10:8006\nRouter|http://192.0.2.1/admin"
        )

    def test_a_list_of_objects_is_accepted_too(self):
        self.assertEqual(services.normalize_web_urls([{"label": "HA", "url": "http://192.0.2.5:8123"}]), "HA|http://192.0.2.5:8123")

    def test_only_http_and_https_are_accepted(self):
        for bad in ("javascript:alert(1)", "ftp://192.0.2.1", "file:///etc/passwd", "//192.0.2.1", "192.0.2.1:8006", "data:text/html,x"):
            with self.assertRaises(ValueError, msg=bad):
                services.normalize_web_urls(bad)

    def test_an_address_with_credentials_spaces_or_no_host_is_refused(self):
        for bad in ("http://user:pw@192.0.2.1", "http://user@192.0.2.1", "http://", "https://192.0.2.1/a b", "http://192.0.2.1:99999"):
            with self.assertRaises(ValueError, msg=bad):
                services.normalize_web_urls(bad)

    def test_limits_on_count_and_lengths(self):
        five = "\n".join("L%d|http://192.0.2.%d" % (n, n) for n in range(5))
        with self.assertRaises(ValueError):
            services.normalize_web_urls(five)
        with self.assertRaises(ValueError):
            services.normalize_web_urls("x" * 41 + "|http://192.0.2.1")
        with self.assertRaises(ValueError):
            services.normalize_web_urls("http://192.0.2.1/" + "a" * 300)

    def test_parsing_skips_a_damaged_stored_line_instead_of_showing_it(self):
        stored = "Good|http://192.0.2.1\nBad|javascript:alert(1)\nhttps://192.0.2.2"
        self.assertEqual(
            services.parse_web_urls(stored),
            [{"label": "Good", "url": "http://192.0.2.1"}, {"label": "Web UI", "url": "https://192.0.2.2"}],
        )
        self.assertEqual(services.parse_web_urls(""), [])
        self.assertEqual(services.parse_web_urls(None), [])


class WebLinksApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "t.db"
        self.repo = create_repository("sqlite", db_path)
        self.repo.init_storage()
        self.repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox")
        self.repo.ensure_device("box", "Box", "192.0.2.20", device_type="linux")
        patcher = mock.patch.dict(os.environ, {"MININOC_ADMIN_TOKEN": TOKEN}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(db_path, clock=lambda: NOW))
        self.headers = {"X-Admin-Token": TOKEN}

    def put(self, device, value):
        return self.client.put("/api/devices/%s/settings" % device, json={"web_urls": value}, headers=self.headers)

    def test_saved_links_come_back_in_settings_topology_and_the_device_detail(self):
        response = self.put("box", "Panel|http://192.0.2.20:8080")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["overrides"]["web_urls"], "Panel|http://192.0.2.20:8080")
        expected = [{"label": "Panel", "url": "http://192.0.2.20:8080"}]
        nodes = {n["id"]: n for n in self.client.get("/api/topology").json()["nodes"]}
        self.assertEqual(nodes["box"]["web_urls"], expected)
        # nothing saved for the hypervisor: its own console address is offered by default
        self.assertEqual(nodes["hv"]["web_urls"], [{"label": "Proxmox", "url": "https://192.0.2.10:8006", "suggested": True}])
        self.assertNotIn("suggested", nodes["box"]["web_urls"][0])
        self.assertEqual(self.client.get("/api/devices/box").json()["web_urls"], expected)

    def test_a_bad_link_is_refused_with_a_message_and_nothing_is_saved(self):
        response = self.put("box", "javascript:alert(1)")
        self.assertEqual(response.status_code, 400)
        self.assertIn("http", response.text)
        self.assertEqual(self.client.get("/api/devices/box/settings").json()["overrides"], {})

    def test_clearing_removes_the_links(self):
        self.put("box", "http://192.0.2.20")
        self.assertEqual(self.put("box", "").json()["overrides"], {})
        self.assertEqual(self.client.get("/api/devices/box").json()["web_urls"], [])

    def test_changing_links_needs_an_admin(self):
        response = self.client.put("/api/devices/box/settings", json={"web_urls": "http://192.0.2.20"})
        self.assertIn(response.status_code, (401, 403))

    def test_a_hypervisor_is_offered_its_console_address_and_nothing_is_saved_by_itself(self):
        view = self.client.get("/api/devices/hv/settings").json()
        self.assertIn({"label": "Proxmox", "url": "https://192.0.2.10:8006"}, view["web_urls_suggested"])
        self.assertEqual(view["overrides"], {})
        self.assertEqual(self.client.get("/api/devices/box/settings").json()["web_urls_suggested"], [])

    def test_the_suggestions_never_expose_the_stored_token(self):
        conn = self.repo.open_write()
        conn.execute(
            "UPDATE devices SET poll_config_json = ? WHERE id = 'hv';",
            ('{"node_name": "pve", "token_id": "u@pve!t", "token_secret": "s3cr3t-value", "port": 8006}',),
        )
        conn.close()
        self.assertNotIn("s3cr3t-value", self.client.get("/api/devices/hv/settings").text)


class DefaultLinksTest(unittest.TestCase):
    """A machine whose address can be worked out gets its link without anybody typing it."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "t.db"
        self.repo = create_repository("sqlite", db_path)
        self.repo.init_storage()
        self.repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox",
                                poll_config_json='{"node_name": "pve", "port": 8006}')
        self.repo.ensure_device("gw", "Router", "192.0.2.1", device_type="router", has_snmp=0)
        self.repo.ensure_device("dns", "AdGuard", "192.0.2.70", device_type="dns", has_snmp=0,
                                poll_config_json='{"dns_type": "adguard", "api_url": "http://192.0.2.70:3000"}')
        self.repo.ensure_device("nas", "NAS", "192.0.2.71", device_type="server", has_snmp=0)
        self.repo.ensure_device("ha", "Home Assistant", "192.0.2.81", device_type="server", has_snmp=0)
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=109, guest_type="qemu", name="haos", status="running",
                                       ip_addresses="", matched_device_id="ha", updated_utc=NOW)
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=108, guest_type="qemu", name="sensor", status="stopped",
                                       ip_addresses="", updated_utc=NOW)
        self.nodes = {n["id"]: n for n in services.get_network_topology(self.repo, NOW)["nodes"]}

    def urls(self, node_id):
        return {link["label"]: link["url"] for link in self.nodes[node_id]["web_urls"]}

    def test_the_hypervisor_the_router_and_a_dns_service_have_a_link_by_default(self):
        self.assertEqual(self.urls("hv"), {"Proxmox": "https://192.0.2.10:8006"})
        self.assertEqual(self.urls("gw"), {"Router": "http://192.0.2.1"})
        self.assertEqual(self.urls("dns"), {"AdGuard": "http://192.0.2.70:3000"})
        self.assertEqual(self.nodes["nas"]["web_urls"], [])  # nothing to go on: it needs to be saved by hand

    def test_a_vm_links_to_its_page_in_proxmox_not_to_the_bare_console(self):
        # the bare console address answers "Error 401" to a browser with no Proxmox session; the VM's page asks for the login
        link = self.urls("ha")["VM in Proxmox"]
        self.assertEqual(link, "https://192.0.2.10:8006/#v1:0:=qemu%2F109")
        self.assertNotIn("console=kvm", link)

    def test_a_machine_nothing_monitors_yet_has_the_console_link_too(self):
        link = self.urls("pvguest:hv:108")["VM in Proxmox"]
        self.assertTrue(link.endswith("qemu%2F108"))

    def test_saved_links_replace_the_suggestions_but_the_vm_console_stays(self):
        self.repo.set_device_settings("ha", {"web_urls": "HA|http://192.0.2.81:8123"}, NOW)
        nodes = {n["id"]: n for n in services.get_network_topology(self.repo, NOW)["nodes"]}
        links = nodes["ha"]["web_urls"]
        self.assertEqual([l["label"] for l in links], ["HA", "VM in Proxmox"])
        self.assertNotIn("suggested", links[0])
        self.repo.set_device_settings("hv", {"web_urls": "PVE|https://pve.example:8006"}, NOW)
        nodes = {n["id"]: n for n in services.get_network_topology(self.repo, NOW)["nodes"]}
        self.assertEqual([l["url"] for l in nodes["hv"]["web_urls"]], ["https://pve.example:8006"])

    def test_the_device_detail_has_the_same_links(self):
        detail = services.get_device_detail(self.repo, "ha", NOW)
        self.assertEqual([l["label"] for l in detail["web_urls"]], ["VM in Proxmox"])
        self.assertEqual([l["label"] for l in services.get_device_detail(self.repo, "gw", NOW)["web_urls"]], ["Router"])


if __name__ == "__main__":
    unittest.main()
