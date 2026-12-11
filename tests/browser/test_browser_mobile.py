"""Browser test: the dashboard on a phone (touch screen, 390 px wide): Topology starts as a list with the detail as a sheet at the
bottom, and no box inside the page keeps a swipe that should scroll the page. Needs Playwright."""

import re
import unittest

from .support import BrowserTestCase

# Boxes that scrolled on their own (and, on a phone, held on to the swipe)
SCROLL_BOXES = (".active-alerts-list", ".alert-history-body", ".table-container.compact", ".log-console-container",
                ".timeline-event-list", ".timeline-hosts-list")


class PhoneTest(BrowserTestCase):
    def phone_page(self):
        context = self.browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                           device_scale_factor=2)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(self.server.base_url + "/")
        page.wait_for_selector("#device-select option", state="attached")
        return page

    def open_topology(self, page):
        page.evaluate("switchTab('tab-topology')")
        page.wait_for_selector("#topology-list .topo-row")

    def test_all_views_are_reachable_in_portrait_and_landscape(self):
        page = self.phone_page()
        menu = page.locator("#nav-menu-btn")
        for width, height in ((320, 640), (844, 390)):
            page.set_viewport_size({"width": width, "height": height})
            for button in page.locator(".nav-tab-btn[data-tab]").all():
                menu.click()
                button.click()
                self.assertEqual(menu.get_attribute("aria-expanded"), "false")
                self.assertTrue(page.locator("#" + button.get_attribute("data-tab")).is_visible())
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)

    def test_device_picker_is_aligned_and_list_options_are_tappable(self):
        page = self.phone_page()
        target = page.locator("#device-select")
        for width, label, value in ((320, "Demo switch", "demo-switch"), (390, "All machines", "*")):
            page.set_viewport_size({"width": width, "height": 640})
            device_box = target.bounding_box()
            nav_box = page.locator("#nav-menu-btn").bounding_box()
            self.assertAlmostEqual(device_box["y"], nav_box["y"], delta=1)
            self.assertGreaterEqual(device_box["height"], 44)
            target.tap()
            option = page.get_by_role("option", name=re.compile("^" + label))
            box = option.bounding_box()
            self.assertGreater(box["width"], device_box["width"])
            self.assertGreaterEqual(box["height"], 44)
            self.assertLessEqual(box["x"] + box["width"], width)
            option.tap()
            self.assertEqual(target.input_value(), value)
            self.assertEqual(page.evaluate("localStorage.getItem('mini-noc-device')"), value)

    def test_keyboard_controls_leave_room_for_the_session(self):
        page = self.phone_page()
        for kind, surface in (("vm", ".pp-console-screen"), ("node", ".pp-console-term")):
            page.goto(self.server.base_url + "/static/console.html?hv=demo&vmid=100&kind=" + kind)
            for width, height in ((320, 560), (740, 330)):
                page.set_viewport_size({"width": width, "height": height})
                self.assertGreater(page.locator(surface).bounding_box()["height"], height * 0.4)
                self.assertFalse(page.locator(".pp-console-hint").evaluate("el => el.open"))
                keys = page.locator(".pp-console-keys button")
                keys.last.scroll_into_view_if_needed()
                self.assertEqual(keys.first.bounding_box()["y"], keys.last.bounding_box()["y"])
                self.assertGreaterEqual(keys.last.bounding_box()["height"], 44)
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)

    def test_topology_starts_as_a_list_grouped_by_hypervisor_not_a_map(self):
        page = self.phone_page()
        self.open_topology(page)
        self.assertTrue(page.locator("#topology-list").is_visible())
        self.assertFalse(page.locator("#topology-viewport").is_visible())
        self.assertGreaterEqual(page.locator("#topology-list .topo-section").count(), 1)
        self.assertGreaterEqual(page.locator("#topology-list .topo-row").count(), 3)
        names = page.locator("#topology-list .topo-row-main strong").all_inner_texts()
        self.assertTrue(all(name.strip() for name in names))

    def test_a_tap_opens_the_detail_as_a_sheet_at_the_bottom_of_the_screen(self):
        page = self.phone_page()
        self.open_topology(page)
        page.locator("#topology-list .topo-row-main").first.click()
        drawer = page.locator("#topology-drawer")
        drawer.wait_for(state="visible")
        box = drawer.bounding_box()
        viewport = page.viewport_size
        self.assertEqual(round(box["x"]), 0)
        self.assertEqual(round(box["width"]), viewport["width"])
        self.assertAlmostEqual(box["y"] + box["height"], viewport["height"], delta=2)  # sits on the bottom edge
        self.assertLessEqual(box["height"], viewport["height"] * 0.83)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))  # no sideways scroll
        page.locator("#drawer-close-btn").click()
        drawer.wait_for(state="hidden")

    def test_the_list_follows_the_search_and_the_filters(self):
        page = self.phone_page()
        self.open_topology(page)
        before = page.locator("#topology-list .topo-row:not(.hidden)").count()
        page.fill("#topo-search-input", "zzz-nothing-matches")
        page.wait_for_selector("#topology-list .topo-list-empty:not(.hidden)")
        self.assertEqual(page.locator("#topology-list .topo-row:not(.hidden)").count(), 0)
        page.fill("#topo-search-input", "")
        page.wait_for_function("document.querySelectorAll('#topology-list .topo-row:not(.hidden)').length > 0")
        self.assertEqual(page.locator("#topology-list .topo-row:not(.hidden)").count(), before)

    def test_the_map_is_one_tap_away_and_the_choice_is_remembered(self):
        page = self.phone_page()
        self.open_topology(page)
        page.locator('[data-topo-view="map"]').click()
        page.locator("#topology-viewport").wait_for(state="visible")
        self.assertFalse(page.locator("#topology-list").is_visible())
        self.assertEqual(page.evaluate("localStorage.getItem('mininoc.topology.view')"), "map")
        page.reload()
        page.evaluate("switchTab('tab-topology')")
        page.locator("#topology-viewport").wait_for(state="visible")

    def test_the_map_leaves_the_vertical_swipe_to_the_page(self):
        page = self.phone_page()
        self.open_topology(page)
        page.locator('[data-topo-view="map"]').click()
        self.assertEqual(page.evaluate("getComputedStyle(document.getElementById('topology-viewport')).touchAction"), "pan-y")

    def test_no_box_inside_the_page_holds_on_to_the_swipe(self):
        page = self.phone_page()
        found = page.evaluate(
            """(selectors) => selectors.map(s => { const el = document.querySelector(s); if (!el) return [s, 'absent'];
                const cs = getComputedStyle(el); return [s, cs.maxHeight, cs.overscrollBehaviorY]; })""",
            list(SCROLL_BOXES),
        )
        present = [row for row in found if row[1] != "absent"]
        self.assertGreaterEqual(len(present), 3)  # the boxes exist in the page, so the check means something
        for selector, max_height, overscroll in present:
            self.assertEqual(max_height, "none", selector)  # it grows with its content: the page scrolls, not the box
            self.assertNotEqual(overscroll, "contain", selector)


