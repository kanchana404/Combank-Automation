#!/usr/bin/python3 -I
"""Native Messaging host for one dedicated Chrome session. No TCP, files or logs of results."""
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import struct
import sys
import time

PATH = Path("/run/combank-browser/statement.sock")
MAXIMUM = 4 * 1024 * 1024


def receive(size, deadline):
    buffer = bytearray()
    while len(buffer) < size:
        if not select.select([0], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError
        piece = os.read(0, min(65536, size - len(buffer)))
        if not piece:
            raise EOFError
        buffer.extend(piece)
    return bytes(buffer)


def request(action, **extra):
    nonce = secrets.token_hex(16)
    msg = json.dumps({"action": action, "nonce": nonce, **extra}).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(msg)) + msg)
    sys.stdout.buffer.flush()
    deadline = time.monotonic() + {"read": 160, "submit": 12}.get(action, 8)
    length, = struct.unpack("=I", receive(4, deadline))
    if not 0 < length <= MAXIMUM:
        raise ValueError
    result = json.loads(receive(length, deadline))
    if result.get("nonce") != nonce or not isinstance(result.get("result"), dict):
        raise ValueError
    return result["result"]


def signin_step(client):
    """Read one length-prefixed sign-in step. Only known fields go to the extension."""
    with client.makefile("rb") as stream:
        size, = struct.unpack("=H", stream.read(2))
        data = json.loads(stream.read(size))
    if data["action"] not in ("submit", "dismiss"):
        raise ValueError
    return request(data["action"], step=str(data["step"]), value=str(data.get("value", "")))


def read_accounts():
    """Only the local operator can choose the pair. Never accept it from HTTP."""
    path = os.environ.get("COMBANK_ACCOUNTS_FILE")
    if path is None:
        return request("read")
    try:
        accounts = json.loads(Path(path).read_text())
        if (not isinstance(accounts, dict) or set(accounts) != {"LKR", "USD"} or
                not all(isinstance(v, str) and re.fullmatch(r"[0-9]{8,14}", v)
                        for v in accounts.values()) or accounts["LKR"] == accounts["USD"]):
            raise ValueError
    except (OSError, ValueError):
        return {"success": False, "error": "accounts_unavailable", "detail": "account_list:configuration"}
    result = request("read", accounts=accounts)
    if result.get("success") is True:
        rows = result.get("accounts")
        if (not isinstance(rows, list) or len(rows) != 2 or
                any(not isinstance(r, dict) or r.get("currency") not in ("USD", "LKR") or
                    r.get("account_number") != accounts[r["currency"]] for r in rows) or
                rows[0]["currency"] == rows[1]["currency"]):
            return {"success": False, "error": "accounts_unavailable", "detail": "account_picker:unexpected_pair"}
    return result


def serve():
    manifest = json.loads((Path(__file__).parent / "com.finance.statement_reader.json").read_text())
    if len(sys.argv) < 2 or [sys.argv[1]] != manifest["allowed_origins"]:
        return
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX) as server:
        PATH.unlink(missing_ok=True)
        server.bind(str(PATH))
        server.listen(1)
        while True:
            readable, _, _ = select.select([server, 0], [], [])
            if 0 in readable:
                return
            with server.accept()[0] as client:
                client.settimeout(3)
                _, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.getuid():
                    continue
                kind = client.recv(1)
                action = {b"S": "state", b"R": "read", b"T": "stage"}.get(kind)
                if action or kind == b"L":
                    if action == "read":
                        result = read_accounts()
                    else:
                        result = request(action) if action else signin_step(client)
                    try:
                        client.sendall(json.dumps(result, allow_nan=False).encode())
                    except OSError:
                        pass


if __name__ == "__main__":
    try:
        serve()
    except (OSError, ValueError, EOFError, TypeError, AttributeError, RecursionError):
        sys.exit(1)
