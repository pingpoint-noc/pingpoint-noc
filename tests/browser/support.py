"""Shared helpers for the browser tests: a real API server on a free port and a Playwright browser.

The tests are optional: when Playwright or its Chromium build is missing, `BrowserTestCase`
skips the whole class, so the normal suite stays green without them.
Install with `pip install playwright` and `python -m playwright install chromium`.
"""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
    PlaywrightError = Exception

REPO_ROOT = Path(__file__).resolve().parents[2]
USERNAME = "browser-tester"
PASSWORD = "correct horse battery staple"
STARTUP_TIMEOUT = 30


def free_port():
    """Ask the OS for a free TCP port on the loopback interface."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def clean_env():
    """Environment for child processes: no admin token or password inherited from the caller."""
    env = dict(os.environ)
    for name in ("MININOC_ADMIN_TOKEN", "MININOC_USER_PASSWORD", "MININOC_DB_PATH"):
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_tool(args, extra_env=None):
    """Run `python -m <tool> ...` in the repo and fail loudly with its output."""
    env = clean_env()
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        [sys.executable, "-m"] + args,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError("tool failed: " + " ".join(args) + "\n" + result.stdout + result.stderr)


class ApiServer:
    """A throw-away `python -m api` process over a seeded temporary database."""

    def __init__(self, with_user, extra_env=None):
        self.with_user = with_user
        self.extra_env = extra_env or {}
        self.tmp = Path(tempfile.mkdtemp(prefix="mininoc-browser-"))
        self.db_path = self.tmp / "demo.db"
        self.port = free_port()
        self.base_url = "http://127.0.0.1:" + str(self.port)
        self.process = None
        self.log_file = None
        self._default_machine = None

    def start(self):
        run_tool(["tools.seed_demo", "--db-path", str(self.db_path)])
        if self.with_user:
            # The password goes through the environment, never through argv.
            run_tool(
                ["tools.manage_users", "--db-path", str(self.db_path), "add", USERNAME],
                {"MININOC_USER_PASSWORD": PASSWORD},
            )
        self.log_file = open(str(self.tmp / "api.log"), "wb")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "api", "--db-path", str(self.db_path),
             "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(REPO_ROOT),
            env=dict(clean_env(), **self.extra_env),
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
        )
        self.wait_until_ready()

    def wait_until_ready(self):
        deadline = time.time() + STARTUP_TIMEOUT
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("API server exited early:\n" + self.read_log())
            try:
                with urllib.request.urlopen(self.base_url + "/healthz", timeout=2) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.2)
        raise RuntimeError("API server did not answer in time:\n" + self.read_log())

    def default_machine(self):
        """The first machine (hierarchy order) with traffic or health data, read from the database; None if there is none."""
        if self._default_machine is None:
            from api import services
            from storage import create_repository

            # The same list, order and rule as the dashboard (/api/overview, firstDeviceWithData in overview.js).
            devices = services.get_overview(create_repository("sqlite", self.db_path), int(time.time()))["devices"]
            with_data = [d for d in devices if d.get("has_snmp") or d.get("has_ipfix") or d.get("has_telemetry")]
            pick = (with_data or devices or [{"id": ""}])[0]["id"]
            self._default_machine = pick
        return self._default_machine or None

    def read_log(self):
        self.log_file.flush()
        return (self.tmp / "api.log").read_text(encoding="utf-8", errors="replace")

    def stop(self):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.log_file is not None:
            self.log_file.close()
        shutil.rmtree(str(self.tmp), ignore_errors=True)


def pick_machine(page, value):
    """Choose a machine ("*" for all). Its list shows on the views of a machine and on Logs; elsewhere set it directly."""
    select = page.locator("#device-select")
    if select.is_visible():
        select.select_option(value)
    else:
        select.evaluate("(el, v) => { el.value = v; el.dispatchEvent(new Event('change')); }", value)


def open_tab(page, tab_id):
    """Show a view, including the views of one machine that have no button in the header."""
    page.evaluate("id => { if (id === STATE.activeTab) { reloadView(id); } else { switchTab(id); } }", tab_id)


class BrowserTestCase(unittest.TestCase):
    """Starts one server and one Chromium per class; skips the class if they are unavailable."""

    WITH_USER = True
    # True: a new server and database for every test (for tests that change the stored data).
    SERVER_PER_TEST = False
    # Extra environment for the API process (for example MININOC_AUTH_READ=1).
    SERVER_ENV = {}
    # Playwright polls with eval(), which the server's Content-Security-Policy forbids; the tests drive the page with it, so
    # contexts bypass the policy. tests/browser/test_browser_csp.py sets this to False to test the policy itself.
    BYPASS_CSP = True

    server = None
    active_server = None  # the per-test server while SERVER_PER_TEST is on
    playwright = None
    browser = None

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("playwright is not installed (optional: pip install playwright)")
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch()
        except PlaywrightError as err:
            cls.playwright.stop()
            cls.playwright = None
            raise unittest.SkipTest("Chromium is not installed: " + str(err).splitlines()[0])
        real_new_context = cls.browser.new_context
        bypass = cls.BYPASS_CSP

        def new_context(*args, **kwargs):
            kwargs.setdefault("bypass_csp", bypass)
            # A browser that never picked a machine opens on "All machines". Most tests are about one machine, so a context
            # starts as if it had picked the first machine with data (what the dashboard opened on before "All" became the
            # default); remember_machine=False gives a browser with empty storage.
            remember = kwargs.pop("remember_machine", True)
            context = real_new_context(*args, **kwargs)
            server = cls.active_server or cls.server
            machine = server.default_machine() if (remember and server is not None) else None
            if machine:
                context.add_init_script(
                    "try { if (!localStorage.getItem('mini-noc-device')) localStorage.setItem('mini-noc-device', %s); } catch (e) {}"
                    % json.dumps(machine)
                )
            return context

        cls.browser.new_context = new_context
        if not cls.SERVER_PER_TEST:
            cls.server = ApiServer(cls.WITH_USER, cls.SERVER_ENV)
            try:
                cls.server.start()
            except Exception:
                cls.tearDownClass()
                raise

    @classmethod
    def tearDownClass(cls):
        if cls.browser is not None:
            cls.browser.close()
            cls.browser = None
        if cls.playwright is not None:
            cls.playwright.stop()
            cls.playwright = None
        if cls.server is not None:
            cls.server.stop()
            cls.server = None

    def setUp(self):
        if self.SERVER_PER_TEST:
            self.server = ApiServer(self.WITH_USER, self.SERVER_ENV)
            self.addCleanup(self.server.stop)
            self.server.start()
            type(self).active_server = self.server
            self.addCleanup(setattr, type(self), "active_server", None)

    def open_page(self, color_scheme="dark", path="/", remember_machine=True):
        """A fresh context on the dashboard (see new_context above for the remembered machine); closed after the test."""
        context = self.browser.new_context(
            color_scheme=color_scheme, viewport={"width": 1400, "height": 900}, remember_machine=remember_machine
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.base_url + path)
        return page

    def sign_in(self, page, password=PASSWORD):
        page.locator("button[data-tab='tab-settings']").click()
        # Settings opens on the alert rules since K117; the sign-in box is behind the "Account" section.
        page.locator("#settings-nav-bar [data-settings-section='account']").click()
        page.fill("#login-username", USERNAME)
        page.fill("#login-password", password)
        page.click("#login-submit")
        if password == PASSWORD:
            # Wait for the session: on a slow runner the next click would otherwise be sent before the login answered (401)
            page.wait_for_function("typeof authSession !== 'undefined' && authSession !== null", timeout=30000)
