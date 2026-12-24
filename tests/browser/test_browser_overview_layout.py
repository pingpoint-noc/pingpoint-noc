"""Browser test: the first screen of Overview (K112, point 1 of the interface backlog). Optional (Playwright + Chromium).

The demo database has several firing alerts, so the alerts banner is tall; what is checked is everything below it:
the machines table comes first, then the indicators of the selected machine with the chart and the top talkers.
"""

import unittest

from .support import BrowserTestCase, open_tab, pick_machine

BOXES = """() => {
  const box = (selector) => {
    const el = document.querySelector(selector);
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return { top: r.top + scrollY, bottom: r.bottom + scrollY, left: r.left, right: r.right, height: r.height };
  };
  const out = {};
  for (const selector of ['#alerts-section', '#pulse-panel', '.target-device-ribbon', '.overview-chart-panel',
      '.overview-side-stack > .panel']) {
    out[selector] = box(selector);
  }
  out.scrollWidth = document.documentElement.scrollWidth;
  out.innerWidth = innerWidth;
  out.clientWidth = document.documentElement.clientWidth;
  return out;
}"""


class OverviewFirstScreenTest(BrowserTestCase):
    WITH_USER = False

    def boxes(self, page):
        page.wait_for_selector("#pulse-board .pulse-row")
        page.wait_for_selector("#active-alerts-list > *", state="attached")  # folded on a phone
        return page.evaluate(BOXES)

    def test_the_chart_follows_the_indicators_of_a_machine(self):
        page = self.open_page()
        open_tab(page, "tab-machine")
        # measure with the indicators filled: their height before the data arrives is not what anybody sees
        page.wait_for_function("document.querySelector('.kpi-row').innerText.includes('sysUpTime')")
        b = page.evaluate(BOXES)
        chart, talkers = b[".overview-chart-panel"], b[".overview-side-stack > .panel"]
        self.assertLessEqual(chart["top"] - b[".target-device-ribbon"]["bottom"], 40)
        self.assertLess(abs(chart["top"] - talkers["top"]), 3)

    def test_every_target_keeps_the_row_inside_the_page(self):
        page = self.open_page()
        self.boxes(page)
        open_tab(page, "tab-machine")
        ids = page.evaluate("[...document.querySelectorAll('#device-select option')].map(o => o.value)")
        self.assertGreaterEqual(len(ids), 3)
        for device_id in ids:
            pick_machine(page, device_id)
            page.wait_for_timeout(700)
            width = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
            self.assertLessEqual(width[0], width[1], "horizontal overflow with target " + device_id)
            right = page.evaluate(
                "Math.max(...[...document.querySelectorAll('.kpi-ribbon .kpi-card:not(.hidden):not(.no-data)')]"
                ".map(el => el.getBoundingClientRect().right))"
            )
            self.assertLessEqual(right, width[1], "indicator outside the page with target " + device_id)

    def test_a_phone_keeps_one_column_without_sideways_scroll(self):
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        b = self.boxes(page)
        self.assertLessEqual(b["scrollWidth"], b["clientWidth"])
        self.assertGreater(b["#pulse-panel"]["height"], 0)


class AlertCountIsNotRepeatedTest(BrowserTestCase):
    WITH_USER = False

    def test_a_phone_shows_the_firing_count_once_at_the_top(self):
        # The sticky strip says "7 alerts firing"; the header badge right under it said it again.
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        page.wait_for_selector("#alert-strip:not(.hidden)")
        self.assertTrue(page.is_visible("#alert-strip"))
        self.assertFalse(page.is_visible("#global-status-badge"))

    def test_a_desktop_keeps_the_header_badge(self):
        page = self.open_page()
        page.wait_for_selector("#active-alerts-list > *", state="attached")  # folded on a phone
        self.assertTrue(page.is_visible("#global-status-badge"))
        self.assertFalse(page.is_visible("#alert-strip"))

    def test_the_alert_list_scrolls_with_its_bar_and_no_fade_over_the_cards(self):
        page = self.open_page()
        page.wait_for_selector("#active-alerts-list > *", state="attached")  # folded on a phone
        for pseudo in ("::before", "::after"):
            content = page.evaluate(
                "getComputedStyle(document.getElementById('active-alerts-list'), '%s').content" % pseudo)
            self.assertIn(content, ("none", "normal"), "a fade is drawn over the alert cards")
        self.assertGreater(page.evaluate("document.getElementById('active-alerts-list').scrollHeight"),
                           page.evaluate("document.getElementById('active-alerts-list').clientHeight"))


if __name__ == "__main__":
    unittest.main()
