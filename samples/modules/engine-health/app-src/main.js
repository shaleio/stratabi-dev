/* Engine Health: a fictional turbofan in WebGL (Three.js, bundled; no network). Synthetic data.

   Renders on demand: a frame is drawn only while the camera moves (OrbitControls damping), a tween runs,
   or the rotors are set to spin. Parts are picked by hover and click; a click sets the page input
   "component" (StrataApp.setParam) and the tiles below the app that list it in triggered_by re-run.
   Per-component state for the colours comes from StrataApp.call("engine_state", {engine}). */
import * as THREE from "three";
import { OrbitControls } from "./vendor/OrbitControls.js";
import { RoomEnvironment } from "./vendor/RoomEnvironment.js";

const App = window.StrataApp || null;
const $ = (id) => document.getElementById(id);
const SEG = 96;

// ---------------------------------------------------------------------------------- colour ramps --
const RAMPS = {
  temperature: { label: "Metal temperature", unit: "°C", min: 0, max: 1100, stops: ["#2f5fd0", "#2aa3b0", "#d9cc4a", "#f08a24", "#e5342a"], key: "temp_c" },
  life: { label: "Life used", unit: "%", min: 0, max: 100, stops: ["#2fae6a", "#9fc24a", "#e0c040", "#ec8a2c", "#e5342a"], key: "life_used_pct" },
  health: { label: "Health", unit: "%", min: 0, max: 100, stops: ["#e5342a", "#ec8a2c", "#e0c040", "#9fc24a", "#2fae6a"], key: "health_pct" },
};
function ramp(mode, value) {
  const r = RAMPS[mode];
  const t = Math.min(1, Math.max(0, (value - r.min) / (r.max - r.min))) * (r.stops.length - 1);
  const i = Math.min(r.stops.length - 2, Math.floor(t));
  return new THREE.Color(r.stops[i]).lerp(new THREE.Color(r.stops[i + 1]), t - i);
}

// ----------------------------------------------------------------------------------------- scene --
const stage = $("stage");
const renderer = new THREE.WebGLRenderer({ canvas: $("gl"), antialias: true, alpha: true, powerPreference: "high-performance" });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.localClippingEnabled = true;
const scene = new THREE.Scene();
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.55;
scene.add(new THREE.HemisphereLight(0xcfe0ff, 0x1a1f2a, 0.5));
const key = new THREE.DirectionalLight(0xffffff, 2.1);
key.position.set(-3, 5, 4);
scene.add(key);
const rim = new THREE.DirectionalLight(0x6fa8ff, 1.2);
rim.position.set(4, 1.5, -4);
scene.add(rim);

const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 60);
const HOME = { pos: new THREE.Vector3(-3.4, 1.9, 5.2), target: new THREE.Vector3(0.55, 0, 0) };
camera.position.copy(HOME.pos);
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.copy(HOME.target);
controls.enableDamping = true;
controls.dampingFactor = 0.09;
controls.minDistance = 1.5;
controls.maxDistance = 14;
controls.update();

const cutPlane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 5);   // clips z > constant
const cut = { on: false, c: 5 };

// -------------------------------------------------------------------------------------- geometry --
const COMP = {};             // id -> {id, name, group, mats, base, box:[x0,x1,r], pickables, spin}
const glass = [];            // the shell meshes: picked only when nothing inside is under the pointer
const rotors = [];           // {obj, speed}

function smooth(pts, n) {
  const curve = new THREE.CatmullRomCurve3(pts.map((p) => new THREE.Vector3(p[0], p[1], 0)), false, "centripetal");
  return curve.getPoints(n).map((v) => new THREE.Vector2(v.x, v.y));
}
function lathe(pts, n, segs) {   // pts: [radius, x]; revolved about the x axis
  const g = new THREE.LatheGeometry(smooth(pts, n), segs || SEG);
  g.rotateZ(-Math.PI / 2);
  return g;
}
function latheStraight(pts, segs) {
  const g = new THREE.LatheGeometry(pts.map((p) => new THREE.Vector2(p[0], p[1])), segs || SEG);
  g.rotateZ(-Math.PI / 2);
  return g;
}
function shaftGeom(x0, x1, r, ri) {
  const pts = ri ? [[ri, x0], [r, x0], [r, x1], [ri, x1]] : [[0.0001, x0], [r, x0], [r, x1], [0.0001, x1]];
  return latheStraight(pts, 48);
}
function bladeGeom(len, chord, thick, twist, camber) {
  const g = new THREE.BoxGeometry(thick, len, chord, 1, 8, 4);
  g.translate(0, len / 2, 0);
  const p = g.attributes.position;
  for (let i = 0; i < p.count; i++) {
    const x = p.getX(i), y = p.getY(i), z = p.getZ(i);
    const a = twist * (y / len);
    const c = Math.cos(a), s = Math.sin(a);
    const edge = 1 - Math.pow(Math.abs(z) / (chord / 2), 2) * 0.55;   // thinner towards the leading and trailing edges
    p.setXYZ(i, x * edge * c - z * s + camber * (z / chord) * (z / chord) * (1 - 0.3 * y / len), y, x * edge * s + z * c);
  }
  g.computeVertexNormals();
  return g;
}

