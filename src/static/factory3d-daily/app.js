// SolarFlow 3D factory dashboard.
//
// Same functions as the classic dashboard (clock, meters, load split,
// machines, approvals, finished jobs, time and weather controls), shown as a
// live 3D factory behind a page that scrolls: the camera flies to a new view
// for each section. Hovering a machine shows the orders scheduled on it.
// Orders and plans are managed only through the agent; this page never
// creates, changes, or approves them.

import * as THREE from "three";
import { SampleFactory, LiveFactory, addHours } from "./data.js";
import { t, lang, setLang, applyStatic } from "./i18n.js";

// Not wired to the factory yet: the page runs on sample data with the same
// shapes as the controller. To wire it up, use `new LiveFactory("")`.
const factory = new SampleFactory();
void LiveFactory;

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- wording

const STATUS_COLOR = {
  running: "#39e08a", scheduled: "#5aa7ff", idle: "#7b8ba6", done: "#7b8ba6", down: "#ff5a5f",
};
const statusLabel = (status) => t(`st_${status}`);
const statusColor = (status) => STATUS_COLOR[status] || STATUS_COLOR.idle;

function parse(value) {
  return value ? new Date(value) : null;
}

function clock12(value) {
  const d = parse(value);
  if (!d) return "—";
  const h = d.getHours() % 12 || 12;
  return `${h}:${String(d.getMinutes()).padStart(2, "0")} ${d.getHours() < 12 ? t("am") : t("pm")}`;
}

function dayLabel(value) {
  const d = parse(value);
  if (!d) return "—";
  return `${t("days")[d.getDay()]} ${d.getDate()} ${t("months")[d.getMonth()]} ${d.getFullYear()}`;
}

function when(value) {
  const d = parse(value);
  if (!d) return "—";
  return `${d.getDate()}/${d.getMonth() + 1} · ${clock12(value)}`;
}

function span(start, end) {
  if (!start || !end) return "—";
  if (start.slice(0, 10) === end.slice(0, 10)) return `${clock12(start)} – ${clock12(end)}`;
  return `${when(start)} – ${when(end)}`;
}

function setText(id, text) {
  $(id).textContent = text;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

let messageTimer = null;
function setMessage(text) {
  const box = $("controlMessage");
  box.textContent = text;
  clearTimeout(messageTimer);
  if (text) messageTimer = setTimeout(() => { box.textContent = ""; }, 4500);
}

// ---------------------------------------------------------------- scene

const canvas = $("scene");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();
scene.fog = new THREE.Fog(0x0a1426, 60, 140);
// A soft studio environment so metal parts have something to reflect.
{
  const envScene = new THREE.Scene();
  const room = new THREE.Mesh(new THREE.BoxGeometry(10, 10, 10), new THREE.MeshBasicMaterial({ color: 0x6a7a92, side: THREE.BackSide }));
  const top = new THREE.Mesh(new THREE.PlaneGeometry(6, 6), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  top.position.y = 4.9;
  top.rotation.x = Math.PI / 2;
  const floorPlate = new THREE.Mesh(new THREE.PlaneGeometry(10, 10), new THREE.MeshBasicMaterial({ color: 0x1b2433 }));
  floorPlate.position.y = -4.9;
  floorPlate.rotation.x = -Math.PI / 2;
  envScene.add(room, top, floorPlate);
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(envScene, 0.04).texture;
  scene.environmentIntensity = 0.55;
  pmrem.dispose();
}

const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 400);
camera.position.set(-46, 40, 58);
// One camera view per page section; scrolling blends between them.
const SHOTS = {
  hero: { pos: [-46, 40, 58], target: [2, -3, 0] },
  energy: { pos: [6, 24, -44], target: [0, 1, -8] },
  power: { pos: [0, 30, 38], target: [0, -4, 3] },
  machines: { pos: [-30, 17, 36], target: [4, 2, 4] },
  controls: { pos: [-6, 66, 24], target: [0, 0, 0] },
  activity: { pos: [44, 24, -34], target: [0, 0, 3] },
};
const camTarget = new THREE.Vector3(2, -3, 0);
const camLook = camTarget.clone();
const camGoal = camera.position.clone();
const goalLook = camTarget.clone();
const mouse = { x: 0, y: 0 };
const smooth = (x) => x * x * (3 - 2 * x);

const powerView = () => document.body.classList.contains("power-view");

// The camera stays where the user leaves it. Drag to turn around the factory,
// use the wheel (or two fingers) to come closer, and the reset button to go back.
const HOME = { pos: new THREE.Vector3(0, 30, 40), target: new THREE.Vector3(0, -2, 2) };
const orbit = { yaw: 0, pitch: 0, dist: 0, target: HOME.target.clone() };
function orbitFromHome() {
  const off = HOME.pos.clone().sub(HOME.target);
  orbit.dist = off.length();
  orbit.yaw = Math.atan2(off.x, off.z);
  orbit.pitch = Math.asin(off.y / orbit.dist);
  orbit.target.copy(HOME.target);
  // Narrow screens (phones) step back so the whole line of machines fits.
  const aspect = camera.aspect || 1.6;
  if (aspect < 1.3) orbit.dist *= Math.min(2.2, (1.3 / aspect) ** 0.8);
}
function scrollGoal() {
  const c = Math.cos(orbit.pitch);
  camGoal.set(Math.sin(orbit.yaw) * c, Math.sin(orbit.pitch), Math.cos(orbit.yaw) * c)
    .multiplyScalar(orbit.dist).add(orbit.target);
  goalLook.copy(orbit.target);
}
document.body.classList.add("power-view");


// Sky dome with a vertical gradient that follows the time of day.
const skyUniforms = {
  top: { value: new THREE.Color(0x0b1a36) },
  bottom: { value: new THREE.Color(0x1d3a66) },
};
const sky = new THREE.Mesh(
  new THREE.SphereGeometry(200, 32, 16),
  new THREE.ShaderMaterial({
    side: THREE.BackSide,
    depthWrite: false,
    uniforms: skyUniforms,
    vertexShader: "varying vec3 vPos; void main(){ vPos = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }",
    fragmentShader: "uniform vec3 top; uniform vec3 bottom; varying vec3 vPos; void main(){ float h = clamp(normalize(vPos).y * 1.6 + 0.2, 0.0, 1.0); gl_FragColor = vec4(mix(bottom, top, h), 1.0); }",
  }),
);
scene.add(sky);

// Stars, visible at night.
const starGeometry = new THREE.BufferGeometry();
const starPositions = [];
for (let i = 0; i < 700; i += 1) {
  const theta = Math.random() * Math.PI * 2;
  const phi = Math.random() * Math.PI * 0.45;
  const r = 180;
  starPositions.push(r * Math.sin(phi) * Math.cos(theta), r * Math.cos(phi), r * Math.sin(phi) * Math.sin(theta));
}
starGeometry.setAttribute("position", new THREE.Float32BufferAttribute(starPositions, 3));
const stars = new THREE.Points(starGeometry, new THREE.PointsMaterial({ color: 0xffffff, size: 0.9, transparent: true, opacity: 0 }));
scene.add(stars);

const hemi = new THREE.HemisphereLight(0x9cc3ff, 0x1a1408, 0.5);
scene.add(hemi);
const sunLight = new THREE.DirectionalLight(0xfff1d0, 2.4);
sunLight.castShadow = true;
sunLight.shadow.mapSize.set(2048, 2048);
Object.assign(sunLight.shadow.camera, { left: -40, right: 40, top: 40, bottom: -40, near: 1, far: 160 });
sunLight.shadow.bias = -0.0004;
scene.add(sunLight, sunLight.target);
const moonLight = new THREE.DirectionalLight(0x6f8fd8, 0.0);
moonLight.position.set(30, 40, -20);
scene.add(moonLight);

const sunOrb = new THREE.Mesh(new THREE.SphereGeometry(3.2, 32, 16), new THREE.MeshBasicMaterial({ color: 0xffd36b }));
const sunHalo = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture("255,206,107"), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
sunHalo.scale.set(26, 26, 1);
sunOrb.add(sunHalo);
scene.add(sunOrb);

function glowTexture(rgb) {
  const size = 128;
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  grad.addColorStop(0, `rgba(${rgb},0.9)`);
  grad.addColorStop(0.35, `rgba(${rgb},0.35)`);
  grad.addColorStop(1, `rgba(${rgb},0)`);
  g.fillStyle = grad;
  g.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

// Floating island platform.
const island = new THREE.Group();
scene.add(island);
const ground = new THREE.Mesh(
  new THREE.CylinderGeometry(34, 30, 3, 8),
  new THREE.MeshStandardMaterial({ color: 0x1b2638, roughness: 0.9, metalness: 0.05 }),
);
ground.position.y = -1.5;
ground.receiveShadow = true;
island.add(ground);
const rock = new THREE.Mesh(
  new THREE.ConeGeometry(30, 16, 8),
  new THREE.MeshStandardMaterial({ color: 0x121a28, roughness: 1, flatShading: true }),
);
rock.rotation.x = Math.PI;
rock.position.y = -11;
island.add(rock);
const floor = new THREE.Mesh(
  new THREE.CylinderGeometry(33.4, 33.4, 0.1, 8),
  new THREE.MeshStandardMaterial({ color: 0x2a3a52, roughness: 0.85 }),
);
floor.position.y = 0.02;
floor.receiveShadow = true;
island.add(floor);
const gridLines = new THREE.GridHelper(48, 24, 0x3f5a82, 0x2c405f);
gridLines.position.set(0, 0.09, 4);
gridLines.material.transparent = true;
gridLines.material.opacity = 0.35;
island.add(gridLines);

// Factory hall: a slab under the machines with a glowing edge.
const hall = new THREE.Mesh(
  new THREE.BoxGeometry(40, 0.4, 16),
  new THREE.MeshStandardMaterial({ color: 0x3a4658, roughness: 0.75, metalness: 0.1 }),
);
hall.position.set(0, 0.2, 6);
hall.receiveShadow = true;
island.add(hall);
const hallEdge = new THREE.Mesh(
  new THREE.BoxGeometry(40.4, 0.08, 16.4),
  new THREE.MeshBasicMaterial({ color: 0xffb547, transparent: true, opacity: 0.35 }),
);
hallEdge.position.set(0, 0.42, 6);
island.add(hallEdge);

// ---- factory building: a steel frame with glass on the back and sides, open at
// the front and over the machines so they stay fully in view. Solar panels sit
// on the back roof strip.
const frameSteel = new THREE.MeshStandardMaterial({ color: 0x8e9bb0, roughness: 0.35, metalness: 0.85 });
const wallGlass = new THREE.MeshStandardMaterial({ color: 0x9fd4ff, roughness: 0.05, metalness: 0.2, transparent: true, opacity: 0.1, depthWrite: false, side: THREE.DoubleSide });
const building = new THREE.Group();
island.add(building);
const ROOF_Y = 10;
function steelBox(w, h, d, x, y, z) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), frameSteel);
  m.position.set(x, y, z);
  m.castShadow = true;
  building.add(m);
  return m;
}
for (let x = -20; x <= 20; x += 8) steelBox(0.45, ROOF_Y, 0.45, x, ROOF_Y / 2 + 0.4, -2);
for (const x of [-20, 20]) {
  steelBox(0.45, ROOF_Y, 0.45, x, ROOF_Y / 2 + 0.4, 14);
  steelBox(0.35, 0.35, 16, x, ROOF_Y + 0.4, 6);
  steelBox(0.25, 0.25, 16, x, 3.4, 6);
  const side = new THREE.Mesh(new THREE.PlaneGeometry(16, ROOF_Y), wallGlass);
  side.rotation.y = Math.PI / 2;
  side.position.set(x, ROOF_Y / 2 + 0.4, 6);
  building.add(side);
}
steelBox(40.4, 0.4, 0.4, 0, ROOF_Y + 0.4, -2);
steelBox(40.4, 0.3, 0.3, 0, 3.4, -2);
steelBox(40.4, 0.35, 0.35, 0, ROOF_Y + 0.4, 2.6);
for (let x = -20; x <= 20; x += 8) steelBox(0.3, 0.3, 4.6, x, ROOF_Y + 0.4, 0.3);
const backGlass = new THREE.Mesh(new THREE.PlaneGeometry(40, ROOF_Y), wallGlass);
backGlass.position.set(0, ROOF_Y / 2 + 0.4, -2);
building.add(backGlass);
// Light strips under the roof beam: they glow at night.
const stripMat = new THREE.MeshBasicMaterial({ color: 0x3a4658 });
for (const x of [-14, -4.7, 4.7, 14]) {
  const strip = new THREE.Mesh(new THREE.BoxGeometry(3.2, 0.08, 0.3), stripMat);
  strip.position.set(x, ROOF_Y + 0.15, 2.6);
  building.add(strip);
}
const hallLight = new THREE.PointLight(0xffc98a, 0, 34, 1.4);
hallLight.position.set(0, 8, 6);
building.add(hallLight);

