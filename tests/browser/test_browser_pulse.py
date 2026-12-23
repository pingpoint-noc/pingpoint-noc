"""Browser test: the Machine Pulse panel on the Overview (rows, one tab stop, keyboard, jump to the timeline). Optional (Playwright)."""

import unittest

from .support import BrowserTestCase


class PulseBoardTest(BrowserTestCase):
    WITH_USER = False

    def open_pulse(self):
        page = self.open_page()
        page.wait_for_selector("#pulse-board .pulse-row")
        return page

    def test_one_row_per_machine_and_a_cell_per_slice(self):
        page = self.open_pulse()
        devices = page.evaluate("[...document.querySelectorAll('#device-select option')].filter(o => o.value !== '*' && o.value !== 'all').length")
        rows = page.locator("#pulse-board .pulse-row").count()
        self.assertEqual(rows, devices)
        cells_per_row = page.evaluate("document.querySelector('#pulse-board .pulse-row').querySelectorAll('.pulse-cell').length")
        self.assertEqual(cells_per_row, 30, "the default 15 minute window has 30 slices")
        page.click(".range-pill-btn[data-range='1h']")
        page.wait_for_function("document.querySelector('#pulse-board .pulse-row').querySelectorAll('.pulse-cell').length === 60")

    def test_the_grid_is_one_tab_stop_with_arrow_keys_and_a_text_label_per_cell(self):
        page = self.open_pulse()
        self.assertEqual(page.get_attribute("#pulse-board", "role"), "grid")
        self.assertEqual(page.locator("#pulse-board .pulse-cell[tabindex='0']").count(), 1)
        labels = page.eval_on_selector_all("#pulse-board .pulse-cell", "els => els.map(e => e.getAttribute('aria-label'))")
        self.assertTrue(all(any(w in label for w in ("ok", "down", "alert", "no data")) for label in labels))
        page.locator("#pulse-board .pulse-cell[tabindex='0']").focus()
        before = page.evaluate("Number(document.activeElement.getAttribute('data-c'))")
        page.keyboard.press("ArrowLeft")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-c'))"), before - 1)
        page.keyboard.press("Home")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-c'))"), 0)
        page.keyboard.press("ArrowDown")
        self.assertEqual(page.evaluate("Number(document.activeElement.getAttribute('data-r'))"), 1)
        self.assertEqual(page.locator("#pulse-board .pulse-cell[tabindex='0']").count(), 1)

    def test_enter_on_a_cell_opens_the_timeline_at_that_moment(self):
        page = self.open_pulse()
        cell = page.locator("#pulse-board .pulse-cell[tabindex='0']")
        cell.focus()
        ts = int(cell.get_attribute("data-ts"))
        page.keyboard.press("Enter")
        page.wait_for_function("document.getElementById('tab-timeline').classList.contains('active')")
        self.assertEqual(page.evaluate("STATE.timelineAtUtc"), ts)

    def page_at(self, width, path="/"):
        context = self.browser.new_context(color_scheme="dark", viewport={"width": width, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url + path)
        page.wait_for_selector("#pulse-board .pulse-row")
        return page

    def test_no_sideways_page_scroll_at_any_width_and_phone_cells_stay_finger_sized(self):
        for width in (390, 600, 768, 1000, 1280, 1519, 1520, 1920, 2560):
            page = self.page_at(width)
            page.wait_for_timeout(300)
            metrics = page.evaluate(
                """() => ({ overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                            cell: document.querySelector('.pulse-cell').getBoundingClientRect().width })"""
            )
            self.assertLessEqual(metrics["overflow"], 0, "page scrolls sideways at %d px" % width)
            if width <= 700:
                self.assertGreaterEqual(metrics["cell"], 9.5, "cells too narrow to tap at %d px" % width)
            else:
                self.assertGreaterEqual(metrics["cell"], 12, "cells too narrow at %d px" % width)

    def test_each_machine_shows_its_figures_beside_its_history(self):
        page = self.page_at(1400)
        figures = page.eval_on_selector_all(
            "#pulse-board .pulse-row", "els => els.map(e => [...e.querySelectorAll('.pulse-figure')].map(f => f.textContent))")
        self.assertTrue(all(len(f) == 4 for f in figures))
        self.assertTrue(any(value.endswith("%") for row in figures for value in row))
        self.assertIn(" up", page.inner_text("#pulse-subtitle"))

    def test_the_legend_swatches_sit_on_the_centre_line_of_their_text(self):
        page = self.open_pulse()
        offsets = page.evaluate(
            """() => [...document.querySelectorAll('.pulse-legend li')].map(li => {
                const k = li.querySelector('.pulse-key span').getBoundingClientRect();
                const t = li.getBoundingClientRect();
                return Math.abs((k.top + k.bottom) / 2 - (t.top + t.bottom) / 2);
            })"""
        )
        self.assertEqual(len(offsets), 6)
        self.assertLess(max(offsets), 1.5)

    def test_the_machine_name_selects_that_machine(self):
        page = self.open_pulse()
        name = page.locator("#pulse-board .pulse-name").nth(1)
        device = name.get_attribute("data-device")
        name.click()
        page.wait_for_function("document.getElementById('device-select').value === %r" % device)


if __name__ == "__main__":
    unittest.main()