function component(id, name, base, opts) {
  const group = new THREE.Group();
  group.name = id;
  scene.add(group);
  COMP[id] = { id, name, group, mats: [], base: new THREE.Color(base), box: opts.box, pickables: [], dataColor: null };
  return COMP[id];
}
function material(c, o) {
  const m = new THREE.MeshStandardMaterial(Object.assign({ color: c.base.clone(), metalness: 0.75, roughness: 0.34 }, o || {}));
  m.userData.cid = c.id;
  c.mats.push(m);
  return m;
}
function addMesh(c, geom, mat, parent, isGlass) {
  const mesh = new THREE.Mesh(geom, mat);
  mesh.userData.cid = c.id;
  (parent || c.group).add(mesh);
  (isGlass ? glass : c.pickables).push(mesh);
  return mesh;
}
function bladeRow(c, mat, parent, o) {   // o: x, n, r0, len, chord, thick, twist, camber, pitch
  const geom = bladeGeom(o.len, o.chord, o.thick, o.twist || 0.5, o.camber || 0.02);
  const mesh = new THREE.InstancedMesh(geom, mat, o.n);
  const m = new THREE.Matrix4(), t = new THREE.Matrix4().makeTranslation(o.x, o.r0, 0);
  const tilt = new THREE.Matrix4().makeRotationY(o.pitch || 0);
  for (let i = 0; i < o.n; i++) {
    m.makeRotationX((i / o.n) * Math.PI * 2 + (o.phase || 0)).multiply(t).multiply(tilt);
    mesh.setMatrixAt(i, m);
  }
  mesh.instanceMatrix.needsUpdate = true;
  mesh.userData.cid = c.id;
  parent.add(mesh);
  c.pickables.push(mesh);
  return mesh;
}
function spoolGroup(c, speed) {
  const g = new THREE.Group();
  c.group.add(g);
  rotors.push({ obj: g, speed });
  return g;
}
function ring(c, mat, parent, x, r, rr, n) {   // a row of small posts (fuel nozzles, vanes) around the axis
  const geom = new THREE.CylinderGeometry(rr, rr, r, 12);
  geom.rotateZ(0);
  const mesh = new THREE.InstancedMesh(geom, mat, n);
  const m = new THREE.Matrix4();
  for (let i = 0; i < n; i++) {
    m.makeRotationX((i / n) * Math.PI * 2).multiply(new THREE.Matrix4().makeTranslation(x, r / 2, 0));
    mesh.setMatrixAt(i, m);
  }
  mesh.userData.cid = c.id;
  parent.add(mesh);
  c.pickables.push(mesh);
}

