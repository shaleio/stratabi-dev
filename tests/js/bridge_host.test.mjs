// The page side of the host bridge (stratabi/assets/strata_app_bridge.js), in a fake page.
// Run: node --test tests/js/   (tests/test_bridge_js.py runs it with the Python suite when node is installed)
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const HOST = fs.readFileSync(new URL("../../stratabi/assets/strata_app_bridge.js", import.meta.url), "utf8");
const TILE = {id: "mail", block: {type: "html_app", config: {module_id: "mailapp"}}, _seal: "v1.1.x"};

function makePage({params = {region: "west", run: null}, responses = []} = {}) {
  const listeners = {};
  const fetches = [];
  const setProps = [];
  const opened = [];
  const navigation = [];
  const created = [];
  const frames = [];
  const grid = {getAttribute: (name) => (name === "data-strata-params" ? JSON.stringify(params) : null)};
  const ctx = {
    console, JSON, Promise, WeakMap, URL, MessageChannel, CustomEvent: class { constructor(type) { this.type = type; } },
    setTimeout: (fn) => setTimeout(fn, 0),
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    dispatchEvent(event) { navigation.push("event:" + event.type); },
    sessionStorage: {getItem: (k) => (k === "dashboard-runtime-session-store" ? JSON.stringify({runtime_session_id: "s1"}) : null)},
    location: {origin: "https://bi.example.com", assign: (href) => navigation.push("assign:" + href)},
    history: {pushState: (_s, _t, href) => navigation.push("push:" + href)},
    open: (url, target, features) => { opened.push([url, target, features]); return {}; },
    dash_clientside: {set_props: (id, props) => setProps.push([id, props])},
    navigator: {clipboard: {writeText: async (text) => { opened.push(["copy", text]); }}},
    fetch: async (url, init) => {
      fetches.push({url, init, body: JSON.parse(init.body)});
      const [status, json] = responses.shift() || [200, {ok: true, value: {echo: JSON.parse(init.body).op}}];
      return {status, json: async () => json};
    },
    getComputedStyle: () => ({getPropertyValue: (name) => ({"--bs-body-bg": "#0d1117", "--bs-body-color": "#e6edf3"})[name] || ""}),
    MutationObserver: class { observe() {} },
    document: {
      readyState: "complete",
      documentElement: {},
      body: {appendChild: (el) => created.push(el)},
      createElement: (tag) => ({tag, style: {}, setAttribute() {}, parentNode: null}),
      querySelectorAll: () => frames.map((f) => f.element),
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(HOST, ctx);

  function addFrame({kind = "app", nonce = "n-1", attrs = {}} = {}) {
    const posted = [];
    const win = {postMessage: (data, target, transfer) => posted.push({data, target, transfer})};
    const values = {"data-strata-bridge": kind, "data-strata-nonce": nonce, "data-strata-tile": JSON.stringify(TILE),
                    "data-strata-dashboard": "dash-key", "data-strata-external": JSON.stringify(["*.studio.sagemaker.aws", "docs.example.com"]),
                    ...attrs};
    const element = {contentWindow: win, isConnected: true, style: {}, closest: () => grid,
                     getAttribute: (name) => (name in values ? values[name] : null),
                     setAttribute: (name, value) => { values[name] = value; }};
    frames.push({element, win});
    return {element, win, posted};
  }

  function hello(frame, nonce, source = frame.win) {
    for (const fn of listeners.message || []) { fn({data: {type: "strata-bridge:hello", nonce}, source}); }
  }

  return {ctx, fetches, setProps, opened, navigation, created, addFrame, hello};
}

function connect(page, options) {
  const frame = page.addFrame(options);
  page.hello(frame, (options && options.nonce) || "n-1");
  assert.equal(frame.posted.length, 1);
  const port = frame.posted[0].transfer[0];
  const inbox = [];
  const waiters = [];
  port.onmessage = (e) => {
    inbox.push(e.data);
    waiters.splice(0).forEach((w) => w());
  };
  let seq = 0;
  async function ask(message) {
    seq += 1;
    const id = seq;
    port.postMessage({id, ...message});
    for (;;) {
      const found = inbox.find((m) => m.kind === "reply" && m.id === id);
      if (found) { return found; }
      await new Promise((r) => waiters.push(r));
    }
  }
  async function next(kind) {
    for (;;) {
      const at = inbox.findIndex((m) => m.kind === kind);
      if (at !== -1) { return inbox.splice(at, 1)[0]; }
      await new Promise((r) => waiters.push(r));
    }
  }
  return {frame, port, ask, next, inbox, close: () => port.close()};
}

test("one port per rendered frame, and only for that frame's own window and nonce", () => {
  const page = makePage();
  const frame = page.addFrame({nonce: "abc"});
  try {
    page.hello(frame, "abc", {postMessage() {}});          // another window
    page.hello(frame, "wrong");                              // not the nonce it was rendered with
    assert.equal(frame.posted.length, 0);
    page.hello(frame, "abc");
    page.hello(frame, "abc");                                // again: ignored
    assert.equal(frame.posted.length, 1);
    const {data, target, transfer} = frame.posted[0];
    assert.deepEqual(JSON.parse(JSON.stringify(data)), {type: "strata-bridge:port", nonce: "abc"});
    assert.equal(target, "*");
    assert.equal(transfer.length, 1);
    frame.element.setAttribute("data-strata-nonce", "def");  // re-rendered: a new document, a new port
    page.hello(frame, "def");
    assert.equal(frame.posted.length, 2);
  } finally {
    frame.posted.forEach((p) => p.transfer[0].close());
  }
});

test("call goes to the route with the tile, the dashboard and the session", async () => {
  const page = makePage({responses: [[200, {ok: true, value: {reports: 2}}], [403, {ok: false, error: "Withheld", code: "seal"}]]});
  const c = connect(page);
  const ok = await c.ask({kind: "call", op: "state", args: {x: 1}});
  assert.deepEqual([ok.ok, ok.value], [true, {reports: 2}]);
  const sent = page.fetches[0];
  assert.equal(sent.url, "/_strata/app/op");
  assert.equal(sent.init.method, "POST");
  assert.equal(sent.init.credentials, "same-origin");
  assert.equal(sent.init.headers["X-Strata-App"], "1");
  assert.equal(sent.init.headers["Content-Type"], "application/json");
  assert.deepEqual(sent.body, {kind: "call", tile: TILE, dashboard_key: "dash-key", runtime_session_id: "s1", op: "state", args: {x: 1}});
  const refused = await c.ask({kind: "call", op: "state", args: {}});
  assert.deepEqual([refused.ok, refused.error, refused.code], [false, "Withheld", "seal"]);
  const big = await c.ask({kind: "call", op: "state", args: {x: "y".repeat(300 * 1024)}});
  assert.equal(big.code, "too_large");
  assert.equal(page.fetches.length, 2);
  c.close();
});

test("a block frame gets params only", async () => {
  const page = makePage();
  const c = connect(page, {kind: "params"});
  for (const kind of ["call", "watch", "download", "navigate", "openExternal", "copy", "resize", "eval"]) {
    const r = await c.ask({kind, op: "state"});
    assert.equal(r.code, "forbidden", kind);
  }
  assert.equal((await c.ask({kind: "setParam", name: "region", value: "east"})).ok, true);
  assert.equal(page.fetches.length, 0);
  c.close();
});

test("setParam drives a page input through set_props; only inputs the page has", async () => {
  const page = makePage();
  const c = connect(page);
  assert.equal((await c.ask({kind: "setParam", name: "payroll", value: 1})).code, "unknown_param");
  assert.equal((await c.ask({kind: "setParam", name: "__proto__", value: 1})).code, "unknown_param");
  assert.equal((await c.ask({kind: "setParam", name: "region", value: {a: 1}})).code, "bad_value");
  assert.equal((await c.ask({kind: "setParam", name: "region", value: [[1]]})).code, "bad_value");
  assert.equal((await c.ask({kind: "setParam", name: "region", value: "x".repeat(9000)})).code, "too_large");
  assert.equal((await c.ask({kind: "setParam", name: "run", value: "r-17"})).ok, true);
  assert.deepEqual(JSON.parse(JSON.stringify(page.setProps)), [[{type: "tile-input", tile_id: "run"}, {value: "r-17"}]]);
  c.close();
});

test("onParam hears the starting value, then every change", async () => {
  const page = makePage();
  const c = connect(page);
  assert.equal((await c.ask({kind: "onParam", name: "region"})).ok, true);
  assert.deepEqual(await c.next("param"), {kind: "param", name: "region", value: "west"});
  page.ctx.StrataAppHost.inputs({_meta: {}, inputs: {region: "east", run: "r1"}});
  assert.deepEqual(await c.next("param"), {kind: "param", name: "region", value: "east"});
  page.ctx.StrataAppHost.inputs({inputs: {region: "east", run: "r2"}});   // region unchanged, run not asked for
  page.ctx.StrataAppHost.inputs({inputs: {region: "north"}});
  assert.deepEqual(await c.next("param"), {kind: "param", name: "region", value: "north"});
  assert.equal(c.inbox.filter((m) => m.kind === "param").length, 0);
  assert.equal((await c.ask({kind: "onParam", name: "salary"})).code, "unknown_param");
  c.close();
});

test("navigate stays on StrataBI", async () => {
  const page = makePage();
  const c = connect(page);
  for (const path of ["//evil.example/x", "https://evil.example", "javascript:alert(1)", "/\\evil.example", "/a b", "dashboard"]) {
    assert.equal((await c.ask({kind: "navigate", path})).code, "bad_path", path);
  }
  assert.equal((await c.ask({kind: "navigate", path: "/dashboard/apps/stratalake?run=1"})).ok, true);
  assert.equal((await c.ask({kind: "navigate", path: "/forge/"})).ok, true);
  assert.deepEqual(page.navigation, ["push:/dashboard/apps/stratalake?run=1", "event:_dashprivate_pushstate", "assign:/forge/"]);
  c.close();
});

test("openExternal opens https hosts the module lists, in a new tab without an opener", async () => {
  const page = makePage();
  const c = connect(page);
  for (const url of ["http://docs.example.com/", "https://evil.example/", "https://studio.sagemaker.aws/",
                     "https://x.studio.sagemaker.aws.evil.example/", "https://user:pw@docs.example.com/", "not a url"]) {
    assert.equal((await c.ask({kind: "openExternal", url})).code, "bad_url", url);
  }
  assert.equal((await c.ask({kind: "openExternal", url: "https://d-1.studio.sagemaker.aws/lab"})).ok, true);
  assert.equal((await c.ask({kind: "openExternal", url: "https://docs.example.com/guide"})).ok, true);
  assert.deepEqual(page.opened.map((o) => o[2]), ["noopener,noreferrer", "noopener,noreferrer"]);
  c.close();
});

test("resize is clamped, and an app page keeps the viewport height", async () => {
  const page = makePage();
  const c = connect(page);
  assert.deepEqual((await c.ask({kind: "resize", height: 50})).value, {height: 120});
  assert.equal(c.frame.element.style.height, "120px");
  assert.deepEqual((await c.ask({kind: "resize", height: 99999})).value, {height: 5000});
  assert.equal((await c.ask({kind: "resize", height: "tall"})).code, "bad_value");
  const p = connect(page, {nonce: "n-2", attrs: {"data-strata-page": "1"}});
  assert.deepEqual((await p.ask({kind: "resize", height: 300})).value, {ignored: true});
  c.close();
  p.close();
});

test("download starts the presigned artifact in a hidden frame", async () => {
  const page = makePage({responses: [[200, {ok: true, value: {url: "https://s3.example/x?sig=1"}}]]});
  const c = connect(page);
  const r = await c.ask({kind: "download", op: "run", run: "a".repeat(64), filename: "q3.csv"});
  assert.deepEqual(r.value, {started: true});
  assert.equal(page.fetches[0].body.run, "a".repeat(64));
  assert.equal(page.created[0].tag, "iframe");
  assert.equal(page.created[0].src, "https://s3.example/x?sig=1");
  c.close();
});

test("a removed frame's port stops answering", async () => {
  const page = makePage();
  const c = connect(page);
  c.frame.element.isConnected = false;
  c.port.postMessage({id: 99, kind: "setParam", name: "region", value: "east"});
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(page.setProps.length, 0);
  assert.equal(c.inbox.length, 0);
  c.close();
});
