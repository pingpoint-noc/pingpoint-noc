"""In-browser terminal over SSH, for machines Proxmox does not run: an access point, a switch, any Linux box.

It reuses the console page, the one-use ticket and the audit trail of `api/console.py`; only the far end differs. Per machine, an
administrator turns it on with the settings `ssh_port`, `ssh_user` and `ssh_auth` ("password" or "key").

Two ways in, as the maintainer asked:
 * `key`: the NOC has one SSH key of its own (ed25519, created the first time it is needed, mode 600, outside the database). The
   public half is copied once into the machine's authorized keys; after that an administrator signed in to the NOC opens a
   terminal with no password. Whoever is a NOC administrator then has a shell there, which is why it is an explicit choice.
 * `password`: the terminal asks for the user name and the password on the page. The password goes straight to the machine: it is
   not stored, not logged and not put in the audit trail.

The first time, the NOC shows the machine's host key fingerprint and waits for a click (trust on first use). The key is then
saved in the machine's settings and checked on every connection: a changed key refuses to connect.

Frames after the WebSocket opens (all text unless noted):
    NOC to page   hostkey:<json>   the machine's key, waiting for "trust"
                  login:<json>     user and password wanted ({"user", "attempt", "error"})
                  ready            the shell is open; closed:<reason>; binary frames are the terminal output
    page to NOC   trust            the fingerprint was checked
                  l<json>          {"user", "password"}
                  i<keys> and r<cols>,<rows>, as for the Proxmox terminals
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time

from fastapi import WebSocketDisconnect

LOGGER = logging.getLogger("mini_noc.console.ssh")

USER_RE = re.compile(r"[A-Za-z0-9._-]{1,32}")
CONNECT_TIMEOUT = 10
HOST_KEY_WAIT = 90
LOGIN_WAIT = 180
MAX_LOGIN_TRIES = 3
MAX_PASSWORD_CHARS = 1024
MAX_ANSWER_CHARS = 4096  # a login is a user name and a password: a bigger frame is not one
READ_CHUNK = 16384
KEEPALIVE_SECONDS = 30
TERM_TYPE = "xterm-256color"


class SshError(Exception):
    """A problem the person should read (shown in the terminal window)."""


class AuthFailed(SshError):
    """The machine did not accept the credentials."""


def available():
    """Whether the SSH library is installed (it is a dependency, but a stripped install may lack it)."""
    try:
        import asyncssh  # noqa: F401
    except ImportError:
        return False
    return True


class SshKeyStore:
    """The NOC's own SSH key. Created on first use with mode 600; never stored in the database and never shown (only its public half)."""

    def __init__(self, path):
        self.path = str(path) if path else None
        self._lock = threading.Lock()

    @property
    def usable(self):
        return self.path is not None and available()

    def private_key(self):
        import asyncssh

        if not self.usable:
            raise SshError("the NOC has no place to keep an SSH key (set MININOC_SSH_KEY_FILE)")
        with self._lock:
            if not os.path.exists(self.path):
                self._create(asyncssh)
            if os.name != "nt" and os.stat(self.path).st_mode & 0o077:
                raise SshError("the NOC's SSH key file can be read by other users: run chmod 600 on it (or delete it and "
                               "re-authorize the new key on your machines)")
            try:
                return asyncssh.read_private_key(self.path)
            except (OSError, asyncssh.KeyImportError):
                raise SshError("the NOC's SSH key file cannot be read")

    def _create(self, asyncssh):
        """Write the key whole and only then give it its name, so that a second worker never reads half of it or overwrites it."""
        key = asyncssh.generate_private_key("ssh-ed25519", comment="pingpoint-noc")
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        temporary = os.path.join(directory, ".noc_ssh_key.%d.%s" % (os.getpid(), os.urandom(4).hex()))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(key.export_private_key())
            try:
                os.link(temporary, self.path)  # fails when another worker got there first: its key stays
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)

    def public_line(self):
        """`ssh-ed25519 AAAA... pingpoint-noc`, the line to add to a machine's authorized keys."""
        return self.private_key().export_public_key().decode("ascii").strip()


def clean_login(user, password):
    """Validate what the page sent. Returns (user, password); SshError when it is not usable."""
    if not isinstance(user, str) or not USER_RE.fullmatch(user):
        raise SshError("the user name may only have letters, digits, dot, dash and underscore (32 at most)")
    if not isinstance(password, str) or not 1 <= len(password) <= MAX_PASSWORD_CHARS:
        raise SshError("the password is empty or too long")
    return user, password


