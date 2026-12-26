#!/usr/bin/env python3
"""Barron Jackrabbit login: dismiss the Important Message overlay before SIGN IN."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from playwright.sync_api import sync_playwright  # noqa: E402

import barron_extract  # noqa: E402


LOGIN_WITH_MODAL = """
<!DOCTYPE html>
<html>
<body>
  <input id="UserName" />
  <input id="Password" type="password" />
  <button id="btn-signin" onclick="window.signedIn = true">SIGN IN</button>
  <div class="modal modal-center in" id="modal-login-message" tabindex="-1" role="dialog"
       style="display:block; position:fixed; inset:0; background:rgba(0,0,0,.4); z-index:9999;">
    <h5>Important Message</h5>
    <p>2027 Summer Accelerated Classes are coming!</p>
    <button id="btn-login-message-ok"
            onclick="document.getElementById('modal-login-message').style.display='none';
                     document.getElementById('modal-login-message').classList.remove('in');">
      OK
    </button>
  </div>
</body>
</html>
"""

LOGIN_WITHOUT_MODAL = """
<!DOCTYPE html>
<html>
<body>
  <input id="UserName" />
  <input id="Password" type="password" />
  <button id="btn-signin" onclick="window.signedIn = true">SIGN IN</button>
</body>
</html>
"""


class BarronLoginModalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def setUp(self):
        self.page = self._browser.new_page(viewport={"width": 1400, "height": 1000})

    def tearDown(self):
        self.page.close()

    def test_dismisses_visible_login_message_and_sign_in_is_clickable(self):
        self.page.set_content(LOGIN_WITH_MODAL)
        self.assertTrue(self.page.locator("#modal-login-message").is_visible())
        dismissed = barron_extract.dismiss_login_message(self.page, timeout_ms=2000)
        self.assertTrue(dismissed)
        self.assertFalse(self.page.locator("#modal-login-message").is_visible())
        self.page.click("button:has-text('SIGN IN')")
        self.assertTrue(self.page.evaluate("window.signedIn"))

    def test_no_modal_is_a_noop_and_sign_in_still_works(self):
        self.page.set_content(LOGIN_WITHOUT_MODAL)
        dismissed = barron_extract.dismiss_login_message(self.page, timeout_ms=500)
        self.assertFalse(dismissed)
        self.page.click("button:has-text('SIGN IN')")
        self.assertTrue(self.page.evaluate("window.signedIn"))


if __name__ == "__main__":
    unittest.main()
