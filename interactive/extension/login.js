// Owner-requested sign-in. Runs only when the private native host asks for it.
// Fills one step at a time with the value it is given. Stores and logs nothing.
(() => {
  "use strict";
  const origin = "https://www.combankdigital.com";
  const steps = {
    username: {
      field: '#login-form [textbox-id="username"] input[type="text"],' +
        '#login-form [ng-model="wrapper.username"] input[type="text"],' +
        '#login-form input[type="text"][placeholder="Username"]',
      button: '#login-form input[type="submit"][value="Continue"]'
    },
    password: {
      field: '#login-form input[type="password"]',
      button: '#login-form input[type="submit"][value="Login"]'
    },
    otp: {
      field: 'input[type="text"][placeholder="OTP"],input[autocomplete="one-time-code"]',
      button: 'input[type="submit"][value="Login"]'
    }
  };
  // The only two notices this may close. Anything else stops the sign-in.
  const notices = {
    preferred_browser: {text: /preferred browser/i, button: "a.submit-confirmation"},
    active_session: {text: /active session|already active/i, button: "a.close-dialog"}
  };
  const rejected = /invalid|incorrect|locked|rejected|wrong|expired|failed/i;
  const dialogs = 'dialog[open],[role=dialog],[role=alertdialog],.ui-dialog';

  const visible = el => el.checkVisibility({visibilityProperty: true, opacityProperty: true})
      && el.getClientRects().length > 0;
  const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  const one = (selector, root) => { const found = all(selector, root); return found.length === 1 ? found[0] : null; };
  const text = el => el.innerText?.trim() || "";
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const fail = error => ({success: false, error});

  function reachable(el) {
    if (el.disabled || el.readOnly || el.closest('[inert],[aria-hidden="true"],[aria-disabled="true"]')) return false;
    el.scrollIntoView({block: "center"});
    const box = el.getBoundingClientRect();
    const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return hit === el || el.contains(hit);
  }

  function noticeDialog(name) {
    return all(dialogs).find(el => notices[name].text.test(text(el)));
  }

  function stage() {
    if (location.origin !== origin || window !== window.top) return "bank_attention_required";
    for (const name of Object.keys(notices)) if (noticeDialog(name)) return name;
    // Labels read "message.…" until the bank's text has loaded, or for good if it was refused.
    if (all(".modal-overlay").length || all("#login-form input").some(el =>
        (el.type === "submit" ? el.value : el.placeholder).startsWith("message."))) return "loading";
    const alerts = all(dialogs + ",.alert-danger").map(text);
    if (alerts.some(s => s.startsWith("message."))) return "loading";
    if (alerts.some(s => rejected.test(s))) return "bank_sign_in_rejected";
    if (alerts.length) return "bank_attention_required";
    for (const name of ["otp", "password", "username"])
      if (one(steps[name].field) && one(steps[name].button)) return name;
    const other = globalThis.bankPanels.state();
    return other === "login_required" ? "loading" : other;
  }

  let busy = false;
  async function submit(name, value) {
    if (busy) return fail("busy");
    if (!Object.hasOwn(steps, name) || typeof value !== "string" || !value) return fail("bad_step");
    busy = true;
    const {field, button} = steps[name];
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    try {
      // Angular can swap the input while it is being filled, so look it up each
      // time. Nothing is sent to the bank until the single click at the end.
      for (const end = performance.now() + 6000; performance.now() < end; await pause(200)) {
        if (stage() !== name) continue;
        let input = one(field);
        if (!input || !reachable(input)) continue;
        if (input.value !== value) {
          input.focus();
          input = one(field);
          if (!input) continue;
          setValue.call(input, value);
          input.dispatchEvent(new Event("input", {bubbles: true}));
          input.dispatchEvent(new Event("change", {bubbles: true}));
          // The bank's form only takes the value when the box loses focus. Without
          // this, its Continue and Login buttons silently do nothing.
          input.blur();
          input.dispatchEvent(new FocusEvent("blur"));
          continue;
        }
        const go = one(button);
        if (!go || !reachable(go)) continue;
        go.click();
        return {success: true};
      }
      const left = one(field);
      if (left) setValue.call(left, "");
      return fail("login_form_changed");
    } finally {
      busy = false;
    }
  }

  function dismiss(name) {
    const box = Object.hasOwn(notices, name) && noticeDialog(name);
    const button = box && one(notices[name].button, box);
    if (!button) return fail("bank_attention_required");
    button.click();
    return {success: true};
  }

  // Files are injected again for every request. Keep the first copy so `busy` holds.
  globalThis.bankLogin ??= Object.freeze({stage, submit, dismiss});
})();
