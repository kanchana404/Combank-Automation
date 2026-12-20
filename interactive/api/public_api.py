"""HTTPS entry point for the daily cron.

Caddy ends TLS and passes only /combank/* here, over a Unix socket. A request needs
the shared token. It can ask for one sign-in and read, or a health check: no other
browser control is reachable. Credentials and statements are passed straight through
and never logged or saved. Only the token's SHA-256 is kept on this server.
"""
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import socketserver
from threading import Lock
import time

CONTROL = "/run/combank-browser-control.sock"
# Finance Tracker gives up after 240 seconds, so stop before it does.
MAX_SECONDS = 225
MAX_BODY = 8192


class Control(HTTPConnection):
    def __init__(self, timeout):
        super().__init__("localhost", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(CONTROL)


def ask(method, path, body=None, timeout=10):
    conn = Control(timeout)
    try:
        conn.request(method, path, body=json.dumps(body) if body else None)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())
    finally:
        conn.close()


def public_reply(status, data):
    if status == 200 and data.get("success") is True:
        return 200, data
    error = data.get("error", "unknown")
    reply = {"success": False, "error": error}
    if data.get("stage"):
        reply["stage"] = data["stage"]
    if data.get("detail"):
        reply["stopped_at"] = data["detail"]
    if data.get("retry_after"):
        reply["retry_after"] = data["retry_after"]
    if error == "bank_login_page_unavailable":
        # The shape Finance Tracker already recognises for this failure.
        reply["detail"] = {"error_type": "BankLoginPageUnavailable"}
        status = 502
    # 401 from here means only one thing: a wrong token.
    return (502 if status in (200, 401) else status), reply


class Request(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, status, data):
        body = json.dumps(data).encode() + b"\n"
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        digest = hashlib.sha256(token.strip().encode("utf-8", "replace")).hexdigest()
        return scheme.lower() == "bearer" and hmac.compare_digest(digest, self.server.token_hash)

    def body(self):
        """Read the body even when the request will be refused. Hanging up on a caller
        that is still sending shows it a broken connection instead of the reason."""
        length = self.headers.get("Content-Length", "")
        if "Transfer-Encoding" in self.headers or not (length.isascii() and length.isdecimal()):
            return b""
        try:
            data = self.rfile.read(min(int(length), 8 * MAX_BODY))
        except OSError:
            return b""
        return data if len(data) <= MAX_BODY else b""

    @staticmethod
    def credentials(body):
        """Username and password only. The cron also sends older fields, which are ignored."""
        try:
            data = json.loads(body)
            found = {"username": data["username"], "password": data["password"]}
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        return found if all(isinstance(v, str) and v.strip() for v in found.values()) else None

    def do_GET(self):
        if not self.allowed():
            return self.reply(401, {"success": False, "error": "wrong_token"})
        if self.path != "/combank/status":
            return self.reply(404, {"success": False, "error": "unknown_route"})
        try:
            status, data = ask("GET", "/status")
            ready = status == 200 and not data["running"]
        except (OSError, HTTPException, ValueError, KeyError):
            return self.reply(503, {"success": False, "error": "browser_service_unavailable"})
        self.reply(200, {"success": True, "ready": ready})

    def do_POST(self):
        body = self.body()
        if not self.allowed():
            return self.reply(401, {"success": False, "error": "wrong_token"})
        if self.path != "/combank/scrape":
            return self.reply(404, {"success": False, "error": "unknown_route"})
        credentials = self.credentials(body)
        if credentials is None:
            return self.reply(400, {"success": False, "error": "send_username_and_password"})
        if not self.server.running.acquire(blocking=False):
            return self.reply(409, {"success": False, "error": "scrape_already_running"})
        started = time.monotonic()
        try:
            status, data = public_reply(*ask("POST", "/scrape", {**credentials, "max_seconds": MAX_SECONDS},
                                             timeout=MAX_SECONDS + 8))
        except TimeoutError:
            status, data = 504, {"success": False, "error": "scrape_took_too_long"}
        except (OSError, HTTPException, ValueError, AttributeError):
            status, data = 503, {"success": False, "error": "browser_service_unavailable"}
        finally:
            self.server.running.release()
        print("scrape", status, data.get("error", "ok"), data.get("stopped_at", ""),
              f"{time.monotonic() - started:.0f}s", flush=True)
        self.reply(status, data)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, *args, token_hash, **kwargs):
        super().__init__(*args, **kwargs)
        self.token_hash = token_hash
        self.running = Lock()

    def handle_error(self, *_):
        print("request failed", flush=True)  # Never a traceback: it could hold request data.


def serve():
    if os.getenv("LISTEN_PID") != str(os.getpid()) or os.getenv("LISTEN_FDS") != "1":
        raise RuntimeError("Use the systemd socket")
    token_hash = Path(os.environ["CREDENTIALS_DIRECTORY"], "token.sha256").read_text().strip()
    if len(token_hash) != 64:
        raise RuntimeError("Token hash missing")
    with Server("", Request, bind_and_activate=False, token_hash=token_hash) as server:
        server.socket.close()
        server.socket = socket.socket(fileno=3)
        server.serve_forever()


if __name__ == "__main__":
    serve()
