// Animated task robots and foreman with his clipboard (docs/MASCOT.md, "Scenes"). show(host, name) upgrades a host that
// already holds a PNG <img>. All hosts share one canvas and one WebGL context: the canvas moves to the host shown last.
// The PNG stays (or comes back) without WebGL, under prefers-reduced-motion, and on any failure.
import { contactShadow, studioScene } from "./foreman3d.js";

const SETTLE = 1000; // ms a host must stay in view before anything is downloaded, so clicking through pages costs nothing
const FOV = 26;
const file = (path) => new URL(path, import.meta.url).href;
const robot = (name) => file(`./scenes/${name}.glb`);

// models: [file, position, contact shadow width and depth]. clips: [file, clip, index of the model it moves], all started together.
// view: camera position, target, and the width and height that must fit in the picture.
const SCENES = {
  cartpole: { models: [["cartpole", [0, 0, 0], [2.3, 0.6]]], clips: [["cartpole", "balance", 0]], view: [[0.9, 1.5, 4.6], [0, 0.66, 0], 2.25, 1.5] },
  reach: { models: [["arm", [0, 0, 0], [1.0, 1.0]]], clips: [["arm", "reach", 0]], view: [[1.7, 1.75, 4.1], [0, 0.56, 0.28], 2.1, 1.45], hide: ["cube"] },
  pick_place: { models: [["arm", [0, 0, 0], [1.0, 1.0]]], clips: [["arm", "pick_place", 0]], view: [[1.1, 1.9, 4.2], [0, 0.5, 0.25], 2.0, 1.45], hide: ["target"] },
  insert: { models: [["arm", [0, 0, 0], [1.0, 1.0]]], clips: [["insert", "insert", 0]], view: [[1.1, 1.9, 4.2], [0, 0.44, 0.25], 2.0, 1.45], hide: ["cube", "target"] },
  biped: { models: [["biped", [0, 0, 0], [2.5, 0.9]]], clips: [["biped", "recover", 0]], view: [[1.5, 1.45, 4.3], [0, 0.6, 0], 2.35, 1.5] },
  push: { models: [["push", [0, 0, 0], [2.3, 1.5]]], clips: [["push", "push", 0]], view: [[0.9, 2.5, 3.7], [0, 0.22, 0], 2.25, 1.5], hide: ["wall"] },
  push_wall: { models: [["push", [0, 0, 0], [2.3, 1.5]]], clips: [["push", "push", 0]], view: [[0.9, 2.5, 3.7], [0, 0.22, 0], 2.25, 1.5] },
  swingup: { models: [["swingup", [0, 0, 0], [2.3, 0.6]]], clips: [["swingup", "swingup", 0]], view: [[0.9, 1.5, 4.6], [0, 0.63, 0], 2.25, 1.55] },
  acrobot: { models: [["acrobot", [0, 0, 0], [1.5, 0.8]]], clips: [["acrobot", "acrobot", 0]], view: [[1.3, 1.35, 4.5], [0, 0.79, 0], 2.0, 1.8] },
  gantry: { models: [["gantry", [0, 0, 0], [2.3, 1.0]]], clips: [["gantry", "gantry", 0]], view: [[0.8, 1.9, 4.1], [0, 0.5, 0], 2.3, 1.5] },
  inspect: {
    models: [["foreman", [-0.92, 0, 0.1], [1.0, 0.72]], ["cartpole", [0.74, 0, -0.4], [2.3, 0.6]]],
    clips: [["clipboard", "inspect", 0], ["cartpole", "balance", 1]],
    view: [[0.35, 1.55, 6], [0.1, 0.76, 0], 3.3, 1.8],
  },
};
const ROBOTS = { cartpole_balance: "cartpole", arm_reach: "reach", so101_reach: "reach", so101_pick_place: "pick_place", so101_stack: "pick_place", so101_stack_three: "pick_place", so101_insert: "insert", so101_drawer: "pick_place", biped_balance: "biped", block_push: "push", block_push_wall: "push_wall", cartpole_swingup: "swingup", acrobot_swingup: "acrobot", pick_place: "gantry" };

// The scene for a task, or null: tasks whose robot has no model keep their text.
export const taskScene = (task) => (Object.hasOwn(ROBOTS, task) ? ROBOTS[task] : null);

