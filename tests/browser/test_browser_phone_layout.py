"""Browser test: the phone layout (K116, point 6 of the interface backlog). Optional (Playwright + Chromium).

At 390 px: a header that leaves the content close to the top, the alert list folded outside Overview, and an Overview
that goes alerts, devices, indicators, chart and then folded panels. A desktop must not change.
"""

import unittest

from .support import BrowserTestCase, open_tab

PHONE = {"width": 390, "height": 844}
FOLDS = ("overview-top-hosts-list", "overview-logs-list", "overview-top-if-table")

TOP = "sel => { const r = document.querySelector(sel).getBoundingClientRect(); return r.top + scrollY; }"
CONTROLS = ("refresh-btn", "pause-btn", "theme-toggle", "nav-menu-btn")


def shown(page, element_id):
    """Not display:none (an empty list is "not visible" to Playwright, which is not what is checked here)."""
    return page.evaluate("id => getComputedStyle(document.getElementById(id)).display !== 'none'", element_id)


class PhoneLayoutTest(BrowserTestCase):
    WITH_USER = False

    def phone(self):
        context = self.browser.new_context(viewport=PHONE)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        page.wait_for_selector("#active-alerts-list .alert-item-card", state="attached")
        return page

    def test_the_header_leaves_the_content_near_the_top(self):
        page = self.phone()
        # Was 300 px (strip 36 + header 251 + gap) before K116.
        self.assertLessEqual(page.evaluate(TOP, "#alerts-section"), 235)

    def test_every_header_control_is_still_on_screen_and_the_page_does_not_scroll_sideways(self):
        page = self.phone()
        for control in CONTROLS:
            box = page.evaluate(
                "id => { const r = document.getElementById(id).getBoundingClientRect();"
                " return [r.left, r.right, r.width, r.height]; }", control)
            self.assertGreaterEqual(box[0], 0, control)
            self.assertLessEqual(box[1], 390, control)
            self.assertGreater(box[2], 0, control)
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
        self.assertTrue(page.is_visible(".clock-display"))
        self.assertTrue(page.is_visible("#range-select ~ *, .time-range-toggle"))
        self.assertIn("Refresh", page.inner_text("#refresh-btn") + page.text_content("#refresh-btn"))

    def test_outside_overview_the_alert_list_is_folded_until_asked(self):
        page = self.phone()
        # folded on the Overview too: the machines must not be pushed screens down
        self.assertFalse(shown(page, "active-alerts-list"))
        self.assertTrue(page.is_visible("#alerts-fold-btn"))
        page.locator("#nav-menu-btn").click()
        open_tab(page, "tab-syslog")
        page.wait_for_function("document.getElementById('tab-syslog').classList.contains('active')")
        self.assertFalse(shown(page, "active-alerts-list"))
        self.assertLessEqual(page.evaluate("document.getElementById('alerts-section').getBoundingClientRect().height"), 130)
        self.assertEqual(page.get_attribute("#alerts-fold-btn", "aria-expanded"), "false")
        page.click("#alerts-fold-btn")
        self.assertTrue(shown(page, "active-alerts-list"))
        self.assertEqual(page.get_attribute("#alerts-fold-btn", "aria-expanded"), "true")
        page.click("#alerts-fold-btn")
        self.assertFalse(shown(page, "active-alerts-list"))

    def test_alerts_then_machines_and_a_machine_folds_the_rest(self):
        page = self.phone()
        order = [page.evaluate(TOP, i) for i in ("#alerts-section", "#pulse-panel")]
        self.assertEqual(order, sorted(order))
        open_tab(page, "tab-machine")
        order = [page.evaluate(TOP, i) for i in ("#alerts-section", "#machine-bar", ".kpi-row", "#overview-chart")]
        self.assertEqual(order, sorted(order))
        # two columns of indicators; a label that does not fit beside its value drops under it
        page.wait_for_function("document.querySelector('.kpi-row').innerText.includes('sysUpTime')")
        self.assertLessEqual(page.evaluate("document.querySelector('.kpi-row').getBoundingClientRect().height"), 640)
        for fold in FOLDS:
            self.assertFalse(shown(page, fold), fold + " should start folded on a phone")
        for fold in FOLDS:
            button = page.locator("button.phone-fold-btn[data-fold='%s']" % fold)
            self.assertEqual(button.get_attribute("aria-expanded"), "false", fold)
            button.click()
            self.assertTrue(shown(page, fold), fold)
            self.assertEqual(button.get_attribute("aria-expanded"), "true", fold)

    def test_section_headers_give_their_description_the_whole_row(self):
        page = self.phone()
        page.wait_for_selector("#pulse-board .pulse-row", state="attached")  # it sits above and moves these as it fills
        for header in page.query_selector_all(".overview-section-header"):
            if not header.is_visible():
                continue
            box = header.bounding_box()
            desc = header.query_selector(".section-desc").bounding_box()
            tag = header.query_selector(".section-tag").bounding_box()
            self.assertGreaterEqual(desc["width"], box["width"] * 0.8, "the description was squeezed beside the title")
            self.assertGreaterEqual(desc["y"], tag["y"] + tag["height"] - 1, "the description sits under the title")
            for button in header.query_selector_all(".btn, .hypervisor-link"):
                if button.is_visible():
                    self.assertGreaterEqual(button.bounding_box()["height"], 43, "touch target")
                    self.assertGreaterEqual(button.bounding_box()["y"], desc["y"] + desc["height"] - 1)

    def test_indicator_cards_keep_value_and_label_apart_and_whole(self):
        page = self.phone()
        open_tab(page, "tab-machine")
        page.wait_for_selector(".kpi-ribbon .kpi-card", state="visible")
        cards = page.evaluate(
            "() => [...document.querySelectorAll('.kpi-ribbon .kpi-card')].filter(c => c.offsetParent)"
            ".map(c => { const r = c.getBoundingClientRect(); const v = c.querySelector('.kpi-value').getBoundingClientRect();"
            " const s = c.querySelector('.kpi-sub').getBoundingClientRect();"
            " return {id: c.id, left: r.left, right: r.right, vr: v.right, vb: v.bottom, sl: s.left, st: s.top, sr: s.right,"
            " sb: s.bottom, sh: s.height, lh: parseFloat(getComputedStyle(c.querySelector('.kpi-sub')).lineHeight) || 16}; })")
        self.assertTrue(cards)
        for c in cards:
            side_by_side = c["sl"] >= c["vr"] - 1
            under = c["st"] >= c["vb"] - 2
            self.assertTrue(side_by_side or under, c["id"] + ": value and label overlap")
            self.assertLessEqual(c["sr"], c["right"] + 1, c["id"] + ": label leaves the card")
            self.assertLessEqual(c["sh"], c["lh"] * 1.6 + 1, c["id"] + ": label broke across lines")

    def test_a_syslog_line_is_a_card_with_its_whole_message_on_screen(self):
        page = self.phone()
        page.evaluate("document.querySelector(\"button[data-tab='tab-syslog']\").click()")
        page.wait_for_selector("#logs-tbody tr .col-message")
        rows = page.evaluate(
            "() => [...document.querySelectorAll('#logs-tbody tr')].slice(0, 6).map(tr => { const m = tr.querySelector('.col-message')"
            ".getBoundingClientRect(); const r = tr.getBoundingClientRect(); const t = tr.querySelector('th').getBoundingClientRect();"
            " return {mleft: m.left, mright: m.right, mwidth: m.width, rheight: r.height, rleft: r.left, rright: r.right, ttop: t.top, mtop: m.top}; })")
        self.assertTrue(rows)
        for row in rows:
            self.assertGreaterEqual(row["mleft"], 0)
            self.assertLessEqual(row["mright"], 390, "the message must not be pushed off screen")
            self.assertGreaterEqual(row["mwidth"], 250, "the message was squeezed into a narrow column")
            self.assertLessEqual(row["rheight"], 260, "a line was hundreds of pixels tall")
            self.assertGreater(row["mtop"], row["ttop"], "the message goes under the time")
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)

    def test_no_tab_scrolls_sideways_at_360_px(self):
        context = self.browser.new_context(viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        page.wait_for_selector("#active-alerts-list .alert-item-card", state="attached")
        tabs = page.evaluate("[...document.querySelectorAll('button[data-tab]')].map(b => b.dataset.tab)")
        self.assertGreaterEqual(len(tabs), 6)
        for tab in dict.fromkeys(tabs):
            page.evaluate("t => document.querySelector(\"button[data-tab='\" + t + \"']\").click()", tab)
            page.wait_for_function("t => document.getElementById(t).classList.contains('active')", arg=tab)
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 1,
                tab + " scrolls sideways at 360 px")

    def test_a_desktop_keeps_the_overview_and_folds_the_alert_strip_elsewhere(self):
        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        page.wait_for_selector("#active-alerts-list .alert-item-card", state="attached")
        self.assertLessEqual(page.evaluate(TOP, "#alerts-section"), 120)
        self.assertFalse(page.is_visible("#alerts-fold-btn"))
        for fold in FOLDS:
            self.assertFalse(page.is_visible("button.phone-fold-btn[data-fold='%s']" % fold), fold)
        self.assertTrue(shown(page, "overview-top-hosts-list"))
        self.assertTrue(shown(page, "overview-logs-list"))
        page.keyboard.press("3")
        page.wait_for_function("document.getElementById('tab-syslog').classList.contains('active')")
        # Outside Overview the strip is its headline until opened ("Show alerts"); the headline still says how many fire
        self.assertTrue(page.is_visible("#alerts-fold-btn"))
        self.assertFalse(shown(page, "active-alerts-list"))
        page.click("#alerts-fold-btn")
        self.assertTrue(shown(page, "active-alerts-list"))


if __name__ == "__main__":
    unittest.main()