function build() {
  // spinner: an ogive nose cone
  let c = component("spinner", "Spinner", "#c9ced6", { box: [-1.8, -1.15, 0.26] });
  const nose = [];
  for (let i = 0; i <= 18; i++) { const u = i / 18; nose.push([0.0001 + 0.27 * Math.sqrt(1 - Math.pow(1 - u, 2.0)) * (u > 0 ? 1 : 0), -1.82 + u * 0.66]); }
  addMesh(c, latheStraight(nose, SEG), material(c, { metalness: 0.9, roughness: 0.18 }), spoolGroup(c, 0.9));

  // fan: hub, 22 wide-chord blades, bypass outlet guide vanes
  c = component("fan", "Fan", "#aeb6c2", { box: [-1.2, -0.62, 0.98] });
  let rot = spoolGroup(c, 0.9);
  const fm = material(c, { metalness: 0.85, roughness: 0.3 });
  addMesh(c, lathe([[0.27, -1.2], [0.28, -1.12], [0.3, -0.98], [0.3, -0.9], [0.27, -0.84]], 24), fm, rot);
  bladeRow(c, fm, rot, { x: -1.16, n: 22, r0: 0.26, len: 0.72, chord: 0.3, thick: 0.022, twist: 0.7, camber: 0.07, pitch: 0.28 });
  const vm = material(c, { metalness: 0.5, roughness: 0.5 });
  bladeRow(c, vm, c.group, { x: -0.7, n: 38, r0: 0.46, len: 0.52, chord: 0.12, thick: 0.014, twist: 0, camber: 0.02 });

  // low-pressure compressor (booster): 3 rotor rows, 3 stator rows
  c = component("lpc", "Low-pressure compressor", "#9aa6b5", { box: [-0.92, -0.34, 0.42] });
  rot = spoolGroup(c, 0.9);
  const lm = material(c);
  addMesh(c, lathe([[0.27, -0.95], [0.29, -0.7], [0.31, -0.5], [0.32, -0.34]], 20), lm, rot);
  for (let i = 0; i < 3; i++) {
    bladeRow(c, lm, rot, { x: -0.85 + i * 0.19, n: 46, r0: 0.28 + i * 0.012, len: 0.12 - i * 0.012, chord: 0.085, thick: 0.01, twist: 0.5, pitch: 0.3 });
    bladeRow(c, lm, c.group, { x: -0.76 + i * 0.19, n: 48, r0: 0.3 + i * 0.012, len: 0.1 - i * 0.012, chord: 0.07, thick: 0.01, twist: 0, pitch: -0.3 });
  }

  // high-pressure compressor: 7 stages, shrinking blades, a tapering drum
  c = component("hpc", "High-pressure compressor", "#8793a6", { box: [-0.28, 0.64, 0.38] });
  rot = spoolGroup(c, 2.2);
  const hm = material(c);
  addMesh(c, lathe([[0.3, -0.3], [0.305, 0.0], [0.3, 0.3], [0.29, 0.64]], 20), hm, rot);
  for (let i = 0; i < 7; i++) {
    const x = -0.25 + i * 0.13, casing = 0.395 - i * 0.012;
    bladeRow(c, hm, rot, { x, n: 52 + i * 3, r0: 0.3, len: casing - 0.31 - 0.004, chord: 0.07 - i * 0.003, thick: 0.009, twist: 0.4, pitch: 0.35 });
    bladeRow(c, hm, c.group, { x: x + 0.06, n: 54 + i * 3, r0: 0.305, len: casing - 0.31 - 0.002, chord: 0.055, thick: 0.009, twist: 0, pitch: -0.35 });
  }

  // combustor: annular liners, glowing flame volume, fuel nozzles
  c = component("combustor", "Combustor", "#b3896a", { box: [0.66, 1.3, 0.38] });
  const cm = material(c, { metalness: 0.55, roughness: 0.42 });
  addMesh(c, lathe([[0.38, 0.66], [0.375, 0.9], [0.36, 1.1], [0.335, 1.3]], 16), cm);
  addMesh(c, lathe([[0.2, 0.66], [0.2, 0.9], [0.215, 1.1], [0.24, 1.3]], 16), cm);
  addMesh(c, lathe([[0.2, 0.66], [0.17, 0.665], [0.14, 0.67], [0.14, 0.675], [0.38, 0.675]], 4, 64), cm);
  const flame = material(c, { color: new THREE.Color("#ff7a2a"), emissive: new THREE.Color("#ff5a10"), emissiveIntensity: 0.9, transparent: true, opacity: 0.55, metalness: 0, roughness: 1, depthWrite: false });
  flame.userData.keepColor = true;
  addMesh(c, lathe([[0.22, 0.7], [0.225, 1.0], [0.23, 1.25]], 6), flame);
  addMesh(c, lathe([[0.36, 0.7], [0.355, 1.0], [0.33, 1.25]], 6), flame);
  ring(c, cm, c.group, 0.66, 0.2, 0.012, 18);

  // high-pressure turbine: 2 stages
  c = component("hpt", "High-pressure turbine", "#c4846a", { box: [1.3, 1.58, 0.36] });
  rot = spoolGroup(c, 2.2);
  const tm = material(c, { metalness: 0.7, roughness: 0.38 });
  addMesh(c, lathe([[0.22, 1.3], [0.23, 1.4], [0.24, 1.5], [0.24, 1.58]], 10), tm, rot);
  for (let i = 0; i < 2; i++) {
    bladeRow(c, tm, rot, { x: 1.36 + i * 0.12, n: 58, r0: 0.23, len: 0.115, chord: 0.06, thick: 0.014, twist: -0.5, pitch: -0.4 });
    bladeRow(c, tm, c.group, { x: 1.31 + i * 0.12, n: 40, r0: 0.23, len: 0.11, chord: 0.06, thick: 0.014, twist: 0, pitch: 0.4 });
  }

  // low-pressure turbine: 4 stages, growing blades
  c = component("lpt", "Low-pressure turbine", "#7f8aa0", { box: [1.62, 2.42, 0.58] });
  rot = spoolGroup(c, 0.9);
  const pm = material(c);
  addMesh(c, lathe([[0.24, 1.62], [0.26, 1.9], [0.28, 2.2], [0.29, 2.42]], 12), pm, rot);
  for (let i = 0; i < 4; i++) {
    const len = 0.1 + i * 0.045;
    bladeRow(c, pm, rot, { x: 1.7 + i * 0.2, n: 62 + i * 4, r0: 0.25 + i * 0.012, len, chord: 0.07 + i * 0.01, thick: 0.012, twist: -0.5, pitch: -0.4 });
    bladeRow(c, pm, c.group, { x: 1.64 + i * 0.2, n: 56 + i * 4, r0: 0.25 + i * 0.012, len: len - 0.005, chord: 0.06 + i * 0.01, thick: 0.012, twist: 0, pitch: 0.4 });
  }

  // nozzle: an outer cone and the plug
  c = component("nozzle", "Exhaust nozzle", "#a79b90", { box: [2.4, 3.5, 0.62] });
  const nm = material(c, { metalness: 0.6, roughness: 0.4, side: THREE.DoubleSide });
  addMesh(c, lathe([[0.64, 2.4], [0.6, 2.6], [0.54, 2.85], [0.48, 3.05]], 14), nm);
  addMesh(c, lathe([[0.3, 2.42], [0.29, 2.7], [0.2, 3.1], [0.0001, 3.52]], 16), nm);

  // shafts
  c = component("lp_shaft", "LP shaft", "#d6b25e", { box: [-1.15, 2.45, 0.06] });
  addMesh(c, shaftGeom(-1.15, 2.45, 0.045), material(c, { metalness: 0.95, roughness: 0.22 }));
  c = component("hp_shaft", "HP shaft", "#6ca2d6", { box: [-0.3, 1.5, 0.11] });
  addMesh(c, shaftGeom(-0.3, 1.5, 0.095, 0.075), material(c, { metalness: 0.95, roughness: 0.22, side: THREE.DoubleSide }));

  // nacelle and the core cowl: glass shells, clipped by the cutaway plane
  c = component("nacelle", "Nacelle and fan case", "#8fb2e8", { box: [-1.95, 0.95, 1.11] });
  const gm = material(c, { color: new THREE.Color("#9db8e0"), metalness: 0.3, roughness: 0.25, transparent: true, opacity: 0.2, side: THREE.DoubleSide, depthWrite: false });
  gm.userData.keepColor = false;
  const outer = [[1.0, -1.95], [1.06, -1.85], [1.11, -1.5], [1.1, -0.8], [1.0, 0.2], [0.84, 0.9]];
  const inner = [[0.8, 0.95], [0.94, 0.2], [1.0, -0.8], [1.0, -1.5], [0.97, -1.85], [1.0, -1.95]];
  addMesh(c, lathe(outer.concat(inner).concat([outer[0]]), 90), gm, null, true);
  addMesh(c, lathe([[0.46, -0.4], [0.45, 0.2], [0.43, 0.9], [0.42, 1.3], [0.5, 1.75], [0.62, 2.35], [0.63, 2.45]], 50), gm, null, true);
  for (const m of c.mats) { m.clippingPlanes = [cutPlane]; }
  // the metal parts clip too, so a cutaway opens the engine to its axis
  for (const k of ["spinner", "fan", "lpc", "hpc", "combustor", "hpt", "lpt", "nozzle", "hp_shaft"]) { for (const m of COMP[k].mats) { m.clippingPlanes = [cutPlane]; } }

  // contact grid
  const grid = new THREE.GridHelper(9, 18, 0x3a4658, 0x252d3a);
  grid.position.set(0.7, -1.2, 0);
  grid.material.transparent = true;
  grid.material.opacity = 0.5;
  scene.add(grid);

  // the outline shown around the selected component, and its label anchor
  outline = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0x4aa3ff, transparent: true, opacity: 0.95, depthTest: false }));
  outline.renderOrder = 10;
  outline.visible = false;
  scene.add(outline);
}
let outline;

