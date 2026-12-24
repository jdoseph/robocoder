// Interactive 3D foreman (docs/MASCOT.md). mount(host) upgrades a host that already holds a PNG <img>: when the host
// scrolls into view it loads three.js and mascot/foreman.glb, then swaps the PNG for a canvas. The PNG stays (or comes
// back) without WebGL, under prefers-reduced-motion, and on any failure.
const POSTERS = { running: "chest-running.png", pass: "chest-pass.png", fail: "chest-fail.png" };
const CHEST = { idle: "#ffc061", running: "#ffbf5a", pass: "#3fbf6a", fail: "#e5484d" }; // running/pass/fail: --fm-* in mascot.css
const MOTION = { neutral: "idle", focused: "thinking", happy: "pass", confused: "fail", sleepy: "sleepy", determined: "retry" };
const TAU = Math.PI * 2;
const DEG = Math.PI / 180;
const asset = (path) => new URL(path, import.meta.url).href;

// value at progress p in [0, 1] through [[position, value], ...], eased between stops
function key(p, stops) {
  let [p0, v0] = stops[0];
  for (const [p1, v1] of stops) {
    if (p <= p1) {
      const k = p1 === p0 ? 1 : Math.max(0, (p - p0) / (p1 - p0));
      return v0 + (v1 - v0) * k * k * (3 - 2 * k);
    }
    [p0, v0] = [p1, v1];
  }
  return v0;
}

const REST = { hatY: 0, hatTilt: 0, hatPitch: 0, hatSpin: 0, hatSquash: 1, bodyY: 0, lean: 0, wheel: 0, gaze: 0, arm: 0, antenna: 0, glow: 1, eyeL: 1, eyeR: 1 };

// Pose of one motion, t seconds after it began. Periods and one-shot timings follow the 2D tables in docs/MASCOT.md.
export function pose(motion, t) {
  const o = { ...REST };
  const loop = (period) => (t % period) / period;
  const once = (length) => Math.min(1, t / length);
  o.bodyY = 0.012 * (1 - Math.cos(TAU * loop(4)));
  o.wheel = 6 * DEG * Math.sin(TAU * loop(4));
  if (motion === "thinking") {
    const side = key(loop(2.4), [[0.18, 1], [0.45, -1], [0.62, -1], [0.88, 1]]);
    o.hatTilt = 9 * DEG * side;
    o.gaze = 14 * DEG * side;
    o.antenna = 0.5 - 0.5 * Math.cos(TAU * loop(1.2));
    o.glow = 0.75 + 0.45 * Math.cos(TAU * loop(1.4));
    o.eyeL = o.eyeR = 0.5;
  } else if (motion === "retry") {
    const p = once(3);
    o.hatY = key(p, [[0.62, 0], [0.7, -0.05], [0.76, 0.01], [0.82, 0]]);
    o.hatPitch = key(p, [[0.62, 0], [0.7, 6 * DEG], [0.82, 0]]);
    o.lean = key(once(0.5), [[0, 5 * DEG], [1, 0]]);
    o.glow = 0.75 + 0.45 * Math.cos(TAU * loop(1.4));
    o.eyeL = o.eyeR = 0.6;
  } else if (motion === "pass") {
    const p = once(3.6);
    o.bodyY += key(once(0.6), [[0, 0], [0.35, 0.09], [0.65, 0], [1, 0]]);
    o.hatY = key(p, [[0.5, 0], [0.58, -0.02], [0.68, 0.22], [0.78, 0.24], [0.88, 0], [0.93, 0.03], [1, 0]]);
    o.hatSpin = key(p, [[0.68, 0], [0.78, 90 * DEG], [0.88, 0]]);
    o.hatSquash = key(p, [[0.5, 1], [0.58, 0.9], [0.68, 1.05], [0.78, 1], [0.88, 0.85], [0.93, 1.05], [1, 1]]);
    o.arm = key(p, [[0, 0], [0.15, -150 * DEG], [0.8, -150 * DEG], [1, 0]]);
    o.eyeL = o.eyeR = 0.7;
  } else if (motion === "fail") {
    const p = once(4.8);
    o.lean = key(once(0.45), [[0, 0], [1, 5 * DEG]]);
    o.hatY = key(p, [[0.08, 0], [0.26, -0.13], [0.52, -0.13], [0.68, 0.02], [0.76, 0]]);
    o.hatPitch = key(p, [[0.08, 0], [0.26, 12 * DEG], [0.52, 12 * DEG], [0.76, 0]]);
    o.arm = key(p, [[0.5, 0], [0.6, -150 * DEG], [0.68, -140 * DEG], [0.8, 0]]);
    o.eyeL = 0.45;
    o.eyeR = 0.8;
  } else if (motion === "sleepy") {
    o.hatY = key(loop(8), [[0.1, 0], [0.6, -0.12], [0.85, -0.12], [1, 0]]);
    o.hatPitch = key(loop(8), [[0.1, 0], [0.6, 10 * DEG], [0.85, 10 * DEG], [1, 0]]);
    o.eyeL = o.eyeR = 0.22;
    o.glow = 0.5;
  } else {
    o.hatTilt = 3 * DEG * -Math.cos(TAU * loop(6.4));
  }
  if (motion === "idle" || motion === "retry") {
    const blink = key(loop(4.2), [[0.92, 1], [0.95, 0.08], [1, 1]]);
    o.eyeL *= blink;
    o.eyeR *= blink;
  }
  return o;
}

