"""Browser test: the in-browser terminal against a fake Proxmox (the real one was checked by hand on a PVE 9.2 host).

It starts its own in-process server so that the console connector can be the fake from tests/test_console.py. The Content-Security-
Policy is applied (BYPASS_CSP is off): the page must be allowed to open its WebSocket with `connect-src 'self'`. Playwright's
wait_for_function(str) uses eval(), which that policy forbids, so this file waits on locators only."""

import asyncio
import os
import struct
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
from tests.test_console import CONFIG, ENV, FakeUpstream, Harness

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


class VncUpstream(FakeUpstream):
    """A small RFB 3.8 server for the browser's real noVNC client."""

    def __init__(self):
        super().__init__()
        self.loop = asyncio.get_running_loop()
        self.frame_sent = False
        self._q().put_nowait(b"RFB 003.008\n")

    async def send(self, data):
        self.sent.append(data)
        if len(self.sent) == 1:  # version exchanged, offer the None security type
            self._q().put_nowait(b"\x01\x01")
        elif len(self.sent) == 2:  # security type selected, announce success
            self._q().put_nowait(bytes(4))
        elif len(self.sent) == 3:
            pixel_format = struct.pack(">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            name = b"Demo VM"
            self._q().put_nowait(struct.pack(">HH", 640, 480) + pixel_format + struct.pack(">I", len(name)) + name)
        elif data[:1] == b"\x03" and not self.frame_sent:
            self.frame_sent = True
            # One white tile at the origin lets the test verify a decoded framebuffer update.
            rectangle = struct.pack(">HHHHi", 0, 0, 8, 8, 0)
            self._q().put_nowait(b"\x00\x00\x00\x01" + rectangle + b"\xff" * (8 * 8 * 4))

    def keys(self):
        return [
            struct.unpack_from(">I", frame, 4)[0]
            for frame in self.sent if len(frame) == 8 and frame[:2] == b"\x04\x01"
        ]

    def disconnect(self):
        self.loop.call_soon_threadsafe(self._q().put_nowait, None)


class BrowserHarness(Harness):
    async def connector(self, target, settings):
        if target["kind"] != "vm":
            return await super().connector(target, settings)
        self.targets.append((target, settings.token_id))
        upstream = VncUpstream()
        self.upstreams.append(upstream)
        return upstream, b"", {"vnc_password": "fixture"}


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
        repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=109, guest_type="qemu", name="Demo VM",
                                  status="running", ip_addresses="", updated_utc=int(time.time()))
        repo.create_user(USERNAME, auth.hash_password(PASSWORD), "admin", int(time.time()))
        patcher = mock.patch.dict(os.environ, ENV, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.harness = BrowserHarness()
        self.live = LiveApp(db_path, self.harness.connector)
        self.live.start()
        self.addCleanup(self.live.stop)

    def page_signed_in(self, width=1400, height=900, has_touch=False):
        """Signed in at desktop size (the sign-in form is behind the tab bar), then resized: the session is a cookie."""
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
        page = self.page_signed_in(width=390, height=844, has_touch=True)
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
        # clear of the alert badge that hangs on the top border (it reaches 7.5 px into the card): at least 4 px of air
        drop = page.evaluate("""() => {
          const g = document.querySelector('.topo-node[data-node-id="hv"]');
          const card = g.querySelector('.topo-node-card').getBoundingClientRect();
          const term = g.querySelector('.topo-node-term rect').getBoundingClientRect();
          return (term.top - card.top) * 84 / card.height;
        }""")
        self.assertGreaterEqual(drop, 11.5)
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

    def test_middle_click_opens_a_terminal_from_the_drawer_and_map_and_a_vm_from_the_list(self):
        page = self.page_signed_in()
        open_topology(page)
        host = page.locator('.topo-node[data-node-id="hv"]')
        host.click()
        with page.context.expect_page() as opened:
            page.locator("#drawer-terminal .web-link-open").click(button="middle")
        opened.value.get_by_text("Connected", exact=True).wait_for()
        opened.value.close()
        page.locator("#drawer-close-btn").click()
        with page.context.expect_page() as opened:
            host.locator(".topo-node-term").click(button="middle")
        opened.value.get_by_text("Connected", exact=True).wait_for()
        opened.value.close()
        page.locator('[data-topo-view="list"]').click()
        with page.context.expect_page() as opened:
            page.locator(".topo-row-term", has_text="GUI").click(button="middle")
        opened.value.get_by_text("Connected", exact=True).wait_for()
        self.assertIn("Demo VM (VM 109)", opened.value.title())
        self.assertEqual([target["kind"] for target, _ in self.harness.targets], ["node", "node", "vm"])
        self.assertFalse(page.locator("#console-overlay").is_visible())

    def test_mobile_vm_keys_fit_and_reconnect(self):
        page = self.page_signed_in(width=390, height=844, has_touch=True)
        page.goto(self.live.base_url + "/static/console.html?kind=vm&hv=hv&vmid=109&label=Demo+VM")
        connected = page.get_by_text("Connected", exact=True)
        connected.wait_for()
        canvas = page.locator(".pp-console-screen canvas")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pixel = canvas.evaluate("el => Array.from(el.getContext('2d').getImageData(1, 1, 1, 1).data)")
            if pixel[:3] == [255, 255, 255]:
                break
            page.wait_for_timeout(30)
        self.assertEqual(pixel[:3], [255, 255, 255])
        fit = page.get_by_role("button", name="Fit to window: on")
        fit.click()
        self.assertEqual(page.get_by_role("button", name="Fit to window: off").get_attribute("aria-pressed"), "false")
        page.get_by_role("button", name="Keyboard", exact=True).click()
        typing = page.get_by_label("Keyboard input for the screen")
        self.assertTrue(typing.evaluate("element => document.activeElement === element"))
        typing.evaluate("""element => {
            element.dispatchEvent(new CompositionEvent('compositionstart'));
            element.value = '\u6f22';
            element.dispatchEvent(new InputEvent('input', {isComposing: true}));
            element.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true}));
            element.dispatchEvent(new CompositionEvent('compositionend', {data: '\u6f22'}));
            element.dispatchEvent(new InputEvent('beforeinput', {inputType: 'deleteContentBackward', cancelable: true}));
        }""")
        page.get_by_role("button", name="Enter", exact=True).click()
        upstream = self.harness.upstreams[0]
        deadline = time.monotonic() + 5
        while len(upstream.keys()) < 3 and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        self.assertEqual(upstream.keys(), [0x01006F22, 0xFF08, 0xFF0D])
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.get_by_role("button", name="Ctrl+Alt+Del", exact=True).click()
        upstream.disconnect()
        reconnect = page.get_by_role("button", name="Reconnect", exact=True)
        reconnect.wait_for()
        self.assertEqual(upstream.keys(), [0x01006F22, 0xFF08, 0xFF0D])
        reconnect.click()
        connected.wait_for()
        self.assertEqual(len(self.harness.upstreams), 2)

    def test_vm_screen_paste_types_the_clipboard_and_explains_a_refusal(self):
        page = self.page_signed_in()
        page.add_init_script(
            "window.__clip = 'aB\\r\\n1'; window.__clipDenied = false;"
            "Object.defineProperty(navigator, 'clipboard', {value: {readText: () =>"
            " window.__clipDenied ? Promise.reject(new Error('denied')) : Promise.resolve(window.__clip)}});"
        )
        page.goto(self.live.base_url + "/static/console.html?kind=vm&hv=hv&vmid=109&label=Demo+VM")
        page.get_by_text("Connected", exact=True).wait_for()
        upstream = self.harness.upstreams[0]
        expected = [0x61, 0x42, 0xFF0D, 0x31]

        modifiers = {0xFFE3, 0xFFE1, 0xFFE9}  # noVNC reports Ctrl, Shift and Alt going down; the shortcut lets go of them again

        def typed():
            return [key for key in upstream.keys() if key not in modifiers]

        def wait_for_keys(count):
            deadline = time.monotonic() + 5
            while len(typed()) < count and time.monotonic() < deadline:
                page.wait_for_timeout(20)

        page.get_by_role("button", name="Paste", exact=True).click()
        wait_for_keys(4)
        self.assertEqual(typed(), expected)
        page.get_by_text("Pasted", exact=True).wait_for()
        # Ctrl+V and Ctrl+Shift+V on the screen do the same (the machine's own clipboard is not shared)
        page.locator(".pp-console-screen canvas").focus()
        page.keyboard.press("Control+V")
        wait_for_keys(8)
        self.assertEqual(typed(), expected + expected)
        page.get_by_text("Pasted", exact=True).wait_for()
        page.keyboard.press("Control+Shift+V")
        wait_for_keys(12)
        self.assertEqual(typed(), expected * 3)
        page.get_by_text("Pasted", exact=True).wait_for()
        # Ctrl+Alt+V sends the key itself to the machine instead of pasting
        page.keyboard.press("Control+Alt+V")
        wait_for_keys(13)
        self.assertEqual(typed(), expected * 3 + [0x76])
        # a refused clipboard says so and moves to the Keyboard box, where pasting works
        page.evaluate("window.__clipDenied = true")
        page.get_by_role("button", name="Paste", exact=True).click()
        page.get_by_text("The browser did not allow reading the clipboard", exact=False).wait_for()
        typing = page.get_by_label("Keyboard input for the screen")
        self.assertTrue(typing.evaluate("element => document.activeElement === element"))
        self.assertEqual(typed(), expected * 3 + [0x76])

    def test_closing_while_the_session_request_is_pending_never_opens_a_socket(self):
        page = self.page_signed_in()
        for kind in ("node", "vm"):
            with self.subTest(kind=kind):
                held = []
                page.route("**/api/console/session", lambda route: held.append(route))
                page.evaluate("(kind) => PingPointConsole.openOverlay({kind, hypervisor_id: 'hv', vmid: kind === 'vm' ? 109 : null})", kind)
                self.assertTrue(page.locator("#console-overlay").is_visible())
                deadline = time.monotonic() + 5
                while not held and time.monotonic() < deadline:
                    page.wait_for_timeout(20)
                self.assertEqual(len(held), 1)
                page.locator("#console-overlay").get_by_role("button", name="Close", exact=True).click()
                page.locator("#console-overlay").wait_for(state="detached")
                with page.expect_response("**/api/console/session") as response:
                    held[0].continue_()
                self.assertEqual(response.value.status, 200)
                page.wait_for_timeout(300)
                self.assertEqual(self.harness.targets, [])
                page.unroute("**/api/console/session")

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
