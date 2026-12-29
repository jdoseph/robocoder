// Interactive 3D foreman (docs/MASCOT.md). mount(host) upgrades a host that already holds a PNG <img>: when the host
// scrolls into view it loads three.js and mascot/foreman.glb, then swaps the PNG for a canvas. The PNG stays (or comes
// back) without WebGL, under prefers-reduced-motion, and on any failure.
const POSTERS = { running: "chest-running.png", pass: "chest-pass.png", fail: "chest-fail.png" };
const CHEST = { idle: "#ffc061", running: "#ffbf5a", pass: "#3fbf6a", fail: "#e5484d" }; // running/pass/fail: --fm-* in mascot.css
// expression: its clip in foreman.glb, and its eye shape as [left, right] morph targets
const EXPRESSIONS = {
  neutral: { clip: "idle", eyes: [null, null] },
  focused: { clip: "thinking", eyes: ["dot", "dot"] },
  happy: { clip: "pass", eyes: ["happy", "happy"] },
  confused: { clip: "fail", eyes: ["dot", "tilt"] },
  sleepy: { clip: "sleepy", eyes: ["narrow", "narrow"] },
  determined: { clip: "retry", eyes: ["narrow", "narrow"] },
};
const LOOPS = new Set(["idle", "thinking", "sleepy"]); // the other clips play once and hand over to idle
const FADE = 0.4; // seconds
const TAU = Math.PI * 2;
const VIEW = { position: [0.8, 1.25, 4.3], target: [0.06, 0.84, 0] };
const asset = (path) => new URL(path, import.meta.url).href;
const smooth = (x) => x * x * (3 - 2 * x);
const ease = (rate, dt) => 1 - Math.exp(-rate * dt); // the same speed at any frame rate

// Plays the clips of one model. A new clip always takes the full FADE to come in over whatever mix of clips shows at
// that moment, so a change in the middle of another change does not snap. A clip asked for again while it still shows
// starts on a second action.
export class Player {
  constructor(THREE, model, clips) {
    this.mixer = new THREE.AnimationMixer(model);
    this.once = THREE.LoopOnce;
    this.clips = Object.fromEntries(clips.map((c) => [c.name, c]));
    this.layers = []; // {name, action, weight, from: the weight when the current clip started}
    this.current = null;
    this.fade = 1;
  }

  play(name) {
    this.fade = this.current ? 0 : 1;
    for (const l of this.layers) l.from = l.weight;
    let layer = this.layers.find((l) => l.name === name && !l.weight);
    if (!layer) {
      const first = !this.layers.some((l) => l.name === name);
      layer = { name, weight: 0, action: this.mixer.clipAction(first ? this.clips[name] : this.clips[name].clone()) };
      this.layers.push(layer);
    }
    if (!LOOPS.has(name)) layer.action.setLoop(this.once).clampWhenFinished = true;
    layer.action.reset().play();
    this.current = layer;
  }

  update(dt) {
    const { action, name } = this.current;
    if (!LOOPS.has(name) && action.time >= action.getClip().duration - FADE) this.play("idle");
    this.fade = Math.min(1, this.fade + dt / FADE);
    const share = smooth(this.fade);
    for (const l of this.layers) {
      l.weight = l === this.current ? share : l.from * (1 - share);
      l.action.setEffectiveWeight(l.weight);
      if (!l.weight && this.fade === 1) l.action.stop();
    }
    this.mixer.update(dt);
  }

  weight(name) {
    return this.layers.reduce((sum, l) => sum + (l.name === name ? l.weight : 0), 0);
  }
}

// A soft round shadow under the wheel: it stays on the floor and fades as foreman hops.
export function contactShadow(THREE) {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const fill = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  for (const [at, alpha] of [[0, 0.55], [0.18, 0.4], [0.45, 0.14], [0.75, 0.03], [1, 0]]) fill.addColorStop(at, `rgba(40,30,24,${alpha})`);
  g.fillStyle = fill;
  g.fillRect(0, 0, 128, 128);
  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false, toneMapped: false }),
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.002;
  shadow.scale.set(1.0, 0.72, 1);
  return shadow;
}