// ---- solar field (behind the machines, facing the sun)
const panels = [];
const panelMaterial = new THREE.MeshStandardMaterial({
  color: 0x1d4c9a, roughness: 0.2, metalness: 0.5, emissive: new THREE.Color(0xffb547), emissiveIntensity: 0,
});
const frameMaterial = new THREE.MeshStandardMaterial({ color: 0x9aa7b8, roughness: 0.5, metalness: 0.7 });
const solarField = new THREE.Group();
solarField.position.set(0, 0, -14);
island.add(solarField);
for (let row = 0; row < 3; row += 1) {
  for (let col = 0; col < 8; col += 1) {
    const g = new THREE.Group();
    const panel = new THREE.Mesh(new THREE.BoxGeometry(3.6, 0.12, 2.2), panelMaterial);
    panel.castShadow = true;
    panel.receiveShadow = true;
    const lines = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(3.6, 0.13, 2.2)),
      new THREE.LineBasicMaterial({ color: 0x6f87ad, transparent: true, opacity: 0.6 }),
    );
    panel.add(lines);
    panel.rotation.x = -0.55;
    panel.position.y = 1.6;
    const post = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 1.6), frameMaterial);
    post.position.y = 0.8;
    post.castShadow = true;
    g.add(panel, post);
    g.position.set(-15.75 + col * 4.5, 0, row * 3.4);
    solarField.add(g);
    panels.push(panel);
  }
}

// Rooftop panels over the back strip of the hall (not over the machines).
for (let col = 0; col < 9; col += 1) {
  const panel = new THREE.Mesh(new THREE.BoxGeometry(4.1, 0.12, 4.0), panelMaterial);
  panel.castShadow = true;
  panel.add(new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(4.1, 0.13, 4.0)),
    new THREE.LineBasicMaterial({ color: 0x6f87ad, transparent: true, opacity: 0.6 }),
  ));
  panel.rotation.x = -0.18;
  panel.position.set(-18 + col * 4.5, ROOF_Y + 0.95, 0.3);
  island.add(panel);
  panels.push(panel);
}

// ---- safety lines on the hall floor and low-poly trees around the island
const safety = new THREE.MeshBasicMaterial({ color: 0xffc247 });
for (const z of [1.4, 10.6]) {
  for (let x = -19; x < 19; x += 2) {
    const dash = new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.03, 0.22), safety);
    dash.position.set(x + 0.5, 0.42, z);
    island.add(dash);
  }
}
const leaf = new THREE.MeshStandardMaterial({ color: 0x2f8f5b, roughness: 0.9, flatShading: true });
const trunk = new THREE.MeshStandardMaterial({ color: 0x5b4330, roughness: 1 });
for (let i = 0; i < 16; i += 1) {
  const angle = (i / 16) * Math.PI * 2 + 0.2;
  const r = 29 + (i % 3);
  const x = Math.cos(angle) * r;
  const z = Math.sin(angle) * r;
  if (x > 22 && z > 4 && z < 16) continue; // leave room for the pylon
  if (Math.abs(z - 21.5) < 4) continue; // the road
  const tree = new THREE.Group();
  const t = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.25, 1.4, 6), trunk);
  t.position.y = 0.7;
  const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(1.2 + (i % 4) * 0.25, 0), leaf);
  crown.position.y = 2.2;
  tree.add(t, crown);
  tree.position.set(x, 0, z);
  tree.traverse((o) => { o.castShadow = true; });
  island.add(tree);
}

// ---- grid pylon and line
const pylon = new THREE.Group();
const steel = new THREE.MeshStandardMaterial({ color: 0x8b98ad, metalness: 0.8, roughness: 0.35 });
const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.25, 0.9, 14, 4, 1, true), steel);
mast.position.y = 7;
const arm = new THREE.Mesh(new THREE.BoxGeometry(6, 0.25, 0.25), steel);
arm.position.y = 12.5;
const arm2 = arm.clone();
arm2.position.y = 10.5;
arm2.scale.x = 0.7;
const gridBeacon = new THREE.Mesh(new THREE.SphereGeometry(0.45, 16, 8), new THREE.MeshBasicMaterial({ color: 0xff5a5f }));
gridBeacon.position.y = 14.4;
pylon.add(mast, arm, arm2, gridBeacon);
pylon.position.set(27, 0, 10);
pylon.traverse((o) => { o.castShadow = true; });
island.add(pylon);

// ---- inverter (where solar and grid meet before the machines)
const inverter = new THREE.Group();
const invBody = new THREE.Mesh(new THREE.BoxGeometry(3.2, 3, 2), new THREE.MeshStandardMaterial({ color: 0x1f2b3e, metalness: 0.4, roughness: 0.4 }));
invBody.position.y = 1.9;
invBody.castShadow = true;
const invScreen = new THREE.Mesh(new THREE.PlaneGeometry(2.2, 1), new THREE.MeshBasicMaterial({ color: 0xffb547 }));
invScreen.position.set(0, 2.3, 1.01);
inverter.add(invBody, invScreen);
inverter.position.set(0, 0.4, -3.5);
island.add(inverter);

// ---- machines: four generic industrial machines, each with its own shape and
// motion (welding robot, hydraulic press, CNC mill, packing line). They share a
// base, a status light, a control screen, a warning ring and a hover halo.
const MACHINE_X = [-14, -4.7, 4.7, 14];
const MACHINE_KINDS = ["robot", "press", "cnc", "packer"];
const machineObjects = new Map();
const tmpV = new THREE.Vector3();

function box(w, h, d, mat, x = 0, y = 0, z = 0) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
  m.position.set(x, y, z);
  return m;
}
function cyl(rt, rb, h, mat, x = 0, y = 0, z = 0, seg = 16) {
  const m = new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg), mat);
  m.position.set(x, y, z);
  return m;
}

// Sparks, chips and steam are left out of the daily copy: they float around the
// machines and only add clutter. The machines' own motion still shows they run.
function makeSparks() {
  return { update() {} };
}
function unusedSparks(parent, rgb, count, size) {
  const list = [];
  for (let i = 0; i < count; i += 1) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(rgb), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0 }));
    s.scale.setScalar(size);
    s.userData.v = new THREE.Vector3();
    s.userData.life = Math.random();
    parent.add(s);
    list.push(s);
  }
  return {
    update(dt, origin, on, spread = 3) {
      for (const s of list) {
        s.userData.life -= dt * 1.8;
        if (s.userData.life <= 0) {
          if (!on) { s.material.opacity = 0; continue; }
          s.userData.life = 0.4 + Math.random() * 0.6;
          s.position.copy(origin);
          s.userData.v.set((Math.random() - 0.5) * spread, Math.random() * spread * 0.8, (Math.random() - 0.5) * spread);
        }
        s.userData.v.y -= 9 * dt;
        s.position.addScaledVector(s.userData.v, dt);
        s.material.opacity = on ? Math.min(1, s.userData.life * 2) : s.material.opacity * 0.9;
      }
    },
  };
}