async def probe_host_key(host, port):
    """The machine's host key, got without logging in. SshError when it cannot be reached."""
    import asyncssh

    try:
        key = await asyncio.wait_for(asyncssh.get_server_host_key(host, port, config=None), CONNECT_TIMEOUT)
    except (OSError, asyncssh.Error, asyncio.TimeoutError) as exc:
        # The page gets one answer for every failure (refused, timed out, not SSH): telling them apart would let it map ports
        LOGGER.info("SSH host key probe of %s:%d failed: %s", host, port, _short(exc))
        raise SshError("Could not open an SSH connection to %s:%d" % (host, port))
    if key is None:
        raise SshError("The machine did not present an SSH host key")
    return key


def key_summary(key, host, port):
    return {"fingerprint": key.get_fingerprint(), "algorithm": key.get_algorithm(), "host": host, "port": port}


def _short(exc):
    text = str(exc) or type(exc).__name__
    return text.replace("\n", " ")[:160]


async def _connect(target, user, password, store, host_key_line):
    import asyncssh

    try:
        trusted = asyncssh.import_public_key(host_key_line)
    except (asyncssh.KeyImportError, ValueError):
        raise SshError("The saved key of this machine is damaged: forget it in Settings (Alert Tuning per Device) and connect again")
    options = dict(
        host=target["host"], port=target["port"], username=user, config=None, agent_path=None, client_keys=None,
        known_hosts=([trusted], [], [], [], [], [], []),  # only the key that was trusted; nothing from files on this machine
        connect_timeout=CONNECT_TIMEOUT, login_timeout=CONNECT_TIMEOUT * 2,
        keepalive_interval=KEEPALIVE_SECONDS, keepalive_count_max=3,
    )
    if password is None:
        options.update(client_keys=[store.private_key()], password=None, public_key_auth=True,
                       password_auth=False, kbdint_auth=False)
    else:
        options.update(password=password, public_key_auth=False)
    try:
        return await asyncssh.connect(**options)
    except asyncssh.HostKeyNotVerifiable:
        raise SshError("The machine's SSH key is not the one you trusted. If it was reinstalled, forget the saved key in "
                       "Settings (Alert Tuning per Device) and connect again; if not, someone may be impersonating it.")
    except asyncssh.PermissionDenied:
        if password is None:
            raise AuthFailed("The machine refused the NOC's SSH key: add the public key shown in Settings to its authorized keys")
        raise AuthFailed("wrong user name or password")
    except (OSError, asyncssh.Error, asyncio.TimeoutError) as exc:
        LOGGER.info("SSH connection to %s:%d failed: %s", target["host"], target["port"], _short(exc))
        raise SshError("Could not open the SSH session (the machine did not answer or refused the connection)")


class SshSession:
    """An open shell: the connection, the process with its terminal, and who it is logged in as."""

    def __init__(self, conn, process, user):
        self.conn = conn
        self.process = process
        self.user = user

    async def close(self):
        for step in (self.process.close, self.conn.close):
            try:
                step()
            except Exception:  # already closed
                pass
        try:
            await asyncio.wait_for(self.conn.wait_closed(), 3)
        except Exception:
            pass


async def _answer(websocket, timeout):
    """The page's next reply to a question. The terminal keeps sending its size ("r...") and keys ("i...") meanwhile (a phone turning
    round, a key typed with the card still open): those are dropped, never taken for an answer and never sent to the machine."""
    deadline = time.monotonic() + timeout
    while True:
        message = await asyncio.wait_for(websocket.receive_text(), max(0.01, deadline - time.monotonic()))
        if len(message) <= MAX_ANSWER_CHARS and message[:1] not in ("i", "r"):
            return message


