"""The cron API's token, body and reply rules. No bank, browser or network."""
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sys
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "api"))
import public_api

TOKEN = "sample-token"
BODY = {"username": "sample-user", "password": "sample-pass", "webpages": ["https://slt.lk/"], "headless": True}
DONE = (200, {"success": True, "accounts": []})


class ApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "a")
        server = public_api.Server(self.path, public_api.Request,
                                   token_hash=hashlib.sha256(TOKEN.encode()).hexdigest())
        Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def call(self, method="POST", path="/combank/scrape", body=BODY, auth="Bearer " + TOKEN):
        conn = HTTPConnection("localhost", timeout=5)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.connect(self.path)
        conn.request(method, path, body=json.dumps(body) if body is not None else None,
                     headers={"Authorization": auth} if auth else {})
        reply = conn.getresponse()
        data = json.loads(reply.read())
        conn.close()
        return reply.status, data

    def test_wrong_token_reaches_nothing(self):
        with patch.object(public_api, "ask") as ask:
            for auth in (None, "Bearer", "Bearer ", "Bearer wrong", TOKEN, "Basic " + TOKEN,
                         "Bearer " + hashlib.sha256(TOKEN.encode()).hexdigest()):
                self.assertEqual(self.call(auth=auth), (401, {"success": False, "error": "wrong_token"}), auth)
                self.assertEqual(self.call("GET", "/combank/status", None, auth)[0], 401)
            ask.assert_not_called()

    def test_refusal_waits_for_a_slow_sender(self):
        # Headers first, body later: the reply must still arrive.
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(self.path)
            client.sendall(b"POST /combank/scrape HTTP/1.1\r\nHost: x\r\nContent-Length: 20\r\n\r\n")
            time.sleep(.3)
            client.sendall(b"x" * 20)
            self.assertIn(b" 401 ", client.recv(4096))

    def test_cron_body_passes_only_the_credentials(self):
        with patch.object(public_api, "ask", return_value=DONE) as ask:
            self.assertEqual(self.call(), DONE)
        self.assertEqual(ask.call_args.args, ("POST", "/scrape", {
            "username": "sample-user", "password": "sample-pass", "max_seconds": 225}))

    def test_other_routes_and_bodies_are_refused(self):
        with patch.object(public_api, "ask") as ask:
            for path in ("/start", "/combank/start", "/combank/stop", "/combank/scrape/", "/scrape"):
                self.assertEqual(self.call(path=path)[0], 404)
            for body in ({}, [], "x", {"username": "a"}, {**BODY, "password": ""}, {**BODY, "password": 1},
                         {**BODY, "webpages": ["x" * 9000]}):
                self.assertEqual(self.call(body=body)[0], 400)
            ask.assert_not_called()

    def test_failures_keep_the_reason_and_the_shape_the_cron_knows(self):
        for inner, expected in [
                ((504, {"success": False, "error": "bank_login_page_unavailable", "stage": "loading"}),
                 (502, {"success": False, "error": "bank_login_page_unavailable", "stage": "loading",
                        "detail": {"error_type": "BankLoginPageUnavailable"}})),
                ((401, {"success": False, "error": "bank_sign_in_rejected"}),
                 (502, {"success": False, "error": "bank_sign_in_rejected"})),
                ((409, {"success": False, "error": "accounts_unavailable", "detail": "second_account:row"}),
                 (409, {"success": False, "error": "accounts_unavailable", "stopped_at": "second_account:row"})),
                ((429, {"success": False, "error": "wait_before_next_sign_in", "retry_after": 60}),
                 (429, {"success": False, "error": "wait_before_next_sign_in", "retry_after": 60}))]:
            with patch.object(public_api, "ask", return_value=inner):
                self.assertEqual(self.call(), expected)
        for error, status in ((TimeoutError(), 504), (ConnectionRefusedError(), 503), (ValueError("sample-pass"), 503)):
            with patch.object(public_api, "ask", side_effect=error):
                reply = self.call()
                self.assertEqual(reply[0], status)
                self.assertNotIn("sample-pass", json.dumps(reply))

    def test_one_at_a_time(self):
        entered, release = Event(), Event()

        def slow(*_, **__):
            entered.set()
            release.wait(5)
            return DONE

        with patch.object(public_api, "ask", side_effect=slow):
            results = []
            first = Thread(target=lambda: results.append(self.call()))
            first.start()
            entered.wait(5)
            self.assertEqual(self.call()[0], 409)
            release.set()
            first.join(5)
            self.assertEqual(results, [DONE])
            self.assertEqual(self.call(), DONE)

    def test_status(self):
        with patch.object(public_api, "ask", return_value=(200, {"running": False, "expires_in": 0})):
            self.assertEqual(self.call("GET", "/combank/status", None), (200, {"success": True, "ready": True}))


if __name__ == "__main__":
    unittest.main()
