/* County Map: a US county choropleth with no basemap and no network. Synthetic data.

   The shapes are the vendored us-atlas topology (already projected, 975 x 610), turned into SVG paths by
   d3-geo's geoPath and topojson-client at load time. The colours come from StrataApp.call("county_map",
   {metric, year}); the metric and year are page inputs (StrataApp.onParam). A click on a county calls
   StrataApp.setParam("county", fips): the native tiles below the app list "county" in triggered_by and
   re-run. A county whose numbers are suppressed in the Lambda arrives as a name in a list, never a
   value, and is drawn hatched. */
import { geoPath } from "./vendor/d3-geo.mjs";
import { feature, mesh } from "./vendor/topojson-client.js";
import topology from "./vendor/counties-albers-10m.json";

const App = window.StrataApp || null;
const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const W = 975, H = 610;
const STOPS = ["#440154", "#472d7b", "#3b528b", "#2c728e", "#21918c", "#28ae80", "#5ec962", "#addc30", "#fde725"];   // viridis

const S = { data: null, metric: null, year: null, selected: null, state: "", seq: 0, timer: 0, hover: null, k: 1 };

// ------------------------------------------------------------------------------------- geometry --
const path = geoPath();
const countyFeatures = feature(topology, topology.objects.counties).features;
const stateFeatures = feature(topology, topology.objects.states).features;
const D = {}, NAME = {}, STATE_NAME = {};
const stateBounds = {};
stateFeatures.forEach((f) => { STATE_NAME[f.id] = f.properties.name; stateBounds[f.id] = path.bounds(f); });

