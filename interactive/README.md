# Private ComBank browser on Linode

This launcher starts regular Google Chrome on the Reelbot VPS. It provides a temporary display over SSH for owner-operated sign-in. The bank login stays inside Chrome. It does not use Selenium or attach a debugger. Credentials are submitted only by `POST /scrape`, described below. The existing scraper and Finance cron remain separate.

## From a Mac terminal

Run from the Combank-Automation repository, substituting your verified SSH host.

```sh
python3 interactive/open_chrome.py root@VPS_HOST
```

The launcher uses the Mac's SSH key and checks the existing host key. To use another key, pass `--identity /path/to/key`. The terminal prints a temporary Screen Sharing password and opens the Mac viewer. Enter the password only in Screen Sharing. If the browser asks to save your banking password, decline. Check the address is https://www.combankdigital.com/ before signing in.

The session lasts at most 15 minutes. Keep the authenticated ComBank dashboard in the foreground. The extension can only read visible savings tables while the bank allows access. Sign out of ComBank, then press Return in Terminal to close the window and the SSH tunnel. Closing the viewer alone leaves the timer running.

## Read-only Chrome extension

Use the optional `--sync` launcher flag to wait for the owner to sign in and then print the two visible account panels once. This flag never signs in for you. If the viewer is already running, the flag attaches to its read-only endpoint without closing the window. The response contains private financial data. Keep it out of logs.

The private browser control socket has two read routes. `GET /extension` returns only the connection and tab state. `GET /transactions` reads the current LKR and USD tables from the open signed-in tab. It returns `source=combank_digital`, `read_at`, and `accounts` only after validating both panels. The timestamp is the time the panels were read. It cannot prove there are new postings or that every page of history is displayed. There is no database fallback, scheduled job or write to Finance Tracker.

For an endpoint-only caller, use a single bodyless request from a trusted terminal.

```sh
ssh -T -o StrictHostKeyChecking=yes -i ~/.ssh/id_ed25519 root@VPS_HOST \
  'curl --disable --silent --show-error --fail-with-body --max-time 200 --unix-socket /run/combank-browser-control.sock -X POST http://localhost/sync'
```

`POST /sync` uses an open dashboard, or starts a regular Chrome window and closes only that window after the check. It returns the same two panels as `GET /transactions`. This route never types or submits credentials. HTTP 409 with `login_required` means an owner sign-in is necessary. A verification or bank attention prompt also returns 409. A missing extension or browser is a 503, and a dashboard load timeout is a 504. Treat all of these as incomplete. Do not advance the last successful import time or retry sign-in. The request does not schedule or run Finance Tracker's daily cron.

The two GET routes reject missing sessions. A login, verification or alert screen stops the read. The extension has no cookie or password API. Its native messaging host restricts connections to this extension and serves only a private Unix socket. The installation is scoped to the systemd namespace of the dedicated browser. Keep the signing key under /etc/combank-browser private and out of version control.

## Statement response

A successful read has `source=combank_digital`, `bank_name`, `read_at` in UTC, `scope=visible_statement_rows`, `account_count`, `transaction_count` and `accounts`. The total counts visible rows across both accounts. Never add LKR and USD amounts together.

Each account includes `account_number`, `currency`, `current_balance`, `available_balance`, `total_holds`, `transaction_count`, `oldest_transaction_date`, `latest_transaction_date` and `transactions`. The account's `balance` is an alias of `available_balance` for existing importers. Dates for the range use YYYY-MM-DD.

Each transaction includes the bank's date (DD/MM/YYYY), credit or debit `type`, `amount`, `currency`, `description`, `extra_details` when displayed, and `balance_after`. The row's legacy `available_balance` is the same post-transaction balance. Money is returned as text to preserve the bank's precision and formatting. A row the bank still shows without a running balance is listed in `pending_transactions` instead of `transactions`, because importers use that balance to recognise a row they already stored. `total_holds` is `Not found` when the bank shows no hold line. An account with no postings has an empty list and null dates. Missing or malformed required balance fields cause the read to fail. Errors do not contain partial accounts or raw page text.

The endpoint reads the tables visible at the time of the request. It does not assert that all pages of history are available or that every returned row is new. Check the date range before reconciling with a previous statement. There is no write to Finance Tracker.

## Automatic sign-in

`POST /scrape` takes a JSON body with exactly `username` and `password`. It opens a normal Chrome window, and the extension fills the username, password and emailed code, reads both accounts, and closes the window. From a Mac terminal:

```sh
python3 interactive/scrape.py root@VPS_HOST
```

