"""Browser test: the SSH terminal of a machine outside Proxmox, against a real SSH server on 127.0.0.1.

The page asks about the machine's key (trust on first use), then for the login, then opens the shell. The Content-Security-Policy is
applied (BYPASS_CSP is off), and this file waits on locators only (wait_for_function(str) uses eval, which that policy forbids)."""

import os
import tempfile
import time
from pathlib import Path
from unittest import mock

from api import auth
from storage import create_repository
from tests.test_console import ENV
from tests.test_console_ssh import PASSWORD as MACHINE_PASSWORD
from tests.test_console_ssh import FakeMachine

from .support import PASSWORD, USERNAME, BrowserTestCase
from .test_browser_console import LiveApp
from .test_browser_topology import open_topology


class SshConsoleBrowserTest(BrowserTestCase):
    WITH_USER = False
    BYPASS_CSP = False

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "ssh.db"
        repo = create_repository("sqlite", db_path)
        repo.init_storage()
        self.machine = FakeMachine().start()
        self.addCleanup(self.machine.stop)
        repo.ensure_device("ap", "Access point", "127.0.0.1", device_type="ap", has_snmp=0)
        repo.set_device_settings("ap", {"ssh_port": str(self.machine.port), "ssh_user": "admin", "ssh_auth": "password"}, int(time.time()))
        repo.create_user(USERNAME, auth.hash_password(PASSWORD), "admin", int(time.time()))
        patcher = mock.patch.dict(os.environ, dict(ENV, MININOC_PVE_CONSOLE_TOKEN_ID="", MININOC_PVE_CONSOLE_SECRET="", MININOC_SSH_KEY_FILE=""),
                                  clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.live = LiveApp(db_path, None)
        self.live.start()
        self.addCleanup(self.live.stop)

    def page_signed_in(self, width=1400, height=900, has_touch=False):
        context = self.browser.new_context(viewport={"width": 1400, "height": 900}, remember_machine=False, has_touch=has_touch)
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

    def open_ssh_button(self, page, phone=False):
        if phone:
            page.evaluate("switchTab('tab-topology')")
            page.wait_for_selector(".topo-node")
            page.evaluate("selectTopologyNode('ap')")
        else:
            open_topology(page)
            page.locator('.topo-node[data-node-id="ap"]').click()
        button = page.locator("#drawer-terminal .web-link-open")
        button.wait_for(state="visible")
        self.assertEqual(button.inner_text(), ">_ SSH")
        return button

    def test_the_key_question_then_the_login_then_a_working_shell(self):
        page = self.page_signed_in()
        self.open_ssh_button(page).click()
        key = page.locator("#console-overlay .pp-console-prompt")
        key.get_by_text("Trust this machine's SSH key?").wait_for()
        self.assertIn(self.machine.host_key.get_fingerprint(), key.inner_text())
        key.get_by_role("button", name="Trust and continue").click()
        login = page.locator("#console-overlay .pp-console-prompt")
        login.get_by_text("Sign in over SSH").wait_for()
        self.assertEqual(login.locator("input[type=text]").input_value(), "admin")
        self.assertEqual(login.locator("input[type=password]").get_attribute("autocomplete"), "off")
        login.locator("input[type=password]").fill(MACHINE_PASSWORD)
        login.get_by_role("button", name="Connect").click()
        page.locator("#console-overlay .pp-console-state", has_text="Connected").wait_for()
        page.locator("#console-overlay .xterm-rows", has_text="hello from the machine").wait_for()
        page.keyboard.type("h")
        page.locator("#console-overlay .xterm-rows", has_text="echo:h").wait_for()
        self.assertEqual(page.locator("#console-overlay .pp-console-prompt").count(), 0)
        self.assertEqual(self.problems, [])

    def connected_page(self):
        page = self.page_signed_in()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.live.base_url)
        self.open_ssh_button(page).click()
        page.get_by_role("button", name="Trust and continue").click()
        login = page.locator("#console-overlay .pp-console-prompt")
        login.locator("input[type=password]").fill(MACHINE_PASSWORD)
        login.get_by_role("button", name="Connect").click()
        page.locator("#console-overlay .pp-console-state", has_text="Connected").wait_for()
        page.locator("#console-overlay .xterm-rows", has_text="hello from the machine").wait_for()
        return page

    def test_ctrl_v_pastes_and_ctrl_c_copies_a_selection(self):
        page = self.connected_page()
        page.evaluate("navigator.clipboard.writeText('pasted-text')")
        page.keyboard.press("Control+V")
        page.locator("#console-overlay .xterm-rows", has_text="echo:pasted-text").wait_for()
        # Ctrl+V is not also sent to the machine as the control character ^V
        self.assertNotIn("\x16", page.locator("#console-overlay .xterm-rows").inner_text())
        page.evaluate("navigator.clipboard.writeText('')")
        page.locator("#console-overlay .xterm-rows span", has_text="hello").first.dblclick(position={"x": 4, "y": 6})
        page.keyboard.press("Control+C")
        page.locator("#console-overlay .pp-console-state", has_text="Copied").wait_for()
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), "hello")

    def test_the_text_has_room_from_the_left_edge_and_the_text_size_can_change(self):
        page = self.connected_page()
        box = page.locator("#console-overlay .pp-console-term").bounding_box()
        rows = page.locator("#console-overlay .xterm-rows").bounding_box()
        self.assertGreaterEqual(rows["x"] - box["x"], 12)
        size = page.locator("#console-overlay .xterm-rows").evaluate("el => parseFloat(getComputedStyle(el).fontSize)")
        page.get_by_role("button", name="Bigger text").click()
        bigger = page.locator("#console-overlay .xterm-rows").evaluate("el => parseFloat(getComputedStyle(el).fontSize)")
        self.assertGreater(bigger, size)
        page.get_by_role("button", name="Smaller text").click()
        page.get_by_role("button", name="Smaller text").click()
        smaller = page.locator("#console-overlay .xterm-rows").evaluate("el => parseFloat(getComputedStyle(el).fontSize)")
        self.assertLess(smaller, size)
        # the choice is kept for the next terminal
        self.assertEqual(page.evaluate("window.localStorage.getItem('pingpoint.console.font')"), str(int(smaller)))

    def test_the_help_box_opens_once_and_then_stays_as_it_was_left(self):
        page = self.connected_page()
        hint = page.locator("#console-overlay .pp-console-hint")
        self.assertTrue(hint.evaluate("el => el.open"))  # the first console ever opened
        page.locator("#console-overlay .pp-console-bar").get_by_role("button", name="Close").click()
        page.locator("#console-overlay").wait_for(state="detached")
        self.open_ssh_button(page).click()
        page.get_by_role("button", name="Trust and continue").click() if page.get_by_role("button", name="Trust and continue").count() else None
        page.locator("#console-overlay .pp-console-hint").wait_for()
        self.assertFalse(page.locator("#console-overlay .pp-console-hint").evaluate("el => el.open"))  # not again
        page.locator("#console-overlay .pp-console-hint summary").click()  # opened by hand: it stays open next time
        self.assertEqual(page.evaluate("window.localStorage.getItem('pingpoint.console.hint')"), "open")

    def test_ctrl_z_and_the_other_control_keys_reach_the_machine(self):
        page = self.connected_page()
        page.keyboard.press("Control+Z")  # the browser's own "undo" must not take it
        page.locator("#console-overlay .xterm-rows", has_text="echo:").wait_for()  # the machine answered: the byte got there
        page.keyboard.press("Control+D")
        page.wait_for_timeout(500)
        self.assertEqual(page.locator("#console-overlay .xterm-rows").inner_text().count("echo:"), 2)

    def test_ctrl_c_with_nothing_selected_is_still_the_interrupt_key(self):
        page = self.connected_page()
        page.keyboard.press("Control+C")
        page.locator("#console-overlay .xterm-rows", has_text="echo:").wait_for()
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), "")

    def test_a_wrong_password_shows_the_reason_and_asks_again(self):
        page = self.page_signed_in()
        self.open_ssh_button(page).click()
        page.get_by_role("button", name="Trust and continue").click()
        login = page.locator("#console-overlay .pp-console-prompt")
        login.locator("input[type=password]").fill("not-the-password")
        login.get_by_role("button", name="Connect").click()
        again = page.locator("#console-overlay .pp-console-prompt .pp-console-error")
        again.wait_for()
        self.assertIn("wrong user name or password", again.inner_text())

    def test_declining_the_key_closes_the_terminal_with_nothing_sent(self):
        page = self.page_signed_in()
        self.open_ssh_button(page).click()
        page.get_by_role("button", name="Cancel").click()
        page.locator("#console-overlay .pp-console-state", has_text="not trusted").wait_for()

    def test_on_a_phone_the_cards_fit_the_screen_and_the_fields_are_easy_to_tap(self):
        page = self.page_signed_in(width=390, height=844, has_touch=True)
        self.open_ssh_button(page, phone=True).click()
        page.get_by_text("Trust this machine's SSH key?").wait_for()
        box = page.locator("#console-overlay .pp-console-prompt").bounding_box()
        self.assertGreaterEqual(box["x"], 0)
        self.assertLessEqual(box["x"] + box["width"], 390)
        page.get_by_role("button", name="Trust and continue").click()
        page.get_by_text("Sign in over SSH").wait_for()
        for selector in ("input[type=text]", "input[type=password]", "button[type=submit]"):
            self.assertGreaterEqual(page.locator("#console-overlay .pp-console-prompt " + selector).bounding_box()["height"], 43, selector)