const metal = new THREE.MeshStandardMaterial({ color: 0xb9c3d0, roughness: 0.3, metalness: 0.85 });
const darkMetal = new THREE.MeshStandardMaterial({ color: 0x2a3547, roughness: 0.45, metalness: 0.6 });
const rubber = new THREE.MeshStandardMaterial({ color: 0x10151f, roughness: 0.9 });
const glass = new THREE.MeshStandardMaterial({ color: 0x9fd4ff, roughness: 0.05, metalness: 0.1, transparent: true, opacity: 0.18, depthWrite: false });
const hazard = new THREE.MeshStandardMaterial({ color: 0xffc247, roughness: 0.6 });

function buildMachine(id, index) {
  const kind = MACHINE_KINDS[index % MACHINE_KINDS.length];
  const g = new THREE.Group();
  g.position.set(MACHINE_X[index], 0.4, 6);
  g.userData.machineId = id;

  const accent = new THREE.MeshStandardMaterial({ color: 0x7b8ba6, emissive: 0x7b8ba6, emissiveIntensity: 0.8 });
  const paint = new THREE.MeshStandardMaterial({
    color: { robot: 0xf08a2c, press: 0x3f74b8, cnc: 0xe4e9ef, packer: 0x2fa58a }[kind], roughness: 0.4, metalness: 0.35,
  });

  // Shared base with a status rim, hazard corners, a control screen and a light mast.
  const base = box(6.4, 0.6, 5.2, darkMetal, 0, 0.3, 0);
  const rim = box(6.6, 0.14, 5.4, accent, 0, 0.12, 0);
  g.add(base, rim);
  for (const [x, z] of [[-3, -2.4], [3, -2.4], [-3, 2.4], [3, 2.4]]) g.add(box(0.4, 0.04, 0.4, hazard, x, 0.69, z));
  const hmiPost = box(0.22, 1.3, 0.22, darkMetal, 2.65, 1.3, 2.05);
  const hmi = box(1.2, 0.85, 0.14, darkMetal, 2.65, 2.25, 2.05);
  hmi.rotation.x = -0.35;
  const screen = new THREE.Mesh(new THREE.PlaneGeometry(0.95, 0.62), new THREE.MeshBasicMaterial({ color: 0x39e08a }));
  screen.position.set(0, 0, 0.08);
  hmi.add(screen);
  const mast = cyl(0.09, 0.09, 4.9, metal, -2.75, 3.1, -2.1, 8);
  const beacon = new THREE.Mesh(new THREE.SphereGeometry(0.42, 16, 12), new THREE.MeshBasicMaterial({ color: 0x7b8ba6 }));
  beacon.position.set(-2.75, 5.8, -2.1);
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture("255,255,255"), color: 0x7b8ba6, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
  glow.scale.set(4, 4, 1);
  beacon.add(glow);
  g.add(hmiPost, hmi, mast, beacon);

  // Output conveyor with crates (the packing line has its own).
  const crates = [];
  if (kind !== "packer") {
    g.add(box(4.2, 0.18, 0.9, rubber, -0.9, 0.85, 1.95));
    const crateMat = new THREE.MeshStandardMaterial({ color: 0xc98a3d, roughness: 0.7 });
    for (let i = 0; i < 3; i += 1) {
      const crate = box(0.6, 0.5, 0.6, crateMat, -2.8 + i * 1.4, 1.2, 1.95);
      crates.push(crate);
      g.add(crate);
    }
  }

  let tick = () => {};
  if (kind === "robot") {
    // Welding robot over a fixture.
    g.add(box(2.4, 0.5, 1.4, darkMetal, 0.7, 0.95, 0.6), box(1.6, 0.12, 1.0, metal, 0.7, 1.26, 0.6));
    const work = box(0.9, 0.35, 0.6, metal, 0.7, 1.5, 0.6);
    g.add(work);
    g.add(cyl(0.95, 1.1, 0.7, darkMetal, -1.3, 1.0, -0.9, 20));
    const turret = new THREE.Group();
    turret.position.set(-1.3, 1.35, -0.9);
    turret.scale.setScalar(1.3);
    turret.add(cyl(0.6, 0.6, 0.5, paint, 0, 0.25, 0, 20));
    const shoulder = new THREE.Group();
    shoulder.position.y = 0.6;
    shoulder.add(box(0.45, 2.6, 0.45, paint, 0, 1.3, 0));
    shoulder.add(cyl(0.32, 0.32, 0.7, darkMetal, 0, 0, 0, 12).rotateZ(Math.PI / 2));
    const elbow = new THREE.Group();
    elbow.position.y = 2.6;
    elbow.add(cyl(0.28, 0.28, 0.6, darkMetal, 0, 0, 0, 12).rotateZ(Math.PI / 2));
    elbow.add(box(0.36, 2.1, 0.36, paint, 0, 1.05, 0));
    const tip = new THREE.Mesh(new THREE.ConeGeometry(0.16, 0.5, 10), darkMetal);
    tip.position.y = 2.3;
    tip.rotation.x = Math.PI;
    elbow.add(tip);
    shoulder.add(elbow);
    turret.add(shoulder);
    g.add(turret);
    const sparks = makeSparks(g, "255,190,90", 14, 0.35);
    tick = (dt, t, speed, running) => {
      const k = running ? 1 : 0.15;
      const phase = t * (0.8 + speed * 0.6);
      turret.rotation.y += ((running ? -0.75 + Math.sin(phase * 0.7) * 0.25 : -0.4) - turret.rotation.y) * Math.min(1, dt * 3);
      shoulder.rotation.x = 0.55 + Math.sin(phase * 1.3) * 0.12 * k;
      elbow.rotation.x = 1.75 + Math.sin(phase * 1.3 + 0.8) * 0.18 * k;
      g.worldToLocal(tip.getWorldPosition(tmpV));
      sparks.update(dt, tmpV, running, 3.2);
    };
  } else if (kind === "press") {
    // Hydraulic press: frame, a ram that strikes, and a puff of steam.
    for (const x of [-1.5, 1.5]) g.add(box(0.55, 4.6, 0.7, paint, x, 2.9, -0.5));
    g.add(box(3.8, 0.95, 1.5, paint, 0, 5.35, -0.5), box(3.2, 0.7, 1.7, darkMetal, 0, 0.95, -0.5));
    g.add(box(2.6, 0.1, 1.3, metal, 0, 1.35, -0.5));
    const rod = cyl(0.22, 0.22, 1, metal, 0, 0, -0.5, 12);
    const ram = box(2.3, 0.8, 1.25, darkMetal, 0, 4.4, -0.5);
    ram.add(box(2.32, 0.12, 1.27, hazard, 0, -0.34, 0));
    g.add(rod, ram, box(1.1, 1.6, 1.2, paint, 2.45, 1.4, -1.3), cyl(0.12, 0.12, 2.6, metal, 2.2, 2.9, -1.3, 8));
    const steam = [];
    for (let i = 0; i < 0; i += 1) {
      const puff = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture("225,232,245"), transparent: true, opacity: 0, depthWrite: false }));
      puff.userData.phase = i / 6;
      g.add(puff);
      steam.push(puff);
    }
    tick = (dt, t, speed, running) => {
      const p = running ? (t * (0.45 + speed * 0.25)) % 1 : 0;
      const stroke = p < 0.25 ? p / 0.25 : p < 0.35 ? 1 : 1 - (p - 0.35) / 0.65;
      const y = 4.4 - 2.55 * stroke * stroke;
      ram.position.y = y;
      rod.scale.y = 5.0 - y;
      rod.position.y = (y + 4.9) / 2 + 0.2;
      steam.forEach((puff) => {
        const q = (t * 0.3 + puff.userData.phase) % 1;
        puff.position.set(-1.9 + Math.sin(q * 6 + puff.userData.phase * 9) * 0.25, 5.9 + q * 3, -0.5 - q * 0.6);
        puff.scale.setScalar(0.7 + q * 2);
        puff.material.opacity = running ? 0.32 * (1 - q) : 0;
      });
    };
  } else if (kind === "cnc") {
    // CNC mill: an open cabinet with a glass front, a moving spindle and chips.
    g.add(box(4.8, 0.3, 3.2, paint, 0, 0.75, -0.6), box(4.8, 0.35, 3.2, paint, 0, 4.25, -0.6));
    g.add(box(0.3, 3.4, 3.2, paint, -2.25, 2.5, -0.6), box(0.3, 3.4, 3.2, paint, 2.25, 2.5, -0.6), box(4.8, 3.4, 0.2, darkMetal, 0, 2.5, -2.1));
    const pane = new THREE.Mesh(new THREE.PlaneGeometry(4.2, 3.2), glass);
    pane.position.set(0, 2.5, 1.0);
    g.add(pane, box(4.2, 0.1, 0.1, hazard, 0, 4.0, 1.02));
    const lamp = box(3.8, 0.06, 0.2, new THREE.MeshBasicMaterial({ color: 0xcfe8ff }), 0, 4.0, -0.6);
    g.add(lamp, box(3.4, 0.4, 2.0, darkMetal, 0, 1.1, -0.6));
    const part = box(1.4, 0.5, 0.9, metal, 0, 1.55, -0.4);
    g.add(part);
    const head = new THREE.Group();
    head.position.set(0, 3.2, -0.4);
    head.add(box(0.9, 1.0, 0.9, darkMetal, 0, 0.3, 0));
    const spindle = cyl(0.12, 0.08, 0.9, metal, 0, -0.55, 0, 10);
    head.add(spindle);
    g.add(head, box(4.0, 0.25, 0.3, metal, 0, 3.75, -0.4));
    const magazine = cyl(0.8, 0.8, 0.3, darkMetal, 2.6, 3.4, -0.8, 18);
    magazine.rotation.z = Math.PI / 2;
    g.add(magazine);
    const chips = makeSparks(g, "190,230,255", 10, 0.22);
    tick = (dt, t, speed, running) => {
      const phase = t * (0.5 + speed * 0.4);
      head.position.x = running ? Math.sin(phase) * 0.6 : head.position.x * 0.95;
      head.position.z = -0.4 + (running ? Math.sin(phase * 1.7) * 0.25 : 0);
      spindle.rotation.y += running ? dt * 40 : 0;
      magazine.rotation.x += running ? dt * 0.4 : 0;
      lamp.material.color.set(running ? 0xcfe8ff : 0x4a5568);
      tmpV.set(head.position.x, 2.05, head.position.z);
      chips.update(dt, tmpV, running, 2.2);
    };
  } else {
    // Packing line: bottles ride a belt under a filling head, boxes stack at the end.
    for (const x of [-2.4, 2.4]) for (const z of [-0.3, 0.9]) g.add(box(0.15, 0.6, 0.15, metal, x, 0.95, z));
    g.add(box(5.6, 0.28, 1.4, rubber, 0, 1.35, 0.3), box(5.7, 0.12, 1.5, paint, 0, 1.2, 0.3));
    for (const x of [-0.6, 0.6]) g.add(box(0.25, 2.8, 0.25, paint, x, 2.6, -0.5), box(0.25, 2.8, 0.25, paint, x, 2.6, 1.1));
    g.add(box(1.6, 0.35, 1.9, paint, 0, 4.1, 0.3));
    const nozzle = new THREE.Group();
    nozzle.position.set(0, 3.5, 0.3);
    nozzle.add(box(0.9, 0.45, 0.7, darkMetal), cyl(0.08, 0.05, 0.5, metal, 0, -0.45, 0, 8));
    g.add(nozzle, cyl(0.7, 0.7, 2.6, metal, -2.2, 2.7, -1.5, 18), cyl(0.72, 0.72, 0.15, paint, -2.2, 4.05, -1.5, 18));
    const bottleMat = new THREE.MeshStandardMaterial({ color: 0x8fd3ff, roughness: 0.15, metalness: 0.1, transparent: true, opacity: 0.85 });
    for (let i = 0; i < 6; i += 1) {
      const bottle = cyl(0.17, 0.17, 0.55, bottleMat, -2.6 + i * 1.0, 1.77, 0.3, 10);
      bottle.add(cyl(0.08, 0.08, 0.18, paint, 0, 0.36, 0, 8));
      crates.push(bottle);
      g.add(bottle);
    }
    const cartonMat = new THREE.MeshStandardMaterial({ color: 0xc98a3d, roughness: 0.7 });
    for (const [x, y, z] of [[2.4, 0.95, -1.6], [1.6, 0.95, -1.6], [2.0, 1.55, -1.6]]) g.add(box(0.75, 0.6, 0.75, cartonMat, x, y, z));
    tick = (dt, t, speed, running) => {
      nozzle.position.y = 3.5 - (running ? Math.max(0, Math.sin(t * (2 + speed * 1.5))) * 0.35 : 0);
    };
  }

  // Warning ring when stopped, and a halo when pointed at.
  const ring = new THREE.Mesh(new THREE.RingGeometry(4.2, 4.6, 48), new THREE.MeshBasicMaterial({ color: 0xff5a5f, transparent: true, opacity: 0, side: THREE.DoubleSide }));
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.05;
  const halo = new THREE.Mesh(new THREE.RingGeometry(3.6, 4.0, 48), new THREE.MeshBasicMaterial({ color: 0xffb547, transparent: true, opacity: 0, side: THREE.DoubleSide }));
  halo.rotation.x = -Math.PI / 2;
  halo.position.y = 0.06;
  g.add(ring, halo);

  g.traverse((o) => {
    if (o.isMesh) {
      const flat = o === ring || o === halo || o.material === glass;
      o.castShadow = !flat;
      o.receiveShadow = true;
      if (o !== ring && o !== halo) o.userData.machineId = id;
    }
  });
  island.add(g);
  return { group: g, accent, beacon, glow, crates, ring, halo, screen, kind, tick, status: "idle", speed: 0 };
}


