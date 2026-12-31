// Run with the standard node test runner. No real tab or bank request.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("./extension/worker.js", import.meta.url), "utf8");
const nonce = "a".repeat(32);
const tab = {id: 4, active: true, status: "complete", url: "https://www.combankdigital.com/"};

function fixture(list, answer) {
  const output = [], calls = [];
  let start, installed, read, disconnect;
  const port = {
    onMessage: {addListener(f) { read = f; }},
    onDisconnect: {addListener(f) { disconnect = f; }},
    postMessage(message) {output.push(message);}
  };
  const chrome = {
    runtime: {
      onStartup: { addListener(f) {start = f;} },
      onInstalled: { addListener(f) {installed = f;} },
      connectNative(name) {
        assert.equal(name,"com.finance.statement_reader");
        return port;
      }
    },
    tabs: {query: async ({url}) => {
      assert.equal(url,"https://www.combankdigital.com/*");
      return typeof list === "function" ? list() : list;
    }},
    scripting: {executeScript: async options => {
      calls.push(options);
      if (answer instanceof Error) throw answer;
      return [{frameId:0, result:answer}];
    }}
  };
  runInNewContext(source,{chrome,URL,setTimeout:()=>{}});
  start();
  installed();
  return {
    async ask(action, key = nonce, accounts) {
      await read({action, nonce:key, accounts});
      return JSON.parse(JSON.stringify(output));
    },
    calls, disconnect
  };
}

test("runs only in one active top-level ComBank tab and correlates the reply", async () => {
  const reply = {success:true, state:"login_required"};
  const f = fixture([tab],reply);
  assert.deepEqual(await f.ask("state"),[{nonce, result:reply}]);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls)),[{
    target:{tabId:4,frameIds:[0]},world:"ISOLATED",files:["panels.js","state.js"]
  }]);
  f.disconnect();
});

test("pinned read passes the local pair into the isolated top frame only", async () => {
  const pair = {LKR:"1111111111",USD:"2222222222"};
  const f = fixture([tab], {success:true});
  await f.ask("read",nonce,pair);
  assert.deepEqual([...f.calls[0].files],["panels.js"]);
  assert.equal(f.calls[1].world,"ISOLATED");
  assert.equal(f.calls[1].args[0],pair);
  assert.equal(typeof f.calls[1].func,"function");
});

test("no tab, multiple tabs, unrelated and background pages do not run scripts", async () => {
  for(const list of [[],[tab,tab],[{...tab,url:"https://example.net/"}],[{...tab,active:false}],[{...tab,status:"loading"}]]) {
    const f = fixture(list);
    const [message] = await f.ask("read");
    assert.equal(message.result.success,false);
    assert.equal(f.calls.length,0);
  }
});

test("bad nonces and unsupported actions never run code", async () => {
  const f = fixture([tab]);
  assert.deepEqual(await f.ask("read","short"),[]);
  assert.equal((await f.ask("unknown"))[0].result.error,"unknown_action");
  assert.equal(f.calls.length,0);
});

test("does not leak exception text or reuse a previous response", async () => {
  const bad = fixture([tab],new Error("private"));
  assert.deepEqual(await bad.ask("read"),[{nonce,result:{success:false,error:"page_unavailable"}}]);
  const result = {success:true,accounts:[{currency:"LKR"},{currency:"USD"}]};
  const ok = fixture([tab],result);
  assert.deepEqual(await ok.ask("read"),[{nonce,result}]);
  assert.equal(ok.calls[0].files[1],"read.js");
});


test("discard data when the active bank tab changes during the read", async () => {
  let calls = 0;
  const f = fixture(() => calls++ ? [{...tab,id:9}] : [tab], {success:true});
  assert.deepEqual(await f.ask("read"),[{nonce,result:{success:false,error:"select_bank_tab"}}]);
});

test("sign-in steps go only to the bank tab and only through known actions", async () => {
  const f = fixture([tab],{success:true});
  assert.deepEqual(JSON.parse(JSON.stringify(await f.ask("stage"))),[{nonce,result:{success:true}}]);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls[0].files)),["panels.js","login.js"]);
  assert.equal(typeof f.calls[1].func,"function");
  const elsewhere = fixture([{...tab,url:"https://example.net/"}],{success:true});
  assert.equal((await elsewhere.ask("submit"))[0].result.error,"select_bank_tab");
  assert.equal(elsewhere.calls.length,0);
  assert.equal((await fixture([tab]).ask("constructor"))[0].result.error,"unknown_action");
});