@contextlib.asynccontextmanager
async def _discarding_input(websocket):
    """While the NOC is still connecting (up to 20 s) the page may keep sending keys and sizes: read and drop them, so that
    nothing typed before the shell exists is written to it afterwards."""
    async def drop():
        while True:
            await websocket.receive_text()

    task = asyncio.ensure_future(drop())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def open_ssh(websocket, target, *, store, save_host_key):
    """Walk the page through trusting the machine's key and logging in, then open the shell. Returns an SshSession.

    `save_host_key(line)` remembers the trusted key (blocking; it writes the machine's settings)."""
    import asyncssh

    host_key = target.get("host_key") or ""
    if not host_key:
        key = await probe_host_key(target["host"], target["port"])
        await websocket.send_text("hostkey:" + json.dumps(key_summary(key, target["host"], target["port"])))
        try:
            answer = await _answer(websocket, HOST_KEY_WAIT)
        except Exception:
            raise SshError("No answer about the machine's key, so nothing was sent to it")
        if answer != "trust":
            raise SshError("The machine's key was not trusted, so nothing was sent to it")
        host_key = key.export_public_key().decode("ascii").strip()
        await asyncio.to_thread(save_host_key, host_key)

    user, conn = target["user"], None
    if target["auth"] == "key":
        async with _discarding_input(websocket):
            conn = await _connect(target, user, None, store, host_key)
    else:
        error = ""
        for attempt in range(1, MAX_LOGIN_TRIES + 1):
            await websocket.send_text("login:" + json.dumps({"user": target["user"], "attempt": attempt, "error": error}))
            try:
                raw = await _answer(websocket, LOGIN_WAIT)
            except Exception:
                raise SshError("No login was entered")
            if not raw.startswith("l"):
                raise SshError("The page did not send a login")
            try:
                data = json.loads(raw[1:])
                user, password = clean_login(data.get("user"), data.get("password"))
            except (ValueError, AttributeError, SshError) as exc:
                error = str(exc) if isinstance(exc, SshError) else "that login could not be read"
                continue
            try:
                async with _discarding_input(websocket):
                    conn = await _connect(target, user, password, store, host_key)
                break
            except AuthFailed as exc:
                error = str(exc)
            finally:
                password = None
        if conn is None:
            raise SshError("Too many wrong logins. " + error)
    try:
        async with _discarding_input(websocket):
            process = await conn.create_process(term_type=TERM_TYPE, term_size=(80, 24), encoding=None)
    except (OSError, asyncssh.Error) as exc:
        conn.close()
        raise SshError("The machine did not give a shell: %s" % _short(exc))
    return SshSession(conn, process, user)


def _parse_size(text):
    try:
        cols, rows = (int(part) for part in text.split(","))
    except ValueError:
        return None
    return (cols, rows) if 1 <= cols <= 500 and 1 <= rows <= 300 else None


async def relay_ssh(browser, session, *, idle_seconds, max_seconds, max_frame_bytes, still_allowed=None):
    """Carry the terminal both ways until either side ends. Returns the reason, in words the page can show."""
    process = session.process
    state = {"last_input": time.monotonic(), "started": time.monotonic()}

    async def from_browser():
        while True:
            message = await browser.receive_text()
            if len(message) > max_frame_bytes:
                continue
            kind, body = message[:1], message[1:]
            if kind == "i":
                state["last_input"] = time.monotonic()
                process.stdin.write(body.encode("utf-8"))
                await process.stdin.drain()  # a paste bigger than the buffer waits here instead of piling up in memory
            elif kind == "r":
                size = _parse_size(body)
                if size is not None:
                    process.change_terminal_size(*size)

    async def from_machine():
        import asyncssh

        while True:
            try:
                data = await process.stdout.read(READ_CHUNK)
            except (asyncssh.Error, OSError):
                data = None
            if data is None:
                # The channel closed under the read: a shell that ended has said how (exit status or signal); a dropped link has not
                await asyncio.sleep(0.05)
                if process.exit_status is not None or process.exit_signal is not None:
                    return "the session ended on the machine"
                return "the connection to the machine was lost"
            if not data:
                return "the session ended on the machine"
            await browser.send_bytes(data)

    async def watch():
        step = max(0.05, min(15.0, idle_seconds / 4))
        while True:
            await asyncio.sleep(step)
            now = time.monotonic()
            if now - state["last_input"] > idle_seconds:
                return "closed after %d minutes without typing" % (idle_seconds // 60)
            if now - state["started"] > max_seconds:
                return "the session reached its time limit"
            if still_allowed is not None and not await asyncio.to_thread(still_allowed):
                return "your session ended, so the console was closed"

    tasks = [asyncio.ensure_future(coro()) for coro in (from_browser, from_machine, watch)]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    reason = "closed"
    for task in done:
        if task.cancelled():
            continue
        error = task.exception()
        if error is None:
            reason = task.result() or reason
        elif not isinstance(error, WebSocketDisconnect):
            LOGGER.warning("SSH relay ended with %s", type(error).__name__)
            reason = "the connection to the machine was lost"
    return reason
