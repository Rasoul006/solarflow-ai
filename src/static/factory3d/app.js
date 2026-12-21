// SolarFlow 3D factory dashboard.
//
// Same functions as the classic dashboard (clock, meters, load split,
// machines, approvals, finished jobs, time and weather controls), shown as a
// live 3D factory. Hovering a machine shows the orders scheduled on it.
// Orders and plans are managed only through the agent; this page never
// creates, changes, or approves them.

import * as THREE from "three";
import { OrbitControls } from "./vendor/OrbitControls.js";
import { SampleFactory, LiveFactory, addHours } from "./data.js";

// Not wired to the factory yet: the page runs on sample data with the same
// shapes as the controller. To wire it up, use `new LiveFactory("")`.
const factory = new SampleFactory();
void LiveFactory;

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- wording

const AR_DAYS = ["الأحد", "الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت"];
const AR_MONTHS = ["كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز", "آب", "أيلول",
  "تشرين الأول", "تشرين الثاني", "كانون الأول"];
const STATUS = {
  running: { label: "شغالة", color: "#39e08a" },
  scheduled: { label: "مجدولة", color: "#5aa7ff" },
  idle: { label: "فاضية", color: "#7b8ba6" },
  done: { label: "خلصت شغلها", color: "#7b8ba6" },
  down: { label: "متوقفة", color: "#ff5a5f" },
};

function parse(value) {
  return value ? new Date(value) : null;
}

function clock12(value) {
  const d = parse(value);
  if (!d) return "—";
  const h = d.getHours() % 12 || 12;
  return `${h}:${String(d.getMinutes()).padStart(2, "0")} ${d.getHours() < 12 ? "ص" : "م"}`;
}

function dayLabel(value) {
  const d = parse(value);
  if (!d) return "—";
  return `${AR_DAYS[d.getDay()]} ${d.getDate()} ${AR_MONTHS[d.getMonth()]} ${d.getFullYear()}`;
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

const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 400);
camera.position.set(-46, 40, 58);
const controls = new OrbitControls(camera, canvas);
controls.target.set(2, -3, 0);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.minDistance = 22;
controls.maxDistance = 95;
controls.maxPolarAngle = Math.PI * 0.47;
controls.autoRotate = true;
controls.autoRotateSpeed = 0.25;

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

// ---- machines
const MACHINE_X = [-14, -4.7, 4.7, 14];
const machineObjects = new Map();

