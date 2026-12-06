/* Cost Forecast: the scenario designer, an html_app with no libraries.

   Each of the four drivers (headcount, production volume, CPI, energy price) gets a lane: its last two
   years, its base path over the forecast horizon (dashed) and the scenario path (amber) with four knots
   at 1/4, 1/2, 3/4 and all of the horizon. Drag a knot (or focus it and use the arrow keys) to say where
   the driver goes against its base path.

   The maths stays in the module's Lambda: StrataApp.call("scenario", {...}) returns the drivers' history
   and base paths, the elasticities of the selected ledger line and the cost effect of the drawn paths.
   Apply scenario publishes the 16 knot values as the page input "scenario" (StrataApp.setParam), and the
   tiles that list it in triggered_by re-run. The app reads the page's own controls (center, category,
   horizon, level) with StrataApp.onParam so it always describes the ledger line the tiles show. */
(function () {
  "use strict";
  var App = window.StrataApp;
  var KNOTS = 4;
  var DRIVERS = ["headcount", "volume", "cpi", "energy"];
  var LIMIT = 40;                       // percent either way, as drawn; the Lambda clamps at 50
  var PRESETS = [
    ["Base", [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]],
    ["Expansion", [[2, 4, 6, 8], [3, 6, 9, 12], [0.5, 1, 1.5, 2], [1, 2, 3, 4]]],
    ["Recession", [[-1, -3, -5, -6], [-4, -8, -11, -12], [-0.5, -1, -1.5, -2], [-5, -8, -10, -10]]],
    ["Energy shock", [[0, 0, 0, 0], [0, 0, 0, 0], [0.5, 1.5, 2, 2], [15, 30, 25, 15]]],
    ["Hiring freeze", [[-1, -2, -3, -4], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]]
  ];
  var SVGNS = "http://www.w3.org/2000/svg";

  var state = {
    inputs: {center: "ALL", category: "ALL", horizon: "12", level: "95"},
    path: zeros(), applied: zeros(), ctx: null, busy: false, again: false, timer: null, lanes: {}
  };

  function zeros() { var a = []; for (var i = 0; i < KNOTS * DRIVERS.length; i += 1) { a.push(0); } return a; }
  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
  function $(id) { return document.getElementById(id); }
  function el(tag, attrs, parent) {
    var node = document.createElementNS(SVGNS, tag);
    for (var k in attrs) { if (Object.prototype.hasOwnProperty.call(attrs, k)) { node.setAttribute(k, attrs[k]); } }
    if (parent) { parent.appendChild(node); }
    return node;
  }
  function signed(x, digits) { var v = Number(x).toFixed(digits); return (x > 0 ? "+" : "") + v; }
  function fmt(x) {
    var a = Math.abs(x);
    return a >= 1000 ? Math.round(x).toLocaleString("en-US") : a >= 100 ? x.toFixed(0) : x.toFixed(1);
  }
  function month(s) {
    var p = String(s).split("-");
    return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(p[1]) - 1] + " " + p[0];
  }
  function message(text) {
    var m = $("msg");
    m.textContent = text || "";
    m.hidden = !text;
  }

  // ------------------------------------------------------------------ the Lambda round trip --
  function refresh() {
    if (!App) { return; }
    if (state.busy) { state.again = true; return; }
    state.busy = true;
    $("impact").textContent = "Updating…";
    var args = {center: state.inputs.center, category: state.inputs.category, horizon: String(state.inputs.horizon),
                level: String(state.inputs.level), path: state.path.slice()};
    App.call("scenario", args).then(function (ctx) {
      state.ctx = ctx;
      message("");
      render();
    }).catch(function (error) {
      message(error && error.code === "rate_limited" ? "Too many updates; wait a moment." :
              "The scenario could not be computed: " + (error && error.message ? error.message : error));
      updateImpact();
    }).then(function () {
      state.busy = false;
      if (state.again) { state.again = false; refresh(); }
    });
  }

  function later() {
    clearTimeout(state.timer);
    state.timer = setTimeout(refresh, 150);
  }

  // ------------------------------------------------------------------------------ drawing --
  function knots(i) { return state.path.slice(i * KNOTS, (i + 1) * KNOTS); }

  // The path the Lambda applies (regression.ramp): linear from 0 at month 0 through the knots, which sit
  // at months h/4, h/2, 3h/4 and h. Drawing needs the same shape; the cost effect comes from the Lambda.
  function knotMonth(j, h) { return h * (j + 1) / KNOTS; }

  function ramp(k, h) {
    var at = [0], val = [0], out = [];
    for (var j = 0; j < KNOTS; j += 1) { at.push(knotMonth(j, h)); val.push(k[j]); }
    for (var t = 1; t <= h; t += 1) {
      var s = 1;
      while (s < at.length - 1 && t > at[s]) { s += 1; }
      out.push(val[s - 1] + (val[s] - val[s - 1]) * (t - at[s - 1]) / (at[s] - at[s - 1]));
    }
    return out;
  }

  function baseAt(d, m) {                 // base path at a (possibly fractional) future month m
    var last = d.history[d.history.length - 1];
    var lo = Math.floor(m), f = m - lo;
    var v0 = lo <= 0 ? last : d.base[lo - 1];
    var v1 = lo + 1 <= d.base.length ? d.base[lo] : d.base[d.base.length - 1];
    return f ? v0 + (v1 - v0) * f : v0;
  }

  function scenarioValues(d, i) {
    var r = ramp(knots(i), d.base.length);
    return d.base.map(function (b, t) { return b * (1 + r[t] / 100); });
  }

  function buildLane(d, i) {
    var lane = document.createElement("div");
    lane.className = "lane";
    lane.innerHTML = '<div class="lhead"><strong></strong><span class="val"></span></div><div class="lsub"></div>';
    var svg = el("svg", {"aria-label": d.label + ": history, base path and scenario path"});
    lane.appendChild(svg);
    $("lanes").appendChild(lane);
    state.lanes[d.id] = {lane: lane, svg: svg, index: i};
    svg.addEventListener("pointerdown", function (ev) { startDrag(d.id, ev); });
    return state.lanes[d.id];
  }

  function geometry(entry, d) {
    if (entry.frozen) { return entry.frozen; }     // fixed while a knot is dragged, so the pointer maps steadily
    var box = entry.svg.getBoundingClientRect();
    var w = Math.max(160, box.width), h = Math.max(60, box.height);
    var nh = d.history.length, nf = d.base.length, n = nh + nf;
    var left = 34, right = 8, top = 6, bottom = 14;
    var lo = Infinity, hi = -Infinity;
    d.history.concat(d.base, scenarioValues(d, entry.index)).forEach(function (v) { lo = Math.min(lo, v); hi = Math.max(hi, v); });
    var pad = Math.max(0.12 * (lo + hi) / 2, 0.15 * (hi - lo));   // room to drag about 12% either way
    lo -= pad;
    hi += pad;
    return {
      w: w, h: h, nh: nh, nf: nf, lo: lo, hi: hi,
      x: function (k) { return left + (w - left - right) * k / (n - 1); },
      y: function (v) { return top + (h - top - bottom) * (1 - (v - lo) / (hi - lo)); },
      v: function (py) { return lo + (hi - lo) * (1 - (py - top) / (h - top - bottom)); }
    };
  }

  function line(points) { return points.map(function (p, k) { return (k ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); }).join(""); }

  function drawLane(d) {
    var entry = state.lanes[d.id] || buildLane(d, DRIVERS.indexOf(d.id));
    var i = entry.index, svg = entry.svg, g = geometry(entry, d);
    entry.g = g;
    svg.setAttribute("viewBox", "0 0 " + g.w + " " + g.h);
    while (svg.firstChild) { svg.removeChild(svg.firstChild); }
    [g.lo + (g.hi - g.lo) * 0.2, (g.lo + g.hi) / 2, g.lo + (g.hi - g.lo) * 0.8].forEach(function (v) {
      el("line", {"class": "grid", x1: g.x(0), x2: g.w - 8, y1: g.y(v), y2: g.y(v)}, svg);
      el("text", {"class": "tick", x: 2, y: g.y(v) + 3}, svg).textContent = fmt(v);
    });
    var nowX = g.x(g.nh - 1);
    el("line", {"class": "now", x1: nowX, x2: nowX, y1: 4, y2: g.h - 12}, svg);
    var hm = state.ctx.history_months, fm = state.ctx.future_months;
    el("text", {"class": "tick", x: g.x(0), y: g.h - 2}, svg).textContent = month(hm[0]);
    var endLabel = el("text", {"class": "tick", x: g.x(g.nh + g.nf - 1), y: g.h - 2, "text-anchor": "end"}, svg);
    endLabel.textContent = month(fm[fm.length - 1]);

    var last = d.history[d.history.length - 1];
    var scen = scenarioValues(d, i);
    var basePts = [[nowX, g.y(last)]], scenPts = [[nowX, g.y(last)]];
    for (var t = 0; t < g.nf; t += 1) {
      basePts.push([g.x(g.nh + t), g.y(d.base[t])]);
      scenPts.push([g.x(g.nh + t), g.y(scen[t])]);
    }
    el("path", {"class": "area", d: line(scenPts) + line(basePts.slice().reverse()).replace(/^M/, "L") + "Z"}, svg);
    el("path", {"class": "hist", d: line(d.history.map(function (v, k) { return [g.x(k), g.y(v)]; }))}, svg);
    el("path", {"class": "base", d: line(basePts)}, svg);
    el("path", {"class": "scen", d: line(scenPts)}, svg);
    el("rect", {"class": "hit", x: nowX, y: 0, width: Math.max(1, g.w - nowX), height: g.h}, svg);
    var k = knots(i);
    for (var j = 0; j < KNOTS; j += 1) {
      var m = knotMonth(j, g.nf), t2 = Math.max(0, Math.ceil(m) - 1);
      var c = el("circle", {"class": "knot", cx: g.x(g.nh - 1 + m), cy: g.y(baseAt(d, m) * (1 + k[j] / 100)), r: 6.5,
                            tabindex: 0, role: "slider", "aria-label": d.label + ", " + month(fm[t2]),
                            "aria-valuemin": -LIMIT, "aria-valuemax": LIMIT, "aria-valuenow": k[j],
                            "aria-valuetext": signed(k[j], 1) + "% against the base path"}, svg);
      c.dataset.knot = String(j);
      c.addEventListener("keydown", keyNudge(d.id, j));
    }
    var head = entry.lane.querySelector(".lhead");
    head.querySelector("strong").textContent = d.label + " (" + d.unit + ")";
    var end = k[KNOTS - 1], val = head.querySelector(".val");
    val.textContent = signed(end, 1) + "% by " + month(fm[fm.length - 1]);
    val.className = "val" + (end > 0 ? " up" : end < 0 ? " down" : "");
    entry.lane.querySelector(".lsub").textContent = "Elasticity " + d.elasticity.toFixed(2) + " (" + d.lo.toFixed(2) +
      " to " + d.hi.toFixed(2) + "). Cost effect in the final month " + signed(d.effect_pct, 1) + "%";
  }

  function updateImpact() {
    var ctx = state.ctx;
    if (!ctx) { $("impact").textContent = ""; return; }
    var dirty = !same(state.path, state.applied);
    $("impact").innerHTML = "";
    var b = document.createElement("b");
    b.textContent = signed(ctx.impact_pct, 1) + "%";
    $("impact").appendChild(document.createTextNode("Cost in month " + ctx.horizon + " "));
    $("impact").appendChild(b);
    $("impact").appendChild(document.createTextNode(" (" + signed(ctx.impact_lo_pct, 1) + " to " +
      signed(ctx.impact_hi_pct, 1) + "%, " + ctx.level + "%)" + (dirty ? ", not applied yet" : "")));
    $("apply").disabled = !dirty;
    $("apply").classList.toggle("dirty", dirty);
    $("what").textContent = ctx.what + ", horizon " + ctx.horizon + " months";
  }

  function render() {
    if (!state.ctx) { return; }
    state.ctx.drivers.forEach(drawLane);
    updateImpact();
    markPreset();
  }

  // ------------------------------------------------------------------------- interaction --
  function setKnot(id, j, pct) {
    var i = DRIVERS.indexOf(id);
    var v = Math.max(-LIMIT, Math.min(LIMIT, Math.round(pct * 2) / 2));
    state.path[i * KNOTS + j] = v;
  }

  function startDrag(id, ev) {
    var entry = state.lanes[id], d = driver(id);
    if (!entry || !d || !entry.g) { return; }
    var target = ev.target, j;
    var pt = toSvg(entry.svg, ev);
    if (target.classList && target.classList.contains("knot")) {
      j = Number(target.dataset.knot);
    } else if (pt.x >= entry.g.x(entry.g.nh - 1)) {
      j = nearestKnot(entry.g, pt.x);         // a click in the future area moves the nearest knot there
    } else {
      return;
    }
    ev.preventDefault();
    entry.svg.setPointerCapture(ev.pointerId);
    entry.frozen = entry.g;
    var move = function (e) {
      var p = toSvg(entry.svg, e);
      setKnot(id, j, (entry.g.v(p.y) / baseAt(d, knotMonth(j, entry.g.nf)) - 1) * 100);
      drawLane(d);
      var c = entry.svg.querySelectorAll(".knot")[j];
      if (c) { c.classList.add("drag"); }
      $("impact").textContent = "Release to recompute…";
    };
    var up = function () {
      entry.frozen = null;
      entry.svg.removeEventListener("pointermove", move);
      entry.svg.removeEventListener("pointerup", up);
      entry.svg.removeEventListener("pointercancel", up);
      refresh();
    };
    entry.svg.addEventListener("pointermove", move);
    entry.svg.addEventListener("pointerup", up);
    entry.svg.addEventListener("pointercancel", up);
    move(ev);
  }

  function nearestKnot(g, x) {
    var best = 0, dist = Infinity;
    for (var j = 0; j < KNOTS; j += 1) {
      var dx = Math.abs(g.x(g.nh - 1 + knotMonth(j, g.nf)) - x);
      if (dx < dist) { dist = dx; best = j; }
    }
    return best;
  }

  function toSvg(svg, ev) {
    var box = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal;
    return {x: (ev.clientX - box.left) * (vb.width / box.width), y: (ev.clientY - box.top) * (vb.height / box.height)};
  }

  function keyNudge(id, j) {
    return function (ev) {
      var step = {ArrowUp: 1, ArrowDown: -1, PageUp: 5, PageDown: -5}[ev.key];
      if (!step && ev.key !== "Home") { return; }
      ev.preventDefault();
      var i = DRIVERS.indexOf(id);
      setKnot(id, j, ev.key === "Home" ? 0 : state.path[i * KNOTS + j] + step);
      drawLane(driver(id));
      var c = state.lanes[id].svg.querySelectorAll(".knot")[j];
      if (c) { c.focus(); }
      later();
    };
  }

  function driver(id) {
    var list = state.ctx ? state.ctx.drivers : [];
    for (var i = 0; i < list.length; i += 1) { if (list[i].id === id) { return list[i]; } }
    return null;
  }

  function preset(values) {
    state.path = [].concat.apply([], values);
    render();
    refresh();
  }

  function markPreset() {
    var buttons = $("presets").querySelectorAll("button");
    PRESETS.forEach(function (p, k) { buttons[k].setAttribute("aria-pressed", same(state.path, [].concat.apply([], p[1])) ? "true" : "false"); });
  }

  function apply() {
    if (!App) { return; }
    var value = state.path.slice();
    App.setParam("scenario", value).then(function () {
      state.applied = value;
      updateImpact();
    }).catch(function (error) { message("Could not apply: " + (error && error.message ? error.message : error)); });
  }

  // --------------------------------------------------------------------------------- start --
  PRESETS.forEach(function (p) {
    var b = document.createElement("button");
    b.type = "button";
    b.textContent = p[0];
    b.setAttribute("aria-pressed", "false");
    b.addEventListener("click", function () { preset(p[1]); });
    $("presets").appendChild(b);
  });
  $("reset").addEventListener("click", function () { preset(PRESETS[0][1]); });
  $("apply").addEventListener("click", apply);
  window.addEventListener("resize", function () { render(); });

  if (!App) {
    message("This app runs inside StrataBI: it needs the host bridge (window.StrataApp).");
    return;
  }
  ["center", "category", "horizon", "level"].forEach(function (name) {
    App.onParam(name, function (value) {
      if (value === null || value === undefined || value === "") { return; }
      state.inputs[name] = Array.isArray(value) ? value[0] : value;
      later();
    });
  });
  App.onParam("scenario", function (value) {
    if (Array.isArray(value) && value.length === KNOTS * DRIVERS.length) {
      state.applied = value.map(Number);
      if (!state.ctx) { state.path = state.applied.slice(); }
      updateImpact();
    }
  });
  if (App.theme) { App.theme(function () { render(); }); }
  window.__scenario = state;               // for tests and the local harness
  later();
})();