// --------------------------------------------------------------------------------- state and look --
const S = { mode: "temperature", data: null, hover: null, selected: null, engine: null, spin: false };

function paint(id) {
  const c = COMP[id], st = S.data && S.data.components[id];
  const sel = S.selected === id, hov = S.hover === id;
  for (const m of c.mats) {
    if (m.userData.keepColor === false) {
      m.opacity = sel || hov ? 0.34 : 0.2;
      m.emissive.set(sel ? 0x1c4a80 : hov ? 0x14304f : 0x000000);
      continue;
    }
    if (m.userData.keepColor) { continue; }
    let col = c.base, glow = 0;
    if (st && S.mode !== "material") { col = ramp(S.mode, st[RAMPS[S.mode].key]); glow = S.mode === "temperature" ? 0.22 : 0.12; }
    m.color.copy(col);
    m.emissive.copy(col).multiplyScalar(glow);
    if (hov) { m.emissive.add(new THREE.Color(0.1, 0.1, 0.1)); }
    if (sel) { m.emissive.add(new THREE.Color(0.05, 0.16, 0.34)); }
  }
}
function paintAll() { Object.keys(COMP).forEach(paint); legend(); request(); }

function legend() {
  const box = $("legend");
  if (S.mode === "material" || !S.data) { box.hidden = true; return; }
  const r = RAMPS[S.mode];
  box.hidden = false;
  $("legend-title").textContent = r.label + " (" + r.unit + ")";
  $("legend-bar").style.background = "linear-gradient(90deg," + r.stops.join(",") + ")";
  $("legend-min").textContent = String(r.min);
  $("legend-max").textContent = String(r.max);
}

