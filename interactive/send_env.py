#!/usr/bin/env python3
"""Copy this project's .env to the VPS and give the sign-in service its Gmail login.

Run from the repository with its venv, and again whenever a secret is replaced:
    venv/bin/python interactive/send_env.py root@VPS_HOST

Values travel over SSH on standard input and are never printed. On the server the
full .env is readable by root only. The service gets just the three Gmail values.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
REMOTE = """
import grp, json, os, sys
data = json.load(sys.stdin)
group = grp.getgrnam("combank-browser").gr_gid
for path, text, gid, mode in (("/etc/combank-browser/combank.env", data["env"], 0, 0o600),
                              ("/opt/combank-browser/gmail.json", json.dumps(data["gmail"]), group, 0o640)):
    new = path + ".new"
    if os.path.lexists(new):
        os.unlink(new)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
    os.chown(new, 0, gid)
    os.chmod(new, mode)
    os.replace(new, path)
    print("saved", path)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="Verified SSH user@host for the Reelbot VPS")
    parser.add_argument("--identity", type=Path, default=Path.home()/".ssh/id_ed25519")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    from main import load_tokens
    token = load_tokens()
    if not token or not token.refresh_token:
        sys.exit("No saved Gmail token found. Nothing sent.")
    payload = {"env": (ROOT / ".env").read_text(), "gmail": {
        "client_id": token.client_id, "client_secret": token.client_secret,
        "refresh_token": token.refresh_token}}
    sys.exit(subprocess.run([
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=12", "-i", str(args.identity),
        "--", args.target, "python3 -I -c '" + REMOTE.replace("'", '"') + "'",
    ], input=json.dumps(payload).encode()).returncode)


if __name__ == "__main__":
    main()
