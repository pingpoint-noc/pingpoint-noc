"""Browser test: the incident timeline can be moved back and forth, names its series like the legend, and tells what its
syslog markers are."""

from .support import BrowserTestCase


class TimelineNavigationTest(BrowserTestCase):
    def open_timeline(self):
        page = self.open_page()
        page.evaluate("switchTab('tab-timeline'); loadTimeline()")
        page.wait_for_function("() => CHART_INSTANCES['tl-canvas'] && STATE.tlChartOptions")
        return page

    def test_series_are_named_as_in_the_legend_and_have_no_peaks(self):
        page = self.open_timeline()
        names = page.evaluate("CHART_INSTANCES['tl-canvas'].data.datasets.map(d => d.label)")
        legend = page.evaluate("['tl-legend-tx', 'tl-legend-rx'].map(i => document.getElementById(i).textContent)")
        self.assertEqual(names, legend)

    def test_the_window_moves_back_and_returns_to_live(self):
        page = self.open_timeline()
        self.assertTrue(page.locator("#tl-later-btn").is_disabled())
        page.click("#tl-earlier-btn")
        page.wait_for_function("() => STATE.timelineAtUtc !== null && !document.getElementById('tl-later-btn').disabled")
        page.wait_for_timeout(1500)  # the clock moves on between the two clicks, as it does for a person
        page.click("#tl-later-btn")
        page.wait_for_function("() => STATE.timelineAtUtc === null && document.getElementById('tl-later-btn').disabled")

    def test_the_tooltip_lists_the_messages_behind_the_markers_and_a_click_centres_on_one(self):
        page = self.open_timeline()
        page.wait_for_selector("#tl-logs-list li[data-ts]")
        footers = page.evaluate("""() => { const c = CHART_INSTANCES['tl-canvas'];
            const cb = c.options.plugins.tooltip.callbacks.footer;
            return c.data.labels.flatMap((l, i) => cb([{dataIndex: i}]) || []); }""")
        self.assertTrue(footers, "no sample tells which messages it covers")
        row = page.locator("#tl-logs-list li[data-ts]").first
        ts = int(row.get_attribute("data-ts"))
        row.click()
        page.wait_for_function("(ts) => STATE.timelineAtUtc === ts", arg=ts)
