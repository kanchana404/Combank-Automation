"""Exercise the login form in Chrome with local markup and dummy values only."""
import unittest
from unittest.mock import patch
from fastapi import HTTPException
from urllib.parse import quote

from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By

from main import (
    BankLoginPageUnavailable, LoginRequest, _login_page_state, scrape_endpoint,
    CONTINUE_BUTTON, LOGIN_BUTTON, PASSWORD_FIELD, USERNAME_FIELD, _fill_login_step,
)


FORM = """
<input id="other" type="text" placeholder="Username" ng-model="other.ngModel">
<input type="submit" value="Continue" onclick="window.wrong=true">
<div id="login-form" class="module top">
  <div name="innerForm">
    <div class="login-p" ng-if="wrapper.firstStep">
      <div name="Username" textbox-id="username" ng-model="wrapper.username">
        <input type="text" name="innerInput" placeholder="Username" hidden>
        <input id="user" name="innerInput" type="text" ng-model="ngModelWrapper.ngModel"
               class="field textarea-non-bold" placeholder="Username" autocomplete="off">
      </div>
    </div>
    <input type="submit" id="next" value="Continue" onclick="window.submissions++">
  </div>
</div>
<script>window.submissions=0; window.wrong=false;</script>
"""


class LoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        options.add_argument("--disable-background-networking")
        cls.driver = webdriver.Chrome(options=options)
        cls.addClassCleanup(cls.driver.quit)

    def load_form(self, script=""):
        self.driver.get("data:text/html;charset=utf-8," + quote(FORM + "<script>" + script + "</script>"))

    def submit_username(self):
        _fill_login_step(self.driver, USERNAME_FIELD, CONTINUE_BUTTON, "sample-user", "username", timeout=4).click()
        self.assertEqual(self.driver.find_element(By.ID, "other").get_property("value"), "")
        self.assertEqual(self.driver.find_element(By.ID, "user").get_property("value"), "sample-user")
        self.assertEqual(self.driver.execute_script("return [window.submissions, window.wrong]"), [1, False])

    def test_uses_scoped_input_and_button(self):
        self.load_form()
        self.submit_username()

    def test_handles_replaced_input_and_late_button(self):
        self.load_form("""
            const box = document.getElementById('user');
            box.placeholder = 'Localized';
            box.readOnly = true;
            const next = document.getElementById('next');
            next.disabled = true;
            setTimeout(() => {
                box.readOnly = false;
                box.addEventListener('focus', () => box.replaceWith(box.cloneNode()), {once:true});
            }, 150);
            setTimeout(() => next.disabled = false, 700);
        """)
        self.submit_username()

    def test_waits_for_overlay_to_leave(self):
        self.load_form("""
            const overlay = document.createElement('div');
            overlay.style.cssText = 'position:fixed;inset:0;background:white';
            document.body.append(overlay);
            setTimeout(() => overlay.remove(), 350);
        """)
        self.submit_username()

    def test_obstructed_form_fails_closed(self):
        self.load_form("""
            document.body.insertAdjacentHTML('beforeend', '<div role="dialog" style="position:fixed;inset:0"></div>');
        """)
        with self.assertRaises(TimeoutException):
            _fill_login_step(self.driver, USERNAME_FIELD, CONTINUE_BUTTON, "sample-user", "username", timeout=.4)
        self.assertEqual(self.driver.find_element(By.ID, "user").get_property("value"), "")
        self.assertEqual(self.driver.execute_script("return window.submissions"), 0)

    def test_refused_login_resources_never_receive_username(self):
        self.load_form("""
            const next = document.getElementById('next');
            next.value = 'message.mobile.login.jsp.continue';
            const user = document.getElementById('user');
            user.placeholder = 'message.common.username2';
            window.typed = false;
            user.oninput = () => window.typed = true;
            document.body.insertAdjacentHTML('beforeend',
                '<div role="dialog">message.common.errors</div>' +
                '<div class="modal-overlay">message.common.pleaseWait</div>');
        """)
        # The fixture is a data URL. Simulate the reported resource failure
        # while using the real browser for the dialog and untranslated labels.
        def report_denial(browser, selector):
            return {**_login_page_state(browser, selector), "refused": True}
        with patch('main._login_page_state', side_effect=report_denial):
            with self.assertRaises(BankLoginPageUnavailable):
                _fill_login_step(self.driver, USERNAME_FIELD, CONTINUE_BUTTON,
                                 "sample-user", "username", timeout=.45)
        self.assertEqual(self.driver.execute_script("return [window.typed,window.submissions]"), [False, 0])

    def test_waits_for_labels_before_typing_even_without_overlay(self):
        self.load_form("""
            const next = document.getElementById('next');
            next.value = 'message.mobile.login.jsp.continue';
            const user = document.getElementById('user');
            window.typedEarly = false;
            user.oninput = () => { if (next.value !== 'Continue') window.typedEarly = true; };
            setTimeout(() => next.value = 'Continue', 500);
        """)
        self.submit_username()
        self.assertFalse(self.driver.execute_script("return window.typedEarly"))

    def test_payload_for_bank_page_failure(self):
        failure = {"success": False, "error_type": "BankLoginPageUnavailable",
                   "error": "ComBank denied resources needed to load the sign-in page."}
        with patch('main.scrape_account_data', return_value=failure):
            with self.assertRaises(HTTPException) as ctx:
                scrape_endpoint(LoginRequest(username="sample-user", password="example"))
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(ctx.exception.detail["error_type"], "BankLoginPageUnavailable")
        self.assertNotIn('sample-user', str(ctx.exception.detail))

    def test_password_step_only_matches_login_form(self):
        self.load_form("""
            document.getElementById('login-form').innerHTML =
                '<input type="password" id="pass"><input type="submit" value="Login" onclick="window.submissions++">';
        """)
        button = _fill_login_step(self.driver, PASSWORD_FIELD, LOGIN_BUTTON, "sample-text", "password", timeout=3)
        self.assertEqual(self.driver.find_element(By.ID, "pass").get_property("value"), "sample-text")
        button.click()
        self.assertEqual(self.driver.execute_script("return window.submissions"), 1)


if __name__ == "__main__":
    unittest.main()
