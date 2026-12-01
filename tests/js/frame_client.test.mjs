// The frame side of the host bridge (stratabi/data/bridge/frame_client.js), in a fake sandboxed frame.
// Run: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const CLIENT = fs.readFileSync(new URL("../../stratabi/data/bridge/frame_client.js", import.meta.url), "utf8");
const plain = (value) => JSON.parse(JSON.stringify(value));

function makeFrame(init) {
  const listeners = {};
  const hellos = [];
  const parent = {postMessage: (data, target) => hellos.push({data: plain(data), target})};
  const style = {};
  const ctx = {
    console, JSON, Promise, Object,
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms || 0, 5)),
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    document: {
      getElementById: (id) => (id === "stratabi-init" && init ? {textContent: JSON.stringify(init)} : null),
      documentElement: {style: {setProperty: (k, v) => { style[k] = v; }}, scrollHeight: 640},
      body: {style: {}, scrollHeight: 600},
    },
  };
  ctx.window = ctx;
  ctx.parent = parent;
  vm.createContext(ctx);
  vm.runInContext(CLIENT, ctx);

  function deliver(event) { for (const fn of listeners.message || []) { fn(event); } }

  // The page's side: answer with a port (as assets/strata_app_bridge.js does).
  function connect(nonce, source = parent) {
    const channel = new MessageChannel();
    const seen = [];
    const waiters = [];
    channel.port1.onmessage = (e) => { seen.push(e.data); waiters.splice(0).forEach((w) => w()); };
    deliver({source, data: {type: "strata-bridge:port", nonce}, ports: [channel.port2]});
    async function next() {
      for (;;) {
        if (seen.length) { return seen.shift(); }
        await new Promise((r) => waiters.push(r));
      }
    }
    return {port: channel.port1, next, seen, close: () => channel.port1.close()};
  }

  return {ctx, hellos, style, deliver, connect};
}

const APP = {theme: {mode: "dark", colors: {text: "#fff"}}, app: {module_id: "mailapp"}, bridge: {kind: "app", nonce: "n-1"}};

test("no bridge in the init payload: nothing is defined and nothing is said", async () => {
  const f = makeFrame({theme: {}});
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(f.hellos.length, 0);
  assert.equal(f.ctx.StrataApp, undefined);
  assert.equal(f.ctx.__strataParams, undefined);
});

test("the frame says hello with its nonce and takes one port, from its parent only", async () => {
  const f = makeFrame(APP);
  assert.deepEqual(f.hellos[0], {data: {type: "strata-bridge:hello", nonce: "n-1"}, target: "*"});
  const pending = f.ctx.StrataApp.call("state", {a: 1});            // queued until the port arrives
  const stranger = f.connect("n-1", {});                            // not the parent
  const wrong = f.connect("other");                                 // not this frame's nonce
  const page = f.connect("n-1");
  const sent = plain(await page.next());
  assert.deepEqual(sent, {id: 1, kind: "call", op: "state", args: {a: 1}});
  page.port.postMessage({kind: "reply", id: 1, ok: true, value: {reports: []}});
  assert.deepEqual(plain(await pending), {reports: []});
  const again = f.connect("n-1");                                   // a second port is refused
  f.ctx.StrataApp.call("state");
  assert.equal(plain(await page.next()).id, 2);
  assert.equal(again.seen.length + stranger.seen.length + wrong.seen.length, 0);
  const hellos = f.hellos.length;
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(f.hellos.length, hellos);                            // hello stops once connected
  [stranger, wrong, page, again].forEach((c) => c.close());
});