function buildMachine(id, index) {
  const g = new THREE.Group();
  g.position.set(MACHINE_X[index], 0.4, 6);
  g.userData.machineId = id;

  const accent = new THREE.MeshStandardMaterial({ color: 0x7b8ba6, emissive: 0x7b8ba6, emissiveIntensity: 0.8 });
  const bodyMat = new THREE.MeshStandardMaterial({ color: 0xdfe6ee, roughness: 0.45, metalness: 0.25 });
  const darkMat = new THREE.MeshStandardMaterial({ color: 0x27354a, roughness: 0.5, metalness: 0.5 });

  const base = new THREE.Mesh(new THREE.BoxGeometry(6.4, 0.6, 5.2), darkMat);
  base.position.y = 0.3;
  const body = new THREE.Mesh(new THREE.BoxGeometry(5, 3.6, 3.6), bodyMat);
  body.position.set(0, 2.4, -0.4);
  const hood = new THREE.Mesh(new THREE.CylinderGeometry(1.8, 1.8, 5, 24, 1, false, 0, Math.PI), bodyMat);
  hood.rotation.z = Math.PI / 2;
  hood.position.set(0, 4.2, -0.4);
  const stripe = new THREE.Mesh(new THREE.BoxGeometry(5.05, 0.25, 3.65), accent);
  stripe.position.set(0, 1.4, -0.4);
  const panel = new THREE.Mesh(new THREE.BoxGeometry(1.4, 1.2, 0.2), darkMat);
  panel.position.set(1.6, 2.8, 1.45);
  const screen = new THREE.Mesh(new THREE.PlaneGeometry(1.1, 0.8), new THREE.MeshBasicMaterial({ color: 0x39e08a }));
  screen.position.set(1.6, 2.85, 1.56);

  // Spinning flywheel on the side.
  const wheel = new THREE.Mesh(new THREE.TorusGeometry(0.9, 0.22, 10, 24), darkMat);
  wheel.position.set(-2.6, 2.6, -0.4);
  wheel.rotation.y = Math.PI / 2;
  const spokes = new THREE.Mesh(new THREE.BoxGeometry(0.15, 1.7, 0.15), accent);
  wheel.add(spokes);

  // Stack with a light on top.
  const stack = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.38, 2.2, 12), darkMat);
  stack.position.set(-1.6, 5.4, -1.2);
  const beacon = new THREE.Mesh(new THREE.SphereGeometry(0.5, 16, 12), new THREE.MeshBasicMaterial({ color: 0x7b8ba6 }));
  beacon.position.set(-1.6, 6.7, -1.2);
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture("255,255,255"), color: 0x7b8ba6, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
  glow.scale.set(4, 4, 1);
  beacon.add(glow);

  // Conveyor in front with crates.
  const belt = new THREE.Mesh(new THREE.BoxGeometry(6.2, 0.25, 1.2), new THREE.MeshStandardMaterial({ color: 0x0f1724, roughness: 0.8 }));
  belt.position.set(0, 1.1, 2.3);
  const crates = [];
  const crateMat = new THREE.MeshStandardMaterial({ color: 0xc98a3d, roughness: 0.7 });
  for (let i = 0; i < 4; i += 1) {
    const crate = new THREE.Mesh(new THREE.BoxGeometry(0.7, 0.6, 0.7), crateMat);
    crate.position.set(-3 + i * 1.6, 1.55, 2.3);
    crate.castShadow = true;
    crates.push(crate);
  }

  // Warning ring shown when the machine is stopped.
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(4.2, 4.6, 48),
    new THREE.MeshBasicMaterial({ color: 0xff5a5f, transparent: true, opacity: 0, side: THREE.DoubleSide }),
  );
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.05;

  // Selection halo under the machine.
  const halo = new THREE.Mesh(
    new THREE.RingGeometry(3.6, 4.0, 48),
    new THREE.MeshBasicMaterial({ color: 0xffb547, transparent: true, opacity: 0, side: THREE.DoubleSide }),
  );
  halo.rotation.x = -Math.PI / 2;
  halo.position.y = 0.06;

  g.add(base, body, hood, stripe, panel, screen, wheel, stack, beacon, belt, ...crates, ring, halo);
  g.traverse((o) => {
    if (o.isMesh) {
      o.castShadow = o !== ring && o !== halo;
      o.receiveShadow = true;
      o.userData.machineId = id;
    }
  });
  island.add(g);

  const smoke = [];
  for (let i = 0; i < 6; i += 1) {
    const puff = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture("220,230,245"), transparent: true, opacity: 0, depthWrite: false }));
    puff.position.set(-1.6, 7, -1.2);
    puff.userData.phase = i / 6;
    g.add(puff);
    smoke.push(puff);
  }

  return { group: g, accent, beacon, glow, wheel, crates, ring, halo, screen, smoke, status: "idle", speed: 0 };
}

