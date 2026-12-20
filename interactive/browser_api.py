"""Local-only Chrome launcher. No WebDriver or browser debugging.

POST /scrape signs in with the credentials in its body, through the extension in
a normal Chrome window. They are held in memory for that request only and are
never logged or saved.
"""
import base64
from datetime import datetime
from email.utils import parseaddr
import html
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import string
import struct
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import Request as WebRequest, urlopen
from http.server import BaseHTTPRequestHandler

RUNTIME = Path("/run/combank-browser")
HOME = Path("/var/lib/combank-browser")
VNC = RUNTIME / "view.sock"
PASSWORD = RUNTIME / "view.pass"
XAUTH = RUNTIME / "Xauthority"
LIMIT = 15 * 60
DISPLAY = ":82"
PUBLIC_PAGE = "https://www.combankdigital.com/"
# {"client_id", "client_secret", "refresh_token"} with the gmail.readonly scope.
GMAIL = Path("/opt/combank-browser/gmail.json")
OTP_SENDERS = ("combank.net", "combankdigital.com")


def stop_child(child):
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=3)


class Desktop:
    def __init__(self):
        self.chrome = self.display = None
        self.deadline = 0

    def stop(self):
        stop_child(self.chrome)
        stop_child(self.display)
        self.chrome = self.display = None
        self.deadline = 0
        for file in (PASSWORD, XAUTH, VNC):
            file.unlink(missing_ok=True)

    def remaining(self):
        if self.chrome is None:
            return 0
        seconds = int(self.deadline - time.monotonic())
        if seconds <= 0 or self.chrome.poll() is not None or self.display.poll() is not None:
            self.stop()
            return 0
        return seconds

    def start(self):
        # A second request cannot replace a running browser or reveal its password.
        if self.remaining():
            return 409, {"error": "A window is already open. Close it before starting another."}
        self.stop()
        key = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
        # VNC is only an additional access check INSIDE an authenticated SSH tunnel.
        with PASSWORD.open("xb") as f:
            subprocess.run(["/usr/bin/tigervncpasswd", "-f"], input=(key + "\n").encode(),
                           stdout=f, stderr=subprocess.DEVNULL, check=True, timeout=5)
        XAUTH.touch(mode=0o600)
        env = {**os.environ, "DISPLAY": DISPLAY, "XAUTHORITY": str(XAUTH)}
        subprocess.run(["/usr/bin/xauth", "-q", "-f", str(XAUTH)], env=env, text=True,
                       input=f"add {DISPLAY} . {secrets.token_hex(16)}\n", check=True, timeout=5)
        quiet = dict(env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
        self.display = subprocess.Popen([
            "/usr/bin/Xtigervnc", DISPLAY, "-auth", str(XAUTH), "-nolisten", "tcp",
            "-localhost", "yes", "-rfbport", "-1", "-rfbunixpath", str(VNC),
            "-SecurityTypes", "VncAuth", "-PasswordFile", str(PASSWORD),
            "-AlwaysShared=0", "-NeverShared=1", "-DisconnectClients=0",
            "-SendCutText=0", "-AcceptCutText=0", "-noclipboard",
            "-desktop", "Private Chrome", "-geometry", "1344x896", "-depth", "24",
        ], **quiet)
        for _ in range(80):
            if self.display.poll() is not None:
                raise RuntimeError("display failed")
            if VNC.is_socket() and Path("/tmp/.X11-unix/X82").is_socket():
                break
            time.sleep(.1)
        else:
            raise RuntimeError("display not ready")
        self.chrome = subprocess.Popen([
            "/usr/bin/google-chrome-stable", "--no-first-run", "--no-default-browser-check",
            "--window-position=0,0", "--window-size=1344,896", PUBLIC_PAGE,
        ], **quiet)
        time.sleep(2)
        if self.chrome.poll() is not None or self.display.poll() is not None:
            raise RuntimeError("Chrome failed")
        self.deadline = time.monotonic() + LIMIT
        return 201, {"window": "started", "view_code": key, "expires_in": LIMIT}


ACCEPTED = frozenset((
    "open_bank_tab", "multiple_bank_tabs", "select_bank_tab", "page_unavailable",
    "login_required", "bank_attention_required", "verification_required",
    "loading", "busy", "accounts_unavailable",
))


def browser_result(read):
    """Only accept a complete response from this browser's local native host."""
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(165 if read else 10)
        client.connect(str(RUNTIME / "statement.sock"))
        client.sendall(b"R" if read else b"S")
        payload = bytearray()
        while block := client.recv(65536):
            payload.extend(block)
            if len(payload) > 4 * 1024 * 1024:
                raise ValueError
    result = json.loads(payload)
    if result.get("success") is not True:
        reason, detail = result.get("error"), result.get("detail")
        reply = {"success": False, "error": reason if reason in ACCEPTED else "page_unavailable"}
        # Which step and check stopped the read: two fixed words, never page text.
        if isinstance(detail, str) and re.fullmatch(r"[a-z_]{1,20}:[a-z_]{1,20}", detail):
            reply["detail"] = detail
            print("read stopped at:", detail, flush=True)
        return 409, reply
    if not read:
        state = result.get("state")
        if state not in ACCEPTED and state != "ready":
            raise ValueError
        return 200, {"state": state, "extension": "connected"}
    try:
        return 200, statement_response(result)
    except (ValueError, KeyError, TypeError, AttributeError):
        return 502, {"success": False, "error": "incomplete_statement"}


def statement_response(result):
    """Project only bank statement fields, keeping formatted amounts lossless."""
    panels = result["accounts"]
    if (not isinstance(panels, list) or result["account_count"] != 2 or len(panels) != 2 or
            {a["currency"] for a in panels} != {"USD", "LKR"} or
            len({a["account_number"] for a in panels}) != 2):
        raise ValueError
    accounts = []
    for panel in panels:
        currency = panel["currency"]
        number = panel["account_number"]
        if not re.fullmatch(r"[0-9]{8,14}", number):
            raise ValueError

        def money(value):
            # Preserve decimal precision and existing API formatting. A missing
            # value must never be interpreted as a zero balance by the caller.
            value = value.strip()
            if not re.fullmatch(rf"(?:{currency}\s*)?-?(?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?:\.[0-9]{{1,2}})?", value):
                raise ValueError
            return value

        entries = panel["transactions"]
        if not isinstance(entries, list) or len(entries) != panel["transaction_count"]:
            raise ValueError
        dates, transactions, pending = [], [], []
        for entry in entries:
            posted = datetime.strptime(entry["date"], "%d/%m/%Y").date()
            if entry["type"] not in ("debit", "credit") or not entry["description"].strip():
                raise ValueError
            details = entry.get("extra_details") or ""
            if not isinstance(details, str):
                raise ValueError
            row = {"type": entry["type"], "date": entry["date"], "description": entry["description"],
                   "amount": money(entry["amount"]), "currency": currency, "extra_details": details}
            # The bank shows "-" until a row has a running balance. Importers identify a
            # row by that balance, so keep these apart or they are stored twice.
            if entry["available_balance"] == "-":
                pending.append(row)
                continue
            after = money(entry["available_balance"])
            dates.append(posted)
            transactions.append({**row, "balance_after": after, "available_balance": after})
        available = money(panel["available_balance"])
        accounts.append({
            "account_number": number, "currency": currency,
            "available_balance": available, "balance": available,
            "current_balance": money(panel["current_balance"]),
            "total_holds": "Not found" if panel["total_holds"] == "Not found" else money(panel["total_holds"]),
            "transaction_count": len(transactions),
            "oldest_transaction_date": min(dates).isoformat() if dates else None,
            "latest_transaction_date": max(dates).isoformat() if dates else None,
            "transactions": transactions, "pending_transactions": pending,
        })
    return {"source": "combank_digital", "success": True,
            "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "bank_name": "Commercial Bank of Ceylon", "scope": "visible_statement_rows",
            "account_count": len(accounts),
            "transaction_count": sum(a["transaction_count"] for a in accounts), "accounts": accounts}


def read_current(desktop):
    status, data = browser_result(True)
    if not desktop.remaining():
        return 409, {"success": False, "error": "browser_closed"}
    return status, data


def sync(desktop):
    """Read the active session, or start and close exactly one normal Chrome."""
    started = not desktop.remaining()
    try:
        if started:
            status, _ = desktop.start()
            if status != 201:
                return 503, {"success": False, "error": "browser_unavailable"}
        # Chrome can send its first extension message while the landing
        # page is still drawing. Let it settle without interacting with it.
        if started:
            time.sleep(4)
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            if desktop.remaining() < 55:
                return 409, {"success": False, "error": "session_expiring"}
            try:
                status, state = browser_result(False)
            except (FileNotFoundError, ConnectionRefusedError):
                if not started:
                    raise
                time.sleep(.5)
                continue
            reason = state.get("state", state.get("error", "page_unavailable"))
            if reason == "ready":
                return read_current(desktop)
            if reason not in ("loading", "open_bank_tab", "page_unavailable"):
                return 409, {"success": False, "error": reason}
            time.sleep(.7)
        return 504, {"success": False, "error": "dashboard_unavailable"}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            RuntimeError, subprocess.SubprocessError):
        return 503, {"success": False, "error": "extension_unavailable"}
    finally:
        if started:
            desktop.stop()


