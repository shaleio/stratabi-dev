/* StrataBI host bridge: the page side.

   An embedded app (module type html_app) runs in a sandboxed frame with a null origin and no network.
   This script is the only way out: it hands each app frame one MessageChannel port, once per rendered
   frame, and answers what comes over it. A frame proves which rendered frame it is with the nonce the
   server put both in its document and on the <iframe> element (data-strata-nonce); the hello must also
   come from that element's own window.

     call / watch / download   POST /_strata/app/op (same origin, X-Strata-App header, the tile's seal);
                               the server checks sign-in, CSRF, the seal, module access, the op and its
                               args, sizes and rates, then runs the op as a tile run (core/html_app.py)
     setParam / onParam        page inputs through Dash's set_props, so native tiles re-run through
                               triggered_by; only inputs this page has (data-strata-params on the grid)
     navigate                  StrataBI paths only
     openExternal              https, hosts the module lists (data-strata-external)
     copy / resize / theme     clipboard, the frame's height, theme tokens

   An installed block whose block.json says "bridge": ["params"] gets setParam / onParam and nothing else
   (data-strata-bridge="params"). Nothing here authenticates the frame to the server: the server
   decides with the page's own session. */
(function () {
  "use strict";
  if (window.StrataAppHost) { return; }

  var ROUTE = "/_strata/app/op";
  var MAX_REQUEST = 256 * 1024;
  var MAX_PARAM = 8 * 1024;
  var MAX_COPY = 1024 * 1024;
  var MAX_INFLIGHT = 8;
  var APP_KINDS = ["call", "watch", "download", "setParam", "onParam", "navigate", "openExternal", "copy", "resize"];
  var PARAM_KINDS = ["setParam", "onParam"];
  var NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
  var states = new WeakMap();   // <iframe> -> {nonce, kind, port, subs, inflight}
  var live = [];                // frames with a port, for theme and param broadcasts
  var lastInputs = null;
  var lastTheme = null;

  function frames() { return document.querySelectorAll("iframe[data-strata-bridge]"); }

  function frameFor(source) {
    var list = frames();
    for (var i = 0; i < list.length; i += 1) {
      if (list[i].contentWindow === source) { return list[i]; }
    }
    return null;
  }

  function parseJSON(text, fallback) {
    try { return text ? JSON.parse(text) : fallback; } catch (e) { return fallback; }
  }

  // ---------------------------------------------------------------- the handshake --
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (!data || data.type !== "strata-bridge:hello" || typeof data.nonce !== "string") { return; }
    var frame = frameFor(event.source);
    if (!frame || frame.getAttribute("data-strata-nonce") !== data.nonce) { return; }
    var state = states.get(frame);
    if (state && state.nonce === data.nonce) { return; }   // this rendered frame already has its port
    if (state && state.port) { state.port.close(); }
    var kind = frame.getAttribute("data-strata-bridge") === "app" ? "app" : "params";
    var channel = new MessageChannel();
    state = {nonce: data.nonce, kind: kind, port: channel.port1, subs: {}, inflight: 0, frame: frame};
    states.set(frame, state);
    live.push(state);
    channel.port1.onmessage = function (e) { handle(state, e.data); };
    event.source.postMessage({type: "strata-bridge:port", nonce: data.nonce}, "*", [channel.port2]);
  });

  function alive(state) {
    if (state.frame.isConnected && states.get(state.frame) === state) { return true; }
    state.port.close();
    var at = live.indexOf(state);
    if (at !== -1) { live.splice(at, 1); }
    return false;
  }

  function reply(state, message, ok, value, code) {
    if (!alive(state)) { return; }
    var out = {kind: "reply", id: message && message.id};
    if (ok) { out.ok = true; out.value = value === undefined ? null : value; }
    else { out.ok = false; out.error = String(value || "Refused."); out.code = code || "refused"; }
    state.port.postMessage(out);
  }

  // ---------------------------------------------------------------- requests --
  function handle(state, message) {
    if (!alive(state)) { return; }
    if (!message || typeof message.kind !== "string") { return; }
    var allowed = state.kind === "app" ? APP_KINDS : PARAM_KINDS;
    if (allowed.indexOf(message.kind) === -1) {
      return reply(state, message, false, "This frame may not use " + message.kind + ".", "forbidden");
    }
    try {
      switch (message.kind) {
        case "call": case "watch": case "download": return server(state, message);
        case "setParam": return setParam(state, message);
        case "onParam": return subscribe(state, message);
        case "navigate": return navigate(state, message);
        case "openExternal": return openExternal(state, message);
        case "copy": return copy(state, message);
        case "resize": return resize(state, message);
      }
    } catch (error) {
      reply(state, message, false, error && error.message, "error");
    }
  }

  function runtimeSession() {
    try {
      var stored = parseJSON(window.sessionStorage.getItem("dashboard-runtime-session-store"), null);
      return stored && typeof stored.runtime_session_id === "string" ? stored.runtime_session_id : null;
    } catch (e) {
      return null;
    }
  }

  function server(state, message) {
    if (state.inflight >= MAX_INFLIGHT) { return reply(state, message, false, "Too many requests at once.", "busy"); }
    var frame = state.frame;
    var body = {
      kind: message.kind,
      tile: parseJSON(frame.getAttribute("data-strata-tile"), null),
      dashboard_key: frame.getAttribute("data-strata-dashboard") || null,
      runtime_session_id: runtimeSession(),
      op: typeof message.op === "string" ? message.op : null
    };
    if (message.kind === "call") { body.args = message.args; }
    if (message.kind === "watch" || message.kind === "download") { body.run = typeof message.run === "string" ? message.run : null; }
    if (message.kind === "download") { body.filename = typeof message.filename === "string" ? message.filename : null; }
    var text;
    try { text = JSON.stringify(body); } catch (e) { return reply(state, message, false, "The arguments are not JSON.", "bad_args"); }
    if (text.length > MAX_REQUEST) { return reply(state, message, false, "The request is larger than 256 KB.", "too_large"); }
    state.inflight += 1;
    fetch(ROUTE, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      headers: {"Content-Type": "application/json", "X-Strata-App": "1"},
      body: text
    }).then(function (response) {
      return response.json().then(function (json) { return {status: response.status, json: json}; },
                                   function () { return {status: response.status, json: null}; });
    }).then(function (result) {
      state.inflight -= 1;
      var json = result.json || {};
      if (result.status === 200 && json.ok === true) {
        if (message.kind === "download" && json.value && typeof json.value.url === "string") {
          fetchDownload(json.value.url);
          return reply(state, message, true, {started: true});
        }
        return reply(state, message, true, json.value);
      }
      reply(state, message, false, json.error || ("The request failed (HTTP " + result.status + ")."), json.code || "http_" + result.status);
    }, function (error) {
      state.inflight -= 1;
      reply(state, message, false, "StrataBI could not be reached: " + (error && error.message), "network");
    });
  }

  function fetchDownload(url) {
    // A hidden frame: the presigned link answers with Content-Disposition: attachment, so the browser
    // saves the file and this page stays where it is (and a refused link cannot replace the page).
    var sink = document.createElement("iframe");
    sink.style.display = "none";
    sink.setAttribute("aria-hidden", "true");
    sink.src = url;
    document.body.appendChild(sink);
    setTimeout(function () { if (sink.parentNode) { sink.parentNode.removeChild(sink); } }, 120000);
  }

  // ---------------------------------------------------------------- page inputs --
  function pageParams(frame) {
    var grid = frame.closest(".sbi-grid");
    return parseJSON(grid && grid.getAttribute("data-strata-params"), {});
  }

  function plain(value, depth) {
    if (value === null || typeof value === "string" || typeof value === "boolean") { return true; }
    if (typeof value === "number") { return isFinite(value); }
    if (Array.isArray(value) && !depth) {
      for (var i = 0; i < value.length; i += 1) { if (!plain(value[i], 1)) { return false; } }
      return true;
    }
    return false;
  }

  function setParam(state, message) {
    var name = message.name;
    var params = pageParams(state.frame);
    if (typeof name !== "string" || !NAME.test(name) || !Object.prototype.hasOwnProperty.call(params, name)) {
      return reply(state, message, false, "This page has no input named " + JSON.stringify(String(name)) + ".", "unknown_param");
    }
    var value = message.value === undefined ? null : message.value;
    if (!plain(value, 0)) {
      return reply(state, message, false, "A page input takes a string, number, boolean, null or a list of those.", "bad_value");
    }
    if (JSON.stringify(value).length > MAX_PARAM) { return reply(state, message, false, "That value is larger than 8 KB.", "too_large"); }
    var dc = window.dash_clientside;
    if (!dc || typeof dc.set_props !== "function") { return reply(state, message, false, "The page is not ready.", "not_ready"); }
    dc.set_props({type: "tile-input", tile_id: name}, {value: value});
    reply(state, message, true, null);
  }

  function currentValue(frame, name) {
    if (lastInputs && Object.prototype.hasOwnProperty.call(lastInputs, name)) { return lastInputs[name]; }
    var params = pageParams(frame);
    return Object.prototype.hasOwnProperty.call(params, name) ? params[name] : null;
  }

  function subscribe(state, message) {
    var name = message.name;
    var params = pageParams(state.frame);
    if (typeof name !== "string" || !NAME.test(name) || !Object.prototype.hasOwnProperty.call(params, name)) {
      return reply(state, message, false, "This page has no input named " + JSON.stringify(String(name)) + ".", "unknown_param");
    }
    state.subs[name] = true;
    reply(state, message, true, null);
    state.port.postMessage({kind: "param", name: name, value: currentValue(state.frame, name)});
  }

  // Called by a clientside callback whenever dashboard-input-store changes (pages/dashboard.py).
  function inputs(data) {
    var next = data && typeof data === "object" ? (data.inputs && typeof data.inputs === "object" ? data.inputs : {}) : {};
    var previous = lastInputs || {};
    lastInputs = next;
    live.slice().forEach(function (state) {
      if (!alive(state)) { return; }
      for (var name in state.subs) {
        if (!Object.prototype.hasOwnProperty.call(state.subs, name)) { continue; }
        if (!Object.prototype.hasOwnProperty.call(next, name)) { continue; }
        if (JSON.stringify(next[name]) === JSON.stringify(previous[name])) { continue; }
        state.port.postMessage({kind: "param", name: name, value: next[name]});
      }
    });
  }

  // ---------------------------------------------------------------- leaving the frame --
  var DASH_PAGE = /^\/(dashboard(\/|$)|builder$|admin$|$)/;

  function navigate(state, message) {
    var path = message.path;
    if (typeof path !== "string" || path.charAt(0) !== "/" || path.charAt(1) === "/" || /[\\\s\u0000-\u001f]/.test(path)) {
      return reply(state, message, false, "navigate() takes a StrataBI path such as /dashboard/apps/<id>.", "bad_path");
    }
    var target = new URL(path, window.location.origin);
    if (target.origin !== window.location.origin) { return reply(state, message, false, "navigate() stays on StrataBI.", "bad_path"); }
    var href = target.pathname + target.search + target.hash;
    if (DASH_PAGE.test(target.pathname)) {
      window.history.pushState({}, "", href);
      window.dispatchEvent(new CustomEvent("_dashprivate_pushstate"));
    } else {
      window.location.assign(href);
    }
    reply(state, message, true, null);
  }

  function hostAllowed(host, patterns) {
    for (var i = 0; i < patterns.length; i += 1) {
      var p = String(patterns[i] || "").toLowerCase();
      if (p.indexOf("*.") === 0) {
        var suffix = p.slice(1);
        if (host.length > suffix.length && host.slice(-suffix.length) === suffix) { return true; }
      } else if (p && host === p) {
        return true;
      }
    }
    return false;
  }

  function openExternal(state, message) {
    var target;
    try { target = new URL(String(message.url)); } catch (e) { target = null; }
    var hosts = parseJSON(state.frame.getAttribute("data-strata-external"), []);
    if (!target || target.protocol !== "https:" || target.username || target.password
        || !hostAllowed(target.hostname.toLowerCase(), Array.isArray(hosts) ? hosts : [])) {
      return reply(state, message, false, "This app may not open that address.", "bad_url");
    }
    // With noopener the browser returns no window handle, so a blocked popup cannot be told apart.
    window.open(target.href, "_blank", "noopener,noreferrer");
    reply(state, message, true, null);
  }

  function copy(state, message) {
    var text = String(message.text == null ? "" : message.text);
    if (text.length > MAX_COPY) { return reply(state, message, false, "That text is larger than 1 MB.", "too_large"); }
    if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
      return reply(state, message, false, "The clipboard is not available here.", "unavailable");
    }
    navigator.clipboard.writeText(text).then(function () { reply(state, message, true, null); },
                                             function (error) { reply(state, message, false, error && error.message, "unavailable"); });
  }

  function resize(state, message) {
    if (state.frame.getAttribute("data-strata-page") === "1") { return reply(state, message, true, {ignored: true}); }
    var px = Number(message.height);
    if (!isFinite(px)) { return reply(state, message, false, "resize() takes a height in pixels.", "bad_value"); }
    px = Math.max(120, Math.min(5000, Math.round(px)));
    state.frame.style.height = px + "px";
    reply(state, message, true, {height: px});
  }

  // ---------------------------------------------------------------- theme --
  function cssVar(style, name) { return (style.getPropertyValue(name) || "").trim(); }

  function luminance(color) {
    var m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color);
    var rgb;
    if (m) {
      var h = m[1].length === 3 ? m[1].replace(/(.)/g, "$1$1") : m[1];
      rgb = [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
    } else {
      m = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i.exec(color);
      if (!m) { return null; }
      rgb = [Number(m[1]), Number(m[2]), Number(m[3])];
    }
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
  }

  function readTheme() {
    var style = getComputedStyle(document.documentElement);
    var colors = {};
    var map = {text: "--bs-body-color", background: "--bs-body-bg", border: "--bs-border-color",
               muted: "--bs-secondary-color", primary: "--bs-primary", secondary: "--bs-secondary",
               success: "--bs-success", info: "--bs-info", warning: "--bs-warning", danger: "--bs-danger"};
    for (var key in map) {
      if (!Object.prototype.hasOwnProperty.call(map, key)) { continue; }
      var value = cssVar(style, map[key]);
      if (value && /^[A-Za-z0-9 #(),.%_+-]{1,200}$/.test(value)) { colors[key] = value; }
    }
    if (!colors.background) { return null; }
    var lum = luminance(colors.background);
    var font = cssVar(style, "--bs-body-font-family");
    return {mode: lum !== null && lum < 0.5 ? "dark" : "light", colors: colors,
            font: /^[A-Za-z0-9 #(),.%'"_+-]{1,200}$/.test(font) ? font : undefined};
  }

  function themeChanged() {
    var next = readTheme();
    if (!next) { return; }
    var text = JSON.stringify(next);
    if (text === lastTheme) { return; }
    var first = lastTheme === null;
    lastTheme = text;
    if (first) { return; }   // frames were rendered with the server's tokens; send only changes
    live.slice().forEach(function (state) {
      if (alive(state) && state.kind === "app") { state.port.postMessage({kind: "theme", theme: next}); }
    });
  }

  function watchTheme() {
    themeChanged();
    new MutationObserver(themeChanged).observe(document.documentElement,
      {attributes: true, attributeFilter: ["data-bs-theme", "class", "style"]});
  }

  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", watchTheme); }
  else { watchTheme(); }

  window.StrataAppHost = Object.freeze({inputs: inputs});
})();
