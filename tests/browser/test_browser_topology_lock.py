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

    def open_sheet(self, page):
        page.evaluate("selectTopologyNode(TOPOLOGY_STATE.data.nodes.find(n => n.type !== 'subnet').id)")
        page.wait_for_timeout(250)
        return page.locator("#topology-drawer")

    def test_a_click_outside_closes_the_panel(self):
        for width in (1400, 390):
            page = self.open_map(width, 800)
            page.evaluate("setTopologyView('list', false)")
            drawer = self.open_sheet(page)
            page.mouse.click(5, 40)
            page.wait_for_timeout(100)
            self.assertFalse(drawer.is_visible(), "still open at %d px" % width)

    def test_the_title_stays_while_the_rest_scrolls_and_pulling_down_closes(self):
        context = self.browser.new_context(viewport={"width": 390, "height": 480}, has_touch=True, is_mobile=True)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.base_url + "/")
        page.wait_for_selector("#device-select option", state="attached")
        page.evaluate("switchTab('tab-topology')")
        page.wait_for_selector(".topo-node", state="attached")
        drawer = self.open_sheet(page)
        title = page.locator("#drawer-node-name").bounding_box()["y"]
        scrolled = page.evaluate("""() => { const s = document.querySelector('.drawer-scroll');
            s.scrollTop = 120; return s.scrollTop; }""")
        self.assertGreater(scrolled, 0, "the sheet has nothing to scroll")
        self.assertEqual(page.locator("#drawer-node-name").bounding_box()["y"], title)
        header = page.locator(".drawer-header").bounding_box()
        x, y = header["x"] + header["width"] / 2, header["y"] + 8
        cdp = context.new_cdp_session(page)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        for step in (40, 90, 150):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y + step}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_timeout(200)
        self.assertFalse(drawer.is_visible())
