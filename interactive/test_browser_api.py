"""Test only the local controller. No browser, SSH or network requests."""
from http.client import HTTPConnection
from pathlib import Path
import socket
import tempfile
from threading import Thread
import unittest
from unittest.mock import Mock

from browser_api import Desktop, Request, Server


class ControlTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = str(Path(root.name) / "control")
        self.server = Server(self.path, Request)
        self.server.desktop = Mock()
        self.server.desktop.remaining.return_value = 123
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None):
        conn = HTTPConnection("localhost")
        conn.sock = socket.socket(socket.AF_UNIX)
        try:
            conn.sock.connect(self.path)
            conn.request(method, path, body=body)
            response = conn.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, response.read()
        finally:
            conn.close()

    def test_request_with_body_or_query_does_not_start(self):
        self.assertEqual(self.request("POST", "/start", b"{}")[0], 400)
        self.assertEqual(self.request("POST", "/start?data=bad")[0], 404)
        self.assertEqual(self.request("GET", "/start")[0], 404)
        self.server.desktop.start.assert_not_called()

    def test_private_status_and_stop(self):
        code, body = self.request("GET", "/status")
        self.assertEqual(code, 200)
        self.assertNotIn(b"view_code", body)
        self.assertEqual(self.request("POST", "/stop")[0], 200)
        self.server.desktop.stop.assert_called_once()

    def test_existing_window_is_not_replaced(self):
        window = Desktop()
        window.remaining = Mock(return_value=10)
        status, body = window.start()
        self.assertEqual(status, 409)
        self.assertNotIn("view_code", body)

    def test_expired_session_stops(self):
        window = Desktop()
        window.chrome = Mock()
        window.stop = Mock()
        self.assertEqual(window.remaining(), 0)
        window.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