// ---- energy flows: glowing particles from the panels / the grid to the machines
function flowCurve(from, to, lift) {
  const mid = from.clone().lerp(to, 0.5);
  mid.y += lift;
  return new THREE.QuadraticBezierCurve3(from, mid, to);
}
const flows = [];
function addFlow(curve, color, count) {
  const sprites = [];
  for (let i = 0; i < count; i += 1) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(color), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0 }));
    s.scale.set(1.1, 1.1, 1);
    s.userData.t = i / count;
    island.add(s);
    sprites.push(s);
  }
  const line = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 40, 0.05, 6, false),
    new THREE.MeshBasicMaterial({ color: `rgb(${color})`, transparent: true, opacity: 0.12 }),
  );
  island.add(line);
  const flow = { curve, sprites, line, strength: 0 };
  flows.push(flow);
  return flow;
}
const solarFlow = addFlow(flowCurve(new THREE.Vector3(0, 2.5, -9), new THREE.Vector3(0, 3.5, -3.5), 3), "255,206,107", 10);
const gridFlow = addFlow(flowCurve(new THREE.Vector3(27, 12.5, 10), new THREE.Vector3(1.6, 3.4, -3.5), 6), "255,90,95", 14);
const machineFlows = MACHINE_X.map((x) => addFlow(flowCurve(new THREE.Vector3(0, 3.4, -2.5), new THREE.Vector3(x, 2, 3.8), 3), "255,226,160", 6));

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
    const color = new THREE.Color(STATUS[m.status]?.color || STATUS.idle.color);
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
  machineFlows.forEach((flow, i) => {
    flow.strength = state.machines[i]?.status === "running" ? 1 : 0;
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
    flow.line.material.opacity = 0.05 + flow.strength * 0.22;
    for (const s of flow.sprites) {
      s.userData.t = (s.userData.t + dt * (0.25 + flow.strength * 0.35)) % 1;
      s.position.copy(flow.curve.getPoint(s.userData.t));
      s.material.opacity = flow.strength * (0.35 + 0.65 * Math.sin(Math.PI * s.userData.t));
    }
  }

  for (const [id, obj] of machineObjects) {
    obj.wheel.rotation.x += obj.speed * dt * 4;
    for (const crate of obj.crates) {
      if (obj.speed > 0) {
        crate.position.x += obj.speed * dt * 1.4;
        if (crate.position.x > 3) crate.position.x = -3;
      }
      crate.visible = obj.status === "running" || obj.status === "scheduled";
    }
    const isDown = obj.status === "down";
    obj.ring.material.opacity = isDown ? 0.45 + 0.4 * Math.sin(t * 5) : 0;
    obj.ring.rotation.z += dt * 0.6;
    const pulse = obj.status === "running" ? 1 + 0.25 * Math.sin(t * 4) : isDown ? 1 + 0.6 * Math.max(0, Math.sin(t * 8)) : 0.9;
    obj.glow.scale.setScalar(4 * pulse);
    const focus = state.hover === id || state.pinned === id;
    obj.halo.material.opacity += ((focus ? 0.8 : 0) - obj.halo.material.opacity) * Math.min(1, dt * 8);
    obj.group.position.y += ((focus ? 0.35 : 0.4) - obj.group.position.y) * Math.min(1, dt * 6);
    obj.smoke.forEach((puff) => {
      const p = (t * 0.25 + puff.userData.phase) % 1;
      puff.position.set(-1.6 + Math.sin(p * 6 + puff.userData.phase * 9) * 0.3, 7.1 + p * 4, -1.2 - p * 0.8);
      puff.scale.setScalar(0.8 + p * 2.4);
      puff.material.opacity = obj.status === "running" ? 0.35 * (1 - p) : 0;
    });
  }

  controls.update();
  renderer.render(scene, camera);
  placeTags();
  placeCard();
  requestAnimationFrame(animate);
}

