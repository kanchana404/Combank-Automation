"""Linux only. Exercise real curl and native framing over temporary sockets with fake panels."""
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

import browser_api
from test_bridge import sample_panels

HOST = """
import json, native, sys
from pathlib import Path
from unittest.mock import patch
native.PATH = Path(sys.argv[1])
sys.argv = ["native.py", "chrome-extension://test/"]
with patch.object(Path, 'read_text', return_value=json.dumps({"allowed_origins":[sys.argv[1]]})):
    native.serve()
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "SO_PEERCRED")
class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        runtime = patch.object(browser_api, "RUNTIME", base)
        runtime.start()
        self.addCleanup(runtime.stop)
        path = base / "statement.sock"
        self.native = subprocess.Popen([sys.executable, "-B", "-c", HOST, str(path)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.native.__exit__, None, None, None)
        self.addCleanup(self.native.terminate)
        for _ in range(150):
            if path.is_socket():
                break
            time.sleep(.02)
        self.assertTrue(path.is_socket())
        control = str(base / "control")
        self.server = browser_api.Server(control, browser_api.Request)
        self.server.desktop = Mock()
        self.server.desktop.remaining.return_value = 120
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.request = ["curl", "--disable", "-sS", "--max-time", "8", "--unix-socket",
                        control, "-X", "POST", "-w", "%{http_code}", "http://localhost/sync"]

    def reply(self, action, result, bad_nonce=False):
        size, = struct.unpack("=I", self.native.stdout.read(4))
        request = json.loads(self.native.stdout.read(size))
        self.assertEqual(request["action"],action)
        nonce = "stale" if bad_nonce else request["nonce"]
        frame = json.dumps({"nonce":nonce,"result":result}).encode()
        self.native.stdin.write(struct.pack("=I", len(frame)) + frame)
        self.native.stdin.flush()

    def test_fresh_request_then_expiry_then_stale_reply(self):
        accounts = sample_panels()
        with subprocess.Popen(self.request, stdout=subprocess.PIPE) as curl:
            self.reply("state",{"success":True,"state":"ready"})
            self.reply("read",{"success":True,"accounts":accounts,"account_count":2})
            data = curl.communicate(timeout=10)[0]
            self.assertEqual(data[-3:],b"200")
            response = json.loads(data[:-3])
            self.assertEqual(response["source"],"combank_digital")
            self.assertEqual(response["transaction_count"],4)
            self.assertEqual(response["accounts"][0]["balance"],"LKR 975.50")
            self.assertEqual(response["accounts"][1]["transactions"][0]["balance_after"],"1,000.00")
        with subprocess.Popen(self.request, stdout=subprocess.PIPE) as curl:
            self.reply("state",{"success":True,"state":"login_required"})
            data = curl.communicate(timeout=10)[0]
            self.assertEqual(data[-3:],b"409")
            self.assertNotIn(b"accounts",data)
        with subprocess.Popen(self.request, stdout=subprocess.PIPE) as curl:
            self.reply("state",{"success":True,"state":"ready"},bad_nonce=True)
            data = curl.communicate(timeout=10)[0]
            self.assertEqual(data[-3:],b"503")
            self.assertNotIn(b"accounts",data)
        self.server.desktop.start.assert_not_called()
        self.server.desktop.stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
