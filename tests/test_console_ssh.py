"""The in-browser terminal over SSH: trust on first use, password and key logins, a changed host key, and what is never stored.

The machine is a real SSH server (asyncssh) on 127.0.0.1 in its own thread, so the NOC's client, the host key checks and the
terminal relay run for real; only the browser is a test client."""

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import asyncssh
from fastapi.testclient import TestClient

from api import ssh_console
from api.app import create_app
from storage import create_repository

NOW = 1_800_000_000
TOKEN = "tok-ssh"
PASSWORD = "pw-of-the-machine"
ENV = {"MININOC_ADMIN_TOKEN": TOKEN, "MININOC_PVE_CONSOLE_TOKEN_ID": "", "MININOC_PVE_CONSOLE_SECRET": "", "MININOC_SSH_KEY_FILE": ""}


class FakeMachine:
    """An SSH server that greets, echoes what is typed and ends on `exit`."""

    def __init__(self, authorized_key_line=None):
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.authorized = authorized_key_line
        self.port = None
        self.sizes = []
        self._ready = threading.Event()
        self._loop = None
        self._server = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("the fake SSH machine did not start")
        return self

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        machine = self

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                return username == "admin" and password == PASSWORD

        async def handle(process):
            process.stdout.write(b"hello from the machine\r\n")
            while True:
                try:
                    data = await process.stdin.read(1024)
                except asyncssh.TerminalSizeChanged as size:  # a server must catch this in its read loop
                    machine.sizes.append((size.width, size.height))
                    continue
                if not data or data.strip() == b"exit":
                    break
                process.stdout.write(b"echo:" + data)
            process.exit(0)

        async def start():
            options = {"server_host_keys": [self.host_key], "process_factory": handle, "encoding": None, "line_editor": False}
            if self.authorized:
                options["authorized_client_keys"] = asyncssh.import_authorized_keys(self.authorized)
            self._server = await asyncssh.create_server(Server, "127.0.0.1", 0, **options)
            self.port = self._server.sockets[0].getsockname()[1]
            self._ready.set()

        self._loop.run_until_complete(start())
        self._loop.run_forever()

    def stop(self):
        async def shutdown():
            self._server.close()
            await self._server.wait_closed()
            for task in asyncio.all_tasks():
                if task is not asyncio.current_task():
                    task.cancel()
            await asyncio.sleep(0)
            self._loop.stop()
        asyncio.run_coroutine_threadsafe(shutdown(), self._loop)
        self._thread.join(5)

    @property
    def host_key_line(self):
        return self.host_key.export_public_key().decode("ascii").strip()


class SshConsoleTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "t.db"
        self.repo = create_repository("sqlite", self.db_path)
        self.repo.init_storage()
        patcher = mock.patch.dict(os.environ, ENV, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(self.db_path, clock=lambda: NOW))
        self.admin = {"X-Admin-Token": TOKEN, "X-PingPoint-Request": "1"}

    def machine(self, **kwargs):
        machine = FakeMachine(**kwargs).start()
        self.addCleanup(machine.stop)
        return machine

    def enable(self, machine, auth="password", host_key=None, user="admin"):
        self.repo.ensure_device("ap", "Access point", "127.0.0.1", device_type="ap", has_snmp=0)
        values = {"ssh_port": str(machine.port), "ssh_user": user, "ssh_auth": auth}
        if host_key:
            values["ssh_host_key"] = host_key
        self.repo.set_device_settings("ap", values, NOW)

    def ticket(self, headers=None):
        response = self.client.post("/api/console/session", json={"kind": "ssh", "device_id": "ap"},
                                    headers=self.admin if headers is None else headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["ticket"]

    def connect(self):
        return self.client.websocket_connect("/api/console/ws?ticket=" + self.ticket())

    def audit_text(self):
        return str(self.repo.list_settings_audit(20))

    # ---- who may open one, and when it is offered -----------------------------------------------------------------------
    def test_a_machine_without_ssh_turned_on_has_no_terminal_and_cannot_be_asked_for_one(self):
        self.repo.ensure_device("ap", "Access point", "127.0.0.1", device_type="ap", has_snmp=0)
        self.assertIsNone(self.client.get("/api/devices/ap").json()["console"])
        response = self.client.post("/api/console/session", json={"kind": "ssh", "device_id": "ap"}, headers=self.admin)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/console/targets").json(), {"targets": []})

    def test_it_is_offered_once_turned_on_and_only_an_administrator_can_open_it(self):
        self.enable(self.machine())
        console = self.client.get("/api/devices/ap").json()["console"]
        self.assertEqual((console["kind"], console["device_id"], console["label"]), ("ssh", "ap", "Access point (SSH)"))
        targets = self.client.get("/api/console/targets").json()["targets"]
        self.assertEqual([(t["kind"], t["machine"]) for t in targets], [("ssh", "Access point")])
        self.assertEqual(self.client.get("/api/console/status").json(), {"configured": False, "ssh": True})
        denied = self.client.post("/api/console/session", json={"kind": "ssh", "device_id": "ap"}, headers={})
        self.assertIn(denied.status_code, (401, 403))

    def test_the_ssh_settings_are_validated_and_a_host_key_can_only_be_forgotten(self):
        self.repo.ensure_device("ap", "Access point", "127.0.0.1", device_type="ap", has_snmp=0)

        def put(payload):
            return self.client.put("/api/devices/ap/settings", json=payload, headers=self.admin)

        for bad in ({"ssh_port": "0"}, {"ssh_port": "70000"}, {"ssh_port": "abc"}, {"ssh_user": "a b"}, {"ssh_user": "x" * 40},
                    {"ssh_auth": "telnet"}, {"ssh_host_key": "ssh-ed25519 AAAA"}):
            self.assertEqual(put(bad).status_code, 400, bad)
        good = put({"ssh_port": "2222", "ssh_user": "root", "ssh_auth": "key"})
        self.assertEqual(good.status_code, 200, good.text)
        self.assertEqual(good.json()["overrides"]["ssh_port"], "2222")
        self.repo.set_device_settings("ap", {"ssh_host_key": "ssh-ed25519 AAAA"}, NOW)
        self.assertEqual(put({"ssh_host_key": None}).status_code, 200)
        self.assertNotIn("ssh_host_key", self.repo.get_device_settings("ap"))

    # ---- the terminal ------------------------------------------------------------------------------------------------------
    def test_first_use_shows_the_fingerprint_then_asks_for_the_login_and_opens_a_shell(self):
        machine = self.machine()
        self.enable(machine)
        with self.connect() as ws:
            first = ws.receive_text()
            self.assertTrue(first.startswith("hostkey:"), first)
            info = json.loads(first[8:])
            self.assertEqual(info["fingerprint"], machine.host_key.get_fingerprint())
            self.assertTrue(info["fingerprint"].startswith("SHA256:"))
            ws.send_text("trust")
            login = ws.receive_text()
            self.assertEqual(json.loads(login[6:])["user"], "admin")
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            self.assertEqual(ws.receive_text(), "ready")
            self.assertIn(b"hello from the machine", ws.receive_bytes())
            ws.send_text("ihi\r")
            self.assertIn(b"echo:hi", ws.receive_bytes())
            ws.send_text("r120,40")  # a resize is accepted
            ws.send_text("iexit\r")
            self.assertTrue(ws.receive_text().startswith("closed:the session ended"))
        self.assertEqual(machine.sizes, [(120, 40)])  # the resize reached the machine
        self.assertEqual(self.repo.get_device_settings("ap")["ssh_host_key"], machine.host_key_line)

    def test_sizes_and_keys_sent_while_a_question_is_open_are_dropped_not_taken_as_the_answer(self):
        machine = self.machine()
        self.enable(machine)
        with self.connect() as ws:
            self.assertTrue(ws.receive_text().startswith("hostkey:"))
            ws.send_text("r80,24")  # a phone turning round
            ws.send_text("itop-secret typed in the wrong place\r")
            ws.send_text("trust")
            self.assertTrue(ws.receive_text().startswith("login:"))
            ws.send_text("r100,30")
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            self.assertEqual(ws.receive_text(), "ready")
            ws.receive_bytes()
            ws.send_text("iexit\r")
        self.assertNotIn("top-secret", str(self.audit_text()))

    def test_with_the_key_already_trusted_it_goes_straight_to_the_login(self):
        machine = self.machine()
        self.enable(machine, host_key=machine.host_key_line)
        with self.connect() as ws:
            self.assertTrue(ws.receive_text().startswith("login:"))

    def test_a_wrong_password_asks_again_and_three_failures_end_the_attempt(self):
        machine = self.machine()
        self.enable(machine, host_key=machine.host_key_line)
        with self.connect() as ws:
            for attempt in (1, 2, 3):
                login = json.loads(ws.receive_text()[6:])
                self.assertEqual(login["attempt"], attempt)
                self.assertEqual(login["error"], "" if attempt == 1 else "wrong user name or password")
                ws.send_text("l" + json.dumps({"user": "admin", "password": "nope"}))
            self.assertTrue(ws.receive_text().startswith("closed:Too many wrong logins"))

    def test_a_changed_host_key_is_refused_before_the_password_is_sent(self):
        machine = self.machine()
        other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode("ascii").strip()
        self.enable(machine, host_key=other)
        with self.connect() as ws:
            ws.receive_text()  # login prompt
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            # a key that is not the trusted one is not "a wrong password": the session ends and says where to forget the key
            message = ws.receive_text()
            self.assertTrue(message.startswith("closed:"), message)
            self.assertIn("not the one you trusted", message)
            self.assertIn("Settings", message)

    def test_a_damaged_saved_host_key_says_to_forget_it(self):
        machine = self.machine()
        self.enable(machine, host_key="ssh-ed25519 AAAAnot-a-key")
        with self.connect() as ws:
            ws.receive_text()  # login prompt
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            message = ws.receive_text()
            self.assertTrue(message.startswith("closed:"), message)
            self.assertIn("damaged", message)
            self.assertIn("forget it", message)

    def test_a_frame_that_is_too_big_to_be_a_login_is_ignored(self):
        machine = self.machine()
        self.enable(machine, host_key=machine.host_key_line)
        with self.connect() as ws:
            self.assertTrue(ws.receive_text().startswith("login:"))
            ws.send_text("l" + json.dumps({"user": "admin", "password": "x" * 5000}))
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            self.assertEqual(ws.receive_text(), "ready")  # the first one was never taken for a login attempt
            ws.receive_bytes()
            ws.send_text("iexit\r")

    def test_keys_typed_while_the_noc_is_still_connecting_never_reach_the_machine(self):
        machine = self.machine()
        self.enable(machine, host_key=machine.host_key_line)
        with self.connect() as ws:
            ws.receive_text()
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            ws.send_text("ityped-before-the-shell-existed\r")
            self.assertEqual(ws.receive_text(), "ready")
            self.assertIn(b"hello from the machine", ws.receive_bytes())
            ws.send_text("ihi\r")
            data = b""
            while b"echo:hi" not in data:
                data += ws.receive_bytes()
            self.assertNotIn(b"typed-before", data)
            ws.send_text("iexit\r")

    def test_the_key_file_is_made_whole_and_a_readable_one_is_refused(self):
        path = Path(self.temp_dir.name) / "own_key"
        first = ssh_console.SshKeyStore(str(path)).private_key()
        self.assertEqual([p.name for p in Path(self.temp_dir.name).glob(".noc_ssh_key.*")], [])  # no temporary file left behind
        again = ssh_console.SshKeyStore(str(path)).private_key()
        self.assertEqual(first.export_public_key(), again.export_public_key())
        if os.name != "nt":
            os.chmod(path, 0o644)
            with self.assertRaises(ssh_console.SshError):
                ssh_console.SshKeyStore(str(path)).private_key()

    def test_declining_the_key_sends_nothing_to_the_machine(self):
        machine = self.machine()
        self.enable(machine)
        with self.connect() as ws:
            ws.receive_text()
            ws.send_text("nope")
            self.assertTrue(ws.receive_text().startswith("closed:The machine's key was not trusted"))
        self.assertNotIn("ssh_host_key", self.repo.get_device_settings("ap"))

    def test_the_nocs_own_key_logs_in_with_nothing_typed(self):
        public = self.client.get("/api/console/ssh-key", headers=self.admin).json()["public_key"]
        self.assertTrue(public.startswith("ssh-ed25519 "))
        self.assertEqual(self.client.get("/api/console/ssh-key", headers=self.admin).json()["public_key"], public)  # stable
        machine = self.machine(authorized_key_line=public)
        self.enable(machine, auth="key", host_key=machine.host_key_line, user="whoever")
        with self.connect() as ws:
            self.assertEqual(ws.receive_text(), "ready")
            self.assertIn(b"hello from the machine", ws.receive_bytes())
            ws.send_text("iexit\r")
        self.assertTrue((Path(self.temp_dir.name) / "noc_ssh_key").exists())

    def test_a_key_the_machine_does_not_know_is_explained(self):
        machine = self.machine(authorized_key_line=asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode("ascii"))
        self.enable(machine, auth="key", host_key=machine.host_key_line)
        with self.connect() as ws:
            self.assertIn("refused the NOC's SSH key", ws.receive_text())

    def test_the_public_key_is_for_administrators_only(self):
        self.assertIn(self.client.get("/api/console/ssh-key").status_code, (401, 403))

    def test_passwords_never_reach_the_audit_trail(self):
        machine = self.machine()
        self.enable(machine)
        with self.connect() as ws:
            ws.receive_text()
            ws.send_text("trust")
            ws.receive_text()
            ws.send_text("l" + json.dumps({"user": "admin", "password": PASSWORD}))
            ws.receive_text(), ws.receive_bytes()
            ws.send_text("itop-secret-typed\r")
            ws.receive_bytes()
        for _ in range(50):
            entries = self.repo.list_settings_audit(20)
            if "console.close" in [e["action"] for e in entries]:
                break
            time.sleep(0.1)
        actions = [e["action"] for e in entries]
        self.assertIn("console.ssh_trust", actions)
        self.assertIn("console.open", actions)
        self.assertNotIn(PASSWORD, str(entries))
        self.assertNotIn("top-secret-typed", str(entries))
        self.assertIn("as admin", str(entries))


class SshHelpersTest(unittest.TestCase):
    def test_login_values_are_checked(self):
        self.assertEqual(ssh_console.clean_login("root", "x"), ("root", "x"))
        for user, password in (("a b", "x"), ("", "x"), ("root", ""), ("root", "x" * 2000), (None, "x"), ("root", 5)):
            with self.assertRaises(ssh_console.SshError):
                ssh_console.clean_login(user, password)

    def test_without_a_place_for_it_there_is_no_nocs_key(self):
        store = ssh_console.SshKeyStore(None)
        self.assertFalse(store.usable)
        with self.assertRaises(ssh_console.SshError):
            store.public_line()


if __name__ == "__main__":
    unittest.main()
