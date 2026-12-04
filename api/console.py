"""In-browser terminal: the NOC relays a browser WebSocket to the Proxmox console of a container or of the hypervisor's shell.

Why the Proxmox API and not SSH: the NOC keeps no private key that opens every machine, a container's console works with no
network or SSH server inside it, and what the NOC holds is one API token that can only open consoles. (Verified on PVE 9.2:
`termproxy` and `vncwebsocket` accept an API token with the VM.Console and Sys.Console privileges.)

Flow
 1. The page asks `POST /api/console/session` (administrators only, with the page's own header) and gets a one-use ticket that
    lives 30 seconds and is tied to the person who asked.
 2. The page opens `WS /api/console/ws?ticket=...`. The NOC redeems the ticket, asks Proxmox for a terminal proxy (`termproxy`),
    opens its `vncwebsocket`, sends `<user>:<ticket>\\n` and waits for `OK`.
 3. From then on it only translates. Browser to NOC: text frames, `i<keys>` for input and `r<cols>,<rows>` for a resize.
    NOC to browser: binary frames with the terminal output, and the text frames `ready` and `closed:<reason>`.
    NOC to Proxmox: `0:<length>:<data>` for input, `1:<cols>:<rows>:` for a resize and `2` as a keep-alive.

Nothing typed or shown is stored or logged; the audit trail records who opened which console and for how long.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import ssl
import threading
import time
import urllib.parse
import urllib.request

from fastapi import Body, Header, HTTPException, WebSocket, WebSocketDisconnect

from api import auth, ssh_console

LOGGER = logging.getLogger("mini_noc.console")

TICKET_SECONDS = 30
MAX_PENDING_TICKETS = 64
MAX_PER_USER = 4
MAX_TOTAL = 16
IDLE_SECONDS = 30 * 60
MAX_SESSION_SECONDS = 8 * 3600
KEEPALIVE_SECONDS = 25
INPUT_CHUNK_BYTES = 1024
MAX_FRAME_BYTES = 64 * 1024
CONNECT_TIMEOUT = 10
KINDS = ("lxc", "node", "vm", "ssh")


class ConsoleError(Exception):
    """A problem the person should read (shown in the terminal window)."""


class ConsoleSettings:
    """The console credentials: an API token that can only open consoles, kept in the environment (never in the database)."""

    def __init__(self, environ=None):
        env = os.environ if environ is None else environ
        self.token_id = env.get("MININOC_PVE_CONSOLE_TOKEN_ID", "").strip()
        self.secret = env.get("MININOC_PVE_CONSOLE_SECRET", "").strip()
        self.verify_tls = env.get("MININOC_PVE_CONSOLE_VERIFY_TLS", "").strip().lower() in ("1", "true", "yes", "on")
        self.ca_file = (env.get("MININOC_PVE_CONSOLE_CA_FILE", "") or env.get("MININOC_PVE_CA_FILE", "")).strip()
        if self.ca_file:
            self.verify_tls = True  # naming the CA is how the certificate gets checked

    @property
    def configured(self):
        return bool(self.token_id and self.secret)


# ---- What a terminal can open ---------------------------------------------------------------------------------------------

def target_for_device(repo, device, settings=None):
    """The console a machine offers, or None: a hypervisor offers its own shell, a monitored container its console, and any
    other machine an SSH terminal when an administrator turned it on for it (`settings`: its per-device settings, if known)."""
    if device.get("device_type") == "proxmox" and device.get("status", "active") == "active":
        return {"kind": "node", "hypervisor_id": device["id"], "vmid": None,
                "label": "%s (shell)" % (device.get("name") or device["id"])}
    guest = repo.find_proxmox_guest_by_matched_device(device["id"])
    if guest is not None:
        return target_for_guest(dict(guest, name=device.get("name") or device["id"]))
    if settings is None:
        settings = repo.get_device_settings(device["id"])
    return ssh_target_for_device(device, settings)


def ssh_target_for_device(device, settings):
    """What the page needs to offer an SSH terminal on this machine (no secret), or None when it was not turned on."""
    if not settings or not settings.get("ssh_port") or not device.get("ip") or device.get("status", "active") != "active":
        return None
    return {"kind": "ssh", "hypervisor_id": None, "device_id": device["id"], "vmid": None,
            "label": "%s (SSH)" % (device.get("name") or device["id"])}


def target_for_guest(guest):
    """The console of a guest: the text console of a container, the screen (VNC) of a VM. Works for a machine nothing monitors
    yet too (an item of list_new_guests)."""
    if guest.get("guest_type") == "lxc":
        return {"kind": "lxc", "hypervisor_id": guest["hypervisor_id"], "vmid": int(guest["vmid"]),
                "label": "%s (container %d)" % (guest["name"], int(guest["vmid"]))}
    if guest.get("guest_type") == "qemu":
        return {"kind": "vm", "hypervisor_id": guest["hypervisor_id"], "vmid": int(guest["vmid"]),
                "label": "%s (VM %d)" % (guest["name"], int(guest["vmid"]))}
    return None


def list_targets(repo, now_ts):
    """Every console the NOC could open right now: each active hypervisor's shell and each container it reported lately.
    Feeds the quick launchers (the command palette) so a terminal is a few keystrokes away."""
    targets = []
    all_settings = repo.get_device_settings()
    for device in repo.list_inventory_devices():
        if device.get("device_type") != "proxmox":
            ssh = ssh_target_for_device(device, all_settings.get(device["id"]))
            if ssh is not None and repo.find_proxmox_guest_by_matched_device(device["id"]) is None:
                targets.append(dict(ssh, machine=device.get("name") or device["id"]))
            continue
        if device.get("status") != "active":
            continue
        node = target_for_device(repo, device)
        if node is not None:
            targets.append(dict(node, machine=device.get("name") or device["id"]))
        for guest in repo.list_proxmox_guests(device["id"]):
            if now_ts - int(guest.get("updated_utc") or 0) > 600:
                continue  # gone from the hypervisor
            target = target_for_guest({"hypervisor_id": device["id"], "vmid": guest["vmid"], "guest_type": guest["guest_type"],
                                       "name": guest["name"]})
            if target is not None:
                targets.append(dict(target, machine=device.get("name") or device["id"], running=guest.get("status") == "running"))
    return targets


def resolve_ssh_target(repo, device_id):
    """An SSH terminal on a monitored machine: its address, port, user and the host key saved for it. ValueError for a bad request."""
    device = repo.get_device_status(str(device_id or ""))
    if device is None or device.get("status") != "active" or not device.get("ip"):
        raise ValueError("unknown machine")
    settings = repo.get_device_settings(device["id"])
    try:
        port = int(settings.get("ssh_port") or 0)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("SSH is not turned on for this machine (Settings, Alert Tuning per Device)")
    user = settings.get("ssh_user") or "root"
    auth_mode = settings.get("ssh_auth") or "password"
    if auth_mode not in ("password", "key") or not ssh_console.USER_RE.fullmatch(user):
        raise ValueError("this machine's SSH settings are not valid")
    return {"kind": "ssh", "device_id": device["id"], "hypervisor_id": None, "vmid": None, "host": device["ip"], "port": port,
            "user": user, "auth": auth_mode, "host_key": settings.get("ssh_host_key") or "",
            "label": "%s (SSH)" % (device.get("name") or device["id"])}


def resolve_target(repo, kind, hypervisor_id, vmid, device_id=None):
    """Validate what the page asked for and return it with the address of the hypervisor. ValueError for a bad request."""
    if kind not in KINDS:
        raise ValueError("kind must be one of: " + ", ".join(KINDS))
    if kind == "ssh":
        return resolve_ssh_target(repo, device_id)
    device = repo.get_device_status(str(hypervisor_id or ""))
    if device is None or device.get("device_type") != "proxmox" or device.get("status") != "active":
        raise ValueError("unknown hypervisor")
    try:
        config = json.loads(device.get("poll_config_json") or "{}")
    except ValueError:
        config = {}
    node = str(config.get("node_name") or "").strip() if isinstance(config, dict) else ""
    if not node:
        raise ValueError("the hypervisor has no node name configured")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", node):  # it goes into the Proxmox URL: no slash, query or fragment
        raise ValueError("the hypervisor's node name has characters a node cannot have")
    try:
        port = int(config.get("port") or 8006)
    except (TypeError, ValueError):
        port = 8006
    label = device.get("name") or device["id"]
    if kind in ("lxc", "vm"):
        try:
            vmid = int(vmid)
        except (TypeError, ValueError):
            raise ValueError("a container or a VM needs its vmid")
        wanted = "lxc" if kind == "lxc" else "qemu"
        guest = next((g for g in repo.list_proxmox_guests(device["id"]) if int(g["vmid"]) == vmid), None)
        if guest is None or guest.get("guest_type") != wanted:
            raise ValueError("unknown container" if kind == "lxc" else "unknown VM")
        label = "%s (container %d)" % (guest["name"], vmid) if kind == "lxc" else "%s (VM %d)" % (guest["name"], vmid)
    else:
        vmid = None
        label = "%s (shell)" % label
    return {"kind": kind, "hypervisor_id": device["id"], "vmid": vmid, "label": label, "host": device["ip"], "port": port,
            "node": node}


# ---- One-use tickets for the page -------------------------------------------------------------------------------------------

class ConsoleTickets:
    """Tickets the page trades for a WebSocket: random, one use, 30 seconds, tied to the person who asked."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    def issue(self, username, target, now_ts, fingerprint=None):
        with self._lock:
            for key in [k for k, v in self._items.items() if v["expires"] <= now_ts]:
                del self._items[key]
            if len(self._items) >= MAX_PENDING_TICKETS:
                raise ValueError("too many consoles being opened at once, try again in a moment")
            ticket = secrets.token_urlsafe(32)
            self._items[ticket] = {"username": username, "target": target, "expires": now_ts + TICKET_SECONDS,
                                   "fingerprint": fingerprint}
            return ticket

    def redeem(self, ticket, now_ts):
        with self._lock:
            entry = self._items.pop(ticket, None)
        if entry is None or entry["expires"] <= now_ts:
            return None
        return entry


