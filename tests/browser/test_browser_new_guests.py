"""Browser test: a machine the hypervisor reports and nothing monitors is drawn in the Topology, can be added from its card and
shows up in the Getting started guide. Needs Playwright."""

import time
import unittest

from .support import BrowserTestCase
from .test_browser_topology import open_topology

NODE = "pvguest:hv-test:100"


class NewGuestsTest(BrowserTestCase):
    SERVER_PER_TEST = True

    def seed_guests(self):
        from storage import create_repository

        repo = create_repository("sqlite", self.server.db_path)
        now = int(time.time())
        repo.ensure_device("hv-test", "Test Hypervisor", "192.0.2.10", device_type="proxmox")
        for vmid, kind, name, ips in ((100, "lxc", "web-new", "192.0.2.50"), (101, "qemu", "vm-new", "")):
            repo.upsert_proxmox_guest(hypervisor_id="hv-test", vmid=vmid, guest_type=kind, name=name, status="running",
                                      ip_addresses=ips, updated_utc=now)

    def select_new_guest(self, page):
        open_topology(page)
        page.locator('.topo-node[data-node-id="%s"]' % NODE).click()
        page.locator("#drawer-new-guest").wait_for(state="visible")

    def test_a_visitor_who_is_not_signed_in_is_told_an_administrator_adds_it(self):
        self.seed_guests()
        page = self.open_page()
        self.select_new_guest(page)
        self.assertIn("An administrator can add it", page.inner_text("#drawer-new-guest"))
        self.assertEqual(page.locator("#drawer-new-guest button").count(), 0)

    def test_the_card_is_dashed_and_the_overview_button_is_replaced_by_the_form(self):
        self.seed_guests()
        page = self.open_page()
        open_topology(page)
        card = page.locator('.topo-node[data-node-id="%s"]' % NODE)
        self.assertIn("topo-node-unmonitored", card.get_attribute("class"))
        self.assertIn("NEW", card.text_content())  # an SVG group has no innerText
        card.click()
        self.assertTrue(page.locator("#drawer-view-overview-btn").evaluate("el => el.classList.contains('hidden')"))

    def test_an_administrator_adds_a_machine_and_gets_the_command(self):
        self.seed_guests()
        page = self.open_page()
        self.sign_in(page)
        self.select_new_guest(page)
        self.assertEqual(page.input_value("#ng-hv-test-100-name"), "web-new")
        self.assertEqual(page.input_value("#ng-hv-test-100-ip"), "192.0.2.50")
        page.click("#drawer-new-guest >> text=Add to monitoring")
        notice = page.locator("#guest-adopted-notice")
        notice.wait_for(state="visible")
        self.assertIn("web-new is now monitored", notice.inner_text())
        self.assertIn("/api/bootstrap.sh", notice.inner_text())
        page.click("#guest-adopted-notice >> text=Done")
        notice.wait_for(state="hidden")
        # the new card is an ordinary monitored one now, and only the other machine is still new
        page.wait_for_function("!document.querySelector('.topo-node[data-node-id=\"%s\"]')" % NODE, timeout=15000)
        remaining = page.evaluate("fetch('/api/guests/new').then(r => r.json()).then(d => d.guests.map(g => g.vmid))")
        self.assertEqual(remaining, [101])

    def test_a_vm_without_an_address_asks_for_one(self):
        self.seed_guests()
        page = self.open_page()
        self.sign_in(page)
        open_topology(page)
        page.locator('.topo-node[data-node-id="pvguest:hv-test:101"]').click()
        page.locator("#drawer-new-guest").wait_for(state="visible")
        page.click("#drawer-new-guest >> text=Add to monitoring")
        message = page.locator("#drawer-new-guest .settings-msg.error")
        message.wait_for(state="visible")
        self.assertIn("IP", message.inner_text())

    def test_the_getting_started_guide_lists_the_new_machines(self):
        self.seed_guests()
        page = self.open_page()
        self.sign_in(page)
        page.locator("button[data-tab='tab-settings']").click()
        page.click("#settings-nav-bar [data-settings-section='inventory']")
        page.wait_for_selector("#setup-guide-steps .setup-guest")
        steps = page.inner_text("#setup-guide-steps")
        self.assertIn("New machines on Proxmox", steps)
        self.assertEqual(page.locator("#setup-guide-steps .setup-guest").count(), 2)

    def test_ignoring_a_machine_removes_it_from_the_map(self):
        self.seed_guests()
        page = self.open_page()
        self.sign_in(page)
        self.select_new_guest(page)
        page.click("#drawer-new-guest >> text=Ignore")
        page.wait_for_function("!document.querySelector('.topo-node[data-node-id=\"%s\"]')" % NODE, timeout=15000)


if __name__ == "__main__":
    unittest.main()