function resize() {
  const w = window.innerWidth;
  const h = window.innerHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", resize);
resize();

// ---------------------------------------------------------------- labels and hover card

const tagBox = $("tags");
const tags = new Map();

function ensureTag(id) {
  if (tags.has(id)) return tags.get(id);
  const node = el("div", "tag");
  const pill = el("div", "pill");
  const dot = el("i");
  const name = el("span", "", id);
  pill.append(dot, name);
  const job = el("div", "job");
  node.append(pill, job);
  tagBox.append(node);
  const tag = { node, dot, job };
  tags.set(id, tag);
  return tag;
}

function updateTags() {
  for (const m of state.machines) {
    const tag = ensureTag(m.id);
    tag.dot.style.background = STATUS[m.status]?.color || STATUS.idle.color;
    if (m.status === "down") tag.job.textContent = "متوقفة" + (m.down_reason ? ` · ${m.down_reason}` : "");
    else if (m.status === "running") tag.job.textContent = `${m.job_name || "—"} · ضل ${m.remaining}`;
    else if (m.status === "scheduled") tag.job.textContent = `${m.job_name || "—"} · ${clock12(m.start_at)}`;
    else tag.job.textContent = STATUS[m.status]?.label || "";
  }
}

const projected = new THREE.Vector3();
function screenOf(id, height = 8.2) {
  const obj = machineObjects.get(id);
  if (!obj) return null;
  projected.set(obj.group.position.x, height, obj.group.position.z);
  projected.project(camera);
  if (projected.z > 1) return null;
  return {
    x: (projected.x * 0.5 + 0.5) * window.innerWidth,
    y: (-projected.y * 0.5 + 0.5) * window.innerHeight,
  };
}

function placeTags() {
  for (const [id, tag] of tags) {
    const p = screenOf(id);
    if (!p) { tag.node.style.opacity = 0; continue; }
    tag.node.style.opacity = state.hover === id || state.pinned === id ? 0 : 1;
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
  const close = el("button", "ghost icon-btn close", "✕");
  close.type = "button";
  close.addEventListener("click", () => { state.pinned = null; refreshCard(); });
  const title = el("h3");
  const name = el("span", "", `آلة ${m.id}`);
  const badge = el("span", "state", STATUS[m.status]?.label || m.status);
  badge.style.color = STATUS[m.status]?.color;
  title.append(name, badge);
  card.append(close, title, el("div", "specs", `${m.power_kw} kW · ${m.units_per_hour} وحدة بالساعة`));

  if (m.down) {
    const box = el("div", "down");
    box.append(el("b", "", "⚠️ الآلة متوقفة"));
    const parts = [];
    if (m.down_reason) parts.push(m.down_reason);
    parts.push(m.down_until ? `لحد ${when(m.down_until)}` : "لحد ما تتصلّح");
    box.append(el("div", "", parts.join(" · ")));
    card.append(box);
  }

  const current = queue[0];
  if (current) {
    const started = current.start_at <= state.clock;
    const box = el("div", started && !m.down ? "now-job" : "now-job waiting");
    box.append(el("div", "specs", started ? "شغّالة هلأ على" : "الطلب الجاي"));
    box.append(el("b", "", current.order_name || "—"));
    const done = current.units - current.remaining;
    const progress = el("div", "progress");
    const fill = el("div");
    fill.style.width = `${Math.round((done / current.units) * 100)}%`;
    progress.append(fill);
    const meta = el("div", "meta");
    meta.append(el("span", "", `${done} من ${current.units} وحدة`), el("span", "", span(current.start_at, current.end_at)));
    box.append(progress, meta);
    card.append(box);
  } else if (!m.down) {
    card.append(el("div", "queue-title", "ما في طلبات مجدولة على هالآلة."));
  }

  const rest = queue.slice(1);
  if (rest.length) {
    card.append(el("div", "queue-title", `بعدها بالدور (${rest.length})`));
    const list = el("ol");
    for (const job of rest.slice(0, 5)) {
      const li = el("li");
      li.append(el("span", "", job.order_name || "—"), el("span", "", `${job.units} وحدة`), el("small", "", span(job.start_at, job.end_at)));
      list.append(li);
    }
    if (rest.length > 5) list.append(el("li", "", `… و${rest.length - 5} كمان`));
    card.append(list);
  }
}

function refreshCard() {
  const id = state.pinned || state.hover;
  card.classList.toggle("pinned", Boolean(state.pinned));
  if (!id) {
    card.classList.remove("show");
    cardFor = null;
    return;
  }
  renderCard(id);
  cardFor = id;
  card.classList.add("show");
}

function placeCard() {
  if (!cardFor) return;
  let x;
  let y;
  if (state.pinned) {
    const p = screenOf(cardFor, 4);
    if (!p) return;
    x = p.x + 40;
    y = p.y - card.offsetHeight / 2;
  } else {
    x = pointer.x + 22;
    y = pointer.y - 30;
  }
  x = Math.max(12, Math.min(window.innerWidth - card.offsetWidth - 12, x));
  y = Math.max(12, Math.min(window.innerHeight - card.offsetHeight - 12, y));
  card.style.left = `${x}px`;
  card.style.top = `${y}px`;
}

const raycaster = new THREE.Raycaster();
const ndc = new THREE.Vector2();
function machineAt(clientX, clientY) {
  ndc.set((clientX / window.innerWidth) * 2 - 1, -(clientY / window.innerHeight) * 2 + 1);
  raycaster.setFromCamera(ndc, camera);
  const hits = raycaster.intersectObjects([...machineObjects.values()].map((o) => o.group), true);
  for (const hit of hits) {
    if (hit.object.userData.machineId && hit.object.visible) return hit.object.userData.machineId;
  }
  return null;
}

let downAt = null;
canvas.addEventListener("pointermove", (event) => {
  pointer.x = event.clientX;
  pointer.y = event.clientY;
  const id = machineAt(event.clientX, event.clientY);
  if (id !== state.hover) {
    state.hover = id;
    canvas.style.cursor = id ? "pointer" : "grab";
    refreshCard();
  }
});
canvas.addEventListener("pointerleave", () => { state.hover = null; refreshCard(); });
canvas.addEventListener("pointerdown", (event) => {
  downAt = { x: event.clientX, y: event.clientY };
  controls.autoRotate = false;
});
canvas.addEventListener("pointerup", (event) => {
  if (!downAt || Math.hypot(event.clientX - downAt.x, event.clientY - downAt.y) > 5) return;
  const id = machineAt(event.clientX, event.clientY);
  state.pinned = id && state.pinned !== id ? id : null;
  refreshCard();
});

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
  setText("eventCount", events.length ? `${events.length} فعّال` : "ما في");
  const list = $("eventList");
  list.replaceChildren();
  for (const event of events) {
    const li = el("li");
    const text = el("span", "", `${when(event.start)} ← ${when(event.end)}`);
    const pct = el("span", "pct", `${event.percent}%`);
    const remove = el("button", "ghost icon-btn", "شيل");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      try {
        await factory.send("DELETE", `/weather/events/${encodeURIComponent(event.id)}`);
        await factory.send("POST", "/solar/sync");
        setMessage("انشال حدث الطقس.");
      } catch (error) {
        setMessage(`ما قدرت أشيله: ${error.message}`);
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
    const lane = el("div", "track");
    lane.style.top = `${row * 20 + 4}px`;
    lane.style.bottom = "auto";
    lane.style.height = "14px";
    box.append(lane);
    const label = el("div", "");
    Object.assign(label.style, { position: "absolute", top: `${row * 20 + 3}px`, left: "-26px", fontSize: ".66rem", color: "var(--muted)" });
    label.textContent = m.id;
    box.append(label);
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
  ticks.style.bottom = "-14px";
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
    if (clock.start) setText("startValue", `البداية ${when(clock.start)}`);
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
    setText("solar", solar.toFixed(0));
    setText("grid", grid.toFixed(0));
    const running = state.machines.filter((m) => m.status === "running").length;
    const scheduled = state.machines.filter((m) => m.status === "scheduled").length;
    setText("loadSub", running ? `${running} آلات شغالة` : "ولا آلة شغالة");
    setText("runningCount", `${running} / ${state.machines.length}`);
    $("gridValue").classList.toggle("hot", grid > 0);
    $("gridValue").classList.toggle("clean", grid === 0);
    setText("gridSub", grid > 0 ? "عم نسحب من الشبكة" : "ما في سحب من الشبكة");
    const active = state.events.filter((e) => e.start <= clock.clock && clock.clock < e.end);
    setText("solarSub", active.length ? `حسب التوقعات × ${active[active.length - 1].percent}% (تحديث طقس)` : "حسب التوقعات");

    const solarUsed = Math.min(load, solar);
    const gridUsed = Math.max(0, load - solarUsed);
    const scale = Math.max(load, 1);
    const bar = $("bar");
    bar.children[0].style.width = `${(solarUsed / scale) * 100}%`;
    bar.children[1].style.width = `${(gridUsed / scale) * 100}%`;
    setText("splitText", "");

    setText("approvalCount", approvals.approvals.length);
    renderList("approvals", approvals.approvals.slice(-3).reverse(),
      (a) => ["✅ خطة موافق عليها", when(a.approved_at)], "ما في موافقات لسا.");
    renderList("history", history.history.slice(-4).reverse(),
      (h) => [`${h.order_name || "طلب"} · ${h.machine_id}`, when(h.finished_at)], "ما خلص شغل لسا.");

    const dot = $("statusDot");
    if (running) { dot.className = "dot running"; setText("statusText", "المصنع شغّال"); }
    else if (scheduled) { dot.className = "dot scheduled"; setText("statusText", "في شغل مجدول"); }
    else { dot.className = "dot"; setText("statusText", "المصنع هادي"); }

    renderEvents(state.events);
    const startInput = $("eventStart");
    const endInput = $("eventEnd");
    if (!startInput.value && document.activeElement !== startInput) startInput.value = clock.clock;
    if (!endInput.value && document.activeElement !== endInput) endInput.value = addHours(clock.clock, 48);

    updateTags();
    renderTimeline();
    applyToScene();
    if (cardFor) renderCard(cardFor);
    $("offline").classList.remove("show");
  } catch (error) {
    $("statusDot").className = "dot offline";
    setText("statusText", "ما في اتصال");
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
    setMessage("ما قدرت أقدّم الوقت.");
  } finally {
    refresh();
  }
}

$("nextHour").addEventListener("click", () => tick(1, "تقدّم الوقت ساعة."));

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
    setMessage("الوقت ما بيرجع لورا. استعمل إعادة الضبط.");
    refresh();
    return;
  }
  await tick(delta, `تقدّم الوقت ${delta} ساعة.`);
});
timeSlider.addEventListener("blur", () => { timeDragging = false; });