// ---- around the factory: a road with traffic, a parking lot, workers walking,
// and a few low buildings. Kept light: no shadows from the small moving parts.
const asphalt = new THREE.MeshStandardMaterial({ color: 0x1a2230, roughness: 0.95 });
const curbMat = new THREE.MeshStandardMaterial({ color: 0x5d6a7e, roughness: 0.8 });
const lineMat = new THREE.MeshBasicMaterial({ color: 0xe9eef5 });
const ROAD_Z = 21.5;
const road = new THREE.Mesh(new THREE.BoxGeometry(56, 0.08, 4.6), asphalt);
road.position.set(0, 0.1, ROAD_Z);
road.receiveShadow = true;
island.add(road);
for (const z of [ROAD_Z - 2.55, ROAD_Z + 2.55]) {
  const curb = new THREE.Mesh(new THREE.BoxGeometry(56, 0.16, 0.5), curbMat);
  curb.position.set(0, 0.12, z);
  island.add(curb);
}
for (let x = -26; x < 27; x += 3) {
  const dash = new THREE.Mesh(new THREE.BoxGeometry(1.4, 0.02, 0.14), lineMat);
  dash.position.set(x, 0.15, ROAD_Z);
  island.add(dash);
}
// Driveway from the road to the hall, and a parking lot beside it.
const drive = new THREE.Mesh(new THREE.BoxGeometry(5, 0.07, 5.2), asphalt);
drive.position.set(0, 0.09, 16.6);
island.add(drive);
const lot = new THREE.Mesh(new THREE.BoxGeometry(14, 0.07, 4.2), asphalt);
lot.position.set(-15, 0.09, 16.6);
island.add(lot);
for (let i = 0; i <= 5; i += 1) {
  const bay = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.02, 3.4), lineMat);
  bay.position.set(-21.5 + i * 2.6, 0.14, 16.6);
  island.add(bay);
}

const CAR_COLORS = [0xe8eef5, 0xd64545, 0x2f6fd6, 0xf2c14e, 0x2a2f38, 0x3aa58f, 0x9aa7b8];
const tyre = new THREE.MeshStandardMaterial({ color: 0x0c0f14, roughness: 0.9 });
const carGlass = new THREE.MeshStandardMaterial({ color: 0x1c2a3d, roughness: 0.1, metalness: 0.6 });
const headMat = new THREE.MeshBasicMaterial({ color: 0xfff2c4 });
const tailMat = new THREE.MeshBasicMaterial({ color: 0xff4040 });
function makeCar(color, truck = false) {
  const car = new THREE.Group();
  const paintMat = new THREE.MeshStandardMaterial({ color, roughness: 0.35, metalness: 0.5 });
  const len = truck ? 4.6 : 3.2;
  car.add(box(len, 0.6, 1.5, paintMat, 0, 0.55, 0));
  if (truck) {
    car.add(box(1.2, 0.9, 1.5, paintMat, len / 2 - 0.6, 1.25, 0));
    car.add(box(len - 1.4, 1.5, 1.6, new THREE.MeshStandardMaterial({ color: 0xdfe4ea, roughness: 0.6 }), -0.7, 1.55, 0));
  } else {
    car.add(box(1.7, 0.55, 1.3, carGlass, -0.1, 1.1, 0));
  }
  for (const x of [len / 2 - 0.6, -len / 2 + 0.6]) for (const z of [-0.72, 0.72]) {
    const w = cyl(0.3, 0.3, 0.22, tyre, x, 0.3, z, 10);
    w.rotation.x = Math.PI / 2;
    car.add(w);
  }
  car.add(box(0.05, 0.16, 1.1, headMat, len / 2 + 0.01, 0.6, 0), box(0.05, 0.14, 1.1, tailMat, -len / 2 - 0.01, 0.6, 0));
  return car;
}
const traffic = [];
for (let i = 0; i < 0; i += 1) { // no traffic in the daily version
  const dir = i % 2 === 0 ? 1 : -1;
  const car = makeCar(CAR_COLORS[i % CAR_COLORS.length], i === 3);
  car.position.set(-26 + i * 9, 0.14, ROAD_Z + (dir > 0 ? 1.1 : -1.1));
  car.rotation.y = dir > 0 ? 0 : Math.PI;
  car.userData.dir = dir;
  car.userData.speed = 3.2 + (i % 3) * 0.9;
  island.add(car);
  traffic.push(car);
}
for (let i = 0; i < 0; i += 1) { // no parked cars in the daily version
  const car = makeCar(CAR_COLORS[(i + 2) % CAR_COLORS.length]);
  car.rotation.y = Math.PI / 2;
  car.position.set(-20.2 + i * 2.6 + (i > 1 ? 2.6 : 0), 0.13, 16.6);
  island.add(car);
}

// Workers in hard hats walking between the parking lot and the hall.
const workers = [];
const skin = new THREE.MeshStandardMaterial({ color: 0xc89b7b, roughness: 0.8 });
const vest = new THREE.MeshStandardMaterial({ color: 0xff8a1f, roughness: 0.7, emissive: 0x331400 });
const trousers = new THREE.MeshStandardMaterial({ color: 0x27354a, roughness: 0.8 });
const helmet = new THREE.MeshStandardMaterial({ color: 0xffd23f, roughness: 0.4 });
const PATHS = []; // no workers in the daily version
const UNUSED_PATHS = [
  [[-18, 15.2], [-2, 15.2]], [[2, 15.2], [18, 15.2]], [[-22, 18.9], [-8, 18.9]],
  [[22.5, 2], [22.5, 13]], [[-22.5, 13], [-22.5, 1]], [[6, 18.9], [20, 18.9]],
];
PATHS.forEach((path, i) => {
  const p = new THREE.Group();
  const legL = box(0.18, 0.7, 0.18, trousers, -0.11, 0.35, 0);
  const legR = box(0.18, 0.7, 0.18, trousers, 0.11, 0.35, 0);
  p.add(legL, legR, box(0.5, 0.65, 0.3, vest, 0, 1.02, 0), cyl(0.17, 0.17, 0.3, skin, 0, 1.5, 0, 10));
  const hat = new THREE.Mesh(new THREE.SphereGeometry(0.21, 10, 6, 0, Math.PI * 2, 0, Math.PI / 2), helmet);
  hat.position.y = 1.63;
  p.add(hat);
  p.scale.setScalar(1.15);
  p.userData = { path, t: i / PATHS.length, speed: 0.05 + (i % 3) * 0.015, legL, legR };
  island.add(p);
  workers.push(p);
});

