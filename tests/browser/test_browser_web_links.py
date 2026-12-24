"""Browser test: the links to a machine's own web interface on the Overview and in the Topology card. Needs Playwright."""

import unittest

from .support import BrowserTestCase, open_tab
from .test_browser_topology import open_topology

LINKS = "Panel|http://192.0.2.20:8080\nhttps://192.0.2.21/admin"


class WebLinksTest(BrowserTestCase):
    SERVER_PER_TEST = True

    def give_links(self):
        from storage import create_repository

        machine = self.server.default_machine()
        create_repository("sqlite", self.server.db_path).set_device_settings(machine, {"web_urls": LINKS}, 1_800_000_000)
        return machine

    def check_buttons(self, page, selector):
        anchors = page.locator(selector + " a")
        anchors.first.wait_for(state="visible")
        self.assertEqual(anchors.count(), 4)  # two links, each with its label button and its new-tab arrow
        same_tab, new_tab = anchors.nth(0), anchors.nth(1)
        self.assertEqual(same_tab.inner_text(), "Panel")
        self.assertEqual(same_tab.get_attribute("href"), "http://192.0.2.20:8080")
        self.assertIsNone(same_tab.get_attribute("target"))
        self.assertEqual(new_tab.get_attribute("href"), "http://192.0.2.20:8080")
        self.assertEqual(new_tab.get_attribute("target"), "_blank")
        self.assertIn("noopener", new_tab.get_attribute("rel"))
        self.assertEqual(anchors.nth(2).inner_text(), "Web UI")  # an address alone gets the default label

    def test_the_overview_shows_the_links_of_the_selected_machine(self):
        self.give_links()
        page = self.open_page()
        open_tab(page, "tab-machine")
        self.check_buttons(page, "#target-web-links")

    def test_a_machine_with_no_saved_links_shows_the_one_that_can_be_worked_out(self):
        # the demo's first machine is a router: its own web page is offered without anybody typing it
        page = self.open_page()
        open_tab(page, "tab-machine")
        link = page.locator("#target-web-links a").first
        link.wait_for(state="visible")
        self.assertTrue(link.get_attribute("href").startswith("http://"))

    def test_the_topology_card_drawer_shows_the_links(self):
        machine = self.give_links()
        page = self.open_page()
        open_topology(page)
        page.locator('.topo-node[data-node-id="%s"]' % machine).click()
        self.check_buttons(page, "#drawer-web-links")

    def test_a_link_with_a_script_address_is_never_written_into_the_page(self):
        page = self.open_page()
        page.wait_for_selector("#target-web-links", state="attached")
        html = page.evaluate(
            "webLinksHtml([{label: 'x', url: 'javascript:alert(1)'}, {label: '<b>y</b>', url: 'http://192.0.2.1/?a=1&b=\"2'}])"
        )
        self.assertNotIn("javascript:", html)
        self.assertNotIn("<b>y</b>", html)
        self.assertIn("&lt;b&gt;y&lt;/b&gt;", html)


if __name__ == "__main__":
    unittest.main()