$("gotoBtn").addEventListener("click", async () => {
  const target = $("gotoInput").value;
  if (!target || !state.clock) return;
  const delta = Math.round((new Date(target) - new Date(state.clock)) / 3600000);
  if (delta <= 0) {
    setMessage("اختار وقت بعد الوقت الحالي، أو استعمل إعادة الضبط.");
    return;
  }
  await tick(delta, `تقدّم الوقت ${delta} ساعة.`);
});

$("eventPercent").addEventListener("input", () => setText("percentBadge", `${$("eventPercent").value}%`));

$("eventApply").addEventListener("click", async () => {
  const start = $("eventStart").value;
  const end = $("eventEnd").value;
  const percent = Number($("eventPercent").value);
  if (!start || !end || end <= start) {
    setMessage("اختار بداية ونهاية بعدها لحدث الطقس.");
    return;
  }
  try {
    const result = await factory.send("POST", "/weather/events", { start, end, percent });
    await factory.send("POST", "/solar/sync");
    setMessage(`الشمس ${percent}% من التوقعات من ${when(result.event.start)} لحد ${when(result.event.end)}.`);
  } catch (error) {
    setMessage(`ما قدرت أضيف الحدث: ${error.message}`);
  } finally {
    refresh();
  }
});

$("eventClear").addEventListener("click", async () => {
  try {
    await factory.send("DELETE", "/weather/events");
    await factory.send("POST", "/solar/sync");
    setMessage("انمسحت أحداث الطقس؛ الشمس رجعت حسب التوقعات.");
  } catch (error) {
    setMessage(`ما قدرت أمسحها: ${error.message}`);
  } finally {
    refresh();
  }
});

$("resetBtn").addEventListener("click", async () => {
  try {
    const result = await factory.send("POST", "/reset", {});
    await factory.send("POST", "/solar/sync");
    setMessage(`رجع المصنع لـ ${when(result.clock)}.`);
  } catch (error) {
    setMessage("ما قدرت أعمل إعادة ضبط.");
  } finally {
    refresh();
  }
});

// Test hooks for screenshots: ?hover=M1 pins a machine card, ?at=HH moves the clock.
const params = new URLSearchParams(location.search);

(async () => {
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
  if (params.get("hover")) {
    controls.autoRotate = false;
    state.pinned = params.get("hover");
    refreshCard();
  }
  requestAnimationFrame(animate);
})();
setInterval(refresh, 2000);
