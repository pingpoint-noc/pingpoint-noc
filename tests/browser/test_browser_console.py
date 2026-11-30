"""Browser test: the in-browser terminal against a fake Proxmox (the real one was checked by hand on a PVE 9.2 host).

It starts its own in-process server so that the console connector can be the fake from tests/test_console.py. The Content-Security-
Policy is applied (BYPASS_CSP is off): the page must be allowed to open its WebSocket with `connect-src 'self'`. Playwright's
wait_for_function(str) uses eval(), which that policy forbids, so this file waits on locators only."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import uvicorn

from api import auth
from api.app import create_app
from storage import create_repository
from tests.test_console import CONFIG, ENV, Harness

from .support import PASSWORD, USERNAME, BrowserTestCase, free_port
from .test_browser_topology import open_topology


class LiveApp:
    def __init__(self, db_path, connector):
        self.port = free_port()
        app = create_app(db_path, console_connector=connector)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.base_url = "http://127.0.0.1:%d" % self.port

    def start(self):
        self.thread.start()
        deadline = time.time() + 15
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError("the in-process server did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(15)


class ConsoleBrowserTest(BrowserTestCase):
    WITH_USER = False
    BYPASS_CSP = False

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "console.db"
        repo = create_repository("sqlite", db_path)
        repo.init_storage()
        repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox", poll_config_json=CONFIG)
        repo.create_user(USERNAME, auth.hash_password(PASSWORD), "admin", int(time.time()))
        patcher = mock.patch.dict(os.environ, ENV, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.harness = Harness()
        self.live = LiveApp(db_path, self.harness.connector)
        self.live.start()
        self.addCleanup(self.live.stop)

    def page_signed_in(self, width=1400, height=900):
        """Signed in at desktop size (the sign-in form is behind the tab bar), then resized: the session is a cookie."""
        context = self.browser.new_context(viewport={"width": 1400, "height": 900}, remember_machine=False)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        self.problems = []
        page.on("console", lambda msg: self.problems.append(msg.text) if "Content Security Policy" in msg.text else None)
        page.goto(self.live.base_url + "/")
        page.locator("button[data-tab='tab-settings']").click()
        page.locator("#settings-nav-bar [data-settings-section='account']").click()
        page.fill("#login-username", USERNAME)
        page.fill("#login-password", PASSWORD)
        page.click("#login-submit")
        page.locator("#session-info:not(.hidden)").wait_for()
        if (width, height) != (1400, 900):
            page.set_viewport_size({"width": width, "height": height})
        return page

    def open_terminal_of_the_hypervisor(self, page, phone=False):
        if phone:  # the map's own controls are folded away on a phone: pick the card the way a tap would
            page.evaluate("switchTab('tab-topology')")
            page.wait_for_selector(".topo-node")
            page.evaluate("selectTopologyNode('hv')")
        else:
            open_topology(page)
            page.locator('.topo-node[data-node-id="hv"]').click()
        button = page.locator("#drawer-terminal .web-link-open")
        button.wait_for(state="visible")
        self.assertEqual(button.inner_text(), ">_ Terminal")
        button.click()
        page.locator("#console-overlay .xterm").wait_for(state="visible")
        page.locator("#console-overlay .pp-console-state", has_text="Connected").wait_for()

    def resizes(self):
        return [f for f in self.harness.upstreams[0].sent if f.startswith(b"1:")]

    def test_the_terminal_opens_from_the_topology_card_and_carries_typing_both_ways(self):
        page = self.page_signed_in()
        self.open_terminal_of_the_hypervisor(page)
        self.assertEqual(self.harness.targets[0][0]["kind"], "node")
        page.keyboard.type("hello world\r")
        page.locator("#console-overlay .xterm-rows", has_text="hello world").wait_for()
        typed = b"".join(f.split(b":", 2)[2] for f in self.harness.upstreams[0].sent if f.startswith(b"0:"))
        self.assertEqual(typed, b"hello world\r")  # a key at a time, each frame counted in bytes
        self.assertEqual(self.problems, [])  # the policy let the page open its WebSocket

    def test_the_terminal_follows_the_window_size(self):
        page = self.page_signed_in()
        self.open_terminal_of_the_hypervisor(page)
        deadline = time.time() + 10
        while not self.resizes() and time.time() < deadline:
            time.sleep(0.1)
        first = self.resizes()[-1]
        wide_cols = int(first.split(b":")[1])
        page.set_viewport_size({"width": 700, "height": 700})
        deadline = time.time() + 10
        while len(self.resizes()) < 2 and time.time() < deadline:
            time.sleep(0.1)
        narrow_cols = int(self.resizes()[-1].split(b":")[1])
        self.assertLess(narrow_cols, wide_cols)

    def test_on_a_phone_the_layer_fills_the_screen_and_the_key_bar_sends_keys(self):
        page = self.page_signed_in(width=390, height=844)
        self.open_terminal_of_the_hypervisor(page, phone=True)
        box = page.locator("#console-overlay").bounding_box()
        # the whole visible area (a headless browser keeps room for a scroll bar that a phone does not have)
        self.assertEqual(round(box["width"]), page.evaluate("document.documentElement.clientWidth"))
        self.assertEqual(round(box["height"]), 844)
        keys = page.locator("#console-overlay .pp-console-keys")
        keys.wait_for(state="visible")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), True)  # no sideways scroll
        keys.get_by_text("Esc", exact=True).click()
        keys.get_by_text("Ctrl", exact=True).click()
        page.keyboard.type("c")
        deadline = time.time() + 5
        while time.time() < deadline and b"0:1:\x03" not in self.harness.upstreams[0].sent:
            time.sleep(0.1)
        self.assertIn(b"0:1:\x1b", self.harness.upstreams[0].sent)  # the Esc button
        self.assertIn(b"0:1:\x03", self.harness.upstreams[0].sent)  # Ctrl armed, then "c": Ctrl+C

    def test_the_back_button_closes_the_terminal_and_stays_in_the_app(self):
        page = self.page_signed_in()
        self.open_terminal_of_the_hypervisor(page)
        url_before = page.url
        page.go_back()
        page.locator("#console-overlay").wait_for(state="detached")
        self.assertEqual(page.url, url_before)  # still on the NOC, not on the page before it
        self.assertTrue(page.locator("#topology-drawer").is_visible())  # and where the person was
        deadline = time.time() + 10
        while not self.harness.upstreams[0].closed and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.harness.upstreams[0].closed)

    def test_closing_with_the_button_leaves_no_extra_step_in_the_history(self):
        page = self.page_signed_in()
        self.open_terminal_of_the_hypervisor(page)
        page.locator("#console-overlay").get_by_text("Close", exact=True).click()
        page.locator("#console-overlay").wait_for(state="detached")
        page.wait_for_timeout(500)
        self.assertFalse(page.evaluate("!!(history.state && history.state.ppConsole)"))

    def test_a_card_with_a_console_has_a_shortcut_that_opens_it_directly(self):
        page = self.page_signed_in()
        open_topology(page)
        shortcut = page.locator('.topo-node[data-node-id="hv"] .topo-node-term')
        shortcut.wait_for(state="attached", timeout=20000)
        shortcut.click()
        page.locator("#console-overlay .pp-console-state", has_text="Connected").wait_for()
        self.assertFalse(page.locator("#topology-drawer").is_visible())  # no drawer in between

    def test_the_command_palette_lists_the_terminals(self):
        page = self.page_signed_in()
        page.wait_for_timeout(2500)  # the page learns which consoles exist a moment after the sign-in
        page.keyboard.press("Control+k")
        page.fill("#cmd-palette-input", "terminal hyp")
        page.locator("#cmd-palette-modal .palette-item, #cmd-palette-modal [role='option']", has_text="Terminal: Hypervisor").first.wait_for()
        page.keyboard.press("Enter")
        page.locator("#console-overlay .pp-console-state", has_text="Connected").wait_for()

    def test_closing_the_layer_closes_the_console(self):
        page = self.page_signed_in()
        self.open_terminal_of_the_hypervisor(page)
        page.locator("#console-overlay").get_by_text("Close", exact=True).click()
        page.locator("#console-overlay").wait_for(state="detached")
        deadline = time.time() + 10
        while not self.harness.upstreams[0].closed and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.harness.upstreams[0].closed)

    def test_the_arrow_opens_the_same_terminal_in_a_new_tab(self):
        page = self.page_signed_in()
        open_topology(page)
        page.locator('.topo-node[data-node-id="hv"]').click()
        arrow = page.locator("#drawer-terminal .web-link-tab")
        arrow.wait_for(state="visible")
        with page.context.expect_page() as opened:
            arrow.click()
        tab = opened.value
        tab.locator(".pp-console-state", has_text="Connected").wait_for()
        self.assertIn("Hypervisor (shell)", tab.title())

    def test_a_visitor_who_is_not_signed_in_gets_no_terminal_button(self):
        context = self.browser.new_context(viewport={"width": 1400, "height": 900}, remember_machine=False)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(self.live.base_url + "/")
        open_topology(page)
        page.locator('.topo-node[data-node-id="hv"]').click()
        page.locator("#topology-drawer").wait_for(state="visible")
        page.wait_for_timeout(500)
        self.assertTrue(page.locator("#drawer-terminal").evaluate("el => el.classList.contains('hidden')"))


if __name__ == "__main__":
    unittest.main()