// A few low buildings at the edge of the site: a warehouse, an office and a store.
function lowBuilding(w, h, d, x, z, color, roof) {
  const b = new THREE.Group();
  const wall = box(w, h, d, new THREE.MeshStandardMaterial({ color, roughness: 0.8 }), 0, h / 2, 0);
  wall.castShadow = true;
  wall.receiveShadow = true;
  b.add(wall, box(w + 0.3, 0.25, d + 0.3, new THREE.MeshStandardMaterial({ color: roof, roughness: 0.6 }), 0, h + 0.12, 0));
  const winMat = new THREE.MeshBasicMaterial({ color: 0x29405f });
  for (let i = 0; i < Math.floor(w / 1.8); i += 1) {
    const win = new THREE.Mesh(new THREE.PlaneGeometry(0.9, 0.7), winMat);
    win.position.set(-w / 2 + 1.1 + i * 1.8, h * 0.6, d / 2 + 0.01);
    b.add(win);
    windowMats.add(winMat);
  }
  b.position.set(x, 0.1, z);
  island.add(b);
}
const windowMats = new Set();
lowBuilding(7, 3.6, 5, -27, 4, 0x8d97a6, 0x55606f);
lowBuilding(5, 2.6, 4, 26.5, -3, 0xd8d2c4, 0x7a6f5c);
lowBuilding(4, 2.2, 3.5, 25.5, 2.4, 0xa8b3c2, 0x4f5a6a);

function animateTown(dt, night) {
  for (const car of traffic) {
    car.position.x += car.userData.dir * car.userData.speed * dt;
    if (car.position.x > 27) car.position.x = -27;
    if (car.position.x < -27) car.position.x = 27;
    car.visible = Math.abs(car.position.x) < 26.5;
  }
  for (const p of workers) {
    const d = p.userData;
    d.t = (d.t + d.speed * dt) % 2;
    const f = d.t < 1 ? d.t : 2 - d.t;
    const [[x1, z1], [x2, z2]] = d.path;
    p.position.set(x1 + (x2 - x1) * f, 0.15, z1 + (z2 - z1) * f);
    p.rotation.y = Math.atan2((x2 - x1) * (d.t < 1 ? 1 : -1), (z2 - z1) * (d.t < 1 ? 1 : -1));
    const swing = Math.sin(d.t * 60) * 0.5;
    d.legL.rotation.x = swing;
    d.legR.rotation.x = -swing;
  }
  headMat.color.set(night ? 0xfff2c4 : 0xb9b39a);
  for (const m of windowMats) m.color.set(night ? 0xffd28a : 0x29405f);
}

// ---- energy flows: glowing particles from the panels / the grid to the machines
function flowCurve(from, to, lift) {
  const mid = from.clone().lerp(to, 0.5);
  mid.y += lift;
  return new THREE.QuadraticBezierCurve3(from, mid, to);
}
const flows = [];
function addFlow(curve, color, count, radius = 0.05) {
  const sprites = [];
  for (let i = 0; i < count; i += 1) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(color), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0 }));
    s.scale.set(1.1, 1.1, 1);
    s.userData.t = i / count;
    island.add(s);
    sprites.push(s);
  }
  const line = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 40, radius, 6, false),
    new THREE.MeshBasicMaterial({ color: `rgb(${color})`, transparent: true, opacity: 0.12 }),
  );
  island.add(line);
  const flow = { curve, sprites, line, strength: 0 };
  flows.push(flow);
  return flow;
}
const solarFlow = addFlow(flowCurve(new THREE.Vector3(0, 2.5, -9), new THREE.Vector3(0, 3.5, -3.5), 3), "255,206,107", 10);
const gridFlow = addFlow(flowCurve(new THREE.Vector3(27, 12.5, 10), new THREE.Vector3(1.6, 3.4, -3.5), 6), "255,90,95", 14);
// Each machine gets two streams from the inverter: sun (yellow) and grid (red).
// Their size follows the kW that machine draws from each source.
const machineFlows = MACHINE_X.map((x) => ({
  sun: addFlow(flowCurve(new THREE.Vector3(-0.6, 3.4, -2.5), new THREE.Vector3(x - 0.5, 5.2, 5.4), 7.5), "255,206,107", 10, 0.12),
  grid: addFlow(flowCurve(new THREE.Vector3(0.6, 3.4, -2.5), new THREE.Vector3(x + 0.5, 5.2, 5.4), 5.5), "255,90,95", 10, 0.12),
}));

// The factory's mix: all machines share one supply line, so every running
// machine uses the same share of sun and grid.
function powerMix() {
  const load = Number(state.meter.load_kw) || 0;
  const solar = Number(state.meter.solar_kw) || 0;
  const sun = load > 0 ? Math.min(1, solar / load) : 0;
  return { load, sun, grid: load > 0 ? 1 - sun : 0 };
}
function machinePower(m) {
  const mix = powerMix();
  const kw = m.status === "running" ? Number(m.power_kw) || 0 : 0;
  return { kw, sunKw: kw * mix.sun, gridKw: kw * mix.grid, sun: mix.sun, grid: mix.grid };
}

// ---- clouds (shown while a weather event dims the sun)
const clouds = new THREE.Group();
const cloudMat = new THREE.MeshStandardMaterial({ color: 0xdde6f2, emissive: 0x55606f, roughness: 1, transparent: true, opacity: 0, depthWrite: false });
for (let i = 0; i < 6; i += 1) {
  const c = new THREE.Group();
  for (let j = 0; j < 5; j += 1) {
    const puff = new THREE.Mesh(new THREE.SphereGeometry(1.6 + Math.random() * 1.4, 14, 10), cloudMat);
    puff.position.set(j * 1.8 - 3.6, Math.random() * 0.8, Math.random() * 1.6);
    c.add(puff);
  }
  c.position.set(-30 + i * 12, 16 + Math.random() * 4, -16 + Math.random() * 14);
  c.userData.speed = 0.6 + Math.random() * 0.6;
  clouds.add(c);
}
scene.add(clouds);

// ---- night lamps around the hall
const lamps = [];
for (const [x, z] of [[-20, -1], [20, -1], [-20, 13], [20, 13]]) {
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 6), steel);
  pole.position.set(x, 3, z);
  const light = new THREE.PointLight(0xffc477, 0, 22, 1.6);
  light.position.set(x, 6.2, z);
  const bulb = new THREE.Mesh(new THREE.SphereGeometry(0.3, 12, 8), new THREE.MeshBasicMaterial({ color: 0x334155 }));
  bulb.position.copy(light.position);
  island.add(pole, light, bulb);
  lamps.push({ light, bulb });
}

// ---------------------------------------------------------------- state → scene

const state = {
  clock: null,
  machines: [],
  meter: { load_kw: 0, solar_kw: 0, grid_kw: 0 },
  schedule: {},
  events: [],
  hover: null,
  pinned: null,
};

let sunTarget = 0.5; // 0 = sunrise, 1 = sunset, outside = night
let sunNow = 0.5;
let cloudTarget = 0;
let solarTarget = 0;

function applyToScene() {
  const hour = state.clock ? new Date(state.clock).getHours() : 12;
  sunTarget = (hour + 0.5 - 6) / 12;
  const solarKw = Number(state.meter.solar_kw) || 0;
  solarTarget = Math.min(1, solarKw / 55);
  const active = state.events.filter((e) => state.clock && e.start <= state.clock && state.clock < e.end);
  const percent = active.length ? active[active.length - 1].percent : 100;
  cloudTarget = percent < 100 ? Math.min(0.9, (100 - percent) / 90) : 0;

  for (const m of state.machines) {
    const obj = machineObjects.get(m.id);
    if (!obj) continue;
    obj.status = m.status;
    const color = new THREE.Color(statusColor(m.status));
    obj.accent.color.copy(color);
    obj.accent.emissive.copy(color);
    obj.beacon.material.color.copy(color);
    obj.glow.material.color.copy(color);
    obj.screen.material.color.copy(m.status === "down" ? new THREE.Color(0xff5a5f) : m.status === "running" ? new THREE.Color(0x39e08a) : new THREE.Color(0x24344d));
    obj.speed = m.status === "running" ? m.units_per_hour / 50 : 0;
  }
  const load = Number(state.meter.load_kw) || 0;
  solarFlow.strength = Math.min(1, Math.min(load, solarKw) / 20);
  gridFlow.strength = Math.min(1, (Number(state.meter.grid_kw) || 0) / 20);
  machineFlows.forEach((pair, i) => {
    const m = state.machines[i];
    const p = m ? machinePower(m) : { sunKw: 0, gridKw: 0 };
    for (const [flow, kw] of [[pair.sun, p.sunKw], [pair.grid, p.gridKw]]) {
      flow.strength = kw > 0.05 ? Math.min(1, 0.35 + kw / 15) : 0;
      flow.size = 0.6 + Math.min(1, kw / 15) * 1.3;
    }
  });
}

