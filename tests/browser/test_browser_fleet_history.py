"""Browser test: the history drill-down under a row of Resources by Machine (G21). Optional (Playwright)."""

import unittest

from .support import BrowserTestCase
from .test_browser_fleet_resources import FLEET

NOW = 1_800_000_000
SPAN = 86400


def points(values, start=NOW - SPAN, step=600, skip=()):
    out = []
    for i, value in enumerate(values):
        if i in skip:
            continue
        out.append({"ts_utc": start + i * step, "value": float(value)})
    return out


def history(cpu_skip=(), memory=None, status="ok", disk_temp=None):
    return {
        "device_id": "web", "name": "web", "range": "24h", "generated_utc": NOW, "start_utc": NOW - SPAN, "as_of_utc": NOW - 60,
        "source_status": status,
        "charts": {
            "cpu": {"title": "CPU", "unit": "%", "threshold": 85.0, "series": [{"label": "CPU", "points": points(range(0, 140, 1), skip=cpu_skip)}]},
            "memory": {"title": "Memory", "unit": "%", "threshold": 90.0,
                       "series": [{"label": "Memory", "points": points([50, 52, 51, 55])}] if memory is None else memory},
            "disk": {"title": "Disk use", "unit": "%", "threshold": 90.0,
                     "series": [{"label": "/", "points": points([40, 41, 42])}, {"label": "/data", "points": points([70, 71, 72])}]},
            "disk_temp": {"title": "Disk temperature", "unit": "°C", "threshold": 60.0, "series": disk_temp or []},
        },
    }


class FleetHistoryTest(BrowserTestCase):
    WITH_USER = False

    def open_panel(self, payload=None, width=1400):
        context = self.browser.new_context(color_scheme="dark", viewport={"width": width, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url)
        page.wait_for_function("typeof switchTab === 'function'")
        self.requested = []
        body = payload or history()

        def serve(route):
            self.requested.append(route.request.url)
            route.fulfill(json=body)

        page.route("**/api/resources/fleet*", lambda route: route.fulfill(json=FLEET))
        page.route("**/api/devices/web/history*", serve)
        page.evaluate("() => { switchTab('tab-health'); document.getElementById('health-group-trends').open = true; }")
        page.wait_for_function("document.querySelectorAll('#fleet-tbody tr').length === 3")
        return page

    def test_only_monitored_machines_get_a_history_button(self):
        page = self.open_panel()
        self.assertEqual(page.locator(".fleet-history-btn").count(), 1)
        self.assertEqual(page.get_attribute(".fleet-history-btn", "aria-expanded"), "false")

    def test_opening_it_draws_a_labelled_chart_per_metric_with_the_alert_limit(self):
        page = self.open_panel()
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-svg")
        self.assertEqual(page.get_attribute(".fleet-history-btn", "aria-expanded"), "true")
        # CPU, memory and disk: the disk temperature chart is left out where nothing reports it
        self.assertEqual(page.locator(".fleet-history-row .fh-card").count(), 3)
        first = page.locator(".fh-svg").first
        self.assertEqual(first.get_attribute("role"), "img")
        self.assertIn("Alert limit 85", first.get_attribute("aria-label"))
        self.assertEqual(page.locator(".fh-card").first.locator(".fh-threshold").count(), 1)
        # two mounts are two lines, named in the legend
        self.assertIn("/data", page.locator(".fh-card").nth(2).inner_text())
        page.click(".fleet-history-btn")
        self.assertEqual(page.locator(".fleet-history-row").count(), 0)
        self.assertEqual(page.get_attribute(".fleet-history-btn", "aria-expanded"), "false")

    def test_a_gap_in_the_data_is_a_gap_in_the_line(self):
        page = self.open_panel(history(cpu_skip=range(50, 70)))
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-svg")
        self.assertEqual(page.locator(".fh-card").first.locator(".fh-line").count(), 2)

    def test_the_range_buttons_ask_for_that_range_and_the_choice_stays_on_a_refresh(self):
        page = self.open_panel()
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-svg")
        page.click("[data-hrange='7d']")
        page.wait_for_function("document.querySelector(\"[data-hrange='7d']\").getAttribute('aria-pressed') === 'true'")
        page.wait_for_timeout(300)
        self.assertTrue(any("range=7d" in url for url in self.requested), self.requested)
        page.click("#refresh-btn")
        page.wait_for_timeout(800)
        self.assertEqual(page.locator(".fleet-history-row").count(), 1)
        self.assertEqual(page.get_attribute("[data-hrange='7d']", "aria-pressed"), "true")

    def test_an_empty_chart_says_why(self):
        page = self.open_panel(history(memory=[]))
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-card")
        self.assertIn("Nothing reported in this range", page.locator(".fh-card").nth(1).inner_text())
        page = self.open_panel(history(memory=[], status="not_collected"))
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-card")
        self.assertIn("does not report it", page.locator(".fh-card").nth(1).inner_text())

    def test_the_disk_temperature_chart_appears_when_a_disk_reports_it(self):
        temps = [{"label": "nvme0", "points": points([44, 46, 59, 47])}]
        page = self.open_panel(history(disk_temp=temps))
        page.click(".fleet-history-btn")
        page.wait_for_selector(".fleet-history-row .fh-svg")
        self.assertEqual(page.locator(".fleet-history-row .fh-card").count(), 4)
        self.assertIn("Alert limit 60", page.locator(".fh-svg").nth(3).get_attribute("aria-label"))

    def test_every_width_fits_and_the_chart_is_drawn_one_unit_per_pixel(self):
        for width in (390, 800, 1400):
            page = self.open_panel(width=width)
            page.click(".fleet-history-btn")
            page.wait_for_selector(".fleet-history-row .fh-svg")
            page.click("#refresh-btn")  # the second drawing uses the measured width of the card
            page.wait_for_timeout(800)
            metrics = page.evaluate(
                """() => { const s = document.querySelector('.fh-svg'); return {
                    scale: s.getBoundingClientRect().width / s.viewBox.baseVal.width,
                    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth }; }"""
            )
            self.assertLessEqual(metrics["overflow"], 0, "page scrolls sideways at %d px" % width)
            self.assertTrue(0.95 <= metrics["scale"] <= 1.05, "scale %.2f at %d px" % (metrics["scale"], width))


if __name__ == "__main__":
    unittest.main()