// A photo studio made of glowing panels, blurred into the light and reflections of every material.
function studio(THREE, renderer) {
  const room = new THREE.Scene();
  room.background = new THREE.Color("#8d8a88");
  const panel = (colour, strength, w, h, x, y, z) => {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color: new THREE.Color(colour).multiplyScalar(strength), side: THREE.DoubleSide }));
    m.position.set(x, y, z);
    m.lookAt(0, 0, 0);
    room.add(m);
  };
  panel("#ffffff", 5, 5, 4, -4, 4.5, 4); // key softbox
  panel("#fff3e8", 1.6, 3, 5, 6, 1.5, 2.5); // warm fill
  panel("#ffffff", 6, 7, 1.6, 1, 4, -5); // rim strip
  panel("#d8cec6", 0.9, 14, 14, 0, -4, 0); // light bounced off the floor
  const pmrem = new THREE.PMREMGenerator(renderer);
  const map = pmrem.fromScene(room, 0.03, 0.1, 100, { size: 64 }).texture; // soft panels need no more, and without a GPU the default 256 freezes the page for seconds
  pmrem.dispose();
  room.traverse((m) => { m.geometry?.dispose(); m.material?.dispose(); });
  return map;
}

// The renderer and the lit, empty scene; web/scenes3d.js uses the same one, so everything on the site looks alike.
export function studioScene(THREE, canvas, context) {
  const renderer = new THREE.WebGLRenderer({ canvas, context, alpha: true, antialias: true });
  renderer.setClearColor(0x000000, 0); // the page shows through around the model
  renderer.setPixelRatio(Math.min(2, devicePixelRatio || 1));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.15;
  renderer.shadowMap.enabled = true;

  const scene = new THREE.Scene();
  scene.environment = studio(THREE, renderer);
  scene.environmentIntensity = 0.85;
  const key = new THREE.DirectionalLight("#fff6ee", 1.7);
  key.position.set(-2, 3.6, 3);
  key.castShadow = true; // the brim on the face, the arm on the body
  key.shadow.mapSize.set(1024, 1024);
  key.shadow.radius = 5;
  key.shadow.normalBias = 0.02;
  Object.assign(key.shadow.camera, { left: -1, right: 1, top: 1.2, bottom: -1.2, near: 1, far: 9 });
  const fill = new THREE.DirectionalLight("#dfe8ff", 0.35);
  fill.position.set(3, 1.2, 2.5);
  const rim = new THREE.DirectionalLight("#ffe2c8", 1.4);
  rim.position.set(2.5, 2.6, -3);
  scene.add(key, fill, rim);
  return { renderer, scene, key };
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
  const { scene: model, animations } = await new GLTFLoader().loadAsync(asset("./mascot/foreman.glb"));
  const { renderer, scene } = studioScene(THREE, canvas, context);
  const shadow = contactShadow(THREE);
  scene.add(model, shadow);

  const camera = new THREE.PerspectiveCamera(28, 1, 0.1, 20);
  camera.position.set(...VIEW.position);
  const controls = new OrbitControls(camera, canvas);
  controls.target.set(...VIEW.target);
  controls.enableZoom = controls.enablePan = false; // the wheel and pinch keep scrolling the page
  controls.enableDamping = true;
  controls.minPolarAngle = Math.PI * 0.25;
  controls.maxPolarAngle = Math.PI * 0.55;
  canvas.style.touchAction = "pan-y"; // a sideways drag turns foreman, a vertical swipe still scrolls
  controls.update();

  const materials = {};
  model.traverse((m) => {
    if (!m.isMesh) return;
    materials[m.material.name] = m.material;
    m.castShadow = m.receiveShadow = true;
    m.frustumCulled = false; // always in view; the shell's bounds would be recomputed from its bones
  });
  for (const m of [materials.eyes, materials.chest_light]) m.toneMapped = false; // the exact state colours
  materials.antenna_tip.emissive.set(CHEST.running);
  materials.antenna_tip.emissiveIntensity = 0;

  const eyes = ["eye_left", "eye_right"].map((n) => model.getObjectByName(n));
  const player = new Player(THREE, model, animations);
  const rest = new THREE.Spherical().setFromVector3(camera.position.clone().sub(controls.target));
  const v = { renderer, scene, camera, controls, player, materials, eyes, shadow, root: model.getObjectByName("root"), rest, orbit: new THREE.Spherical(), offset: new THREE.Vector3(), colour: new THREE.Color(), pull: 1 };
  // Compile off the main thread where the browser can; elsewhere the hidden first draw in load() compiles.
  if (context.getExtension("KHR_parallel_shader_compile")) await renderer.compileAsync(scene, camera);
  return v;
}

