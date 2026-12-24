"""Browser test: a machine that only answers ping shows no traffic or log cards (not zeros); one with data keeps them."""

import time

from storage import create_repository

from .support import BrowserTestCase, pick_machine


class QuietTargetTest(BrowserTestCase):
    WITH_USER = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if getattr(cls, "server", None) is None:
            return
        repo = create_repository("sqlite", cls.server.db_path)
        repo.ensure_device(device_id="ping-only", name="Ping only switch", ip="192.0.2.99", device_type="switch", has_snmp=0)
        now = int(time.time())
        repo.record_device_metrics("ping-only", now, [
            {"metric_name": "icmp_loss_pct", "label": "", "value": 0.0}, {"metric_name": "icmp_rtt_avg_ms", "label": "", "value": 1.25},
            {"metric_name": "icmp_rtt_max_ms", "label": "", "value": 2.5}, {"metric_name": "icmp_jitter_ms", "label": "", "value": 0.2}])
        repo.ensure_device(device_id="agent-host", name="Agent host", ip="192.0.2.98", device_type="linux", has_snmp=0)
        repo.touch_device_telemetry("agent-host", int(time.time()))

    def open_target(self, device_id):
        page = self.open_page()
        page.wait_for_selector("#device-select option", state="attached")
        pick_machine(page, device_id)
        page.wait_for_selector("#kpi-reach-val")
        page.wait_for_timeout(1500)
        return page

    def test_a_ping_only_switch_hides_the_traffic_and_log_cards(self):
        page = self.open_target("ping-only")
        for selector in ("#kpi-host-traffic", "#kpi-host-syslog", "#overview-router-bw-wrap"):
            self.assertFalse(page.locator(selector).is_visible(), selector)
        self.assertFalse(page.locator("#overview-host-activity-wrap").is_visible())
        self.assertTrue(page.locator("#overview-quiet-note").is_visible())
        # the ribbon shows what ping does know instead of leaving a gap
        self.assertIn("1.25 ms", page.locator("#kpi-ping-rtt-val").inner_text())
        self.assertEqual(page.locator("#kpi-ping-loss-val").inner_text(), "0 %")
        # the empty side panels would only repeat the note
        self.assertFalse(page.locator("#overview-talkers-title").is_visible())
        self.assertFalse(page.locator("#overview-syslog-title").is_visible())

    def test_a_machine_that_sends_data_keeps_its_cards(self):
        page = self.open_target(self.server.default_machine())
        page.wait_for_selector(".target-device-ribbon")
        self.assertFalse(page.locator("#overview-quiet-note").is_visible())
        self.assertFalse(page.locator("#kpi-ping-rtt").is_visible())

    def test_a_host_with_an_agent_keeps_its_cards_even_when_the_window_is_empty(self):
        page = self.open_target("agent-host")
        self.assertTrue(page.locator("#kpi-host-traffic").is_visible())
        self.assertTrue(page.locator("#kpi-host-syslog").is_visible())
        self.assertFalse(page.locator("#overview-quiet-note").is_visible())
        self.assertFalse(page.locator("#kpi-ping-rtt").is_visible())
