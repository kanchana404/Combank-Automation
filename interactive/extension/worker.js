// Only the local native host can ask for a status, a fresh statement read, or one
// sign-in step. Sign-in values pass straight to the bank tab: nothing is stored.
// No page messaging, stored results or network requests.
const site = "https://www.combankdigital.com";
let channel;
let reconnects = 0;

const signIn = {
  stage: () => ({success: true, stage: globalThis.bankLogin.stage()}),
  submit: (step, value) => globalThis.bankLogin.submit(step, value),
  dismiss: step => globalThis.bankLogin.dismiss(step)
};

async function request(action, step = "", value = "", accounts) {
  const login = Object.hasOwn(signIn, action);
  if (!login && !["state", "read"].includes(action)) return {success: false, error: "unknown_action"};
  const tabs = await chrome.tabs.query({url: site + "/*"});
  if (!tabs.length) return {success: false, error: "open_bank_tab"};
  if (tabs.length !== 1) return {success: false, error: "multiple_bank_tabs"};
  const tab = tabs[0];
  if (!tab.active || tab.discarded || new URL(tab.url).origin !== site)
    return {success: false, error: "select_bank_tab"};
  if (tab.status !== "complete") return {success: false, error: "loading"};
  if (login) {
    const target = {tabId: tab.id, frameIds: [0]};
    await chrome.scripting.executeScript({target, world: "ISOLATED", files: ["panels.js", "login.js"]});
    const [reply] = await chrome.scripting.executeScript({
      target, world: "ISOLATED", func: signIn[action], args: [step, value]
    });
    return reply?.result || {success: false, error: "page_unavailable"};
  }
  const injection = {target: {tabId: tab.id, frameIds: [0]}, world: "ISOLATED"};
  const pinned = action === "read" && accounts !== undefined;
  if (pinned) await chrome.scripting.executeScript({...injection, files: ["panels.js"]});
  const result = await chrome.scripting.executeScript(pinned
    ? {...injection, func: pair => globalThis.bankPanels.read(pair), args: [accounts]}
    : {...injection, files: ["panels.js", action + ".js"]});
  if (result.length !== 1 || result[0].frameId !== 0 || !result[0].result)
    return {success: false, error: "page_unavailable"};
  const current = await chrome.tabs.query({url: site + "/*"});
  if (current.length !== 1 || current[0].id !== tab.id || !current[0].active ||
      current[0].status !== "complete" || new URL(current[0].url).origin !== site)
    return {success: false, error: "select_bank_tab"};
  return result[0].result;
}

function connect() {
  if (channel) return;
  const port = channel = chrome.runtime.connectNative("com.finance.statement_reader");
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    if (channel === port) {
      channel = null;
      // Only restore the local transport. Never repeat a request or a bank action.
      if (reconnects++ < 2) setTimeout(connect, 1500);
    }
  });
  port.onMessage.addListener(async message => {
    const {nonce, action, step, value} = message;
    if (!/^[a-f0-9]{32}$/.test(nonce)) return;
    let result;
    try { result = await request(action, step, value, message.accounts); }
    catch { result = {success: false, error: "page_unavailable"}; }
    if (channel === port) port.postMessage({nonce, result});
  });
}
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
