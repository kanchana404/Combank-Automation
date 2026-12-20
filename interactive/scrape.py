#!/usr/bin/env python3
"""Sign in once through the VPS browser and print both accounts as JSON.

The username and password are prompted for, then sent over SSH on standard input.
They never appear in a command line, a file or a log.
"""
import argparse
import getpass
import json
from pathlib import Path
import subprocess
import sys
import warnings

CURL = ("curl --disable --silent --show-error --max-time 1000 "
        "--unix-socket /run/combank-browser-control.sock "
        "--header 'Content-Type: application/json' --data-binary @- http://localhost/scrape")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Verified SSH user@host for the Reelbot VPS")
    parser.add_argument("--identity", type=Path, default=Path.home()/".ssh/id_ed25519")
    args = parser.parse_args()
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        credentials = {"username": getpass.getpass("ComBank username: "),
                       "password": getpass.getpass("ComBank password: ")}
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        sys.exit("Run in a private interactive terminal. Nothing submitted.")
    if not all(v.strip() for v in credentials.values()):
        sys.exit("Both fields are required. Nothing submitted.")
    print("Signing in on the VPS. It waits for the bank as long as needed, up to 15 minutes.", file=sys.stderr)
    reply = subprocess.run([
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=12", "-o", "ServerAliveInterval=10",
        "-i", str(args.identity), "--", args.target, CURL,
    ], input=json.dumps(credentials).encode(), stdout=subprocess.PIPE)
    try:
        result = json.loads(reply.stdout)
    except ValueError:
        sys.exit("No answer from the VPS. Check its status before trying again.")
    print(json.dumps(result, indent=2))
    sys.exit(0 if result.get("success") is True else 1)


if __name__ == "__main__":
    main()