const reduced = matchMedia("(prefers-reduced-motion: reduce)");
let stage = null; // {canvas, renderer, ...} once built
let building = null; // one build at a time, for one stage
let broken = false; // no WebGL, three.js did not load, or a lost context: PNGs from here on
let current = null; // {host, name, view, failed}
let visible = false;
let settle = 0;
let raf = 0;
let last = 0;

async function open() {
  const canvas = document.createElement("canvas");
  canvas.setAttribute("aria-hidden", "true");
  const context = canvas.getContext("webgl2", { alpha: true, antialias: true });
  if (!context) throw new Error("no WebGL"); // before any download
  canvas.addEventListener("webglcontextlost", fail);
  sized.observe(canvas); // its size can change when its host does not
  const [THREE, { GLTFLoader }] = await Promise.all([import("./vendor/three/three.module.min.js"), import("./vendor/three/GLTFLoader.min.js")]);
  const camera = new THREE.PerspectiveCamera(FOV, 1, 0.1, 20);
  const parallel = Boolean(context.getExtension("KHR_parallel_shader_compile"));
  return { THREE, canvas, camera, parallel, loader: new GLTFLoader(), files: new Map(), scenes: new Map(), ...studioScene(THREE, canvas, context) };
}

const load = (s, name) => {
  if (!s.files.has(name)) s.files.set(name, s.loader.loadAsync(name === "foreman" ? file("./mascot/foreman.glb") : robot(name)));
  return s.files.get(name);
};