function fmt(n) { return typeof n === "number" ? n.toLocaleString("en-US") : "-"; }
function row(k, v) {
  const d = document.createElement("div");
  d.className = "kv";
  const a = document.createElement("span"), b = document.createElement("span");
  a.textContent = k; b.textContent = v;
  d.append(a, b);
  return d;
}
function info() {
  const box = $("info-body");
  box.textContent = "";
  const d = S.data;
  if (!d) { box.append(row("State", "Reading engine state")); return; }
  const id = S.selected, st = id && d.components[id];
  $("info-title").textContent = st ? st.name : "Engine " + d.engine;
  $("info-sub").textContent = st ? "Engine " + d.engine : "Click a part to select it. The tiles below follow.";
  const chip = $("info-chip");
  chip.hidden = !st;
  if (st) { chip.textContent = st.status; chip.dataset.status = st.status.replace(/\s/g, "").toLowerCase(); }
  if (!st) {
    box.append(row("Flights", fmt(d.flights)), row("Hours", fmt(d.hours)));
    const worst = Object.values(d.components).sort((a, b) => b.life_used_pct - a.life_used_pct)[0];
    box.append(row("Most worn", worst.name + ", " + worst.life_used_pct + "% used"));
    $("split").hidden = true;
    return;
  }
  box.append(
    row("Life used", st.life_used_pct + "%"),
    row("Health", st.health_pct + "%"),
    row("Remaining", fmt(st.rul_flights) + " flights"),
    row("80% range", fmt(st.rul_p10) + " to " + fmt(st.rul_p90)),
    row("Metal temp", st.temp_c + " °C of " + st.temp_limit_c),
    row("Dominant", st.dominant)
  );
  const total = Math.max(st.creep_pct + st.thermal_pct + st.lcf_pct, 0.0001);
  $("split").hidden = false;
  $("split-creep").style.width = (100 * st.creep_pct / total) + "%";
  $("split-thermal").style.width = (100 * st.thermal_pct / total) + "%";
  $("split-lcf").style.width = (100 * st.lcf_pct / total) + "%";
  $("split-text").textContent = "creep " + st.creep_pct + "% · thermal " + st.thermal_pct + "% · LCF " + st.lcf_pct + "%";
}