function el(name, attrs, parent) {
  const n = document.createElementNS(NS, name);
  Object.keys(attrs || {}).forEach((k) => n.setAttribute(k, attrs[k]));
  if (parent) { parent.appendChild(n); }
  return n;
}
const svg = $("map");
const defs = el("defs", {}, svg);
const pattern = el("pattern", { id: "hatch", width: 4, height: 4, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
el("line", { x1: 0, y1: 0, x2: 0, y2: 4, class: "hatch-line" }, pattern);
const vp = el("g", { id: "vp" }, svg);
const layer = el("g", { id: "counties" }, vp);
const NODES = {};
countyFeatures.forEach((f) => {
  const d = path(f);
  D[f.id] = d;
  NAME[f.id] = f.properties.name;
  NODES[f.id] = el("path", { d, class: "c wait", "data-f": f.id }, layer);
});
el("path", { id: "state-lines", d: path(mesh(topology, topology.objects.states, (a, b) => a !== b)) }, vp);
el("path", { id: "nation", d: path(feature(topology, topology.objects.nation)) }, vp);
const picked = el("path", { id: "picked", d: "" }, vp);

// ---------------------------------------------------------------------------------------- colour --
function hex(c) { return [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)); }
const RGB = STOPS.map(hex);
function colour(t) {
  t = Math.min(1, Math.max(0, t)) * (RGB.length - 1);
  const i = Math.min(RGB.length - 2, Math.floor(t)), f = t - i;
  const c = RGB[i].map((v, j) => Math.round(v + (RGB[i + 1][j] - v) * f));
  return "rgb(" + c.join(",") + ")";
}
function fmtValue(v) {
  if (v == null) { return ""; }
  return S.data.unit === "%" ? v.toFixed(1) + "%" : Math.round(v).toLocaleString() + " per 1,000";
}

function paint() {
  const d = S.data;
  if (!d) { return; }
  const [lo, hi] = d.domain;
  const sup = new Set(d.suppressed);
  for (const id in NODES) {
    const n = NODES[id], v = d.values[id];
    if (v !== undefined) { n.setAttribute("class", "c"); n.style.fill = colour((v - lo) / (hi - lo)); }
    else { n.style.fill = ""; n.setAttribute("class", sup.has(id) ? "c sup" : "c none"); }
  }
  $("legend-title").textContent = d.label + ", " + d.year;
  $("legend-bar").style.background = "linear-gradient(90deg," + STOPS.join(",") + ")";
  const u = d.unit === "%" ? "%" : "";
  $("legend-min").textContent = lo + u;
  $("legend-max").textContent = hi + u + (d.unit === "%" ? "" : " per 1,000");
  $("status").textContent = "Nation " + fmtValue(d.nation) + " · " + d.suppressed.length.toLocaleString() + " counties suppressed";
  info();
}

// --------------------------------------------------------------------------------------- tooltip --
const tip = $("tip");
function describe(id) {
  const d = S.data;
  if (!d) { return "Loading"; }
  if (d.values[id] !== undefined) { return fmtValue(d.values[id]) + " (" + d.year + ")"; }
  return d.suppressed.indexOf(id) >= 0 ? "Suppressed: too few patients for a number" : "No data";
}
function showTip(id, ev) {
  tip.replaceChildren();
  const b = document.createElement("b");
  b.textContent = NAME[id] + ", " + STATE_NAME[id.slice(0, 2)];
  const line = document.createElement("div");
  line.textContent = S.data ? S.data.label + ": " + describe(id) : "Loading";
  const m = document.createElement("div");
  m.className = "m";
  m.textContent = "FIPS " + id + ". Synthetic.";
  tip.append(b, line, m);
  tip.hidden = false;
  const r = $("stage").getBoundingClientRect();
  const x = ev.clientX - r.left, y = ev.clientY - r.top;
  tip.style.left = Math.min(x + 14, r.width - tip.offsetWidth - 6) + "px";
  tip.style.top = Math.min(y + 14, r.height - tip.offsetHeight - 6) + "px";
}
svg.addEventListener("mousemove", (ev) => {
  const id = ev.target && ev.target.getAttribute && ev.target.getAttribute("data-f");
  if (id) { showTip(id, ev); } else { tip.hidden = true; }
});
svg.addEventListener("mouseleave", () => { tip.hidden = true; });
svg.addEventListener("click", (ev) => {
  const id = ev.target && ev.target.getAttribute && ev.target.getAttribute("data-f");
  if (id) { select(id, true, true); }
});

// ------------------------------------------------------------------------------------------ zoom --
function zoomTo(stateId) {
  S.state = stateId || "";
  $("state").value = S.state;
  if (!stateId || !stateBounds[stateId]) {
    S.k = 1;
    vp.style.transform = "translate(0px,0px) scale(1)";
  } else {
    const [[x0, y0], [x1, y1]] = stateBounds[stateId];
    const k = Math.min(10, 0.86 / Math.max((x1 - x0) / W, (y1 - y0) / H));
    const tx = W / 2 - k * (x0 + x1) / 2, ty = H / 2 - k * (y0 + y1) / 2 + 12;
    S.k = k;
    vp.style.transform = "translate(" + tx + "px," + ty + "px) scale(" + k + ")";
  }
  pattern.setAttribute("patternTransform", "rotate(45) scale(" + (1 / S.k) + ")");
}

// ------------------------------------------------------------------------------------- selection --
function info() {
  const box = $("sel");
  if (!S.selected) { box.hidden = true; return; }
  box.hidden = false;
  $("sel-name").textContent = NAME[S.selected] + ", " + STATE_NAME[S.selected.slice(0, 2)];
  $("sel-value").textContent = S.data ? S.data.label + ": " + describe(S.selected) : "";
}
function select(id, emit, zoom) {
  if (!NAME[id]) { return; }
  const changed = id !== S.selected;
  S.selected = id;
  picked.setAttribute("d", D[id]);
  if (zoom && id.slice(0, 2) !== S.state) { zoomTo(id.slice(0, 2)); }
  info();
  if (emit && changed && App) { App.setParam("county", id).catch(note); }
}
function note(err) {
  const m = $("msg");
  if (!err) { m.hidden = true; return; }
  m.textContent = err.message || String(err);
  m.hidden = false;
}

// ------------------------------------------------------------------------------------------ data --
function load() {
  if (!App || !S.metric || !S.year) { return; }
  const seq = ++S.seq;
  $("status").textContent = "Updating";
  App.call("county_map", { metric: S.metric, year: Number(S.year) }).then((d) => {
    if (seq !== S.seq) { return; }
    S.data = d;
    note(null);
    paint();
    if (!S.selected) { select(d.default_county, true, false); }
  }, (err) => { if (seq === S.seq) { $("status").textContent = ""; note(err); } });
}
function later() { clearTimeout(S.timer); S.timer = setTimeout(load, 30); }

// ---------------------------------------------------------------------------------------- toolbar --
const sel = $("state");
sel.append(new Option("United States", ""));
Object.keys(STATE_NAME).sort((a, b) => STATE_NAME[a].localeCompare(STATE_NAME[b])).forEach((id) => sel.append(new Option(STATE_NAME[id], id)));
sel.addEventListener("change", () => zoomTo(sel.value));
$("btn-reset").addEventListener("click", () => zoomTo(""));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { zoomTo(""); } });

// -------------------------------------------------------------------------------------------- go --
if (App) {
  App.onParam("metric", (v) => { if (v && v !== S.metric) { S.metric = String(v); later(); } });
  App.onParam("year", (v) => { if (v && String(v) !== S.year) { S.year = String(v); later(); } });
  App.onParam("county", (v) => { if (v && v !== S.selected) { select(String(v), false, true); } });
  App.theme((t) => { document.body.dataset.mode = (t && t.mode) || ""; });
} else {
  note(new Error("This app runs inside StrataBI: open it from the Apps menu. The colours need its data."));
}
window.__county = { S, select, zoomTo, NODES };