The response has the same shape as `/transactions`. Credentials are held in memory for that request only. Each step is submitted at most once and nothing is retried. A slow page is waited for until the 15-minute window is about to close. The service log records stage names only. If the sign-in fails after the password is sent, the next one is refused for 30 minutes (HTTP 429) to avoid locking the account. Otherwise, including when the dashboard opened but the read failed, the wait is 60 seconds. Restarting the service clears this wait. The extension closes only the "preferred browser" and "active session" notices. Any other prompt stops the sign-in.

| Error | Meaning |
| --- | --- |
| `bank_login_page_unavailable` | The login page never became usable. Nothing was sent. |
| `bank_sign_in_rejected` | The bank refused the sign-in. Check the details by hand before trying again. |
| `verification_required` | A code is needed and no mailbox is configured. |
| `otp_not_received` | No new code arrived from the bank within 5 minutes. |
| `sign_in_incomplete` | The page stopped moving forward after a step. `stage` says where. |
| `accounts_unavailable` | Signed in, but an account could not be read. `detail` names the step and the check, such as `second_account:row`. |

For emailed codes, send this project's `.env` and saved Gmail token to the server. Run it again whenever a secret is replaced:

```sh
venv/bin/python interactive/send_env.py root@VPS_HOST
```

This writes the full `.env` to `/etc/combank-browser/combank.env` (root only) and the three Gmail values the service uses to `/opt/combank-browser/gmail.json`. Only a code from combank.net or combankdigital.com that arrives after the password is sent is used.

An optional `max_seconds` (90 to 900) shortens the wait for callers that cannot hold a request open for 15 minutes.

Anyone with root on this server, or its SSH key, can use this route. The window is closed without signing out of the bank.

## HTTPS endpoint for the daily cron

`api/` holds a small service that Caddy exposes as `https://YOUR_DOMAIN/combank/`. Both routes need `Authorization: Bearer <token>`.

| Route | Use |
| --- | --- |
| `POST /combank/scrape` | Signs in and returns the statement response above. The body needs `username` and `password`; other fields are ignored. |
| `GET /combank/status` | Says whether the browser is free. It never opens a window. |

It runs as its own `combank-api` user with no network access, allows one scrape at a time, and stops after 225 seconds because Finance Tracker gives up at 240. Bank credentials come with each call and are not kept on the server. A 401 always means a wrong token. A bank refusal is a 502 with `bank_sign_in_rejected`. The service log has the result code, the step that failed and the duration only.

The token is `SCRAPE_API_TOKEN` in this project's `.env`. The server keeps only its SHA-256 in `/etc/combank-api/token.sha256`. To replace it, change it in `.env` and in Vercel, write the new hash to that file, and restart `combank-api.service`.

[DEPLOY.md](DEPLOY.md) covers installing and updating it. It depends on one `import` line in `/etc/caddy/Caddyfile`. If another app on the same server replaces that file, add the line back.

## Status and troubleshooting

Check the private session state without opening a window.

```sh
ssh -o StrictHostKeyChecking=yes -i ~/.ssh/id_ed25519 root@VPS_HOST 'curl -fsS --unix-socket /run/combank-browser-control.sock http://localhost/status'
```

If an old session was interrupted, close it only when nobody is using it.

```sh
ssh -o StrictHostKeyChecking=yes -i ~/.ssh/id_ed25519 root@VPS_HOST 'curl -fsS --unix-socket /run/combank-browser-control.sock -X POST http://localhost/stop'
```

The launcher uses `curl --unix-socket "$control" -X POST http://localhost/start` through its own SSH tunnel. The response includes a private temporary viewer code. Never paste this response into a chat or log. A second launch returns 409. Requests containing a body return 400. Only `/scrape` accepts a body.

`--check` opens and closes one test session without signing in. It verifies the viewer handshake and control socket. It does not prove the bank accepted a login.

## Server setup

Follow [DEPLOY.md](DEPLOY.md) to set up a new VPS or update the current one.

The control socket is open to root and the `combank-api` user only. The VNC display is a separate Unix socket inside a 0700 directory. The only public entry is the token-protected endpoint above. The Mac forwards its viewer port only on loopback. To remove the launcher from service after signing out, disable and stop `combank-browser.socket` and stop `combank-browser.service`. This does not delete browser data.

After an update, Chrome loads the new extension the second time the window opens. The installer expects the dedicated service to be idle and the extension version to increase for updates. It packages the extension locally and restarts that service. Unit tests use `test_bridge.py` and `test_panels.py`. The latter needs Playwright and Google Chrome. It runs against synthetic HTML only.

`test_login_page.py` loads the real extension in Chrome for Testing against a synthetic page.

Run the controller and launcher tests with `python3 -B -m unittest test_signin test_browser_api test_bridge test_launcher test_public_api` and the extension worker tests with `node --test test_worker.mjs`.

On Linux, `python3 -B -m unittest test_integration` checks curl, the Unix socket, native message framing, and correlation of response nonces using a synthetic browser peer.
