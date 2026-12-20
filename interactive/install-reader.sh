#!/bin/bash
# Run on the VPS as root, from a staged copy of this folder, with the browser idle. See DEPLOY.md.
set -euo pipefail
umask 077
base=/opt/combank-browser
dest="$base/reader"
control=/run/combank-browser-control.sock
key=/etc/combank-browser/reader.pem
id combank-browser >/dev/null  # Only a server prepared with DEPLOY.md has this account.
test "$(curl -fsS --unix-socket "$control" http://localhost/status | python3 -c 'import json,sys;print(json.load(sys.stdin)["running"])')" = False
if pgrep -u combank-browser -x 'chrome|Xtigervnc' >/dev/null; then exit 12; fi
for js in panels.js state.js read.js login.js worker.js manifest.json; do test -s "extension/$js"; done
python3 -m py_compile browser_api.py native.py
install -d -o root -g combank-browser -m0750 "$dest" "$dest"/{registration,hosts}
install -d -m0700 /etc/combank-browser
build=$(mktemp -d /var/lib/combank-browser/build.XXXXXXXX)
chown combank-browser:combank-browser "$build"
install -d -o root -g combank-browser -m0750 "$build/extension"
install -m0640 -g combank-browser extension/* "$build/extension/"
args=()
if [ -f "$key" ]; then
    install -o combank-browser -g combank-browser -m0600 "$key" "$build/extension.pem"
    args+=("--pack-extension-key=$build/extension.pem")
fi
runuser -u combank-browser -- env HOME="$build" xvfb-run -a /usr/bin/google-chrome-stable \
    --user-data-dir="$build/packing" "--pack-extension=$build/extension" "${args[@]}"
test -s "$build/extension.crx"
test -s "$build/extension.pem"
chown root:root "$build/extension.pem"
chmod 0600 "$build/extension.pem"
if [ ! -e "$key" ]; then mv "$build/extension.pem" "$key"; else cmp "$build/extension.pem" "$key"; unlink "$build/extension.pem"; fi
id=$(openssl pkey -in "$key" -pubout -outform DER | sha256sum | cut -c1-32 | tr 0-9a-f a-p)
version=$(python3 -c "import json;print(json.load(open('extension/manifest.json'))['version'])")
install -m0640 -g combank-browser "$build/extension.crx" "$dest/extension.crx"
install -m0750 -g combank-browser native.py "$dest/native.py"
echo "{\"external_crx\":\"$dest/extension.crx\",\"external_version\":\"$version\"}" > "$dest/registration/$id.json"
cat > "$dest/com.finance.statement_reader.json" <<MANIFEST
{"name":"com.finance.statement_reader","description":"Private ComBank statement bridge","type":"stdio","path":"$dest/native.py","allowed_origins":["chrome-extension://$id/"]}
MANIFEST
chown root:combank-browser "$dest/registration/$id.json" "$dest/com.finance.statement_reader.json"
chmod 0640 "$dest/registration/$id.json" "$dest/com.finance.statement_reader.json"
install -m0640 -g combank-browser "$dest/com.finance.statement_reader.json" "$dest/hosts/"
test -f "$base/browser_api.orig" || cp -p "$base/browser_api.py" "$base/browser_api.orig"
install -m0640 -g combank-browser browser_api.py "$base/browser_api.py"
install -D -m0644 statement.conf /etc/systemd/system/combank-browser.service.d/statement.conf
systemctl daemon-reload
systemctl restart combank-browser.service
curl -fsS --max-time 8 --unix-socket "$control" http://localhost/status
echo "Installed dedicated reader $version"