// ------------------------------------------------------------------------- render on demand loop --
let raf = 0, needs = true, tweens = [];
function request() { needs = true; if (!raf) { raf = requestAnimationFrame(frame); } }
function frame(now) {
  raf = 0;
  let again = false;
  tweens = tweens.filter((t) => { const done = t(now); if (!done) { again = true; } return !done; });
  if (S.spin) {
    for (const r of rotors) { r.obj.rotation.x += r.speed * 0.045; }
    again = true; needs = true;
  }
  const moved = controls.update();
  if (moved) { again = true; needs = true; }
  if (needs) { needs = false; draw(); }
  if (again) { raf = requestAnimationFrame(frame); }
}
function draw() {
  renderer.render(scene, camera);
  placeLabel();
}
const tmp = new THREE.Vector3();
function placeLabel() {
  const el = $("label");
  const c = S.selected && COMP[S.selected];
  if (!c) { el.hidden = true; return; }
  tmp.set((c.box[0] + c.box[1]) / 2, c.box[2] * (S.selected === "nacelle" ? 1 : 1.0) + 0.05, 0).project(camera);
  const w = stage.clientWidth, h = stage.clientHeight;
  el.hidden = false;
  el.textContent = c.name;
  el.style.left = Math.min(Math.max((tmp.x * 0.5 + 0.5) * w, 40), w - 40) + "px";
  el.style.top = Math.min(Math.max((-tmp.y * 0.5 + 0.5) * h - 14, 50), h - 30) + "px";
}
function tween(ms, fn) {
  let t0 = null;
  tweens.push((now) => {
    if (t0 === null) { t0 = now; }
    const u = Math.min(1, (now - t0) / ms), e = u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2;
    fn(e);
    needs = true;
    return u >= 1;
  });
  request();
}

// ----------------------------------------------------------------------------------- interaction --
const ray = new THREE.Raycaster();
const ptr = new THREE.Vector2();
let down = null, pickQueued = false, last = { x: 0, y: 0 };

function pick() {
  const inner = [];
  for (const k in COMP) { for (const m of COMP[k].pickables) { inner.push(m); } }
  ray.setFromCamera(ptr, camera);
  const visible = (hit) => !cut.on || cut.c > 1.3 || hit.point.z <= cut.c;
  let hit = ray.intersectObjects(inner, false).find(visible);
  if (!hit) { hit = ray.intersectObjects(glass, false).find(visible); }
  return hit ? hit.object.userData.cid : null;
}
function setHover(id) {
  if (id === S.hover) { return; }
  const old = S.hover;
  S.hover = id;
  if (old) { paint(old); }
  if (id) { paint(id); }
  renderer.domElement.style.cursor = id ? "pointer" : "grab";
  const tip = $("tip");
  if (id) {
    const st = S.data && S.data.components[id];
    const r = RAMPS[S.mode];
    tip.textContent = COMP[id].name + (st && r ? " · " + r.label.toLowerCase() + " " + st[r.key] + " " + r.unit : "");
    tip.hidden = false;
  } else { tip.hidden = true; }
  request();
}
function moveTip(e) {
  const b = stage.getBoundingClientRect();
  const tip = $("tip");
  tip.style.left = Math.min(e.clientX - b.left + 14, b.width - tip.offsetWidth - 6) + "px";
  tip.style.top = Math.max(e.clientY - b.top - 30, 4) + "px";
}
renderer.domElement.addEventListener("pointermove", (e) => {
  const b = renderer.domElement.getBoundingClientRect();
  ptr.set(((e.clientX - b.left) / b.width) * 2 - 1, -((e.clientY - b.top) / b.height) * 2 + 1);
  last = { x: e.clientX, y: e.clientY };
  if (e.buttons) { return; }
  moveTip(e);
  if (!pickQueued) { pickQueued = true; requestAnimationFrame(() => { pickQueued = false; setHover(pick()); }); }
});
renderer.domElement.addEventListener("pointerleave", () => setHover(null));
renderer.domElement.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY }; });
renderer.domElement.addEventListener("pointerup", (e) => {
  if (!down || Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4) { down = null; return; }
  down = null;
  const b = renderer.domElement.getBoundingClientRect();
  ptr.set(((e.clientX - b.left) / b.width) * 2 - 1, -((e.clientY - b.top) / b.height) * 2 + 1);
  const id = pick();
  select(id === S.selected ? null : id, true);
});
controls.addEventListener("change", request);