async function compose(s, name) {
  const { THREE } = s;
  const spec = SCENES[name];
  const names = [...new Set([...spec.models, ...spec.clips].map(([n]) => n))];
  const files = Object.fromEntries(await Promise.all(names.map(async (n) => [n, await load(s, n)])));
  const group = new THREE.Group();
  for (const [n, position, [w, d]] of spec.models) {
    const holder = new THREE.Group();
    const shadow = contactShadow(THREE);
    shadow.scale.set(w, d, 1);
    // cartpole.glb, arm.glb and push.glb are each used by several scenes, one at a time; bones without a skin clone plainly
    holder.add(n === "foreman" ? files[n].scene : files[n].scene.clone(), shadow);
    holder.position.set(...position);
    group.add(holder);
  }
  // The clipboard file has foreman's bones, but no body: its clip drives his, and the board moves into his claw.
  if (files.clipboard) group.getObjectByName("arm_hand").add(files.clipboard.scene.getObjectByName("clipboard"));
  // The insert file has arm.glb's bones without the arm: its clip drives the arm, and the peg and socket join it.
  if (files.insert) group.getObjectByName("root").add(...["peg", "socket"].map((n) => files.insert.scene.getObjectByName(n)));
  for (const n of spec.hide || []) group.getObjectByName(n).visible = false;
  group.traverse((m) => {
    if (!m.isMesh) return;
    if (m.material.type === "MeshStandardMaterial") m.castShadow = m.receiveShadow = true;
    if (m.material.name === "eyes" || m.material.name === "chest_light") {
      m.material.toneMapped = false; // the exact state colours
      m.castShadow = false;
    }
    m.frustumCulled = false;
  });
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(8, 8), new THREE.ShadowMaterial({ color: "#281e18", opacity: 0.16 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = 0.001;
  floor.receiveShadow = true;
  group.add(floor); // after the models: clips find those by index
  const mixer = new THREE.AnimationMixer(group);
  for (const [n, clip, model] of spec.clips) mixer.clipAction(files[n].animations.find((c) => c.name === clip), group.children[model]).play();
  group.visible = false;
  s.scene.add(group);
  if (s.parallel) {
    group.visible = true;
    const compiled = s.renderer.compileAsync(group, s.camera, s.scene);
    group.visible = false;
    await compiled;
  }
  const cold = new Map(); // material -> its meshes, until warm() has drawn them
  group.traverse((m) => { if (m.isMesh) cold.set(m.material, [...(cold.get(m.material) || []), m]); });
  return { group, mixer, spec, cold };
}

// A first draw waits for every new shader, without a GPU for seconds in all. So draw one material at a time behind the
// PNG, and let the page breathe in between. Stops when `mine` is no longer the scene to show; the next show() goes on.
async function warm(s, { group, cold }, mine) {
  const meshes = [];
  group.traverse((m) => { if (m.isMesh) meshes.push(m); });
  for (const [material, some] of cold) {
    if (broken || mine !== current) return;
    for (const m of meshes) m.visible = some.includes(m);
    group.visible = true;
    s.renderer.render(s.scene, s.camera);
    group.visible = false;
    for (const m of meshes) m.visible = true;
    cold.delete(material);
    await new Promise((ok) => setTimeout(ok));
  }
}

const sceneOf = (s, name) => {
  if (!s.scenes.has(name)) s.scenes.set(name, compose(s, name));
  return s.scenes.get(name);
};

function draw(dt) {
  current.view.mixer.update(dt);
  stage.renderer.render(stage.scene, stage.camera);
}

function frame(now) {
  raf = requestAnimationFrame(frame);
  const dt = Math.min(0.1, Math.max(0, now - last) / 1000); // no jump after a pause
  last = now;
  draw(dt);
}

function resize() {
  if (!stage || !current?.view) return;
  const { canvas, camera, renderer } = stage;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h || (stage.width === w && stage.height === h && stage.framed === current.view)) return;
  Object.assign(stage, { width: w, height: h, framed: current.view });
  const [position, target, wide, high] = current.view.spec.view;
  camera.position.set(...position);
  camera.lookAt(...target);
  camera.aspect = w / h;
  const distance = Math.hypot(...position.map((p, i) => p - target[i]));
  camera.fov = (2 * Math.atan(Math.max(high, wide / camera.aspect) / 2 / distance) * 180) / Math.PI;
  camera.updateProjectionMatrix();
  Object.assign(stage.key.shadow.camera, { left: -wide / 2, right: wide / 2 }).updateProjectionMatrix();
  renderer.setSize(w, h, false); // the size on the page comes from pages.css
  renderer.render(stage.scene, camera); // resizing clears the canvas: never show it empty
}

// The one place that decides what shows: canvas or PNG, moving or stopped.
function sync() {
  if (!current) return;
  const { host, view } = current;
  const show3d = Boolean(view) && !broken && !reduced.matches;
  host.dataset.view = show3d ? "3d" : "png"; // pages.css shows one of them
  const moving = show3d && visible && !document.hidden;
  if (moving && !raf) {
    resize();
    last = performance.now();
    raf = requestAnimationFrame(frame);
  } else if (!moving && raf) {
    cancelAnimationFrame(raf);
    raf = 0;
  }
  const wanted = !view && !current.failed && visible && !broken && !reduced.matches && !document.hidden;
  if (!wanted) {
    clearTimeout(settle);
    settle = 0;
  } else if (!settle) settle = setTimeout(upgrade, stage ? 0 : SETTLE, current);
}

function fail() {
  broken = true;
  sync();
  stage?.renderer.dispose();
  stage?.canvas.remove();
}

async function upgrade(mine) {
  try {
    building ??= open();
    const s = await building;
    if (broken) return;
    stage = s;
    if (mine !== current) return;
    const view = await sceneOf(s, mine.name);
    if (broken || mine !== current) return;
    if (s.shown) s.shown.group.visible = false;
    s.shown = null;
    await warm(s, view, mine);
    if (broken || mine !== current) return;
    view.group.visible = true;
    s.shown = view;
    mine.host.append(s.canvas);
    mine.view = view;
    resize();
    draw(0); // upload everything while the PNG still shows
    sync();
  } catch {
    if (!stage) return fail();
    Object.assign(mine, { view: null, failed: true }); // only this scene: the others may still load
    sync();
  }
}

const seen = new IntersectionObserver((entries) => {
  for (const e of entries) if (e.target === current?.host) visible = e.isIntersecting;
  sync();
});
const sized = new ResizeObserver(resize);
reduced.addEventListener("change", sync);
document.addEventListener("visibilitychange", sync);

export function show(host, name) {
  if (current?.host === host && current.name === name) return;
  if (raf) cancelAnimationFrame(raf);
  clearTimeout(settle);
  raf = settle = 0;
  if (current) {
    current.host.dataset.view = "png";
    seen.unobserve(current.host);
  }
  current = { host, name, view: null };
  visible = false; // the observer reports the new host
  seen.observe(host);
  sync();
}