class PhoneWithAHypervisorTest(BrowserTestCase):
    SERVER_PER_TEST = True

    def test_the_machines_of_a_hypervisor_are_grouped_and_the_new_ones_are_apart(self):
        import time

        from storage import create_repository

        repo = create_repository("sqlite", self.server.db_path)
        repo.ensure_device("hv-m", "Hyper", "192.0.2.10", device_type="proxmox")
        repo.ensure_device("web-m", "Web", "192.0.2.50", device_type="linux", has_snmp=0)
        now = int(time.time())
        repo.upsert_proxmox_guest(hypervisor_id="hv-m", vmid=100, guest_type="lxc", name="web", status="running",
                                  ip_addresses="192.0.2.50", matched_device_id="web-m", updated_utc=now)
        repo.upsert_proxmox_guest(hypervisor_id="hv-m", vmid=101, guest_type="qemu", name="fresh-vm", status="running",
                                  ip_addresses="", updated_utc=now)
        context = self.browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(self.server.base_url + "/")
        page.wait_for_selector("#device-select option", state="attached")
        page.evaluate("switchTab('tab-topology')")
        page.wait_for_selector("#topology-list .topo-row")
        titles = [t.lower() for t in page.locator("#topology-list .topo-section-title").all_inner_texts()]  # shown in capitals
        self.assertIn("proxmox hyper", titles)
        self.assertIn("not monitored yet on hyper", titles)
        fresh = page.locator("#topology-list .topo-row-new")
        self.assertEqual(fresh.count(), 1)
        self.assertIn("fresh-vm", fresh.inner_text())


class DesktopKeepsItsMapTest(BrowserTestCase):
    def test_a_desktop_browser_still_starts_on_the_map_and_its_boxes_scroll(self):
        context = self.browser.new_context(viewport={"width": 1400, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(self.server.base_url + "/")
        page.wait_for_selector("#device-select option", state="attached")
        page.click("#nav-tab-topology")
        page.wait_for_selector(".topo-node")
        self.assertTrue(page.locator("#topology-viewport").is_visible())
        self.assertFalse(page.locator("#topology-list").is_visible())
        touch = "getComputedStyle(document.getElementById('topology-viewport')).touchAction"
        self.assertEqual(page.evaluate(touch), "auto")  # locked: a finger scrolls the page
        page.click("#topo-lock")
        self.assertEqual(page.evaluate(touch), "none")


if __name__ == "__main__":
    unittest.main()
