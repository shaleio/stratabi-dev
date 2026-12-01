/* StrataBI host bridge: the frame side (core/html_app.py inlines this into every app frame, and into
   an installed block's frame when its block.json asks for "bridge": ["params"]).

   The frame has a null origin and no network (CSP connect-src 'none'). It says hello to its page
   with the nonce it was rendered with; the page (assets/strata_app_bridge.js) answers once with one
   MessageChannel port, and everything after that goes over the port:

     frame -> page   {id, kind, ...}          kind: call | watch | download | setParam | onParam |
                                                    navigate | openExternal | copy | resize
     page -> frame   {kind: "reply", id, ok, value | error, code}
                     {kind: "param", name, value}
                     {kind: "theme", theme}

   Requests made before the port arrives are queued. An app frame gets window.StrataApp; a block frame
   gets window.__strataParams (setParam / onParam only), which its StrataBlock object picks up. */
(function () {
  "use strict";
  var island = document.getElementById("stratabi-init");
  if (!island) { return; }
  var init;
  try { init = JSON.parse(island.textContent); } catch (e) { return; }
  var bridge = init && init.bridge;
  if (!bridge || typeof bridge.nonce !== "string" || !bridge.nonce) { return; }

  var isApp = bridge.kind === "app";
  var port = null;
  var queue = [];
  var seq = 0;
  var pending = {};
  var runs = {};
  var values = {};
  var paramFns = {};
  var themeFns = [];
  var theme = init.theme || null;
  var own = Object.prototype.hasOwnProperty;

  function later(error) { setTimeout(function () { throw error; }, 0); }

  function post(message) {
    if (port) { port.postMessage(message); } else { queue.push(message); }
  }

  function request(kind, body) {
    return new Promise(function (resolve, reject) {
      seq += 1;
      var id = seq;
      var message = {id: id, kind: kind};
      for (var key in body) { if (own.call(body, key)) { message[key] = body[key]; } }
      pending[id] = {resolve: resolve, reject: reject};
      try {
        post(message);
      } catch (error) {   // a value the structured clone cannot carry (a function, a DOM node)
        delete pending[id];
        reject(new Error("StrataApp: that value cannot be sent (" + error.message + ")."));
      }
    });
  }

  function settle(message) {
    var entry = pending[message.id];
    if (!entry) { return; }
    delete pending[message.id];
    if (message.ok) {
      entry.resolve(message.value);
    } else {
      var error = new Error(String(message.error || "The request failed."));
      error.code = message.code || "error";
      entry.reject(error);
    }
  }

  function applyTheme(next) {
    if (!next || typeof next !== "object") { return; }
    theme = next;
    var style = document.documentElement.style;
    var colors = next.colors || {};
    for (var key in colors) { if (own.call(colors, key)) { style.setProperty("--sb-" + key, String(colors[key])); } }
    if (next.font) { style.setProperty("--sb-font", String(next.font)); }
    if (document.body) { document.body.style.colorScheme = next.mode === "dark" ? "dark" : "light"; }
    themeFns.slice().forEach(function (fn) { try { fn(theme); } catch (error) { later(error); } });
  }

  function deliver(name, value) {
    values[name] = value;
    (paramFns[name] || []).slice().forEach(function (fn) { try { fn(value, name); } catch (error) { later(error); } });
  }

  function onPortMessage(event) {
    var message = event.data || {};
    if (message.kind === "reply") { settle(message); }
    else if (message.kind === "param" && typeof message.name === "string") { deliver(message.name, message.value); }
    else if (message.kind === "theme") { applyTheme(message.theme); }
  }

  window.addEventListener("message", function (event) {
    if (port || event.source !== window.parent) { return; }
    var data = event.data;
    if (!data || data.type !== "strata-bridge:port" || data.nonce !== bridge.nonce) { return; }
    if (!event.ports || event.ports.length !== 1) { return; }
    port = event.ports[0];
    port.onmessage = onPortMessage;
    var waiting = queue;
    queue = [];
    waiting.forEach(function (message) { port.postMessage(message); });
  });

  // Hello, until the page answers (its script may still be loading); the page hands one port per
  // rendered frame and ignores every later hello.
  var tries = 0;
  (function hello() {
    if (port || tries > 40) { return; }
    tries += 1;
    window.parent.postMessage({type: "strata-bridge:hello", nonce: bridge.nonce}, "*");
    setTimeout(hello, tries < 10 ? 100 : 500);
  })();

  function setParam(name, value) { return request("setParam", {name: String(name), value: value}); }

  function onParam(name, fn) {
    name = String(name);
    if (typeof fn !== "function") { throw new TypeError("StrataApp.onParam(name, fn): fn must be a function."); }
    var first = !paramFns[name];
    (paramFns[name] = paramFns[name] || []).push(fn);
    if (first) {
      request("onParam", {name: name}).catch(function (error) { later(error); });
    } else if (own.call(values, name)) {
      try { fn(values[name], name); } catch (error) { later(error); }
    }
    return function off() {
      var list = paramFns[name] || [];
      var at = list.indexOf(fn);
      if (at !== -1) { list.splice(at, 1); }
    };
  }

  if (!isApp) {
    window.__strataParams = Object.freeze({setParam: setParam, onParam: onParam});
    return;
  }

  var TERMINAL = {SUCCEEDED: true, FAILED: true, CANCELLED: true};

  function watch(run, onUpdate) {
    var id = run && typeof run === "object" ? run.run : run;
    var op = run && typeof run === "object" ? run.op : runs[id];
    if (typeof id !== "string" || !id) { return Promise.reject(new Error("StrataApp.watch(run): run is what call() returned for an async op.")); }
    var delay = 800;
    return new Promise(function (resolve, reject) {
      (function poll() {
        request("watch", {op: op, run: id}).then(function (state) {
          if (typeof onUpdate === "function") { try { onUpdate(state); } catch (error) { later(error); } }
          if (state && TERMINAL[state.status]) {
            // A JSON result resolves to the value; a file (CSV, Markdown, ...) to its artifact
            // {format, name, bytes, text?}, which download(handle) saves.
            if (state.status === "SUCCEEDED") { resolve(own.call(state, "result") ? state.result : state.artifact); }
            else {
              var error = new Error(String(state.message || "The run failed."));
              error.code = "failed";
              reject(error);
            }
            return;
          }
          delay = Math.min(5000, Math.round(delay * 1.4));
          setTimeout(poll, delay);
        }, reject);
      })();
    });
  }

  function measure() {
    var root = document.documentElement;
    var body = document.body;
    return Math.max(root ? root.scrollHeight : 0, body ? body.scrollHeight : 0);
  }

  window.StrataApp = Object.freeze({
    contract: 1,
    app: init.app || null,
    /* Run one of the operations this app's module declares. sync ops resolve to their JSON result;
       async ops resolve to a handle ({op, run, status}) for watch(). */
    call: function (op, args) {
      return request("call", {op: String(op), args: args === undefined ? {} : args}).then(function (value) {
        if (value && typeof value === "object" && typeof value.run === "string") { runs[value.run] = value.op; }
        return value;
      });
    },
    watch: watch,
    setParam: setParam,
    onParam: onParam,
    download: function (run, filename) {
      var id = run && typeof run === "object" ? run.run : run;
      var op = run && typeof run === "object" ? run.op : runs[id];
      return request("download", {op: op, run: id, filename: filename === undefined ? null : String(filename)});
    },
    navigate: function (path) { return request("navigate", {path: String(path)}); },
    openExternal: function (url) { return request("openExternal", {url: String(url)}); },
    theme: function (fn) {
      if (typeof fn === "function") {
        themeFns.push(fn);
        try { fn(theme); } catch (error) { later(error); }
      }
      return theme;
    },
    copy: function (text) { return request("copy", {text: String(text)}); },
    resize: function (height) {
      return request("resize", {height: height === undefined || height === null ? measure() : height});
    }
  });
})();