class SignInStopped(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def google(url, token=None, form=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    data = urlencode(form).encode() if form else None
    with urlopen(WebRequest(url, data=data, headers=headers), timeout=15) as response:
        return json.load(response)


def mail_text(part):
    """Plain text of one message, falling back to its HTML with the tags removed."""
    found = {"text/plain": "", "text/html": ""}
    queue = [part]
    while queue:
        part = queue.pop(0)
        queue.extend(part.get("parts", []))
        data = part.get("body", {}).get("data")
        if data and part.get("mimeType") in found:
            found[part["mimeType"]] += base64.urlsafe_b64decode(data + "==").decode("utf-8", "replace")
    page = re.sub(r"(?is)<(style|script)\b.*?</\1>|<!--.*?-->|<[^>]+>", " ", found["text/html"])
    return found["text/plain"].strip() or html.unescape(page)


def newest_code(messages, since):
    """Only a code the bank sent after this sign-in began. An older one is never used."""
    for message in sorted(messages, key=lambda m: int(m["internalDate"]), reverse=True):
        if int(message["internalDate"]) / 1000 < since:
            return None
        sender = next((h["value"] for h in message["payload"].get("headers", [])
                       if h["name"].lower() == "from"), "")
        domain = parseaddr(sender)[1].rpartition("@")[2].lower()
        if not any(domain == d or domain.endswith("." + d) for d in OTP_SENDERS):
            continue
        code = re.search(r"(?<!\d)\d{6}(?!\d)", mail_text(message["payload"]))
        if code:
            return code[0]
    return None


def email_code(since, wait=300):
    if not GMAIL.exists():
        raise SignInStopped(409, "verification_required")
    try:
        token = google("https://oauth2.googleapis.com/token",
                       form={**json.loads(GMAIL.read_text()), "grant_type": "refresh_token"})["access_token"]
        base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        query = urlencode({"maxResults": 5, "q": "newer_than:1d {" + " ".join(
            "from:" + d for d in OTP_SENDERS) + "}"})
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            found = google(f"{base}?{query}", token).get("messages", [])
            code = newest_code([google(f"{base}/{m['id']}?format=full", token) for m in found], since)
            if code:
                return code
            time.sleep(4)
    except (OSError, ValueError, KeyError, TypeError):
        raise SignInStopped(502, "otp_mailbox_unavailable") from None
    raise SignInStopped(504, "otp_not_received")


STAGES = frozenset(("username", "password", "otp", "preferred_browser", "active_session", "ready", "loading"))
STOPS = {"bank_sign_in_rejected": 401, "bank_attention_required": 409, "verification_required": 409,
         "multiple_bank_tabs": 409}


def extension_call(action=None, step=None, value=None):
    """Ask for the current stage, or perform one sign-in step."""
    payload = b"T"
    if action:
        body = json.dumps({"action": action, "step": step, "value": value or ""}).encode()
        payload = b"L" + struct.pack("=H", len(body)) + body
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(16)
        client.connect(str(RUNTIME / "statement.sock"))
        client.sendall(payload)
        reply = bytearray()
        while block := client.recv(65536):
            reply.extend(block)
            if len(reply) > 4096:
                raise ValueError
    return json.loads(reply)


def settled_stage(desktop, samples=3):
    """The page stage once it has held still for a few polls, otherwise 'loading'."""
    last, count = None, 0
    for _ in range(samples * 2):
        if not desktop.remaining():
            raise SignInStopped(409, "browser_closed")
        try:
            reply = extension_call()
            stage = reply.get("stage") or reply.get("error")
        except (FileNotFoundError, ConnectionRefusedError):
            stage = "loading"  # Chrome is still connecting the extension.
        if stage not in STAGES and stage not in STOPS:
            stage = "loading"
        count = count + 1 if stage == last else 1
        last = stage
        if count == samples:
            return stage
        time.sleep(.7)
    return "loading"


def sign_in_and_read(desktop, credentials, progress):
    """Submit each step at most once. Any surprise stops the sign-in: it is never retried.

    A slow page is waited for until the window itself is about to close.
    """
    done, reads = set(), 0
    code_since = time.time()
    previous = None
    while True:
        stage = settled_stage(desktop)
        if stage != previous:
            previous = progress["stage"] = stage
            print("sign-in stage:", stage, flush=True)  # Stage names only, never page text.
        if stage in STOPS:
            raise SignInStopped(STOPS[stage], stage)
        if stage == "ready" and reads < 3:
            # A notice can open just after the dashboard does. Reading again is safe.
            reads += 1
            progress["signed_in"] = True
            status, data = read_current(desktop)
            if status == 200 or data["error"] != "bank_attention_required" or reads == 3:
                return status, data
            continue
        if stage not in ("loading", "ready") and stage not in done:
            done.add(stage)
            if stage in ("preferred_browser", "active_session"):
                reply = extension_call("dismiss", stage)
            else:
                value = (email_code(code_since, max(10, min(300, desktop.remaining() - 60)))
                         if stage == "otp" else credentials[stage])
                if stage == "password":
                    progress["password_sent"] = True
                    code_since = time.time() - 5
                reply = extension_call("submit", stage, value)
            if reply.get("success") is not True:
                raise SignInStopped(502, "login_form_changed")
        elif desktop.remaining() < 60:
            raise SignInStopped(504, "sign_in_incomplete" if done else "bank_login_page_unavailable")


def scrape(server, credentials):
    """One sign-in, one read, then close the window. Cools down to protect the account.

    max_seconds is for callers that cannot wait for the whole window.
    """
    wait = int(server.sign_in_after - time.monotonic())
    if wait > 0:
        return 429, {"success": False, "error": "wait_before_next_sign_in", "retry_after": wait}
    desktop = server.desktop
    if desktop.remaining():
        return 409, {"success": False, "error": "browser_in_use"}
    progress, status = {}, 503
    try:
        if desktop.start()[0] != 201:
            return 503, {"success": False, "error": "browser_unavailable"}
        if "max_seconds" in credentials:
            desktop.deadline = min(desktop.deadline, time.monotonic() + credentials["max_seconds"])
        status, data = sign_in_and_read(desktop, credentials, progress)
    except SignInStopped as stop:
        status, data = stop.status, {"success": False, "error": stop.code, "stage": progress.get("stage")}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            RuntimeError, struct.error, subprocess.SubprocessError):
        status, data = 503, {"success": False, "error": "extension_unavailable"}
    finally:
        desktop.stop()
        # The bank may count a failure after the password as a bad attempt. Once the
        # dashboard has opened the sign-in worked, whatever happens to the read.
        failed = progress.get("password_sent") and not progress.get("signed_in")
        server.sign_in_after = time.monotonic() + (30 * 60 if failed else 60)
    return status, data


class Request(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, status, data):
        body = json.dumps(data).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def has_body(self):
        lengths = self.headers.get_all("Content-Length", ["0"])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            return True
        length = lengths[0]
        if length == "0":
            return False
        # Reject all bodies. Drain small fixed-length ones so a client writing
        # headers and body separately can receive the 400 before we close.
        if len(length) <= 4 and length.isascii() and length.isdecimal() and int(length) <= 4096:
            try:
                self.rfile.read(int(length))
            except OSError:
                pass
        return True

    def credentials(self):
        """Exactly two short strings and an optional time limit, or None."""
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            return None
        if not (lengths[0].isascii() and lengths[0].isdecimal() and 0 < int(lengths[0]) <= 2048):
            return None
        try:
            data = json.loads(self.rfile.read(int(lengths[0])))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or set(data) - {"max_seconds"} != {"username", "password"}:
            return None
        if not all(isinstance(v, str) and v.strip() and len(v) <= 128 and v.isprintable()
                   for v in (data["username"], data["password"])):
            return None
        limit = data.get("max_seconds", LIMIT)
        if type(limit) is not int or not 90 <= limit <= LIMIT:
            return None
        return data

    def do_GET(self):
        if self.path in ("/extension", "/transactions"):
            if self.has_body():
                return self.reply(400, {"success": False, "error": "no_body_allowed"})
            seconds = self.server.desktop.remaining()
            read = self.path == "/transactions"
            if seconds < (50 if read else 12):
                return self.reply(409, {"success": False, "error": "session_expiring" if seconds else "browser_closed"})
            try:
                status, data = read_current(self.server.desktop) if read else browser_result(False)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                return self.reply(503, {"success": False, "error": "extension_unavailable"})
            return self.reply(status, data)
        if self.path != "/status":
            return self.reply(404, {"error": "Unknown route"})
        seconds = self.server.desktop.remaining()
        self.reply(200, {"running": bool(seconds), "expires_in": seconds})

    def do_POST(self):
        if self.path == "/scrape":
            credentials = self.credentials()
            if credentials is None:
                return self.reply(400, {"success": False, "error": "send_username_and_password"})
            return self.reply(*scrape(self.server, credentials))
        if self.has_body():
            return self.reply(400, {"error": "No request body allowed"})
        if self.path == "/sync":
            return self.reply(*sync(self.server.desktop))
        if self.path == "/stop":
            self.server.desktop.stop()
            return self.reply(200, {"window": "closed"})
        if self.path != "/start":
            return self.reply(404, {"error": "Unknown route"})
        try:
            result = self.server.desktop.start()
        except Exception as exc:
            self.server.desktop.stop()
            print("Launch failed:", type(exc).__name__, flush=True)
            return self.reply(503, {"error": "Chrome could not start"})
        self.reply(*result)


class Server(socketserver.UnixStreamServer):
    sign_in_after = 0

    def service_actions(self):
        self.desktop.remaining()


def serve():
    if os.getenv("LISTEN_PID") != str(os.getpid()) or os.getenv("LISTEN_FDS") != "1":
        raise RuntimeError("Use the private systemd socket")
    os.umask(0o077)
    with Server("", Request, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = socket.socket(fileno=3)
        if server.socket.family != socket.AF_UNIX:
            raise RuntimeError("Unix sockets only")
        server.desktop = Desktop()
        try:
            server.serve_forever(poll_interval=.5)
        finally:
            server.desktop.stop()


if __name__ == "__main__":
    serve()