test("errors carry their code; async ops are watched to the end", async () => {
  const f = makeFrame(APP);
  const page = f.connect("n-1");
  const refused = f.ctx.StrataApp.call("do", {});
  const m1 = plain(await page.next());
  page.port.postMessage({kind: "reply", id: m1.id, ok: false, error: "args not valid", code: "bad_args"});
  await assert.rejects(refused, (e) => e.code === "bad_args" && e.message === "args not valid");

  const started = f.ctx.StrataApp.call("run", {sql: "select 1"});
  const m2 = plain(await page.next());
  page.port.postMessage({kind: "reply", id: m2.id, ok: true, value: {op: "run", run: "r".repeat(64), status: "RUNNING"}});
  const handle = await started;
  const updates = [];
  const done = f.ctx.StrataApp.watch(handle, (state) => updates.push(plain(state).status));
  const w1 = plain(await page.next());
  assert.deepEqual([w1.kind, w1.op, w1.run], ["watch", "run", "r".repeat(64)]);
  page.port.postMessage({kind: "reply", id: w1.id, ok: true, value: {status: "RUNNING"}});
  const w2 = plain(await page.next());
  page.port.postMessage({kind: "reply", id: w2.id, ok: true, value: {status: "SUCCEEDED", result: {rows: 3}}});
  assert.deepEqual(plain(await done), {rows: 3});
  assert.deepEqual(updates, ["RUNNING", "SUCCEEDED"]);

  const failing = f.ctx.StrataApp.watch(handle.run);                // a bare run id: the op is remembered
  const w3 = plain(await page.next());
  assert.equal(w3.op, "run");
  page.port.postMessage({kind: "reply", id: w3.id, ok: true, value: {status: "FAILED", message: "syntax error"}});
  await assert.rejects(failing, /syntax error/);
  page.close();
});

test("watch shows progress messages and resolves a file result to its artifact", async () => {
  const f = makeFrame(APP);
  const page = f.connect("n-1");
  const handle = {op: "export", run: "e".repeat(64), status: "RUNNING"};
  const messages = [];
  const done = f.ctx.StrataApp.watch(handle, (state) => messages.push(plain(state).message || plain(state).status));
  const w1 = plain(await page.next());
  page.port.postMessage({kind: "reply", id: w1.id, ok: true, value: {status: "RUNNING", message: "Waiting for the query to finish."}});
  const w2 = plain(await page.next());
  const artifact = {format: "csv", name: "result.csv", bytes: 12, text: "a,b\r\n1,2\r\n"};
  page.port.postMessage({kind: "reply", id: w2.id, ok: true, value: {status: "SUCCEEDED", artifact}});
  assert.deepEqual(plain(await done), artifact);
  assert.deepEqual(messages, ["Waiting for the query to finish.", "SUCCEEDED"]);

  const json = f.ctx.StrataApp.watch(handle);
  const w3 = plain(await page.next());
  page.port.postMessage({kind: "reply", id: w3.id, ok: true, value: {status: "SUCCEEDED", result: null}});
  assert.equal(await json, null);                                   // a JSON null is a result, not a file
  page.close();
});

test("params, theme and resize", async () => {
  const f = makeFrame(APP);
  const page = f.connect("n-1");
  const heard = [];
  const off = f.ctx.StrataApp.onParam("region", (value, name) => heard.push([name, value]));
  const sub = plain(await page.next());
  assert.deepEqual([sub.kind, sub.name], ["onParam", "region"]);
  page.port.postMessage({kind: "reply", id: sub.id, ok: true, value: null});
  page.port.postMessage({kind: "param", name: "region", value: "west"});
  page.port.postMessage({kind: "param", name: "other", value: "x"});
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(heard, [["region", "west"]]);
  off();
  page.port.postMessage({kind: "param", name: "region", value: "east"});

  const themes = [];
  assert.equal(f.ctx.StrataApp.theme((t) => themes.push(plain(t).mode)).mode, "dark");
  page.port.postMessage({kind: "theme", theme: {mode: "light", colors: {text: "#111", background: "#fff"}}});
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(themes, ["dark", "light"]);
  assert.equal(f.style["--sb-background"], "#fff");
  assert.deepEqual(heard, [["region", "west"]]);

  f.ctx.StrataApp.resize();
  const r = plain(await page.next());
  assert.deepEqual([r.kind, r.height], ["resize", 640]);           // measured when not given
  assert.throws(() => f.ctx.StrataApp.onParam("x", "not a function"), {name: "TypeError"});
  assert.ok(Object.isFrozen(f.ctx.StrataApp));
  page.close();
});

test("a block frame gets setParam / onParam only", async () => {
  const f = makeFrame({theme: {}, bridge: {kind: "params", nonce: "b-1"}});
  assert.equal(f.ctx.StrataApp, undefined);
  assert.deepEqual(Object.keys(f.ctx.__strataParams).sort(), ["onParam", "setParam"]);
  const page = f.connect("b-1");
  f.ctx.__strataParams.setParam("region", "east");
  assert.deepEqual(plain(await page.next()), {id: 1, kind: "setParam", name: "region", value: "east"});
  page.close();
});