// WebGL first: without it nothing is downloaded.
async function build(canvas) {
  const context = canvas.getContext("webgl2", { alpha: true, antialias: true });
  if (!context) throw new Error("no WebGL");
  const [THREE, { GLTFLoader }, { OrbitControls }] = await Promise.all([
    import("./vendor/three/three.module.min.js"),
    import("./vendor/three/GLTFLoader.min.js"),
    import("./vendor/three/OrbitControls.min.js"),
  ]);
  const model = (await new GLTFLoader().loadAsync(asset("./mascot/foreman.glb"))).scene;
  const renderer = new THREE.WebGLRenderer({ canvas, context, alpha: true, antialias: true });
  renderer.setPixelRatio(Math.min(2, devicePixelRatio || 1));

  const scene = new THREE.Scene();
  const keyLight = new THREE.DirectionalLight("#ffffff", 2.4);
  keyLight.position.set(-2, 3.5, 3);
  const rim = new THREE.DirectionalLight("#ffe2c8", 1.2);
  rim.position.set(3, 2, -2);
  scene.add(model, new THREE.HemisphereLight("#ffffff", "#cfc8c0", 1.9), keyLight, rim);

  const camera = new THREE.PerspectiveCamera(28, 1, 0.1, 20);
  camera.position.set(0.75, 1.15, 3.95);
  const controls = new OrbitControls(camera, canvas);
  controls.target.set(0.05, 0.8, 0);
  controls.enableZoom = controls.enablePan = false; // the wheel and pinch keep scrolling the page
  controls.enableDamping = true;
  controls.minPolarAngle = Math.PI * 0.25;
  controls.maxPolarAngle = Math.PI * 0.55;
  canvas.style.touchAction = "pan-y"; // a sideways drag turns foreman, a vertical swipe still scrolls

  const node = Object.fromEntries(["wheel", "body", "head", "hat", "antenna", "arm_shoulder", "eye_left", "eye_right", "chest_light"].map((n) => {
    const found = model.getObjectByName(n);
    if (!found) throw new Error(`foreman.glb has no ${n}`);
    return [n, found];
  }));
  const meshes = (root) => { const out = []; root.traverse((x) => { if (x.isMesh) out.push(x); }); return out; };
  const chest = meshes(node.chest_light)[0].material;
  // the antenna shares the hat's material: give it its own, so it can blink alone
  const tips = meshes(node.antenna).map((m) => { m.material = m.material.clone(); m.material.emissive.set(CHEST.running); return m.material; });
  return { renderer, scene, camera, controls, model, node, chest, tips, bodyY: node.body.position.y, hatY: node.hat.position.y };
}

