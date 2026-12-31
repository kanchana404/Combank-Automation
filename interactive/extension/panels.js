// Owner-requested read of the two visible savings statements. No sign-in handling.
(() => {
  "use strict";
  const origin = "https://www.combankdigital.com";
  const label = 'div[name="account"] .drop-down-label';
  const option = 'div[name="account"] ul.drop-down-list li span.ng-binding';
  const savings = 'li[class*="savings"]';
  const visible = el => el.checkVisibility({visibilityProperty: true, opacityProperty: true})
      && el.getClientRects().length > 0;
  const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  const text = el => el?.innerText?.trim() || "";
  const single = items => items.length === 1 ? items[0] : null;
  const one = (selector, root) => single(all(selector, root));
  const num = el => {
    const s = text(el);
    return /[*•]/.test(s) ? null : single(s.match(/\b\d{8,14}\b/g) || []);
  };

  // Which step was running and which check failed last. Fixed words only, never page text.
  let step = "", why = "";
  const not = reason => { why = reason; return null; };
  const attention = reason => { why = reason; return "bank_attention_required"; };

  function state() {
    if (location.origin !== origin || window !== window.top) return attention("other_page");
    if (document.hidden) return attention("tab_hidden");
    if (all('input[autocomplete="one-time-code"],input[placeholder*="OTP" i],input[placeholder*="verification code" i]').length)
      return "verification_required";
    if (all('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true],.ui-dialog,.modal,.alert-danger').length)
      return attention("notice");
    // The bank covers the page with "Please wait" during every request. That is only
    // loading. The same overlay with a title asks the owner to approve something.
    if (all(".spinner-modal").length) return "verification_required";
    if (all(".modal-overlay").length) return "loading";
    if (/(?:^|\/)login(?:$|[/?#])/i.test(location.pathname + location.hash) ||
        all('#login-form,input[type=password],input[placeholder="Username" i]').length)
      return "login_required";
    if (all(label).length > 1) return attention("two_pickers");
    return one(label) || all(savings).length ? "ready" : "loading";
  }

  function guard() {
    const s = state();
    if (s !== "ready" && s !== "loading") throw new Error(s);
    return s;
  }

  function click(el) {
    if (guard() !== "ready" || !el || !el.isConnected || !visible(el) ||
        !el.matches([label, option, savings].join(",")) ||
        el.closest('input,select,textarea,[inert],[aria-disabled=true],:disabled,[contenteditable]'))
      throw new Error("blocked");
    const link = el.closest("a[href]");
    const button = el.closest("button");
    if ((link && !["", "#"].includes(link.getAttribute("href"))) ||
        (button?.form && button.type !== "button")) throw new Error("blocked");
    // The bank's account picker selects on mousedown and ignores a plain click.
    el.dispatchEvent(new MouseEvent("mousedown", {bubbles: true, cancelable: true}));
    el.click();
  }

  const money = /^(?:(LKR|USD)\s*)?(-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?)$/;
  function amount(s, currency) {
    const match = money.exec(s);
    if (!match || (match[1] && match[1] !== currency)) return null;
    const n = Number(match[2].replaceAll(",", ""));
    return Number.isFinite(n) && Math.abs(n) < 1e13 ? n : null;
  }

  function validDate(s) {
    const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(s);
    if (!match) return false;
    const [, d, m, y] = match.map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    return dt.getUTCDate() === d && dt.getUTCMonth() === m - 1 && dt.getUTCFullYear() === y;
  }

  function balance(name, fallback) {
    const headings = all("li > span").filter(el => text(el).toLowerCase().replace(/[:\s]+$/, "") === name);
    if (!headings.length && fallback) return text(one(fallback));
    return headings.length === 1 ? text(one(":scope > strong", headings[0].parentElement)) : "";
  }

  function panel(expected, prior) {
    const account_number = num(one(label));
    if (!account_number || (expected && account_number !== expected) || all(option).length) return not("account_number");
    const current_balance = balance("current balance");
    const currency = money.exec(current_balance)?.[1];
    const available_balance = balance("available balance", "strong.amount-0.credits.ng-binding");
    // The bank leaves this line out when an account has no hold information.
    const total_holds = all("li").some(el => /total holds/i.test(text(el)))
      ? balance("total holds", 'li[ng-if*="holdAmount"] strong') : "Not found";
    if (!currency || prior?.data.currency === currency) return not("currency");
    if ([current_balance, available_balance].some(s => amount(s, currency) === null)) return not("balances");
    if (total_holds !== "Not found" && amount(total_holds, currency) === null) return not("holds");
    const rows = all('tbody tr[ng-repeat*="transaction"]');
    // No rows is only an answer when the bank itself says there are none.
    if (!rows.length && !/^no transactions/i.test(text(one("table.transactions tbody td.beneficiary")))) return not("no_rows");
    if (new Set(rows.map(r => r.closest("table"))).size > 1) return not("tables");
    const signatures = new Set(), transactions = [];
    for (const row of rows) {
      const cells = all("td.amount", row);
      const type = text(one("td span.arrow.icon", row)).toLowerCase();
      const date = text(one("td:nth-of-type(2)", row));
      const description = text(one("td:nth-of-type(3) div.no-border:not(.extra)", row));
      const value = amount(text(cells[0]), currency);
      // The bank shows "-" for a row that has no running balance yet.
      const after = text(cells[1]) === "-" ? "-" : amount(text(cells[1]), currency);
      if (!["credit", "debit"].includes(type) || !validDate(date) || !description ||
          cells.length !== 2 || value === null || after === null) return not("row");
      const key = JSON.stringify([date, type, description, value, after]);
      if (prior?.signatures.has(key)) return not("previous_account");  // Still showing the other account.
      signatures.add(key);
      transactions.push({type, date, description, amount: text(cells[0]), available_balance: text(cells[1]),
        // Remarks stay folded until the row is expanded, so read them without clicking.
        extra_details: (row.querySelector("div.extra.no-border")?.textContent || "").replace(/\s+/g, " ").trim()});
    }
    return {signatures, data: {account_number, currency, available_balance, current_balance,
      total_holds, transactions, transaction_count: transactions.length}};
  }

  async function waitFor(fn, stable = false) {
    const end = performance.now() + 30000;
    let last = "";
    while (performance.now() < end) {
      const value = guard() === "ready" && fn();
      if (value && !stable) return value;
      const fingerprint = value && JSON.stringify(value.data);
      if (fingerprint && fingerprint === last) return value;
      last = fingerprint;
      await new Promise(resolve => setTimeout(resolve, stable ? 400 : 150));
    }
    throw new Error(why || "incomplete");
  }

  async function switchAccount(current, expected, pair) {
    step = "account_picker";
    why = "";
    if (num(one(label)) !== current.data.account_number) throw new Error("changed");
    click(one(label));
    let other;
    if (pair) {
      // The menu can also list other products, repeated spans and masked cards.
      // Select only the configured counterpart, then verify the loaded panel.
      const counterpart = pair[current.data.currency === "LKR" ? "USD" : "LKR"];
      if (expected && expected !== counterpart) throw new Error("changed");
      other = await waitFor(() => {
        const matches = all(option).filter(el => text(el) === counterpart);
        if (!matches.length) return not("target_missing");
        const rows = new Set(matches.map(el => el.closest("li")));
        if (rows.size !== 1) return not("duplicate_target");
        return matches[0];
      });
    } else {
      const options = await waitFor(() => {
        const items = all(option).filter(el => /^\d{8,14}$/.test(text(el)));
        return items.length >= 2 && items;
      });
      const numbers = options.map(text);
      if (options.length !== 2 || !numbers.includes(current.data.account_number) ||
          numbers[0] === numbers[1]) throw new Error("ambiguous");
      other = options.find(el => text(el) !== current.data.account_number);
    }
    const target = text(other);
    if (expected && target !== expected) throw new Error("changed");
    click(other);
    step = "second_account";
    const next = await waitFor(() => panel(target, current), true);
    if (pair && pair[next.data.currency] !== next.data.account_number) throw new Error("unexpected_pair");
    return next;
  }

  let busy = false;
  async function read(pair) {
    if (busy) return {success: false, error: "busy"};
    busy = true;
    try {
      let first = null;
      step = "account_list";
      why = "";
      if (pair !== undefined && (!pair || ![pair.LKR, pair.USD].every(v =>
          typeof v === "string" && /^\d{8,14}$/.test(v)) || pair.LKR === pair.USD))
        throw new Error("configuration");
      await waitFor(() => true);
      const alreadyOpen = Boolean(one(label));
      if (!alreadyOpen) {
        let entries = all(savings);
        if (pair && entries.length > 1) {
          entries = entries.filter(el => [pair.LKR, pair.USD].includes(num(el)));
          if (!entries.length) throw new Error("target_missing");
        }
        if (entries.length > 2 || (entries.length === 2 &&
            (!entries.every(num) || num(entries[0]) === num(entries[1])))) throw new Error("ambiguous");
        first = num(entries[0]);
        click(entries[0]);
      }
      step = "first_account";
      const primary = await waitFor(() => panel(first), true);
      if (pair && pair[primary.data.currency] !== primary.data.account_number)
        throw new Error("unexpected_pair");
      const secondary = await switchAccount(primary, null, pair);
      // If the request began on an open panel, reselect it through the normal
      // account picker instead of returning the original on-screen snapshot.
      const refreshed = alreadyOpen ? await switchAccount(secondary, primary.data.account_number, pair) : primary;
      if (guard() !== "ready") throw new Error("changed");
      const accounts = [refreshed.data, secondary.data];
      return {success: true, accounts, account_count: accounts.length};
    } catch (e) {
      const s = state();
      if (s === "ready" || s === "loading")
        return {success: false, error: "accounts_unavailable", detail: step + ":" + e.message};
      return {success: false, error: s, detail: step + ":" + (why || "stopped")};
    } finally {
      busy = false;
    }
  }

  globalThis.bankPanels = Object.freeze({state, read});
})();