const clockAnim = new THREE.Clock();
function animate() {
  const dt = Math.min(clockAnim.getDelta(), 0.05);
  const t = clockAnim.elapsedTime;

  sunNow += (sunTarget - sunNow) * Math.min(1, dt * 1.8);
  const day = sunNow >= 0 && sunNow <= 1;
  const arc = Math.PI * Math.min(Math.max(sunNow, -0.15), 1.15);
  const sunPos = new THREE.Vector3(-Math.cos(arc) * 70, Math.sin(arc) * 55, -38);
  sunOrb.position.copy(sunPos);
  sunOrb.visible = sunPos.y > -4;
  sunLight.position.copy(sunPos);
  const elevation = Math.max(0, Math.sin(arc));
  const dim = 1 - cloudTarget * 0.6;
  sunLight.intensity = (day ? 0.4 + 2.4 * elevation : 0) * dim;
  sunLight.color.setHSL(0.1, 0.8, 0.6 + 0.3 * elevation);
  moonLight.intensity = day ? 0 : 1.0;
  hemi.intensity = day ? 0.35 + 0.45 * elevation : 0.4;

  const dusk = day ? 1 - Math.min(1, elevation * 2.5) : 0;
  const top = new THREE.Color(day ? 0x2c6fc2 : 0x060d1f).lerp(new THREE.Color(0x24345a), dusk * 0.6);
  const bottom = new THREE.Color(day ? 0x9fd0ff : 0x0d1a33).lerp(new THREE.Color(0xff9a52), dusk * 0.85);
  top.lerp(new THREE.Color(0x56657d), cloudTarget * 0.6);
  bottom.lerp(new THREE.Color(0x8792a3), cloudTarget * 0.6);
  skyUniforms.top.value.copy(top);
  skyUniforms.bottom.value.copy(bottom);
  scene.fog.color.copy(bottom).multiplyScalar(0.45);
  stars.material.opacity = day ? Math.max(0, 0.6 - elevation * 3) : 0.85;

  const night = !(day && elevation > 0.15);
  hallLight.intensity = night ? 160 : 0;
  stripMat.color.set(night ? 0xffe2b0 : 0x3a4658);
  scene.environmentIntensity = night ? 0.12 : 0.55 * dim;
  animateTown(dt, night);
  for (const lamp of lamps) {
    lamp.light.intensity = day && elevation > 0.15 ? 0 : 90;
    lamp.bulb.material.color.set(day && elevation > 0.15 ? 0x334155 : 0xffd08a);
  }

  panelMaterial.emissiveIntensity += (solarTarget * 0.55 - panelMaterial.emissiveIntensity) * Math.min(1, dt * 2);
  invScreen.material.color.setHSL(0.1, 0.9, 0.25 + solarTarget * 0.4);

  cloudMat.opacity += (cloudTarget - cloudMat.opacity) * Math.min(1, dt * 1.5);
  clouds.visible = cloudMat.opacity > 0.01;
  clouds.children.forEach((c) => {
    c.position.x += c.userData.speed * dt;
    if (c.position.x > 40) c.position.x = -40;
  });

  gridBeacon.material.color.set(gridFlow.strength > 0 ? (Math.sin(t * 6) > 0 ? 0xff5a5f : 0x5a1416) : 0x3a4658);

  for (const flow of flows) {
    flow.line.material.opacity = 0.05 + flow.strength * (flow.size ? 0.45 : 0.22);
    for (const s of flow.sprites) {
      s.userData.t = (s.userData.t + dt * (0.25 + flow.strength * 0.35)) % 1;
      s.position.copy(flow.curve.getPoint(s.userData.t));
      s.material.opacity = flow.strength * (0.35 + 0.65 * Math.sin(Math.PI * s.userData.t));
      if (flow.size) s.scale.setScalar(flow.size);
    }
  }

  for (const [id, obj] of machineObjects) {
    const running = obj.status === "running";
    obj.tick(dt, t, obj.speed, running);
    for (const crate of obj.crates) {
      if (obj.speed > 0) {
        crate.position.x += obj.speed * dt * 1.2;
        const [from, to] = obj.kind === "packer" ? [-2.7, 2.7] : [-2.9, 1.1];
        if (crate.position.x > to) crate.position.x = from;
      }
      crate.visible = running || obj.status === "scheduled";
    }
    const isDown = obj.status === "down";
    obj.ring.material.opacity = isDown ? 0.45 + 0.4 * Math.sin(t * 5) : 0;
    obj.ring.rotation.z += dt * 0.6;
    const pulse = obj.status === "running" ? 1 + 0.25 * Math.sin(t * 4) : isDown ? 1 + 0.6 * Math.max(0, Math.sin(t * 8)) : 0.9;
    obj.glow.scale.setScalar(1.6 + 0.2 * (pulse - 1)); // small, so the status light does not float like a ball
    const focus = state.hover === id || state.pinned === id;
    obj.halo.material.opacity += ((focus ? 0.8 : 0) - obj.halo.material.opacity) * Math.min(1, dt * 8);
    obj.group.position.y += ((focus ? 0.35 : 0.4) - obj.group.position.y) * Math.min(1, dt * 6);
  }

  // The camera only moves when the user moves it; a short ease keeps it smooth.
  const k = Math.min(1, dt * 10);
  camera.position.lerp(camGoal, k);
  camLook.lerp(goalLook, k);
  camera.lookAt(camLook);
  renderer.render(scene, camera);
  placeTags();
  placeCard();
  requestAnimationFrame(animate);
}

