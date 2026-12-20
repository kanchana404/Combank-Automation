#!/usr/bin/env python3
"""Start one interactive VPS browser over SSH. Never enter bank details in this script."""
import argparse
import json
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time


def call(control, method, path, *, allow_state=False):
    data = subprocess.check_output([
        "curl", "--disable", "--silent", "--show-error", "--noproxy", "*",
        "--max-time", "200", "--unix-socket", str(control),
        "--request", method, "http://localhost/" + path,
    ])
    answer = json.loads(data)
    if "error" in answer and not allow_state:
        raise RuntimeError(answer["error"])
    return answer


def collect(control, deadline):
    # Poll only extension state. Never click a login button or request a secret.
    print("Waiting for the ComBank dashboard. Sign in only inside the VPS browser.", file=sys.stderr)
    last = None
    while time.monotonic() < deadline - 60:
        info = call(control, "GET", "extension", allow_state=True)
        state = info.get("state", info.get("error"))
        if state == "ready":
            result = call(control, "GET", "transactions")
            if result.get("source") != "combank_digital" or result.get("success") is not True:
                raise RuntimeError("No complete bank statement returned.")
            print(json.dumps(result, indent=2), flush=True)
            return
        if state in ("browser_closed", "session_expiring"):
            raise RuntimeError(state)
        if state != last:
            print("Bank tab:", state, file=sys.stderr)
            last = state
        time.sleep(2)
    raise RuntimeError("No signed-in dashboard before timeout.")


def run(target, identity, check, sync=False):
    if not check and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("Run from an interactive terminal without redirection.")
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="cb-view-") as temp:
        control = Path(temp) / "control.sock"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        tunnel = subprocess.Popen([
            "ssh", "-NT", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "IdentitiesOnly=yes", "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=12", "-i", str(identity),
            "-L", f"{control}:/run/combank-browser-control.sock",
            "-L", f"127.0.0.1:{port}:/run/combank-browser/view.sock",
            "--", target,
        ])
        started = False
        try:
            deadline = time.monotonic() + 20
            while not control.exists():
                if tunnel.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Could not open the private SSH tunnel.")
                time.sleep(.1)
            if sync:
                previous = call(control, "GET", "status")
                if previous.get("running"):
                    collect(control, time.monotonic() + previous["expires_in"])
                    return
            result = call(control, "POST", "start")
            started = True
            deadline = time.monotonic() + result["expires_in"]
            if check:
                with socket.create_connection(("127.0.0.1", port), timeout=8) as viewer:
                    banner = viewer.makefile("rb").readline(32)
                    if not banner.startswith(b"RFB "):
                        raise RuntimeError("Unexpected viewer response")
                if not call(control, "GET", "status")["running"]:
                    raise RuntimeError("The browser exited early.")
                print("Private tunnel, browser process and viewer connection OK.")
                return
            print("Temporary Screen Sharing password:", result.pop("view_code"), flush=True)
            print("Enter that code only in the Mac Screen Sharing prompt.")
            print("Enter your bank details only inside the ComBank Digital page.")
            print("Sign out of the bank, then press Return here to close the window.")
            print("The window closes automatically after 15 minutes.", flush=True)
            subprocess.run(["open", f"vnc://127.0.0.1:{port}"], check=True)
            if sync:
                collect(control, deadline)
                print("Read complete. Sign out inside Chrome, then press Return to close.", flush=True)
            while tunnel.poll() is None and time.monotonic() < deadline:
                if select.select([sys.stdin], [], [], 5)[0]:
                    sys.stdin.readline()
                    break
                if not call(control, "GET", "status")["running"]:
                    break
        finally:
            try:
                if started and tunnel.poll() is None:
                    call(control, "POST", "stop")
                    print("VPS window closed.")
                elif started:
                    print("SSH disconnected. The server will expire the window within 15 minutes.")
            finally:
                if tunnel.poll() is None:
                    tunnel.terminate()
                tunnel.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Verified SSH user@host for the Reelbot VPS")
    parser.add_argument("--identity", type=Path, default=Path.home()/".ssh/id_ed25519")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Test only, with no sign-in")
    group.add_argument("--sync", action="store_true", help="Print both live panels once the bank dashboard opens")
    args = parser.parse_args()
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        run(args.target, args.identity, args.check, args.sync)
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
