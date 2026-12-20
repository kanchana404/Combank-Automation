#!/bin/bash
# Run on the VPS as root, from a staged copy of this folder, with the browser idle. See DEPLOY.md.
# token.sha256 (the hash, never the token) must be staged beside this file.
set -euo pipefail
umask 077
control=/run/combank-browser-control.sock
site=/etc/caddy/Caddyfile
id combank-browser >/dev/null  # Only a server prepared with DEPLOY.md has this account.
test "$(curl -fsS --unix-socket "$control" http://localhost/status | python3 -c 'import json,sys;print(json.load(sys.stdin)["running"])')" = False
grep -qxE '[0-9a-f]{64}' token.sha256
python3 -m py_compile public_api.py
id combank-api >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin combank-api
install -d -o root -g combank-api -m0750 /opt/combank-api
install -o root -g combank-api -m0640 public_api.py /opt/combank-api/public_api.py
install -d -m0700 /etc/combank-api
install -m0600 token.sha256 /etc/combank-api/token.sha256
install -m0644 combank-api.service combank-api.socket /etc/systemd/system/
install -D -m0644 control-access.conf /etc/systemd/system/combank-browser.socket.d/api.conf
systemctl daemon-reload
systemctl stop combank-browser.service
systemctl restart combank-browser.socket
systemctl start combank-browser.service
systemctl enable --now combank-api.socket
systemctl restart combank-api.service

install -m0644 combank.caddy /etc/caddy/combank.caddy
if ! grep -q 'import /etc/caddy/combank.caddy' "$site"; then
    echo "Add 'import /etc/caddy/combank.caddy' inside your site block in $site, then run this again." >&2
    exit 1
fi
# Caddy keeps serving its current config unless the new one is valid.
caddy validate --config "$site" --adapter caddyfile >/dev/null 2>&1 || { echo "$site is not valid. Nothing was reloaded." >&2; exit 1; }
systemctl reload caddy
systemctl is-active combank-browser.service combank-api.service caddy
echo "Installed cron API"