// The daily layout gives the scene its own side of the screen, so sizes and
// screen positions come from the canvas, not the window.
function resize() {
  const w = canvas.clientWidth || window.innerWidth;
  const h = canvas.clientHeight || window.innerHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", () => { resize(); });
resize();

// ---------------------------------------------------------------- labels and hover card

const tagBox = $("tags");
const tags = new Map();

function ensureTag(id) {
  if (tags.has(id)) return tags.get(id);
  const node = el("div", "tag");
  const dot = el("i");
  const head = el("span", "head");
  head.append(dot, el("span", "", id));
  const power = el("div", "power");
  const kw = el("div", "kw");
  const split = el("div", "split");
  const sunBar = el("b", "s");
  const gridBar = el("b", "g");
  split.append(sunBar, gridBar);
  const nums = el("div", "nums");
  const sunText = el("span", "sv");
  const gridText = el("span", "gv");
  nums.append(sunText, gridText);
  power.append(kw, split, nums);
  node.append(head, power);
  tagBox.append(node);
  const tag = { node, dot, kw, sunBar, gridBar, sunText, gridText };
  tags.set(id, tag);
  return tag;
}

function updateTags() {
  for (const m of state.machines) {
    const tag = ensureTag(m.id);
    tag.dot.style.background = statusColor(m.status);
    const p = machinePower(m);
    const pct = (v) => Math.round(v * 100);
    tag.kw.textContent = p.kw ? `${p.kw.toFixed(0)} kW` : statusLabel(m.status);
    tag.sunBar.style.width = `${p.kw ? pct(p.sun) : 0}%`;
    tag.gridBar.style.width = `${p.kw ? 100 - pct(p.sun) : 0}%`;
    tag.sunText.textContent = p.kw ? `☀ ${pct(p.sun)}% · ${p.sunKw.toFixed(1)} kW` : "";
    tag.gridText.textContent = p.kw ? `⚡ ${100 - pct(p.sun)}% · ${p.gridKw.toFixed(1)} kW` : "";
  }
  const mix = powerMix();
  setText("powerNote", mix.load > 0
    ? t("powerNote", { s: Math.round(mix.sun * 100), g: 100 - Math.round(mix.sun * 100) })
    : t("powerIdle"));
}

const projected = new THREE.Vector3();
function toScreen(p) {
  const r = canvas.getBoundingClientRect();
  return { x: r.left + (p.x * 0.5 + 0.5) * r.width, y: r.top + (-p.y * 0.5 + 0.5) * r.height };
}

function screenAt(id, height, dz) {
  const obj = machineObjects.get(id);
  if (!obj) return null;
  projected.set(obj.group.position.x, height, obj.group.position.z + dz);
  projected.project(camera);
  if (projected.z > 1) return null;
  return toScreen(projected);
}

function screenOf(id, height = 7.6) {
  const obj = machineObjects.get(id);
  if (!obj) return null;
  projected.set(obj.group.position.x, height, obj.group.position.z);
  projected.project(camera);
  if (projected.z > 1) return null;
  return {
    ...toScreen(projected),
  };
}

function placeTags() {
  // In the power view the tags sit in front of the machines, so the power
  // streams above them stay visible.
  const below = document.body.classList.contains("power-view");
  for (const [id, tag] of tags) {
    const p = below ? screenAt(id, 0.4, 4.2) : screenOf(id);
    tag.node.style.transform = below ? "translate(-50%, 0)" : "";
    if (!p) { tag.node.style.opacity = 0; continue; }
    tag.node.style.opacity = below || (state.hover !== id && state.pinned !== id) ? 1 : 0;
    tag.node.style.left = `${p.x}px`;
    tag.node.style.top = `${p.y}px`;
  }
}

const card = $("card");
let cardFor = null;
const pointer = { x: 0, y: 0 };

function renderCard(id) {
  const m = state.machines.find((x) => x.id === id);
  if (!m) return;
  const queue = state.schedule[id] || [];
  card.replaceChildren();
  const close = el("button", "close", "✕");
  close.type = "button";
  close.addEventListener("click", () => { state.pinned = null; refreshCard(); renderMachineList(); });
  const head = el("div", "head");
  const badge = el("span", "state", statusLabel(m.status));
  badge.style.color = statusColor(m.status);
  head.append(el("b", "", t("machine", { id: m.id })), badge);
  // Three columns: the machine, what it does now, what comes next.
  const colA = el("div", "col");
  const colB = el("div", "col");
  const colC = el("div", "col");
  card.append(close, colA, colB, colC);
  colA.append(head, el("div", "specs", t("specs", { kw: m.power_kw, rate: m.units_per_hour })));

  if (m.down) {
    const box = el("div", "down");
    box.append(el("b", "", t("isDown")));
    const parts = [];
    if (m.down_reason) parts.push(m.down_reason);
    parts.push(m.down_until ? t("until", { when: when(m.down_until) }) : t("untilRepaired"));
    box.append(el("div", "", parts.join(" · ")));
    colA.append(box);
  }

  const current = queue[0];
  if (current) {
    const started = current.start_at <= state.clock;
    const box = el("div", started && !m.down ? "now-job" : "now-job waiting");
    box.append(el("div", "specs", started ? t("workingOn") : t("nextOrder")));
    box.append(el("b", "", current.order_name || "—"));
    const done = current.units - current.remaining;
    const progress = el("div", "progress");
    const fill = el("div");
    fill.style.width = `${Math.round((done / current.units) * 100)}%`;
    progress.append(fill);
    const meta = el("div", "meta");
    meta.append(el("span", "", t("progress", { done, units: current.units })), el("span", "", span(current.start_at, current.end_at)));
    box.append(progress, meta);
    colB.append(box);
  } else if (!m.down) {
    colB.append(el("div", "queue-title", t("noQueue")));
  }

  const rest = queue.slice(1);
  if (rest.length) {
    colC.append(el("div", "queue-title", t("queued", { n: rest.length })));
    const list = el("ol");
    for (const job of rest.slice(0, 2)) {
      const li = el("li");
      li.append(el("span", "", job.order_name || "—"), el("span", "", t("units", { n: job.units })), el("small", "", span(job.start_at, job.end_at)));
      list.append(li);
    }
    if (rest.length > 2) list.append(el("li", "", t("more", { n: rest.length - 2 })));
    colC.append(list);
  }
}

// The machine summary in the schedule section (information only).
function renderMachineList() {
  const box = $("machineList");
  box.replaceChildren();
  for (const m of state.machines) {
    const button = el("div", "mcard");
    const top = el("div", "top");
    const st = el("span", "state");
    const dot = el("i");
    dot.style.background = statusColor(m.status);
    st.append(dot, el("span", "", statusLabel(m.status)));
    top.append(el("span", "", m.id), st);
    let job = "—";
    if (m.status === "down") job = m.down_reason || statusLabel("down");
    else if (m.job_name) job = m.job_name;
    button.append(top, el("div", "job", job));
    box.append(button);
  }
}

function refreshCard() {
  const id = state.pinned || state.hover;
  card.classList.toggle("pinned", Boolean(state.pinned));
  document.body.classList.toggle("card-open", Boolean(id));
  if (!id) {
    card.classList.remove("show");
    cardFor = null;
    return;
  }
  renderCard(id);
  cardFor = id;
  card.classList.add("show");
}


// The card docks at the bottom of the machines view, under the machines, so it
// never covers them.
function placeCard() {}

const raycaster = new THREE.Raycaster();
const ndc = new THREE.Vector2();
function machineAt(clientX, clientY) {
  const r = canvas.getBoundingClientRect();
  ndc.set(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
  camera.updateMatrixWorld();
  raycaster.setFromCamera(ndc, camera);
  const hits = raycaster.intersectObjects([...machineObjects.values()].map((o) => o.group), true);
  for (const hit of hits) {
    if (hit.object.userData.machineId && hit.object.visible) return hit.object.userData.machineId;
  }
  return null;
}

let downAt = null;
let sceneReady = false;
let dragging = null;
let dwell = null;
const touches = new Map();

// Show a machine's orders in the text column and bring that part into view.
function openMachine(id) {
  clearTimeout(dwell);
  if (!id) return;
  const changed = state.pinned !== id;
  state.pinned = id;
  refreshCard();
  renderMachineList();
  const r = card.getBoundingClientRect();
  const hidden = r.top < 70 || r.bottom > window.innerHeight;
  if (changed || hidden) card.scrollIntoView({ behavior: "smooth", block: "center" });
}

canvas.addEventListener("pointerdown", (event) => {
  canvas.setPointerCapture(event.pointerId);
  touches.set(event.pointerId, { x: event.clientX, y: event.clientY });
  downAt = { x: event.clientX, y: event.clientY };
  dragging = { x: event.clientX, y: event.clientY, moved: false, pan: event.button === 2 || event.shiftKey };
});
canvas.addEventListener("contextmenu", (event) => event.preventDefault());
canvas.addEventListener("pointermove", (event) => {
  if (!sceneReady) return;
  if (touches.size === 2 && touches.has(event.pointerId)) {
    // Two fingers: pinch to come closer.
    const [a, b] = [...touches.values()];
    const before = Math.hypot(a.x - b.x, a.y - b.y);
    touches.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const [c, d] = [...touches.values()];
    const after = Math.hypot(c.x - d.x, c.y - d.y);
    if (before > 0 && after > 0) zoomBy(before / after);
    if (dragging) dragging.moved = true;
    return;
  }
  if (touches.has(event.pointerId)) touches.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (dragging) {
    const dx = event.clientX - dragging.x;
    const dy = event.clientY - dragging.y;
    if (!dragging.moved && Math.hypot(event.clientX - downAt.x, event.clientY - downAt.y) < 5) return;
    dragging.moved = true;
    dragging.x = event.clientX;
    dragging.y = event.clientY;
    if (dragging.pan) {
      const s = orbit.dist / 900;
      const right = new THREE.Vector3(Math.cos(orbit.yaw), 0, -Math.sin(orbit.yaw));
      const fwd = new THREE.Vector3(Math.sin(orbit.yaw), 0, Math.cos(orbit.yaw));
      orbit.target.addScaledVector(right, -dx * s).addScaledVector(fwd, -dy * s);
      orbit.target.x = Math.max(-30, Math.min(30, orbit.target.x));
      orbit.target.z = Math.max(-30, Math.min(30, orbit.target.z));
    } else {
      orbit.yaw -= dx * 0.006;
      orbit.pitch = Math.max(0.12, Math.min(1.45, orbit.pitch + dy * 0.004));
    }
    scrollGoal();
    canvas.style.cursor = "grabbing";
    return;
  }
  if (event.pointerType !== "mouse") return;
  pointer.x = event.clientX;
  pointer.y = event.clientY;
  const id = machineAt(event.clientX, event.clientY);
  if (id !== state.hover) {
    state.hover = id;
    canvas.style.cursor = id ? "pointer" : "grab";
    clearTimeout(dwell);
    // Resting on a machine for a moment opens its orders, like a click.
    if (id) dwell = setTimeout(() => { if (state.hover === id) openMachine(id); }, 450);
  }
});
canvas.addEventListener("pointerleave", () => { state.hover = null; clearTimeout(dwell); });
function endDrag(event) {
  touches.delete(event.pointerId);
  const wasDrag = dragging && dragging.moved;
  dragging = null;
  canvas.style.cursor = state.hover ? "pointer" : "grab";
  if (wasDrag || !downAt) return;
  if (Math.hypot(event.clientX - downAt.x, event.clientY - downAt.y) > 5) return;
  openMachine(machineAt(event.clientX, event.clientY));
}
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", (event) => { touches.delete(event.pointerId); dragging = null; });
function zoomBy(f) {
  orbit.dist = Math.max(14, Math.min(110, orbit.dist * f));
  scrollGoal();
}
canvas.addEventListener("wheel", (event) => {
  event.preventDefault();
  zoomBy(Math.exp(event.deltaY * 0.0012));
}, { passive: false });
$("viewReset").addEventListener("click", () => { orbitFromHome(); scrollGoal(); });

// ---------------------------------------------------------------- data → panels

let timeDragging = false;

function setControlsEnabled(enabled) {
  for (const id of ["timeSlider", "nextHour", "resetBtn", "gotoInput", "gotoBtn", "eventApply", "eventClear"]) {
    $(id).disabled = !enabled;
  }
}

function renderList(id, items, formatter, emptyText) {
  const list = $(id);
  list.replaceChildren();
  if (!items.length) {
    list.append(el("li", "empty", emptyText));
    return;
  }
  for (const item of items) {
    const [a, b] = formatter(item);
    const li = el("li");
    li.append(el("span", "", a), el("span", "", b));
    list.append(li);
  }
}

function renderEvents(events) {
  setText("eventCount", events.length ? t("activeEvents", { n: events.length }) : t("none"));
  const list = $("eventList");
  list.replaceChildren();
  for (const event of events) {
    const li = el("li");
    const text = el("span", "", `${when(event.start)} ← ${when(event.end)}`);
    const pct = el("span", "pct", `${event.percent}%`);
    const remove = el("button", "ghost icon-btn", t("remove"));
    remove.type = "button";
    remove.addEventListener("click", async () => {
      try {
        await factory.send("DELETE", `/weather/events/${encodeURIComponent(event.id)}`);
        await factory.send("POST", "/solar/sync");
        setMessage(t("msgRemoved"));
      } catch (error) {
        setMessage(t("msgRemoveFail", { e: error.message }));
      } finally {
        refresh();
      }
    });
    li.append(text, pct, remove);
    list.append(li);
  }
}

function renderTimeline() {
  const box = $("timeline");
  box.replaceChildren();
  if (!state.clock) return;
  const day = state.clock.slice(0, 10);
  const from = 6;
  const to = 20;
  const width = to - from;
  box.style.height = `${state.machines.length * 20 + 18}px`;
  state.machines.forEach((m, row) => {
    const lane = el("div", "lane");
    lane.style.top = `${row * 20 + 4}px`;
    const label = el("div", "lane-label", m.id);
    label.style.top = `${row * 20 + 3}px`;
    box.append(lane, label);
    for (const job of state.schedule[m.id] || []) {
      if (job.start_at.slice(0, 10) !== day && job.end_at.slice(0, 10) !== day) continue;
      const start = Math.max(from, job.start_at.slice(0, 10) < day ? from : new Date(job.start_at).getHours());
      const end = Math.min(to, job.end_at.slice(0, 10) > day ? to : new Date(job.end_at).getHours());
      if (end <= start) continue;
      const seg = el("div", "seg", job.order_name || "");
      Object.assign(seg.style, {
        top: `${row * 20 + 2}px`, height: "18px", padding: "2px 6px",
        left: `${((start - from) / width) * 100}%`, width: `${((end - start) / width) * 100}%`,
      });
      if (m.status === "down") seg.style.background = "linear-gradient(180deg, rgba(255,90,95,.85), rgba(255,90,95,.5))";
      else if (job.start_at <= state.clock) seg.style.background = "linear-gradient(180deg, rgba(57,224,138,.9), rgba(57,224,138,.55))";
      seg.title = `${job.order_name} · ${span(job.start_at, job.end_at)}`;
      box.append(seg);
    }
  });
  const hour = new Date(state.clock).getHours();
  if (hour >= from && hour <= to) {
    const now = el("div", "now");
    now.style.left = `${((hour - from) / width) * 100}%`;
    box.append(now);
  }
  const ticks = el("div", "ticks");
  for (const h of [6, 9, 12, 15, 18]) ticks.append(el("span", "", clock12(`${day}T${String(h).padStart(2, "0")}:00`)));
  box.append(ticks);
}

async function refresh() {
  try {
    const [machines, meter, clock, approvals, history, schedule, events] = await Promise.all([
      factory.get("/machines"),
      factory.get("/meter"),
      factory.get("/clock"),
      factory.get("/approvals"),
      factory.get("/history"),
      factory.get("/schedule"),
      factory.get("/weather/events").catch(() => ({ events: [] })),
    ]);
    state.clock = clock.clock;
    state.machines = machines.machines;
    state.meter = meter;
    state.events = events.events || [];
    state.schedule = Object.fromEntries(schedule.machines.map((m) => [m.id, m.queue || []]));

    if (state.machines.length && machineObjects.size === 0) {
      state.machines.forEach((m, i) => machineObjects.set(m.id, buildMachine(m.id, i)));
    }

    setText("clockTime", clock12(clock.clock));
    setText("clockDate", dayLabel(clock.clock));
    if (clock.start) setText("startValue", t("start", { when: when(clock.start) }));
    const gotoInput = $("gotoInput");
    if (document.activeElement !== gotoInput) {
      gotoInput.min = clock.clock;
      if (!gotoInput.value || gotoInput.value < clock.clock) gotoInput.value = clock.clock;
    }
    if (!timeDragging) {
      $("timeSlider").value = new Date(clock.clock).getHours();
      setText("timeValue", clock12(clock.clock));
    }
    setControlsEnabled(true);

    const load = Number(meter.load_kw) || 0;
    const solar = Number(meter.solar_kw) || 0;
    const grid = Number(meter.grid_kw) || 0;
    setText("load", load.toFixed(0));
    setText("heroLoad", load.toFixed(0));
    setText("heroSolar", solar.toFixed(0));
    setText("heroGrid", grid.toFixed(0));
    $("heroGridValue").classList.toggle("hot", grid > 0);
    $("heroGridValue").classList.toggle("clean", grid === 0);
    setText("solar", solar.toFixed(0));
    setText("grid", grid.toFixed(0));
    const running = state.machines.filter((m) => m.status === "running").length;
    const scheduled = state.machines.filter((m) => m.status === "scheduled").length;
    setText("loadSub", running ? t("running", { n: running }) : t("noneRunning"));
    setText("runningCount", `${running} / ${state.machines.length}`);
    $("gridValue").classList.toggle("hot", grid > 0);
    $("gridValue").classList.toggle("clean", grid === 0);
    setText("gridSub", grid > 0 ? t("drawingGrid") : t("noGrid"));
    const active = state.events.filter((e) => e.start <= clock.clock && clock.clock < e.end);
    setText("solarSub", active.length ? t("forecastEvent", { p: active[active.length - 1].percent }) : t("forecast"));

    const solarUsed = Math.min(load, solar);
    const gridUsed = Math.max(0, load - solarUsed);
    const scale = Math.max(load, 1);
    const bar = $("bar");
    bar.children[0].style.width = `${(solarUsed / scale) * 100}%`;
    bar.children[1].style.width = `${(gridUsed / scale) * 100}%`;

    setText("approvalCount", approvals.approvals.length);
    renderList("approvals", approvals.approvals.slice(-3).reverse(),
      (a) => [t("approvedPlan"), when(a.approved_at)], t("noApprovals"));
    renderList("history", history.history.slice(-4).reverse(),
      (h) => [`${h.order_name || t("order")} · ${h.machine_id}`, when(h.finished_at)], t("noFinished"));

    const dot = $("statusDot");
    if (running) { dot.className = "dot running"; setText("statusText", t("factoryRunning")); }
    else if (scheduled) { dot.className = "dot scheduled"; setText("statusText", t("factoryScheduled")); }
    else { dot.className = "dot"; setText("statusText", t("factoryQuiet")); }

    renderEvents(state.events);
    const startInput = $("eventStart");
    const endInput = $("eventEnd");
    if (!startInput.value && document.activeElement !== startInput) startInput.value = clock.clock;
    if (!endInput.value && document.activeElement !== endInput) endInput.value = addHours(clock.clock, 48);

    updateTags();
    renderMachineList();
    renderTimeline();
    applyToScene();
    if (cardFor) renderCard(cardFor);
    $("offline").classList.remove("show");
  } catch (error) {
    $("statusDot").className = "dot offline";
    setText("statusText", t("offlineShort"));
    $("offline").classList.add("show");
    setControlsEnabled(false);
    console.error(error);
  }
}

// ---------------------------------------------------------------- controls (same actions as the classic dashboard)

async function tick(hours, message) {
  try {
    let moved = 0;
    while (moved < hours) {
      const step = Math.min(168, hours - moved); // The controller allows 168 hours per tick.
      await factory.send("POST", "/tick", { hours: step });
      moved += step;
    }
    await factory.send("POST", "/solar/sync");
    setMessage(message);
  } catch (error) {
    setMessage(t("msgTickFail"));
  } finally {
    refresh();
  }
}

$("nextHour").addEventListener("click", () => tick(1, t("msgHour")));

const timeSlider = $("timeSlider");
timeSlider.addEventListener("pointerdown", () => { timeDragging = true; });
timeSlider.addEventListener("keydown", () => { timeDragging = true; });
timeSlider.addEventListener("input", () => {
  timeDragging = true;
  const day = state.clock ? state.clock.slice(0, 10) : "2026-01-01";
  setText("timeValue", clock12(`${day}T${String(timeSlider.value).padStart(2, "0")}:00`));
});
timeSlider.addEventListener("change", async () => {
  const delta = Number(timeSlider.value) - new Date(state.clock).getHours();
  timeDragging = false;
  if (delta <= 0) {
    setMessage(t("msgBackward"));
    refresh();
    return;
  }
  await tick(delta, t("msgHours", { n: delta }));
});
timeSlider.addEventListener("blur", () => { timeDragging = false; });

$("gotoBtn").addEventListener("click", async () => {
  const target = $("gotoInput").value;
  if (!target || !state.clock) return;
  const delta = Math.round((new Date(target) - new Date(state.clock)) / 3600000);
  if (delta <= 0) {
    setMessage(t("msgLater"));
    return;
  }
  await tick(delta, t("msgHours", { n: delta }));
});

$("eventPercent").addEventListener("input", () => setText("percentBadge", `${$("eventPercent").value}%`));

$("eventApply").addEventListener("click", async () => {
  const start = $("eventStart").value;
  const end = $("eventEnd").value;
  const percent = Number($("eventPercent").value);
  if (!start || !end || end <= start) {
    setMessage(t("msgEventRange"));
    return;
  }
  try {
    const result = await factory.send("POST", "/weather/events", { start, end, percent });
    await factory.send("POST", "/solar/sync");
    setMessage(t("msgEvent", { p: percent, from: when(result.event.start), to: when(result.event.end) }));
  } catch (error) {
    setMessage(t("msgEventFail", { e: error.message }));
  } finally {
    refresh();
  }
});

$("eventClear").addEventListener("click", async () => {
  try {
    await factory.send("DELETE", "/weather/events");
    await factory.send("POST", "/solar/sync");
    setMessage(t("msgCleared"));
  } catch (error) {
    setMessage(t("msgClearFail", { e: error.message }));
  } finally {
    refresh();
  }
});

$("resetBtn").addEventListener("click", async () => {
  try {
    const result = await factory.send("POST", "/reset", {});
    await factory.send("POST", "/solar/sync");
    setMessage(t("msgReset", { when: when(result.clock) }));
  } catch (error) {
    setMessage(t("msgResetFail"));
  } finally {
    refresh();
  }
});

// Arabic / English.
function applyLanguage() {
  applyStatic();
  resize();
  setText("langBtn", t("langButton"));
  refresh();
  if (cardFor) renderCard(cardFor);
}
$("langBtn").addEventListener("click", () => {
  setLang(lang === "ar" ? "en" : "ar");
  applyLanguage();
});

// Test hooks for screenshots: ?at=HH moves the clock, ?cloud=P adds a weather
// event, ?hover=M1 pins a machine card, ?section=machines scrolls there.
const params = new URLSearchParams(location.search);

(async () => {
  applyStatic();
  setText("langBtn", t("langButton"));
  await factory.send("POST", "/solar/sync");
  await refresh();
  if (params.get("at")) {
    const delta = Number(params.get("at")) - new Date(state.clock).getHours();
    if (delta > 0) await tick(delta, "");
  }
  if (params.get("cloud")) {
    await factory.send("POST", "/weather/events", { start: state.clock, end: addHours(state.clock, 24), percent: Number(params.get("cloud")) });
    await refresh();
  }
  orbitFromHome();
  if (params.get("view")) {
    const [yaw, pitch, dist] = params.get("view").split(",").map(Number);
    orbit.yaw += yaw || 0; orbit.pitch += pitch || 0; orbit.dist *= dist || 1;
  }
  if (params.get("section")) {
    document.querySelector(`section[data-shot="${params.get("section")}"]`)?.scrollIntoView({ behavior: "instant" });
  }
  scrollGoal();
  if (params.get("hover")) {
    state.pinned = params.get("hover");
    refreshCard();
    card.scrollIntoView({ behavior: "instant", block: "center" });
  }
  camera.position.copy(camGoal);
  camLook.copy(goalLook);
  sceneReady = true;
  requestAnimationFrame(animate);
})();
setInterval(refresh, 2000);
