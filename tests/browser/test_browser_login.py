"""Browser test: sign-in from the Settings tab (K27). Optional, needs Playwright + Chromium."""

import time
import unittest

from .support import BrowserTestCase, USERNAME


class LoginFlowTest(BrowserTestCase):
    def test_wrong_password_shows_a_generic_message_and_no_session(self):
        page = self.open_page()
        self.sign_in(page, "not the password")
        message = page.locator("#login-msg")
        message.wait_for(state="visible")
        page.wait_for_function("document.getElementById('login-msg').textContent.indexOf('Not signed in') === 0")
        text = message.inner_text()
        self.assertIn("wrong username or password", text)
        # The same text for an unknown user: the page must not reveal which one is wrong.
        self.assertNotIn(USERNAME, text)
        self.assertIsNone(page.evaluate("sessionStorage.getItem('mini-noc-session')"))
        self.assertTrue(page.locator("#login-form").is_visible())
        # The password field is cleared after every attempt.
        self.assertEqual(page.input_value("#login-password"), "")

    def test_right_password_signs_in_and_keeps_the_token_out_of_the_url(self):
        page = self.open_page()
        self.sign_in(page)
        page.wait_for_function("document.getElementById('session-label').textContent !== ''")
        self.assertEqual(page.inner_text("#session-label"), "Signed in as " + USERNAME + " (admin)")
        self.assertFalse(page.locator("#login-form").is_visible())
        # The session is an HttpOnly cookie: the page holds no token at all, so nothing can leak it from storage or the URL.
        cookies = {c["name"]: c for c in page.context.cookies()}
        self.assertTrue(cookies["mn_session"]["httpOnly"])
        token = cookies["mn_session"]["value"]
        self.assertNotIn(token, page.url)
        self.assertNotIn("token", page.url)
        self.assertNotIn("mn_session", page.evaluate("document.cookie"))
        self.assertNotIn(token, page.evaluate("JSON.stringify(Object.assign({}, localStorage, sessionStorage))"))
        self.assertIsNone(page.evaluate("sessionStorage.getItem('mini-noc-session')"))

    def test_remember_this_device_makes_the_cookie_last_90_days(self):
        page = self.open_page()
        page.locator("button[data-tab='tab-settings']").click()
        page.locator("#settings-nav-bar [data-settings-section='account']").click()
        page.locator("#login-remember").wait_for(state="visible", timeout=10000)
        page.check("#login-remember")
        self.sign_in(page)
        page.wait_for_function("document.getElementById('session-label').textContent !== ''")
        cookie = {c["name"]: c for c in page.context.cookies()}["mn_session"]
        days = (cookie["expires"] - time.time()) / 86400
        self.assertGreater(days, 89)
        self.assertLess(days, 91)

    def test_a_new_tab_and_a_reload_stay_signed_in_and_can_save(self):
        page = self.open_page()
        self.sign_in(page)
        page.wait_for_function("document.getElementById('session-label').textContent !== ''")
        page.reload()
        page.locator("button[data-tab='tab-settings']").click()
        page.wait_for_function("document.getElementById('session-label').textContent !== ''")
        self.assertEqual(page.inner_text("#session-label"), "Signed in as " + USERNAME + " (admin)")
        self.assertFalse(page.locator("#login-form").is_visible())
        # A second tab shares the cookie, so it is signed in too (it used to ask again) and may make changes.
        other = page.context.new_page()
        other.goto(self.server.base_url)
        other.locator("button[data-tab='tab-settings']").click()
        other.wait_for_function("document.getElementById('session-label').textContent !== ''", timeout=10000)
        self.assertEqual(other.inner_text("#session-label"), "Signed in as " + USERNAME + " (admin)")
        status = other.evaluate(
            "fetch('/api/settings', {method: 'PUT', headers: authHeaders({'Content-Type': 'application/json'}),"
            " body: JSON.stringify({})}).then(r => r.status)"
        )
        self.assertNotIn(status, (401, 403))

    def test_sign_out_drops_the_session(self):
        page = self.open_page()
        self.sign_in(page)
        page.wait_for_function("document.getElementById('session-label').textContent !== ''")
        page.click("#logout-btn")
        page.wait_for_function("document.getElementById('login-form').classList.contains('hidden') === false")
        self.assertIsNone(page.evaluate("sessionStorage.getItem('mini-noc-session')"))
        self.assertEqual(page.inner_text("#login-msg"), "Signed out.")


if __name__ == "__main__":
    unittest.main()