function apply(v, o, turn) {
  const { node } = v;
  v.model.rotation.y = turn;
  node.wheel.rotation.x = o.wheel;
  node.body.position.y = v.bodyY + o.bodyY;
  node.body.rotation.x = o.lean;
  node.head.rotation.y = o.gaze;
  node.hat.position.y = v.hatY + o.hatY;
  node.hat.rotation.set(o.hatPitch, o.hatSpin, o.hatTilt);
  node.hat.scale.y = o.hatSquash;
  node.arm_shoulder.rotation.x = o.arm;
  node.eye_left.scale.y = o.eyeL;
  node.eye_right.scale.y = o.eyeR;
  v.chest.emissiveIntensity = o.glow;
  for (const m of v.tips) m.emissiveIntensity = o.antenna;
}

export function mount(host, state = {}) {
  const img = host.querySelector("img");
  const idlePoster = img.src;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let current = {};
  let view = null; // the built scene, kept while the PNG shows for reduced motion
  let canvas = null;
  let status = "waiting"; // waiting | loading | ready | failed
  let visible = false;
  let raf = 0;
  let last = 0;
  let motionTime = 0;
  let turnTime = 0;
  let dragging = false;

  function frame(now) {
    raf = requestAnimationFrame(frame);
    const dt = Math.min(0.1, (now - last) / 1000); // no jump after a pause
    last = now;
    motionTime += dt;
    if (!dragging) turnTime += dt;
    apply(view, pose(MOTION[current.expr] || "idle", motionTime), 35 * DEG * Math.sin(TAU * turnTime / 16));
    view.chest.emissive.set(CHEST[current.chest] || CHEST.idle);
    view.controls.update();
    view.renderer.render(view.scene, view.camera);
  }

  function resize() {
    const w = host.clientWidth, h = host.clientHeight;
    if (!view || !w || !h) return;
    view.camera.aspect = w / h;
    view.camera.updateProjectionMatrix();
    view.renderer.setSize(w, h);
  }

  // The one place that decides what shows: canvas or PNG, moving or stopped.
  function sync() {
    const show3d = status === "ready" && !reduced.matches;
    host.dataset.view = show3d ? "3d" : "png";
    img.style.display = show3d ? "none" : "";
    if (canvas) canvas.style.display = show3d ? "block" : "none";
    if (show3d && visible && !raf) {
      resize();
      last = performance.now();
      raf = requestAnimationFrame(frame);
    } else if (!(show3d && visible) && raf) {
      cancelAnimationFrame(raf);
      raf = 0;
    }
    if (status === "waiting" && visible && !reduced.matches) load();
  }

  function fail() {
    status = "failed";
    sync();
    if (view) { view.controls.dispose(); view.renderer.dispose(); }
    canvas.remove();
  }

  async function load() {
    status = "loading";
    canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", img.alt);
    canvas.style.cursor = "grab";
    try {
      view = await build(canvas);
      view.controls.addEventListener("start", () => { dragging = true; canvas.style.cursor = "grabbing"; });
      view.controls.addEventListener("end", () => { dragging = false; canvas.style.cursor = "grab"; });
      canvas.addEventListener("webglcontextlost", fail);
      host.append(canvas);
      new ResizeObserver(resize).observe(host);
      status = "ready";
      sync();
    } catch {
      fail();
    }
  }

  // {expr, chest, label} as in mascot.js runState(); the same state again does not restart its motion
  function setState({ expr = "neutral", chest = "idle", label } = {}) {
    if (expr !== current.expr || chest !== current.chest) motionTime = 0;
    current = { expr, chest };
    host.dataset.expr = expr;
    host.dataset.chest = chest;
    const poster = POSTERS[chest] ? asset(`./mascot/${POSTERS[chest]}`) : idlePoster;
    if (img.src !== poster) img.src = poster;
    if (label) img.alt = label;
    canvas?.setAttribute("aria-label", img.alt);
  }

  setState(state);
  reduced.addEventListener("change", sync);
  new IntersectionObserver((entries) => { visible = entries[entries.length - 1].isIntersecting; sync(); }).observe(host);
  sync();
  return { setState };
}