class ConsoleCounter:
    """Open consoles, per person and overall (in memory: a restart closes every console anyway)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._per_user = {}

    def acquire(self, username):
        with self._lock:
            if sum(self._per_user.values()) >= MAX_TOTAL or self._per_user.get(username, 0) >= MAX_PER_USER:
                return False
            self._per_user[username] = self._per_user.get(username, 0) + 1
            return True

    def release(self, username):
        with self._lock:
            left = self._per_user.get(username, 0) - 1
            if left > 0:
                self._per_user[username] = left
            else:
                self._per_user.pop(username, None)


# ---- The Proxmox side -------------------------------------------------------------------------------------------------------

def _ssl_context(settings):
    context = ssl.create_default_context(cafile=settings.ca_file or None)
    context.check_hostname = False  # the hypervisor is reached by IP address
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT  # Proxmox's own CA has no key usage extension, which Python 3.13 refuses
    if not settings.verify_tls:
        context.verify_mode = ssl.CERT_NONE  # a Proxmox certificate is self-signed unless the person installed one
    return context


def _termproxy_path(target):
    if target["kind"] == "lxc":
        return "/nodes/%s/lxc/%d" % (target["node"], target["vmid"])
    if target["kind"] == "vm":
        return "/nodes/%s/qemu/%d" % (target["node"], target["vmid"])
    return "/nodes/%s" % target["node"]


def _create_proxy(target, settings):
    """POST termproxy, or vncproxy for a VM's screen (blocking). Returns {"port", "ticket", "user"}; ConsoleError says what
    Proxmox answered."""
    is_vm = target["kind"] == "vm"
    url = "https://%s:%d/api2/json%s/%s" % (target["host"], target["port"], _termproxy_path(target), "vncproxy" if is_vm else "termproxy")
    request = urllib.request.Request(
        url, data=b"websocket=1" if is_vm else b"", method="POST",
        headers={"Authorization": "PVEAPIToken=%s=%s" % (settings.token_id, settings.secret)},
    )
    try:
        with urllib.request.urlopen(request, context=_ssl_context(settings), timeout=CONNECT_TIMEOUT) as response:
            data = json.load(response).get("data") or {}
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")[:200].replace(settings.secret, "<secret>")
        raise ConsoleError("Proxmox refused the console (%s). %s" % (exc.code, "The machine must be running." if exc.code == 500 else text))
    except (OSError, ValueError) as exc:
        raise ConsoleError("Could not reach Proxmox: %s" % str(exc).replace(settings.secret, "<secret>"))
    if not all(k in data for k in (("port", "ticket") if is_vm else ("port", "ticket", "user"))):
        raise ConsoleError("Proxmox answered without a console ticket")
    return {"port": str(data["port"]), "ticket": str(data["ticket"]), "user": str(data.get("user", ""))}


async def connect_proxmox(target, settings):
    """Open the console of `target` on its hypervisor. Returns (upstream websocket, bytes that arrived with the greeting, extra);
    `extra` carries the VNC password of a VM's screen (the ticket, valid for this one connection)."""
    from websockets.asyncio.client import connect  # imported late: the rest of the NOC does not need it

    proxy = await asyncio.to_thread(_create_proxy, target, settings)
    query = urllib.parse.urlencode({"port": proxy["port"], "vncticket": proxy["ticket"]})
    uri = "wss://%s:%d/api2/json%s/vncwebsocket?%s" % (target["host"], target["port"], _termproxy_path(target), query)
    try:
        upstream = await connect(
            uri, ssl=_ssl_context(settings), subprotocols=["binary"], open_timeout=CONNECT_TIMEOUT, ping_interval=None,
            max_size=(16 if target["kind"] == "vm" else 1) * 2 ** 20, additional_headers={"Authorization": "PVEAPIToken=%s=%s" % (settings.token_id, settings.secret)},
        )
    except Exception as exc:  # websockets raises several kinds; the person needs one readable line
        raise ConsoleError("Could not open the console on Proxmox: %s" % str(exc).replace(settings.secret, "<secret>")[:160])
    if target["kind"] == "vm":
        # A VM's screen speaks VNC from the first byte: no "user:ticket" line. The ticket is the VNC password.
        return upstream, b"", {"vnc_password": proxy["ticket"]}
    try:
        await upstream.send((proxy["user"] + ":" + proxy["ticket"] + "\n").encode("utf-8"))
        first = await asyncio.wait_for(upstream.recv(), CONNECT_TIMEOUT)
    except Exception:
        await upstream.close()
        raise ConsoleError("Proxmox did not accept the console ticket")
    first = first.encode("utf-8") if isinstance(first, str) else first
    if not first.startswith(b"OK"):
        await upstream.close()
        raise ConsoleError("Proxmox did not accept the console ticket")
    return upstream, first[2:], {}