function select(id, emit) {
  const old = S.selected;
  S.selected = id && COMP[id] ? id : null;
  if (old) { paint(old); }
  if (S.selected) { paint(S.selected); }
  showOutline();
  info();
  if (S.selected) { focusOn(S.selected); }
  if (emit && App) { App.setParam("component", S.selected || "").catch(note); }
  request();
}
function showOutline() {
  const c = S.selected && COMP[S.selected];
  if (!c) { outline.visible = false; return; }
  const [x0, x1, r] = c.box;
  const g = new THREE.EdgesGeometry(new THREE.CylinderGeometry(r, r, x1 - x0, 24, 1, true), 1);
  g.rotateZ(Math.PI / 2);
  g.translate((x0 + x1) / 2, 0, 0);
  outline.geometry.dispose();
  outline.geometry = g;
  outline.visible = true;
}
function focusOn(id) {
  const c = COMP[id];
  const from = controls.target.clone();
  const to = new THREE.Vector3(HOME.target.x * 0.4 + ((c.box[0] + c.box[1]) / 2) * 0.6, 0, 0);
  tween(450, (e) => { controls.target.lerpVectors(from, to, e); });
}
function resetView() {
  const p0 = camera.position.clone(), t0 = controls.target.clone();
  tween(600, (e) => { camera.position.lerpVectors(p0, HOME.pos, e); controls.target.lerpVectors(t0, HOME.target, e); });
}
function setCut(on) {
  cut.on = on;
  const from = cut.c, to = on ? 0 : 5;
  tween(500, (e) => { cut.c = from + (to - from) * e; cutPlane.constant = cut.c; });
  $("btn-cut").setAttribute("aria-pressed", String(on));
}

// --------------------------------------------------------------------------------------- controls --
function note(err) {
  const m = $("msg");
  m.textContent = err && err.message ? err.message : String(err || "");
  m.hidden = !m.textContent;
}
function setMode(mode) {
  S.mode = mode;
  document.querySelectorAll("[data-mode]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
  paintAll();
  if (S.hover) { const h = S.hover; S.hover = null; setHover(h); }
}
document.querySelectorAll("[data-mode]").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
$("btn-cut").addEventListener("click", () => setCut(!cut.on));
$("btn-spin").addEventListener("click", () => { S.spin = !S.spin; $("btn-spin").setAttribute("aria-pressed", String(S.spin)); request(); });
$("btn-reset").addEventListener("click", resetView);
$("engine").addEventListener("change", (e) => loadEngine(e.target.value, true));

function loadEngine(id, emit) {
  if (!App) { return Promise.resolve(); }
  $("status").textContent = "Reading engine state";
  return App.call("engine_state", { engine: id }).then((d) => {
    S.data = d;
    S.engine = d.engine;
    const sel = $("engine");
    if (!sel.options.length) {
      d.engines.forEach((e) => { const o = document.createElement("option"); o.value = e.id; o.textContent = e.id + "  ·  " + fmt(e.flights) + " flights"; sel.append(o); });
    }
    sel.value = d.engine;
    $("status").textContent = "";
    note(null);
    paintAll();
    info();
    if (emit) { return App.setParam("engine", d.engine).catch(note); }
    return null;
  }, (err) => { $("status").textContent = ""; note(err); });
}

function resize() {
  const w = stage.clientWidth, h = Math.max(stage.clientHeight, 200);
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.fov = w / h < 1.1 ? 42 : 30;
  camera.updateProjectionMatrix();
  request();
}
new ResizeObserver(resize).observe(stage);

// -------------------------------------------------------------------------------------------- go --
build();
resize();
setMode("temperature");
info();
if (App) {
  loadEngine(null, true);
  if (App.onParam) {
    App.onParam("component", (v) => { if ((v || null) !== S.selected) { select(v || null, false); } });
  }
  App.theme && App.theme(() => request());
} else {
  note(new Error("This app runs inside StrataBI: open it from the Apps menu. Colours need its data."));
}
window.__engine = { S, COMP, select, setMode, setCut, request, camera };
