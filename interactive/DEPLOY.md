# Deploy the ComBank scraper on a VPS

This sets up a VPS that signs in to ComBank in a normal Chrome window, reads both accounts, and returns them as JSON from a private HTTPS address. Use it for a new server, or jump to [Update an existing server](#update-an-existing-server).

```
Vercel cron ── HTTPS + token ──> Caddy ──> combank-api ──> combank-browser ──> Chrome + extension ──> ComBank
                                                                  └── reads the emailed code from Gmail
```

Replace `VPS_HOST` with the server's IP address and `YOUR_DOMAIN` with its web address everywhere below. Steps marked **Mac** run in Terminal from this `interactive` folder. Steps marked **VPS** run as root on the server.

The update steps were run as written on 20 December 2026. The new-server steps were written from that same working server and have not been tried on a blank one yet, so check each result as you go.

## What you need

- Ubuntu 24.04 on x86-64, with 2 GB of memory or more. The browser may use up to 1.5 GB.
- SSH access as root with the key `~/.ssh/id_ed25519`. Connect once by hand first, so the server's host key is saved.
- A domain or subdomain with an A record pointing at the server. On Cloudflare, use "DNS only".
- This project's `.env` with `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `MONGODB_URI`, and a Gmail token already saved in MongoDB. See [MONGODB_SETUP.md](../MONGODB_SETUP.md).
- The project's Python environment in `../venv`.

## Set up a new server

### 1. Install the packages (VPS)

```sh
apt-get update
apt-get install -y curl openssl python3 caddy xauth xvfb fonts-liberation tigervnc-standalone-server tigervnc-tools
install -d -m0755 /etc/apt/keyrings
curl -fsSL https://dl.google.com/linux/linux_signing_key.pub -o /etc/apt/keyrings/combank-google.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/combank-google.asc] https://dl.google.com/linux/chrome/deb/ stable main" > /etc/apt/sources.list.d/combank-google.list
apt-get update
apt-get install -y google-chrome-stable
```

Open only SSH and web traffic:

```sh
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw enable
```

### 2. Create the browser account and folders (VPS)

```sh
useradd --system --user-group --no-create-home --home-dir /var/lib/combank-browser --shell /usr/sbin/nologin combank-browser
install -d -o root -g combank-browser -m0750 /opt/combank-browser
install -d -m0755 /opt/google/chrome/extensions /etc/opt/chrome/native-messaging-hosts
```

### 3. Copy this folder to the server (Mac)

```sh
HOST=root@VPS_HOST
ssh $HOST 'rm -rf /root/combank-stage && mkdir -m700 /root/combank-stage'
COPYFILE_DISABLE=1 tar --no-xattrs --exclude __pycache__ -cf - . | ssh $HOST 'tar -xf - -C /root/combank-stage --no-same-owner'
```

### 4. Install the browser service and the extension (VPS)

```sh
cd /root/combank-stage
install -m0640 -g combank-browser browser_api.py /opt/combank-browser/
install -m0644 combank-browser.service combank-browser.socket /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now combank-browser.socket
curl -fsS --unix-socket /run/combank-browser-control.sock http://localhost/status
bash install-reader.sh
```

The status line should say `"running": false`. The installer should end with `Installed dedicated reader` and a version. Chrome's "Broken pipe" messages in between are harmless.

### 5. Send the Gmail login (Mac)

```sh
../venv/bin/python send_env.py $HOST
```

### 6. Set up the web address (VPS)

On a server used only for this, replace `/etc/caddy/Caddyfile` with:

```
YOUR_DOMAIN {
	import /etc/caddy/combank.caddy
	respond 404
}
```

If the server already hosts something, keep its file and add only the `import` line inside the existing site block. Do not reload Caddy yet. The next step does it.

### 7. Create the token and install the endpoint (Mac)

This makes a token if `.env` has none, and sends only its SHA-256 to the server.

```sh
grep -q '^SCRAPE_API_TOKEN=' ../.env || printf '\nSCRAPE_API_TOKEN=%s\n' "$(openssl rand -hex 32)" >> ../.env
grep '^SCRAPE_API_TOKEN=' ../.env | cut -d= -f2- | tr -d '\n' | shasum -a 256 | cut -c1-64 | ssh $HOST 'cat > /root/combank-stage/api/token.sha256'
ssh $HOST 'cd /root/combank-stage/api && bash install-api.sh'
```

### 8. Load the extension (Mac)

Chrome only starts using a new extension version the second time it opens, so this opens and closes the window twice. It enters no bank details.

```sh
ssh $HOST 'c() { curl -sS --max-time 70 --unix-socket /run/combank-browser-control.sock "$@"; }
for n in 1 2; do c -X POST http://localhost/start >/dev/null; sleep 14; c http://localhost/extension; c -X POST http://localhost/stop; sleep 3; done
rm -rf /root/combank-stage'
```

The second check must show `"state": "login_required", "extension": "connected"`. That also proves the bank's login page loads from this server. If it stays on `loading`, the bank may be refusing that provider's addresses. Try another provider before going further.

### Pin Finance Tracker's accounts (VPS)

For a tracker with an established LKR and USD pair, use version 1.2.0 or later. The native host can restrict the reader to these two accounts even when ComBank lists additional products. Keep the file off Git and out of the extension package.

1. From the verified active accounts in Finance Tracker, prepare a private JSON object with exactly the keys `LKR` and `USD`. Each value is the full account number as a string, preserving leading zeros. Transfer it over SSH without printing it or putting it in command arguments.
2. Install it as `/opt/combank-browser/reader/accounts.json` owned by `root:combank-browser` with mode `0640`.
3. Create `/etc/systemd/system/combank-browser.service.d/accounts.conf` with these lines:

   ```ini
   [Service]
   Environment=COMBANK_ACCOUNTS_FILE=/opt/combank-browser/reader/accounts.json
   ```

4. Run `systemctl daemon-reload`. Restart the browser service only when idle and outside any sign-in cooldown. The reader installer preserves both files on subsequent updates.

Once configured, a missing or malformed file, an unknown first account, an absent or ambiguous target, or a currency mismatch stops the read. The HTTP caller cannot change the pair. Installations without the variable still require exactly two distinct visible numbers.

### 9. Test it (Mac)

Check the address and token. This never opens the bank:

```sh
curl -sS https://YOUR_DOMAIN/combank/status -H "Authorization: Bearer $(grep '^SCRAPE_API_TOKEN=' ../.env | cut -d= -f2-)"
```

It should answer `{"success": true, "ready": true}`. Then do one real sign-in, which takes about a minute:

```sh
python3 scrape.py $HOST
```

### 10. Connect Vercel

Set these in the Finance Tracker project, then redeploy it. Environment changes only reach new deployments.

| Variable | Value |
| --- | --- |
| `SCRAPE_API_URL` | `https://YOUR_DOMAIN/combank/scrape` |
| `SCRAPE_API_TOKEN` | The value from `.env` |
| `SCRAPE_USERNAME`, `SCRAPE_PASSWORD` | The ComBank login |

The cron must send the token as `Authorization: Bearer <token>`. Never put it in the address, because addresses are logged.

Finance Tracker accepts only one scraper address. If `YOUR_DOMAIN` changes, also change `endpoint` in its `lib/ledger/statement-contract.ts`, or every run stops with "SCRAPE_API_URL does not match".

When moving to a new server, switch `SCRAPE_API_URL` only after step 9 works. Then stop the old server with `systemctl disable --now combank-api.socket combank-api.service combank-browser.socket combank-browser.service`.

## Update an existing server

1. If anything in `extension/` changed, raise `version` in `extension/manifest.json`. Chrome ignores an update with the same number.
2. Back up the current version (Mac):

   ```sh
   HOST=root@VPS_HOST
   ssh $HOST 'b=/root/combank-backup-$(date +%Y%m%d-%H%M) && mkdir -m700 $b && cp -a /opt/combank-browser /opt/combank-api /etc/caddy/Caddyfile $b/ && echo $b'
   ```

3. Copy the folder again with [step 3](#3-copy-this-folder-to-the-server-mac).
4. Run the tests on the server, then install (Mac):

   ```sh
   ssh $HOST 'cd /root/combank-stage && python3 -B -m unittest test_signin test_browser_api test_bridge test_launcher test_integration test_public_api && bash install-reader.sh'
   ```

5. Repeat [step 7](#7-create-the-token-and-install-the-endpoint-mac) and [step 8](#8-load-the-extension-mac), then the address check from step 9.

The installers stop without changing anything if a browser window is open.

To go back, copy `browser_api.py` and `reader/` from the backup to `/opt/combank-browser/`, and `public_api.py` to `/opt/combank-api/`. Restart `combank-browser.service` and `combank-api.service`. For an older extension, reinstall the old source with a higher version number instead, because Chrome will not downgrade.

## Replace a secret

| Secret | What to do |
| --- | --- |
| Endpoint token | Change `SCRAPE_API_TOKEN` in `.env`, repeat steps 3 and 7, update Vercel and redeploy. |
| Google client secret or Gmail token | Update `.env` and the saved token, then repeat step 5. |
| ComBank password | Update `SCRAPE_PASSWORD` in Vercel and redeploy. The server does not store it. |

## When something fails

```sh
ssh $HOST 'journalctl -u combank-api -u combank-browser --since "1 hour ago" --no-pager'
```

The log has only stage names and result codes. [README.md](README.md#automatic-sign-in) explains each error.

| Sign | Likely cause |
| --- | --- |
| HTTP 401 | Wrong token, or Vercel was not redeployed after changing it. |
| HTTP 404 or another app's page | The `import` line is missing from `/etc/caddy/Caddyfile`. |
| HTTP 502 with an empty body | `combank-api` is not running. Check `systemctl status combank-api.socket`. |
| `wait_before_next_sign_in` | Wait the seconds in `retry_after`. After a failed sign-in this is 30 minutes, to avoid locking the account. |
| `unknown_action` or an old version | Chrome has not loaded the new extension. Repeat step 8. |
| `login_form_changed`, or `accounts_unavailable` with a `detail` | The bank changed its page. `detail` names the step to look at in `extension/`. |

## Where things are on the server

| Path | Contents |
| --- | --- |
| `/opt/combank-browser/` | Browser service, extension and Gmail login |
| `/opt/combank-api/` | HTTPS endpoint |
| `/etc/combank-browser/reader.pem` | The extension's signing key. A new server makes its own. |
| `/etc/combank-browser/combank.env` | A copy of `.env`, readable by root only |
| `/etc/combank-api/token.sha256` | Hash of the endpoint token |
| `/etc/caddy/combank.caddy` | The web route, imported by the Caddyfile |
| `/var/lib/combank-browser/` | Chrome's own profile |