def frame_input(data):
    """The Proxmox frames for typed text: `0:<byte length>:<data>`, split so that no frame is large."""
    raw = data.encode("utf-8")
    return [b"0:%d:" % len(raw[start:start + INPUT_CHUNK_BYTES]) + raw[start:start + INPUT_CHUNK_BYTES]
            for start in range(0, len(raw), INPUT_CHUNK_BYTES)]


def frame_resize(text):
    """`r<cols>,<rows>` from the page to `1:<cols>:<rows>:`; None when it is not a sensible size."""
    try:
        cols, rows = (int(part) for part in text.split(","))
    except ValueError:
        return None
    if not (1 <= cols <= 500 and 1 <= rows <= 300):
        return None
    return ("1:%d:%d:" % (cols, rows)).encode("ascii")


# ---- The relay and the routes -----------------------------------------------------------------------------------------------

async def relay(browser, upstream, initial, idle_seconds=IDLE_SECONDS, max_seconds=MAX_SESSION_SECONDS,
                keepalive_seconds=KEEPALIVE_SECONDS, still_allowed=None):
    """Carry bytes both ways until either side closes. Returns the reason, in words the page can show.
    `still_allowed()` is asked every few seconds: a console must not outlive the session that opened it."""
    state = {"last_input": time.monotonic(), "started": time.monotonic()}
    if initial:
        await browser.send_bytes(initial)

    async def from_browser():
        while True:
            message = await browser.receive_text()
            if len(message) > MAX_FRAME_BYTES:
                continue
            kind, body = message[:1], message[1:]
            if kind == "i":
                state["last_input"] = time.monotonic()
                for frame in frame_input(body):
                    await upstream.send(frame)
            elif kind == "r":
                frame = frame_resize(body)
                if frame is not None:
                    await upstream.send(frame)

    async def from_proxmox():
        async for message in upstream:
            await browser.send_bytes(message.encode("utf-8") if isinstance(message, str) else message)
        return "the console was closed on the hypervisor"

    async def watch():
        step = max(0.05, min(15.0, keepalive_seconds))
        since_ping = 0.0
        while True:
            await asyncio.sleep(step)
            since_ping += step
            now = time.monotonic()
            if now - state["last_input"] > idle_seconds:
                return "closed after %d minutes without typing" % (idle_seconds // 60)
            if now - state["started"] > max_seconds:
                return "the session reached its time limit"
            if still_allowed is not None and not await asyncio.to_thread(still_allowed):
                return "your session ended, so the console was closed"
            if since_ping >= keepalive_seconds:
                since_ping = 0.0
                await upstream.send(b"2")

    tasks = [asyncio.ensure_future(coro()) for coro in (from_browser, from_proxmox, watch)]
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
        elif isinstance(error, WebSocketDisconnect):
            reason = "closed"
        else:
            LOGGER.warning("Console relay ended with %s", type(error).__name__)
            reason = "the connection to the hypervisor was lost"
    return reason


async def relay_raw(browser, upstream, idle_seconds=IDLE_SECONDS, max_seconds=MAX_SESSION_SECONDS, still_allowed=None):
    """The same for a VM's screen: VNC bytes both ways, untouched. A session counts as used when the person presses a key, moves
    the pointer or pastes (VNC messages 4, 5 and 6); the screen refresh requests the viewer sends by itself do not count."""
    state = {"last_input": time.monotonic(), "started": time.monotonic()}

    async def from_browser():
        while True:
            message = await browser.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            data = message.get("bytes")
            if not data or len(data) > 4 * MAX_FRAME_BYTES:
                continue  # text frames are not VNC
            if data[:1] in (b"\x04", b"\x05", b"\x06"):
                state["last_input"] = time.monotonic()
            await upstream.send(data)

    async def from_proxmox():
        async for message in upstream:
            await browser.send_bytes(message.encode("utf-8") if isinstance(message, str) else message)
        return "the console was closed on the hypervisor"

    async def watch():
        while True:
            await asyncio.sleep(min(15.0, max(0.05, idle_seconds / 4)))
            now = time.monotonic()
            if now - state["last_input"] > idle_seconds:
                return "closed after %d minutes without use" % (idle_seconds // 60)
            if now - state["started"] > max_seconds:
                return "the session reached its time limit"
            if still_allowed is not None and not await asyncio.to_thread(still_allowed):
                return "your session ended, so the console was closed"

    tasks = [asyncio.ensure_future(coro()) for coro in (from_browser, from_proxmox, watch)]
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
            LOGGER.warning("Console relay ended with %s", type(error).__name__)
            reason = "the connection to the hypervisor was lost"
    return reason


def _origin_allowed(websocket):
    """A page of this NOC opens the console, not another site (the ticket is secret too; this is a second lock)."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # not a browser: it cannot have a ticket unless it was given one
    netloc = urllib.parse.urlsplit(origin).netloc.lower()
    allowed = {websocket.headers.get("host", "").lower(), websocket.headers.get("x-forwarded-host", "").lower()}
    return netloc in allowed and netloc != ""


def attach_console(app, *, repo, authorize_admin, record_audit, clock, connector=connect_proxmox, environ=None, ssh_key_file=None):
    """Register the console routes on `app`. `connector(target, settings)` opens the Proxmox side (tests pass a fake).
    `ssh_key_file` is where the NOC keeps its own SSH key (MININOC_SSH_KEY_FILE wins); without one only password logins work."""
    tickets = ConsoleTickets()
    counter = ConsoleCounter()
    env = os.environ if environ is None else environ
    key_store = ssh_console.SshKeyStore(env.get("MININOC_SSH_KEY_FILE", "").strip() or ssh_key_file)

    def save_host_key_for(device_id, actor):
        def save(line):
            repo.set_device_settings(device_id, {"ssh_host_key": line}, clock())
            record_audit(actor, "console.ssh_trust", [device_id])
        return save

    def settings_now():
        return ConsoleSettings(environ)

    def session_still_valid(username, fingerprint):
        """True while the person who opened the console is still an administrator with the same password and no sign-out
        everywhere since. An emergency-token console (no user row) is checked only by its time limits."""
        if fingerprint is None:
            return lambda: True

        def check():
            user = repo.get_user(username)
            return (user is not None and user["role"] == "admin"
                    and auth.password_fingerprint(user["password_hash"], user.get("token_version", 0)) == fingerprint)

        return check

    @app.post("/api/console/session")
    def console_session(
        payload: dict = Body(default={}),
        x_admin_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ):
        actor = authorize_admin(x_admin_token, authorization)
        is_ssh = payload.get("kind") == "ssh"
        if is_ssh and not ssh_console.available():
            raise HTTPException(status_code=503, detail="SSH terminals need the asyncssh package, which is not installed")
        if not is_ssh and not settings_now().configured:
            raise HTTPException(
                status_code=503,
                detail="the console is not set up: create a Proxmox API token that only has console permissions and set "
                "MININOC_PVE_CONSOLE_TOKEN_ID and MININOC_PVE_CONSOLE_SECRET on the NOC",
            )
        user = repo.get_user(actor)  # None for the emergency admin token: nothing in the database to check it against
        fingerprint = auth.password_fingerprint(user["password_hash"], user.get("token_version", 0)) if user else None
        try:
            target = resolve_target(repo, payload.get("kind"), payload.get("hypervisor_id"), payload.get("vmid"),
                                    payload.get("device_id"))
            if target["kind"] == "ssh" and target["auth"] == "key" and not key_store.usable:
                raise ValueError("this machine uses the NOC's SSH key, but the NOC has nowhere to keep one (set MININOC_SSH_KEY_FILE)")
            ticket = tickets.issue(actor, target, clock(), fingerprint)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ticket": ticket, "expires_in": TICKET_SECONDS, "label": target["label"]}

    @app.get("/api/console/status")
    def console_status():
        """Whether consoles are set up (the page shows the Terminal buttons only then): `configured` is the Proxmox console
        token, `ssh` whether SSH terminals can be opened at all."""
        return {"configured": settings_now().configured, "ssh": ssh_console.available()}

    @app.get("/api/console/targets")
    def console_targets():
        """The consoles that could be opened (empty when none is set up). Opening one still needs an administrator."""
        targets = list_targets(repo, clock())
        if not settings_now().configured:
            targets = [t for t in targets if t["kind"] == "ssh"]
        return {"targets": targets}

    @app.get("/api/console/ssh-key")
    def console_ssh_key(
        x_admin_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ):
        """The public half of the NOC's own SSH key, to copy into a machine's authorized keys (administrators only; it is
        created the first time it is asked for)."""
        authorize_admin(x_admin_token, authorization)
        if not key_store.usable:
            raise HTTPException(status_code=503, detail="the NOC has nowhere to keep an SSH key: set MININOC_SSH_KEY_FILE")
        try:
            return {"public_key": key_store.public_line()}
        except ssh_console.SshError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.websocket("/api/console/ws")
    async def console_ws(websocket: WebSocket):
        if not _origin_allowed(websocket):
            await websocket.close(code=4403)
            return
        entry = tickets.redeem(websocket.query_params.get("ticket", ""), clock())
        if entry is None:
            await websocket.close(code=4401)
            return
        username, target = entry["username"], entry["target"]
        allowed = session_still_valid(username, entry["fingerprint"])
        if not await asyncio.to_thread(allowed):
            await websocket.close(code=4403)
            return
        if not counter.acquire(username):
            await websocket.close(code=4429)
            return
        started = time.monotonic()
        await websocket.accept()
        opened = False
        upstream = None
        ssh_session = None
        reason = "closed"
        try:
            if target["kind"] == "ssh":
                try:
                    ssh_session = await ssh_console.open_ssh(
                        websocket, target, store=key_store, save_host_key=save_host_key_for(target["device_id"], username))
                except ssh_console.SshError as exc:
                    try:
                        await websocket.send_text("closed:" + str(exc))
                    except Exception:
                        pass  # the page already left
                    return
                opened = True
                record_audit(username, "console.open", ["%s as %s" % (target["label"], ssh_session.user)])
                await websocket.send_text("ready")
                reason = await ssh_console.relay_ssh(
                    websocket, ssh_session, idle_seconds=IDLE_SECONDS, max_seconds=MAX_SESSION_SECONDS,
                    max_frame_bytes=MAX_FRAME_BYTES, still_allowed=allowed)
                try:
                    await websocket.send_text("closed:" + reason)
                except Exception:
                    pass
                return
            try:
                connected = await connector(target, settings_now())
                upstream, initial = connected[0], connected[1]
                extra = connected[2] if len(connected) > 2 else {}
            except ConsoleError as exc:
                await websocket.send_text("closed:" + str(exc))
                return
            opened = True
            record_audit(username, "console.open", [target["label"]])
            await websocket.send_text("ready")
            if target["kind"] == "vm":
                # The viewer needs the VNC password and must be attached before the server's first bytes ("RFB 003.008") arrive:
                # it says "go" when it is, and only then does anything flow.
                await websocket.send_text("vnc-password:" + extra.get("vnc_password", ""))
                try:
                    go = await asyncio.wait_for(websocket.receive_text(), 15)
                except Exception:
                    go = ""
                if go != "go":
                    await websocket.send_text("closed:the page did not start the screen")
                    return
                reason = await relay_raw(websocket, upstream, still_allowed=allowed)
            else:
                reason = await relay(websocket, upstream, initial, still_allowed=allowed)
            try:
                await websocket.send_text("closed:" + reason)
            except Exception:
                pass
        finally:
            # Nothing awaited before these two: they must run even when the task is cancelled (a server shutting down).
            counter.release(username)
            if opened:
                record_audit(username, "console.close", [target["label"], "%d s" % int(time.monotonic() - started)])
            if upstream is not None:
                try:
                    await upstream.close()
                except Exception:
                    pass
            if ssh_session is not None:
                await ssh_session.close()
            try:
                await websocket.close()
            except Exception:
                pass