// After a drag the glide runs out first, then the camera eases back to where it was.
function orbit(v, dt, dragging) {
  const { camera, controls, rest } = v;
  v.pull = dragging ? 0 : Math.min(1, v.pull + dt / 1.6);
  if (!dragging) {
    const o = v.orbit.setFromVector3(v.offset.copy(camera.position).sub(controls.target));
    const k = ease(3.2 * smooth(v.pull), dt);
    let away = o.theta - rest.theta;
    away -= TAU * Math.round(away / TAU); // the short way round
    o.theta = rest.theta + away * (1 - k);
    o.phi += (rest.phi - o.phi) * k;
    camera.position.setFromSpherical(o).add(controls.target);
  }
  controls.dampingFactor = 1 - 0.94 ** (dt * 60);
  controls.update();
}

// What the clips do not hold: eye shapes, light colours and glow, the floor shadow.
function dress(v, { expr, chest }, time, dt) {
  const { eyes } = EXPRESSIONS[v.player.current.name === "wave" ? "happy" : expr] || EXPRESSIONS.neutral;
  v.eyes.forEach((eye, i) => {
    for (const [name, index] of Object.entries(eye.morphTargetDictionary)) {
      eye.morphTargetInfluences[index] += ((eyes[i] === name ? 1 : 0) - eye.morphTargetInfluences[index]) * ease(14, dt);
    }
  });
  const light = v.materials.chest_light;
  light.emissive.lerp(v.colour.set(CHEST[chest] || CHEST.idle), ease(10, dt));
  const pulse = chest === "running" ? 0.86 + 0.14 * Math.cos((TAU * time) / 1.4) : 1;
  light.emissiveIntensity += (pulse - light.emissiveIntensity) * ease(10, dt);
  v.materials.antenna_tip.emissiveIntensity = v.player.weight("thinking") * (0.5 - 0.5 * Math.cos((TAU * time) / 1.2));
  v.shadow.material.opacity = 1 - Math.min(0.6, v.root.position.y * 5);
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
  let time = 0;
  let dragging = false;

  function draw(dt) {
    time += dt;
    view.player.update(dt);
    host.dataset.motion = view.player.current.name;
    dress(view, current, time, dt);
    orbit(view, dt, dragging);
    view.renderer.render(view.scene, view.camera);
  }

  function frame(now) {
    raf = requestAnimationFrame(frame);
    const dt = Math.min(0.1, Math.max(0, now - last) / 1000); // no jump after a pause
    last = now;
    draw(dt);
  }

  function resize() {
    const w = host.clientWidth, h = host.clientHeight;
    if (!view || !w || !h) return;
    if (view.width === w && view.height === h) return;
    Object.assign(view, { width: w, height: h });
    view.camera.aspect = w / h;
    view.camera.updateProjectionMatrix();
    view.renderer.setSize(w, h);
    view.renderer.render(view.scene, view.camera); // resizing clears the canvas: never show it empty
  }

  // The one place that decides what shows: canvas or PNG, moving or stopped.
  function sync() {
    const show3d = status === "ready" && !reduced.matches;
    host.dataset.view = show3d ? "3d" : "png";
    img.style.display = show3d ? "none" : "";
    if (canvas) canvas.style.display = show3d ? "block" : "none";
    const moving = show3d && visible && !document.hidden;
    if (moving && !raf) {
      resize();
      last = performance.now();
      raf = requestAnimationFrame(frame);
    } else if (!moving && raf) {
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
      play(true);
      status = "ready";
      resize();
      draw(0); // upload everything while the PNG still shows
      sync();
    } catch {
      fail();
    }
  }

  // Foreman waves when he first appears with nothing to report; after that every state has its own clip.
  function play(greet = false) {
    const { clip } = EXPRESSIONS[current.expr] || EXPRESSIONS.neutral;
    view.player.play(greet && clip === "idle" ? "wave" : clip);
  }

  // {expr, chest, label} as in mascot.js runState(); the same state again does not restart its motion
  function setState({ expr = "neutral", chest = "idle", label } = {}) {
    const changed = expr !== current.expr || chest !== current.chest;
    current = { expr, chest };
    if (changed && view) play();
    host.dataset.expr = expr;
    host.dataset.chest = chest;
    const poster = POSTERS[chest] ? asset(`./mascot/${POSTERS[chest]}`) : idlePoster;
    if (img.src !== poster) img.src = poster;
    if (label) img.alt = label;
    canvas?.setAttribute("aria-label", img.alt);
  }

  setState(state);
  reduced.addEventListener("change", sync);
  document.addEventListener("visibilitychange", sync);
  new IntersectionObserver((entries) => { visible = entries[entries.length - 1].isIntersecting; sync(); }).observe(host);
  sync();
  return { setState };
}
