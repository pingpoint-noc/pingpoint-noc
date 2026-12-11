"""Browser test: the map is locked until asked (the page scrolls over it), and the phone's detail sheet keeps the scroll."""

from .support import BrowserTestCase


class TopologyLockTest(BrowserTestCase):
    def open_map(self, width=1400, height=900):
        page = self.open_page()
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("switchTab('tab-topology')")
        page.wait_for_selector(".topo-node", state="attached")
        page.evaluate("setTopologyView('map', false)")
        page.wait_for_timeout(400)
        page.evaluate("document.getElementById('topology-viewport').scrollIntoView({block: 'start'})")
        return page

    def wheel_over_the_map(self, page):
        box = page.locator("#topology-viewport").bounding_box()
        page.mouse.move(box["x"] + 30, box["y"] + box["height"] / 2)
        page.mouse.wheel(0, -200)
        page.wait_for_timeout(300)
        return page.evaluate("TOPOLOGY_STATE.scale")

    def test_the_wheel_zooms_only_after_unlocking(self):
        page = self.open_map()
        scale = page.evaluate("TOPOLOGY_STATE.scale")
        before = page.evaluate("window.scrollY")
        self.assertEqual(self.wheel_over_the_map(page), scale)
        self.assertLess(page.evaluate("window.scrollY"), before, "the page did not scroll over the locked map")
        page.evaluate("document.getElementById('topology-viewport').scrollIntoView({block: 'start'})")
        page.click("#topo-lock")
        self.assertNotEqual(self.wheel_over_the_map(page), scale)
        page.keyboard.press("Escape")
        self.assertEqual(page.locator("#topo-lock").get_attribute("aria-pressed"), "false")

    def test_the_page_does_not_scroll_behind_the_sheet_on_a_phone(self):
        page = self.open_map(390, 800)
        overflow = "getComputedStyle(document.documentElement).overflowY"
        page.evaluate("selectTopologyNode(TOPOLOGY_STATE.data.nodes[0].id)")
        self.assertEqual(page.evaluate(overflow), "hidden")
        page.click("#drawer-close-btn")
        self.assertNotEqual(page.evaluate(overflow), "hidden")
