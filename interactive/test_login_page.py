"""Load the real extension in Chrome for Testing against a synthetic bank page.

Needs Playwright with its Chromium installed.
Every request is answered locally. The real bank is never contacted.
"""
import os
from pathlib import Path
import tempfile

from playwright.sync_api import sync_playwright
from sample_accounts import _HTML

BASE = "https://www.combankdigital.com/"
PAGE = """<div id="app"></div><input type="text" placeholder="Username" id="other">
<script>
window.log = [];
const app = document.getElementById('app');
const notice = (text, cls, next) => { app.innerHTML =
  `<div class="ui-dialog" role="dialog">${text}<a class="button small ${cls}" href="#">OK</a></div>`;
  app.querySelector('a').onclick = e => { e.preventDefault(); log.push(cls); next(); }; };
function step(html, button, next) {
  app.innerHTML = `<div id="login-form">${html}<input type="submit" value="${button}" disabled></div>`;
  const go = app.querySelector('[type=submit]');
  // Like the bank's page: replace the box on first focus, enable the button after
  // input, and only hand the value to the form once the box loses focus.
  let model = '';
  const wire = el => { el.addEventListener('input', () => setTimeout(() => go.disabled = !el.value, 120));
    el.addEventListener('blur', () => model = el.value); };
  const first = app.querySelector('input'); wire(first);
  first.addEventListener('focus', () => { const copy = first.cloneNode(); wire(copy); first.replaceWith(copy); }, {once: true});
  go.onclick = () => { if (model) { log.push(model); next(); } };
}
const dashboard = () => { log.push(document.getElementById('other').value);
  document.getElementById('other').remove(); app.innerHTML = document.getElementById('dash').innerHTML; };
const start = () => step('<div textbox-id="username"><input type="text" placeholder="Username"></div>', 'Continue',
  () => step('<input type="password">', 'Login',
  () => step('<input type="text" placeholder="OTP">', 'Login',
  () => notice('Preferred browser', 'submit-confirmation',
  () => notice('We detected an already active session', 'close-dialog', dashboard)))));
/*START*/
</script><template id="dash">DASH</template>"""
MARKUP, SCRIPT = _HTML.split("<script>")
FULL = PAGE.replace("DASH", MARKUP) + "<script>" + SCRIPT


def run(context, worker, page):
    def ask(*args):
        return worker.evaluate("args => request(...args)", list(args))

    def load(html):
        page.unroute("**/*")
        page.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html)
                   if r.request.resource_type == "document" else r.abort())
        page.goto(BASE)
        page.bring_to_front()

    def stage():
        return ask("stage")["stage"]

    load(FULL.replace("/*START*/", "start();"))
    for name, value in (("username", "sample-user"), ("password", "sample-pass"), ("otp", "123456")):
        assert stage() == name, (name, stage())
        assert ask("submit", "password" if name == "username" else "username", "wrong") != {"success": True}
        assert ask("submit", name, value) == {"success": True}
    for name in ("preferred_browser", "active_session"):
        assert stage() == name
        assert ask("dismiss", name) == {"success": True}
    assert page.evaluate("log") == ["sample-user", "sample-pass", "123456", "submit-confirmation", "close-dialog", ""]  # decoy box untouched
    assert stage() == "ready"
    result = ask("read")
    assert result["success"] and [a["currency"] for a in result["accounts"]] == ["LKR", "USD"]

    def shows(extra, expected):
        load(FULL.replace("/*START*/", "start();" + extra))
        assert stage() == expected, (extra, stage())
        assert ask("submit", "username", "sample-user")["success"] is False
        assert page.evaluate("log") == []

    add = "document.body.insertAdjacentHTML('beforeend', `%s`);"
    # This is what Selenium sees: untranslated labels under an error and a spinner.
    shows("app.querySelector('[type=submit]').value='message.login.continue';" +
          add % '<div role="dialog">message.common.errors</div><div class="modal-overlay">message.common.pleaseWait</div>',
          "loading")
    shows(add % '<div role="dialog">Invalid username or password</div>', "bank_sign_in_rejected")
    shows(add % '<div role="dialog">Please approve this transfer</div>', "bank_attention_required")

    load(FULL.replace("/*START*/", "start();") + '<div style="position:fixed;inset:0;background:#fff"></div>')
    assert ask("submit", "username", "sample-user") == {"success": False, "error": "login_form_changed"}
    assert page.evaluate("log") == []
    page.goto("about:blank")
    assert ask("submit", "username", "sample-user") == {"success": False, "error": "open_bank_tab"}


if __name__ == "__main__":
    extension = str(Path(__file__).resolve().parent / "extension")
    with sync_playwright() as p, tempfile.TemporaryDirectory() as profile:
        context = p.chromium.launch_persistent_context(
            profile, channel="chromium", executable_path=os.environ.get("CHROME_FOR_TESTING"), headless=True,
            args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"])
        try:
            worker = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker")
            run(context, worker, context.pages[0])
        finally:
            context.close()
    print("Extension sign-in test passed")
