"""The in-browser terminal: one-use tickets, who may open a console, the translation to the Proxmox protocol and its limits.

The Proxmox side is a fake that echoes what is typed (the real one was checked by hand on a PVE 9.2 host)."""

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api import console
from api.app import create_app
from storage import create_repository

NOW = 1_800_000_000
TOKEN = "tok-console"
ENV = {"MININOC_ADMIN_TOKEN": TOKEN, "MININOC_PVE_CONSOLE_TOKEN_ID": "u@pve!c", "MININOC_PVE_CONSOLE_SECRET": "s3cr3t-console"}
PAGE = {"X-PingPoint-Request": "1"}
CONFIG = '{"node_name": "pve", "token_id": "u@pve!t", "token_secret": "never-shown", "port": 8006}'


class FakeUpstream:
    """What the hypervisor's websocket looks like to the relay: send(), async iteration and close()."""

    def __init__(self):
        self.sent = []
        self.closed = False
        self._queue = None

    def _q(self):
        if self._queue is None:
            self._queue = asyncio.Queue()
        return self._queue

    async def send(self, data):
        self.sent.append(data)
        if data.startswith(b"0:"):
            payload = data.split(b":", 2)[2]
            self._q().put_nowait(None if payload == b"QUIT" else payload)  # typing QUIT ends the console on the "hypervisor"

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._q().get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self):
        self.closed = True
        self._q().put_nowait(None)


class Harness:
    def __init__(self):
        self.upstreams = []
        self.targets = []
        self.fail_with = None

    async def connector(self, target, settings):
        self.targets.append((target, settings.token_id))
        if self.fail_with:
            raise console.ConsoleError(self.fail_with)
        upstream = FakeUpstream()
        self.upstreams.append(upstream)
        return upstream, b"welcome\r\n"


class ConsoleApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        db_path = Path(self.temp_dir.name) / "t.db"
        self.repo = create_repository("sqlite", db_path)
        self.repo.init_storage()
        self.repo.ensure_device("hv", "Hypervisor", "192.0.2.10", device_type="proxmox", poll_config_json=CONFIG)
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=190, guest_type="lxc", name="box", status="running",
                                       updated_utc=NOW)
        self.repo.upsert_proxmox_guest(hypervisor_id="hv", vmid=109, guest_type="qemu", name="vm", status="running",
                                       updated_utc=NOW)
        patcher = mock.patch.dict(os.environ, ENV, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.harness = Harness()
        self.client = TestClient(create_app(db_path, clock=lambda: NOW, console_connector=self.harness.connector))
        self.admin = {"X-Admin-Token": TOKEN}

    def session(self, payload=None, headers=None):
        body = {"kind": "lxc", "hypervisor_id": "hv", "vmid": 190} if payload is None else payload
        return self.client.post("/api/console/session", json=body, headers=self.admin if headers is None else headers)

    def ticket(self, **kwargs):
        response = self.session(**kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["ticket"]

    # ---- who may ask, and for what -------------------------------------------------------------------------------------
    def test_a_session_needs_an_administrator(self):
        self.assertIn(self.session(headers={}).status_code, (401, 403))

    def test_an_administrator_gets_a_short_one_use_ticket_and_the_label(self):
        body = self.session().json()
        self.assertEqual(body["expires_in"], 30)
        self.assertEqual(body["label"], "box (container 190)")
        self.assertGreater(len(body["ticket"]), 30)

    def test_without_console_credentials_it_says_how_to_set_them_up(self):
        with mock.patch.dict(os.environ, {"MININOC_PVE_CONSOLE_SECRET": ""}):
            response = self.session()
            self.assertEqual(response.status_code, 503)
            self.assertIn("MININOC_PVE_CONSOLE_TOKEN_ID", response.json()["detail"])
            self.assertEqual(self.client.get("/api/console/status").json(), {"configured": False})
        self.assertEqual(self.client.get("/api/console/status").json(), {"configured": True})

    def test_bad_requests_are_refused(self):
        for payload in ({"kind": "vm", "hypervisor_id": "hv"}, {"kind": "lxc", "hypervisor_id": "nope", "vmid": 190},
                        {"kind": "lxc", "hypervisor_id": "hv", "vmid": 999}, {"kind": "lxc", "hypervisor_id": "hv", "vmid": 109},
                        {"kind": "lxc", "hypervisor_id": "hv"}, {}):
            self.assertEqual(self.session(payload).status_code, 400, payload)

    def test_the_list_of_consoles_has_the_shell_and_the_fresh_containers_but_not_vms(self):
        targets = self.client.get("/api/console/targets").json()["targets"]
        self.assertEqual(sorted((t["kind"], t["vmid"]) for t in targets), [("lxc", 190), ("node", None)])
        self.assertTrue(all(t["label"] and t["machine"] == "Hypervisor" for t in targets))
        with mock.patch.dict(os.environ, {"MININOC_PVE_CONSOLE_SECRET": ""}):
            self.assertEqual(self.client.get("/api/console/targets").json(), {"targets": []})

    def test_a_node_name_that_would_change_the_proxmox_url_is_refused(self):
        for bad in ("pve/../x", "pve?x=1", "pve#frag", "a b", "x" * 65):
            conn = self.repo.open_write()
            conn.execute("UPDATE devices SET poll_config_json = ? WHERE id = 'hv';", ('{"node_name": "%s"}' % bad,))
            conn.close()
            self.assertEqual(self.session(payload={"kind": "node", "hypervisor_id": "hv"}).status_code, 400, bad)

    def test_the_ticket_carries_the_fingerprint_of_the_session_that_asked(self):
        tickets = console.ConsoleTickets()
        ticket = tickets.issue("admin", {}, NOW, "fp-1")
        self.assertEqual(tickets.redeem(ticket, NOW + 1)["fingerprint"], "fp-1")

    def test_the_node_shell_is_offered_and_the_stored_api_token_is_never_used(self):
        ticket = self.ticket(payload={"kind": "node", "hypervisor_id": "hv"})
        with self.client.websocket_connect("/api/console/ws?ticket=" + ticket) as ws:
            self.assertEqual(ws.receive_text(), "ready")
        target, token_id = self.harness.targets[0]
        self.assertEqual((target["kind"], target["node"], target["host"]), ("node", "pve", "192.0.2.10"))
        self.assertEqual(token_id, "u@pve!c")  # the console token from the environment, not the poller's read-only one

    # ---- the websocket ------------------------------------------------------------------------------------------------
    def connect(self, ticket, **kwargs):
        return self.client.websocket_connect("/api/console/ws?ticket=" + ticket, **kwargs)

    def test_a_ticket_works_once(self):
        ticket = self.ticket()
        with self.connect(ticket) as ws:
            self.assertEqual(ws.receive_text(), "ready")
        with self.assertRaises(WebSocketDisconnect) as caught:
            with self.connect(ticket):
                pass
        self.assertEqual(caught.exception.code, 4401)

    def test_unknown_or_missing_tickets_and_foreign_origins_are_refused(self):
        for ticket, kwargs, code in (("nope", {}, 4401), ("", {}, 4401), (self.ticket(), {"headers": {"origin": "http://evil.example"}}, 4403)):
            with self.assertRaises(WebSocketDisconnect) as caught:
                with self.connect(ticket, **kwargs):
                    pass
            self.assertEqual(caught.exception.code, code)

    def test_the_pages_own_origin_is_accepted(self):
        with self.connect(self.ticket(), headers={"origin": "http://testserver"}) as ws:
            self.assertEqual(ws.receive_text(), "ready")

    def test_an_expired_ticket_is_refused(self):
        tickets = console.ConsoleTickets()
        ticket = tickets.issue("admin", {}, NOW)
        self.assertIsNone(tickets.redeem(ticket, NOW + console.TICKET_SECONDS))
        again = tickets.issue("admin", {}, NOW)
        self.assertEqual(tickets.redeem(again, NOW + 5)["username"], "admin")

    def test_typing_resizing_and_output_are_translated(self):
        with self.connect(self.ticket()) as ws:
            self.assertEqual(ws.receive_text(), "ready")
            self.assertEqual(ws.receive_bytes(), b"welcome\r\n")  # what arrived with Proxmox's greeting
            ws.send_text("iecho hi\r")
            self.assertEqual(ws.receive_bytes(), b"echo hi\r")  # the fake echoes it back
            ws.send_text("r120,40")
            ws.send_text("iQUIT")
            self.assertEqual(ws.receive_text(), "closed:the console was closed on the hypervisor")
        sent = self.harness.upstreams[0].sent
        self.assertIn(b"0:8:echo hi\r", sent)
        self.assertIn(b"1:120:40:", sent)
        self.assertTrue(self.harness.upstreams[0].closed)

    def test_a_nonsense_size_or_frame_is_ignored(self):
        with self.connect(self.ticket()) as ws:
            ws.receive_text(), ws.receive_bytes()
            for junk in ("r0,0", "r9999,10", "rabc", "x???", ""):
                ws.send_text(junk)
            ws.send_text("iQUIT")
            ws.receive_text()
        self.assertEqual([f for f in self.harness.upstreams[0].sent if f.startswith(b"1:")], [])

    def test_a_connection_error_is_shown_in_the_terminal(self):
        self.harness.fail_with = "Proxmox refused the console (500). The machine must be running."
        with self.connect(self.ticket()) as ws:
            self.assertEqual(ws.receive_text(), "closed:Proxmox refused the console (500). The machine must be running.")

    def test_a_fifth_console_for_one_person_is_refused(self):
        tickets = [self.ticket() for _ in range(5)]
        sockets = []
        try:
            for ticket in tickets[:4]:
                ws = self.connect(ticket)
                sockets.append(ws)
                ws.__enter__()
                self.assertEqual(ws.receive_text(), "ready")
            with self.assertRaises(WebSocketDisconnect) as caught:
                with self.connect(tickets[4]):
                    pass
            self.assertEqual(caught.exception.code, 4429)
        finally:
            for ws in sockets:
                ws.__exit__(None, None, None)
        with self.connect(self.ticket()) as ws:  # a place is free again
            self.assertEqual(ws.receive_text(), "ready")

    def test_opening_and_closing_are_audited_without_what_was_typed(self):
        with self.connect(self.ticket()) as ws:
            ws.receive_text(), ws.receive_bytes()
            ws.send_text("iSECRET-PASSWORD\r")
            ws.receive_bytes()
        for _ in range(50):  # the server notes the close a moment after the page has gone
            entries = self.repo.list_settings_audit(10)
            if "console.close" in [e["action"] for e in entries]:
                break
            time.sleep(0.1)
        actions = [e["action"] for e in entries]
        self.assertIn("console.open", actions)
        self.assertIn("console.close", actions)
        self.assertNotIn("SECRET-PASSWORD", str(entries))
        self.assertNotIn("s3cr3t-console", str(entries))

    def test_topology_and_device_detail_say_which_machines_have_a_terminal(self):
        self.repo.ensure_device("box", "Box", "192.0.2.50", device_type="linux")
        self.repo.link_proxmox_guest("hv", 190, "box")
        nodes = {n["id"]: n for n in self.client.get("/api/topology").json()["nodes"]}
        self.assertEqual(nodes["hv"]["console"]["kind"], "node")
        self.assertEqual((nodes["box"]["console"]["kind"], nodes["box"]["console"]["vmid"]), ("lxc", 190))
        self.assertEqual(self.client.get("/api/devices/box").json()["console"]["label"], "Box (container 190)")
        self.repo.ensure_device("plain", "Plain", "192.0.2.99", device_type="linux")
        self.assertIsNone(self.client.get("/api/devices/plain").json()["console"])


class RelayTest(unittest.TestCase):
    """The relay on its own, with a browser stand-in, for the timers that are too slow to wait for in a full test."""

    class Browser:
        def __init__(self):
            self.sent = []
            self.incoming = asyncio.Queue()

        async def send_bytes(self, data):
            self.sent.append(data)

        async def receive_text(self):
            return await self.incoming.get()

    def run_relay(self, **kwargs):
        async def go():
            browser, upstream = self.Browser(), FakeUpstream()
            reason = await console.relay(browser, upstream, b"", **kwargs)
            return reason, browser, upstream

        return asyncio.run(go())

    def test_a_console_nobody_types_in_is_closed(self):
        reason, _browser, _upstream = self.run_relay(idle_seconds=0.2, keepalive_seconds=0.05)
        self.assertIn("without typing", reason)

    def test_the_session_has_a_time_limit(self):
        reason, _browser, _upstream = self.run_relay(max_seconds=0.2, idle_seconds=100, keepalive_seconds=0.05)
        self.assertIn("time limit", reason)

    def test_a_keepalive_goes_to_the_hypervisor_while_the_console_is_open(self):
        reason, _browser, upstream = self.run_relay(idle_seconds=0.4, keepalive_seconds=0.1)
        self.assertIn(b"2", upstream.sent)

    def test_a_console_is_closed_when_the_session_that_opened_it_ends(self):
        reason, _browser, _upstream = self.run_relay(idle_seconds=100, keepalive_seconds=0.05, still_allowed=lambda: False)
        self.assertIn("session ended", reason)

    def test_a_console_stays_open_while_the_session_is_valid(self):
        reason, _browser, _upstream = self.run_relay(idle_seconds=0.3, keepalive_seconds=0.05, still_allowed=lambda: True)
        self.assertIn("without typing", reason)

    def test_long_pastes_are_split_into_small_frames_and_counted_in_bytes(self):
        frames = console.frame_input("é" * 1500)  # 3000 bytes
        self.assertTrue(all(len(f.split(b":", 2)[2]) <= console.INPUT_CHUNK_BYTES for f in frames))
        self.assertEqual(sum(int(f.split(b":")[1]) for f in frames), 3000)
        self.assertEqual(console.frame_input("a"), [b"0:1:a"])
        self.assertEqual(console.frame_resize("80,24"), b"1:80:24:")
        self.assertIsNone(console.frame_resize("0,24"))


if __name__ == "__main__":
    unittest.main()
