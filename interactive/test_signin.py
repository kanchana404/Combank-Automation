"""Sign-in order, safety limits and email codes. No browser, bank or network."""
import base64
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import tempfile
from threading import Thread
import unittest
from unittest.mock import Mock, patch

import browser_api
from browser_api import SignInStopped, newest_code, scrape

LOGIN = {"username": "sample-user", "password": "sample-pass"}
DATA = (200, {"success": True, "accounts": ["private"]})


def message(body, sender="Bank <Commercial_bk@combank.net>", at=1000, mime="text/plain"):
    return {"internalDate": str(at * 1000), "payload": {
        "headers": [{"name": "From", "value": sender}], "mimeType": "multipart/mixed",
        "parts": [{"mimeType": mime, "body": {"data": base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")}}]}}


class FlowTests(unittest.TestCase):
    def run_flow(self, stages, code="123456", reads=(DATA,), submit_ok=True):
        """Each stage is what the page shows until a step is submitted or dismissed."""
        self.sent, position = [], [0]

        def call(action=None, step=None, value=None):
            if action is None:
                stage = stages[min(position[0], len(stages) - 1)]
                if stage in ("loading", "ready"):
                    position[0] += 1
                return {"success": True, "stage": stage}
            self.sent.append((action, step, value))
            position[0] += 1
            return {"success": submit_ok}

        clock = [1000.0]
        server = Mock(sign_in_after=0)
        started = []
        server.desktop.remaining.side_effect = lambda: (
            max(0, 900 - int(clock[0] - 1000)) if started else started.append(1) or 0)
        server.desktop.start.return_value = (201, {"view_code": "x"})
        codes = Mock(side_effect=code) if isinstance(code, Exception) else Mock(return_value=code)
        with patch.object(browser_api, "extension_call", side_effect=call), \
                patch.object(browser_api, "read_current", side_effect=list(reads)), \
                patch.object(browser_api, "email_code", codes), \
                patch.object(browser_api.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)), \
                patch.object(browser_api.time, "monotonic", side_effect=lambda: clock[0]):
            result = scrape(server, LOGIN)
        server.desktop.stop.assert_called_once()
        self.cooldown = server.sign_in_after - clock[0]
        return result

    def test_full_sign_in(self):
        self.assertEqual(self.run_flow(["loading", "username", "password", "otp", "preferred_browser",
                                        "active_session", "ready", "ready", "ready"]), DATA)
        self.assertEqual(self.sent, [
            ("submit", "username", "sample-user"), ("submit", "password", "sample-pass"),
            ("submit", "otp", "123456"), ("dismiss", "preferred_browser", None),
            ("dismiss", "active_session", None)])
        self.assertEqual(self.cooldown, 60)

    def test_rejected_password_is_sent_once_and_cools_down(self):
        status, body = self.run_flow(["username", "password", "bank_sign_in_rejected"])
        self.assertEqual((status, body["error"]), (401, "bank_sign_in_rejected"))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.cooldown, 1800)

    def test_form_that_comes_back_is_not_submitted_again(self):
        status, body = self.run_flow(["username", "password", "username"])
        self.assertEqual((status, body["error"], body["stage"]), (504, "sign_in_incomplete", "username"))
        self.assertEqual([s[1] for s in self.sent], ["username", "password"])

    def test_refused_login_page_sends_nothing(self):
        status, body = self.run_flow(["loading"])
        self.assertEqual((status, body["error"]), (504, "bank_login_page_unavailable"))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.cooldown, 60)

    def test_slow_page_is_waited_for(self):
        self.assertEqual(self.run_flow(["username"] + ["loading"] * 600 + ["password"] + ["ready"] * 3), DATA)
        self.assertEqual([s[1] for s in self.sent], ["username", "password"])

    def test_caller_time_limit_shortens_the_window(self):
        server = Mock(sign_in_after=0)
        server.desktop.remaining.return_value = 0
        server.desktop.start.return_value = (201, {})
        server.desktop.deadline = browser_api.time.monotonic() + 900
        with patch.object(browser_api, "sign_in_and_read", return_value=DATA):
            self.assertEqual(scrape(server, {**LOGIN, "max_seconds": 200}), DATA)
        self.assertAlmostEqual(server.desktop.deadline, browser_api.time.monotonic() + 200, delta=5)

    def test_missing_code_stops(self):
        status, body = self.run_flow(["username", "password", "otp"], code=SignInStopped(504, "otp_not_received"))
        self.assertEqual((status, body["error"]), (504, "otp_not_received"))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.cooldown, 1800)

    def test_notice_after_dashboard_allows_one_more_read(self):
        blocked = (409, {"success": False, "error": "bank_attention_required"})
        ready = ["ready"] * 3
        self.assertEqual(self.run_flow(ready + ["active_session"] + ready, reads=(blocked, DATA)), DATA)
        self.assertEqual(self.run_flow(ready * 4, reads=(blocked,) * 3), blocked)

    def test_failed_read_after_a_good_sign_in_allows_another_try_soon(self):
        failed = (409, {"success": False, "error": "accounts_unavailable"})
        self.assertEqual(self.run_flow(["username", "password", "otp"] + ["ready"] * 3, reads=(failed,)), failed)
        self.assertEqual(self.cooldown, 60)

    def test_cooldown_and_open_window_block_a_start(self):
        server = Mock(sign_in_after=browser_api.time.monotonic() + 50)
        self.assertEqual(scrape(server, LOGIN)[0], 429)
        server.sign_in_after = 0
        server.desktop.remaining.return_value = 300
        self.assertEqual(scrape(server, LOGIN)[0], 409)
        server.desktop.start.assert_not_called()
        server.desktop.stop.assert_not_called()


class CodeTests(unittest.TestCase):
    def test_only_a_new_code_from_the_bank(self):
        self.assertEqual(newest_code([message("Your OTP is 111111", at=900),
                                      message("Your OTP is 222222", at=1005)], 1000), "222222")
        self.assertIsNone(newest_code([message("Your OTP is 111111", at=900)], 1000))
        for sender in ("x@combank.net.evil.test", "combank.net <x@evil.test>", "x@notcombank.net"):
            self.assertIsNone(newest_code([message("OTP 333333", sender, 1005)], 1000))

    def test_html_mail_ignores_markup_and_longer_numbers(self):
        body = '<style>p{color:#999999}</style><p style="color:#123456">Ref 12345678 code <b>654321</b></p>'
        self.assertEqual(newest_code([message(body, at=1005, mime="text/html")], 1000), "654321")

    def test_no_mailbox_configured(self):
        with patch.object(browser_api, "GMAIL", Path("/nonexistent")), self.assertRaises(SignInStopped) as stop:
            browser_api.email_code(0)
        self.assertEqual(stop.exception.code, "verification_required")


class BodyTests(unittest.TestCase):
    def test_only_two_short_strings_start_a_sign_in(self):
        with tempfile.TemporaryDirectory() as root, patch.object(browser_api, "scrape", return_value=DATA) as run:
            server = browser_api.Server(str(Path(root) / "c"), browser_api.Request)
            server.desktop = Mock()
            Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
            try:
                for body, expected in [
                        (LOGIN, 200), ({}, 400), ({"username": "a"}, 400), ({**LOGIN, "otp": "1"}, 400),
                        ({**LOGIN, "password": ""}, 400), ({**LOGIN, "password": 5}, 400),
                        ({**LOGIN, "username": "a\nb"}, 400), ({**LOGIN, "password": "x" * 129}, 400), ([], 400),
                        ({**LOGIN, "max_seconds": 225}, 200), ({**LOGIN, "max_seconds": 5}, 400),
                        ({**LOGIN, "max_seconds": True}, 400), ({**LOGIN, "max_seconds": "225"}, 400)]:
                    conn = HTTPConnection("localhost")
                    conn.sock = socket.socket(socket.AF_UNIX)
                    conn.sock.connect(str(Path(root) / "c"))
                    conn.request("POST", "/scrape", body=json.dumps(body))
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, expected, body)
                    self.assertNotIn(b"sample-pass", reply.read())
                    conn.close()
                self.assertEqual(run.call_count, 2)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
