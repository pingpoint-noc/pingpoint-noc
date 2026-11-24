"""Browser test: where the alerts live (rail on wide screens, folded strip below), groups by machine, theme swap without a fade,
and the tab groups. Optional (Playwright)."""

import json
import unittest

from .support import BrowserTestCase


class AlertRailTest(BrowserTestCase):
    WITH_USER = False

    def page_at(self, width, path="/"):
        context = self.browser.new_context(color_scheme="dark", viewport={"width": width, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url + path)
        return page

    def boxes(self, page):
        return page.evaluate(
            """() => {
                const r = id => document.getElementById(id).getBoundingClientRect();
                const a = r('alerts-section'), m = r('main-content');
                return { aLeft: a.left, aTop: a.top, aRight: a.right, mLeft: m.left, mRight: m.right, mWidth: m.width,
                         scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth };
            }"""
        )

    def test_a_wide_screen_puts_the_alerts_in_a_rail_beside_the_view(self):
        page = self.page_at(1680)
        page.wait_for_selector("#active-alerts-list .alert-item-card")
        b = self.boxes(page)
        self.assertGreaterEqual(b["aLeft"], b["mRight"] - 1, "the rail sits at the right of the view")
        self.assertLess(b["aTop"], 200, "and starts under the header, not below the view")
        self.assertGreaterEqual(b["mWidth"], 1100, "the view keeps the width the desktop layout was designed for")
        self.assertLessEqual(b["scrollWidth"], b["clientWidth"])
        # The rail follows the person to every view, open, with no fold button
        page.keyboard.press("5")
        page.wait_for_function("document.getElementById('tab-syslog').classList.contains('active')")
        self.assertTrue(page.is_visible("#active-alerts-list .alert-item-card"))
        self.assertFalse(page.is_visible("#alerts-fold-btn"))
        b = self.boxes(page)
        self.assertGreaterEqual(b["aLeft"], b["mRight"] - 1)

    def test_opening_the_history_gives_the_banner_its_width_back(self):
        page = self.page_at(1680)
        page.wait_for_selector("#active-alerts-list .alert-item-card")
        page.click("#toggle-alert-history-btn")
        page.wait_for_selector("#alert-history-box", state="visible")
        b = self.boxes(page)
        self.assertLess(b["aLeft"], 100, "full-width banner while the history table is open")
        self.assertGreaterEqual(b["mWidth"], 1400)

    def test_four_or_more_alerts_group_by_machine(self):
        page = self.page_at(1400)

        def handler(route):
            data = route.fetch().json()
            base = data["active"][0]
            alerts = []
            for i in range(3):
                clone = dict(base)
                clone["id"] = 9000 + i
                clone["rule_id"] = "group_rule_%d" % i
                clone["device_id"] = "grouped-box"
                clone["ack_by"] = None
                alerts.append(clone)
            other = dict(base)
            other["id"] = 9100
            other["rule_id"] = "lonely_rule"
            other["device_id"] = "lonely-box"
            other["ack_by"] = None
            alerts.append(other)
            data["active"] = alerts
            data["active_count"] = len(alerts)
            route.fulfill(body=json.dumps(data), content_type="application/json")

        page.route("**/api/alerts", handler)
        page.reload()
        page.wait_for_selector(".alert-group")
        self.assertEqual(page.locator(".alert-group").count(), 1)
        summary = page.locator(".alert-group > summary")
        self.assertIn("grouped-box", summary.inner_text())
        self.assertIn("3 alerts", summary.inner_text())
        # The machine with one alert keeps its plain card, outside any group
        self.assertEqual(page.locator("#active-alerts-list > .alert-item-card").count(), 1)
        # Nothing hidden by default with so few alerts; the group folds and opens, and the choice survives a refresh
        self.assertTrue(page.locator(".alert-group").evaluate("el => el.open"))
        summary.click()
        self.assertFalse(page.locator(".alert-group .alert-item-card").first.is_visible())
        page.click("#refresh-btn")
        page.wait_for_timeout(600)
        self.assertFalse(page.locator(".alert-group").evaluate("el => el.open"))
        self.assertIn("4 FIRING", page.inner_text("#alerts-title"))

    def test_the_theme_swaps_at_once_without_a_colour_fade(self):
        page = self.page_at(1400)
        page.wait_for_selector("#active-alerts-list .alert-item-card")
        before = page.evaluate("document.documentElement.getAttribute('data-theme')")
        during = page.evaluate(
            """() => {
                document.getElementById('theme-toggle').click();
                return [document.documentElement.classList.contains('theme-switching'),
                        getComputedStyle(document.getElementById('alerts-section')).transitionDuration];
            }"""
        )
        self.assertEqual(during, [True, "0s"])
        page.wait_for_function("!document.documentElement.classList.contains('theme-switching')")
        self.assertNotEqual(page.evaluate("document.documentElement.getAttribute('data-theme')"), before)

    def test_the_rail_card_controls_line_up_with_the_text_of_the_card(self):
        page = self.page_at(1680)
        page.wait_for_selector("#active-alerts-list .alert-item-card")
        rows = page.evaluate(
            """() => [...document.querySelectorAll('#alerts-section .alert-item-card')].map(card => {
                const c = card.getBoundingClientRect();
                const a = card.querySelector('.alert-item-actions').getBoundingClientRect();
                const t = card.querySelector('.alert-item-left').getBoundingClientRect();
                return { left: a.left - c.left, right: c.right - a.right, text: t.left - c.left };
            })"""
        )
        self.assertTrue(rows)
        for row in rows:
            self.assertLess(abs(row["left"] - row["right"]), 2, "controls off-centre in the card: %r" % row)
            self.assertLess(abs(row["left"] - row["text"]), 2, "controls not aligned with the text: %r" % row)

    def test_screen_readers_hear_only_alert_changes(self):
        page = self.page_at(1400)
        state = {"drop": False}

        def handler(route):
            data = route.fetch().json()
            if state["drop"]:
                data["active"] = data["active"][1:]
                data["active_count"] = len(data["active"])
            route.fulfill(body=json.dumps(data), content_type="application/json")

        page.route("**/api/alerts", handler)
        page.reload()
        page.wait_for_selector("#active-alerts-list .alert-item-card")
        # The first load says nothing, and the whole banner is no longer a live region (it re-spoke on every refresh)
        self.assertEqual((page.text_content("#alerts-live") or "").strip(), "")
        self.assertIsNone(page.get_attribute("#alerts-section", "aria-live"))
        state["drop"] = True
        page.click("#refresh-btn")
        page.wait_for_function("document.getElementById('alerts-live').textContent.indexOf('resolved') !== -1")

    def test_device_pills_list_what_needs_attention_first_and_say_it_in_words(self):
        page = self.page_at(1400)
        page.wait_for_selector("#welcome-devices .avail-pill")
        order = page.eval_on_selector_all(
            "#welcome-devices .avail-pill",
            "els => els.map(e => ['down', 'stale', 'indeterminate', 'ok'].findIndex(c => e.classList.contains('avail-' + c)))")
        self.assertEqual(order, sorted(order))
        needing = page.locator("#welcome-devices .avail-pill:not(.avail-ok)").count()
        self.assertEqual(page.locator("#welcome-devices .avail-pill:not(.avail-ok) .avail-state").count(), needing)

    def test_tab_groups_are_separated_on_the_one_row_bar_only(self):
        page = self.page_at(1400)
        self.assertEqual(page.locator(".nav-sep:visible").count(), 2)
        page.set_viewport_size({"width": 1000, "height": 900})
        self.assertEqual(page.locator(".nav-sep:visible").count(), 0)


if __name__ == "__main__":
    unittest.main()
