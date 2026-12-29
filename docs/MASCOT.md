# Mascot: foreman

Status: all seven slices are built: the shared SVG component (1), the docs hero (2), the run viewer (3), loading and empty states (4), the leaderboard header and the brand hat tip (5), the favicon (6) and the not-found views (7), plus the interactive 3D foreman ("3D on the site" below) and the README foreman. "Where foreman is" below lists every place in the web app. Original slice brief: `INTEGRATION.md` in the kit (`/workspace/robocoder-spec/mascot/INTEGRATION.md`).

## Who foreman is

Foreman is the site foreman of the robot workshop: a white capsule robot with a dark face screen and amber pill eyes, a terracotta-orange hard hat with a notch antenna, one wheel, and a graphite gripper arm with orange joint rings. It stands for the loop robocoder runs: write the controller, run it in simulation, read the result, fix it, repeat.

Joseph Do picked the design on 2026-12-19. The tone is serious, clean and premium. The default face is focused but friendly. Foreman never jokes at the user's expense: a fail is "oops, try again", not mockery. It appears next to real state (a run is running, passed, failed) and never replaces text. Every state is also written in words.

## Assets

The kit lives in `/workspace/robocoder-spec/mascot/`, outside this repo. **Slice 1 shipped:** the shippable PNG assets (`foreman-default.png`, `chest-*.png`, `pose-*.png`, `favicon-32.png`, `favicon-180.png`, `brand.png`) are now in `web/mascot/` together with `web/mascot.js` and `web/mascot.css` (`reference-foreman.jpg` and `gen/` remain outside the repo).

| file | use |
|---|---|
| `reference-foreman.jpg` | the picked design; reference only, not shipped |
| `foreman-default.png` | above the run list with nothing to report: a 400 px transparent still of the 3D model |
| `chest-pass.png`, `chest-running.png`, `chest-fail.png` | the same for a run that passed, runs or failed; 400 px, transparent. The kit has 1024 px renders under the same names |
| `pose-front.png` | top of the README: a 240 px transparent still of the 3D model, so it has no box on GitHub in light or dark mode. The kit has the opaque 1024 px render under the same name |
| `pose-three-quarter.png` | docs hero: a 520 px transparent still of the 3D model, in the pose the canvas rests in |
| `pose-waving.png` | `#/new`: a 208 px transparent still of the 3D model in his `wave` clip; the 1024 px original stays in the kit |
| `favicon-32.png`, `favicon-180.png` | head icon, cropped close from `favicon-512.png`: the tab icon and the `apple-touch-icon` of `web/index.html` and the docs page |
| `brand.png` | the 28 px brand mark in the web app header, 56 px: the head of `favicon-180.png` without its light tile. The icons keep the tile, because iOS puts black behind a transparent one |
| `expr-*.png`, `pose-cube.png`, `favicon-512.png`, `favicon-16.png` | five expressions and the neutral one, a pose with a cube, more head icons; no page uses them, so they stay in the kit |
| `face.html` | the live SVG face: 6 expressions, blink, thinking scan, chest states, per-state hat motion (`data-motion`), hover tip, in pure HTML/CSS/SVG |
| `INTEGRATION.md` | slice brief for Neon |
| `gen/` | drafts and rejected variants; not part of the kit, never ship |

The stills of the 3D model and `brand.png` are made by `web/tests/support/foreman_posters.mjs` (`node tests/support/foreman_posters.mjs [name ...]` from `web/`). Run it after a change to the model or the light, and pick a second at which he does not blink. No picture, canvas or host of foreman on the site has a background, border or shadow of its own.

The site uses the SVG face (`face.html`), not the PNGs, for anything animated or small. PNGs are for the hero pose, README and docs, and the favicon. `face.html` has an inline `<style>` block; `robocoder serve` sends `style-src 'self'`, so that CSS must move into a linked `.css` file. No inline styles or scripts anywhere.

## 3D model

`web/mascot/foreman.glb` (296 KB, about 7,900 triangles) is foreman as a glTF 2.0 binary: one armature, skinned shell, seven baked clips. It has no textures, no Draco, no meshopt and no required extensions, so any glTF 2.0 loader reads it without plugins. +Y is up, it faces +Z, the wheel stands on y = 0, and it is about 1.5 units tall. Colours follow the PNG kit: white shell, terracotta hat and joint rings, graphite arm.

`scripts/foreman_blender.py` builds the model, the rig and the clips with Blender 4.5 LTS (built with 4.5.18). Blender is not a dependency: nobody needs it to run, test or serve robocoder, only to rebuild this file. Do not edit the `.glb` by hand; change the script and rebuild:

```
blender -b --factory-startup --python-exit-code 1 --python scripts/foreman_blender.py
pytest tests/test_foreman_glb.py
```

The test reads the committed file without Blender. It pins the size cap (300 KB), the bones, materials, clip names and lengths, seamless loops, one-shots that start and end at rest, and a limit on how far a bone may move in one frame. It cannot tell whether the `.glb` was rebuilt after a change to the script, so commit both together.

```
root                         hop: position.y; roll along the floor: position.z; turn: rotation.y
├── wheel                    spin: rotation.x (matches root's position.z, so it never slips)
└── body                     pivots at the axle, for leaning; squash and stretch: scale
    ├── head                 the shell bends between body and head, there is no neck seam
    │   ├── eyes             glance: rotation.y slides both round the screen; blink: scale.y
    │   └── hat
    │       └── antenna
    └── arm_shoulder
        └── arm_elbow
            └── arm_hand
                └── claw_inner, claw_outer    open and close: rotation.z
```

Left and right are foreman's own, so the arm is on its left (+X). Every bone rests with no rotation or scale, on the world's axes. Meshes hang from the bones as `<bone>_mesh`, plus `shell` (skinned), `chest_light`, `eye_left` and `eye_right`. The eyes have the morph targets `happy`, `dot`, `narrow` and `tilt`.

| clip | plays | length | what happens |
|---|---|---|---|
| `idle` | loop | 12.8 s | breathes, rocks on the wheel, looks round the workshop, blinks; two 6.4 s hat wobbles |
| `thinking` | loop | 4.8 s | two 2.4 s eye scans with the hat tilt, claw tapping under the chin |
| `sleepy` | loop | 8 s | nods off, the hat tips over the eyes, he shakes it back |
| `pass` | once | 3.6 s | happy hop with the arm thrown up, then the hat pops with a quarter spin and lands |
| `fail` | once | 4.8 s | sags, the hat tips over the eyes, he pushes it back and straightens |
| `retry` | once | 3 s | short nod, then a tug on the brim |
| `wave` | once | 3 s | waves |

Hat timings are those of "Hat motion per state" below. In 3D the slump and the slide tip the hat about the middle of its dome instead of moving it down, because a hat that sinks would show the head through it. The hat, antenna, forearm and claws trail the parts they hang from; that is a spring simulation in the script, not keyed.

`chest_light` and `eyes` are separate materials, used by nothing else. They only emit light, so set `material.emissive`, not `material.color`, to recolour them. `antenna_tip` is its own material so it can blink.

## 3D on the site

`web/foreman3d.js` exports `mount(host)`. The host already holds a PNG `<img>`; the script swaps it for a canvas once the host scrolls into view. It appears in two places:

| where | host | shows |
|---|---|---|
| docs hero (`docs/index.html`, written by `robocoder/leaderboard.py` `hero_html`) | `#hero-foreman`, 260 px, 200 px under 700 px wide | idle |
| every view with the run list (`#/`, `#/run/<id>`), above that list | `#home-foreman`, 200 px; inside the Runs drawer below 1200 px | the state of the run shown, from `runState()` |

- **Drag** sideways to turn it. The turn glides to a stop, then the camera eases back to the resting angle. Zoom and pan are off, so the wheel and vertical swipes still scroll the page. The canvas is not a Tab stop.
- **State:** `setState({expr, chest, label})` takes the same values as the 2D face. Each expression has a clip and an eye shape (`EXPRESSIONS`). The first time foreman shows with nothing to report, he waves. Pass, fail, retry and wave play once and hand over to `idle`; the eyes and the chest light keep the state. The 3D chest light has no check or x, so the state is also in the canvas `aria-label` and in the run card text.
- **Changing clips:** `Player` fades every new clip in over 0.4 s from whatever shows at that moment, even in the middle of another fade. Eyes, light colour and glow ease as well.
- **Light:** sRGB output with ACES tone mapping; a small studio of glowing panels, made in code and baked into a 64 px light map (a bigger one freezes a page without a GPU while loading), gives soft light and reflections, plus key, fill and rim lights, the key light's shadow and a soft contact shadow. Eyes and chest light skip tone mapping, so they keep their exact colours.
- **Time:** everything moves by the clock, not by the frame, and one frame never counts for more than 0.1 s. The loop stops while foreman is off screen or the tab is hidden.
- **PNG instead of 3D:** no WebGL 2, `prefers-reduced-motion: reduce` (also when it is switched on later), any load error, or a lost WebGL context. Without WebGL or with reduced motion, three.js is never downloaded. The PNG follows the chest state too.
- **One foreman per view:** while the 3D one shows, the run card's `#run-foreman` is hidden. At 1200 px and wider the 3D one shows on every run view; below that the 2D one shows while the drawer is closed.

Tests: `web/tests/foreman3d.spec.mjs`, `web/tests/foreman3d-nowebgl.spec.mjs`, `tests/test_foreman3d_site.py`.

## Scenes

Small animated models built in Blender, shown by `web/scenes3d.js`. `show(host, name)` swaps the PNG in the host for a canvas, as the 3D foreman does.

| scene | where | what happens (9.6 s loop) |
|---|---|---|
| `inspect` | `#/tasks` | foreman reads his clipboard, looks up, follows the cart with head and eyes, nods, reads on |
| `cartpole` | `#no-clip` of `cartpole_balance` | the cart moves along its rail and the pole leans into every move |
| `reach` | `#no-clip` of `arm_reach`, `so101_reach` | the arm springs after a target that hops between four places |
| `pick_place` | `#no-clip` of `so101_pick_place`, `so101_stack`, `so101_stack_three`, `so101_drawer` | the arm carries a cube to the other side and back |
| `insert` | `#no-clip` of `so101_insert` | the arm lifts a square peg, turns it over a fixed socket until it fits, drops it in and lets go; then it takes the peg back the same way (12 s loop) |
| `biped` | `#no-clip` of `biped_balance` | a ram pushes the biped from the left, he leans and steps forward; one from the right, he steps back |
| `push` | `#no-clip` of `block_push` | a pusher under a gantry slides a block onto the goal, goes round it and pushes it back |
| `push_wall` | `#no-clip` of `block_push_wall` | the same clip with the wall shown: the block goes through its gap |
| `swingup` | `#no-clip` of `cartpole_swingup` | the cart swings its hanging pole up, balances it and swings it back down |
| `acrobot` | `#no-clip` of `acrobot_swingup` | two links swing up by the elbow alone, stand with the tip over the glowing line, and swing back down (12 s loop) |
| `gantry` | `#no-clip` of `pick_place` | a gantry gripper lifts the box over the wall onto the glowing pad, lets go, and takes it back when the other pad lights up |

`#no-clip` is the stage of an attempt without a video. The caption says the robot illustrates the task, not the attempt. A task without a scene, such as a custom one, keeps its text.

| file | KB | holds |
|---|---|---|
| `web/scenes/cartpole.glb` | 64 | cart-pole, clip `balance` |
| `web/scenes/arm.glb` | 108 | desk arm with the SO-101's joints, a cube and a target; clips `reach` and `pick_place` |
| `web/scenes/insert.glb` | 25 | peg and socket on the arm's bones, clip `insert`; it moves the arm from `arm.glb`, so the arm is not stored twice |
| `web/scenes/biped.glb` | 137 | biped with the task's six joints, two rams on a rig; clip `recover` |
| `web/scenes/push.glb` | 67 | table, gantry pusher, block, goal and a wall that `push` hides; clip `push` |
| `web/scenes/swingup.glb` | 69 | the cart-pole with a higher rail and a shorter pole, so it can hang; clip `swingup` |
| `web/scenes/acrobot.glb` | 59 | two links on a frame with the goal line; clip `acrobot` |
| `web/scenes/gantry.glb` | 68 | table, wall, gantry with two fingers, box and two pads; clip `gantry` |
| `web/scenes/clipboard.glb` | 27 | clipboard on foreman's bones, clip `inspect`; it moves the body from `foreman.glb`, so his model is not stored twice |

`scripts/scenes_blender.py` builds all nine with the materials, rig and curve fitting of `scripts/foreman_blender.py`. The same script gives the same bytes. After a change, rebuild the models, retake the posters and test:

```
blender -b --factory-startup --python-exit-code 1 --python scripts/scenes_blender.py
(cd web && npm ci && node ../scripts/scene_posters.mjs)
pytest tests/test_scenes_glb.py
```

- **Swing-ups:** both follow the tasks' equations of motion without friction, slowed down: the cart-pole plays in under half the real gravity, the acrobot 1.09 times slower than real. The way down is the way up played backwards. Both use more force than the tasks allow: the cart pushes harder than 3 N, so it needs fewer swings, and the elbow peaks at 8.5 N·m (limit 8).
- **WebGL contexts:** all scenes share one canvas and one context; the canvas moves to the view that needs it. A run page at 1200 px or wider has two contexts, the 3D foreman's and the scene's. On home the robot stays a PNG.
- **Live runs:** while a run started in this tab is queued or running, the robot stays a PNG. Without a GPU, loading a scene holds up the page long enough for the live status to skip an attempt.
- **Loading:** nothing is downloaded until the picture has been in view for 1 s. Shaders compile one material at a time behind the PNG, so the page can respond in between.
- **PNG instead of 3D:** as for the 3D foreman. A scene that fails to load leaves the other scenes working. On Tasks the PNG is the cart-pole under the 2D foreman, who hides while the 3D one shows.
- **Still:** the loop stops off screen and in hidden tabs, and one frame never counts for more than 0.1 s.

Tests: `tests/test_scenes_glb.py` (without Blender), `web/tests/scenes3d.spec.mjs`, `web/tests/scenes3d-blender3.spec.mjs`, `web/tests/scenes3d-blender4.spec.mjs`.

## Where foreman is

At most one foreman per view in the web app. The brand mark in the header is the logo and does not count. Outside home and the run card he is decorative: `aria-hidden="true"` or an empty `alt`, never a Tab stop.

| view | foreman | width, desktop / 700 px and below |
|---|---|---|
| `#/` and `#/run/<id>` | 3D or PNG above the run list (`#home-foreman`), from `runState()`; below 1200 px the list is a drawer, so `#run-foreman`, the 2D one in the run card, shows until it is opened | 3D 200 px; 2D 56 / 40 px |
| `#/leaderboard` | `#lb-foreman` beside the heading, neutral; the chest shows the check only when every integrity check passes | 40 / 32 px |
| `#/new` | `pose-waving.png` beside the heading, on the form and on the read-only notice | 104 / 80 px |
| `#/tasks` | in the 3D scene `inspect`; with a PNG, the 2D one, neutral ("Scenes") | scene 480 px / page width less 48 px; 2D 120 / 96 px |
| `#/tasks/new` | neutral, beside the heading; above it on the read-only notice | 40 px; notice 120 / 96 px |
| pages that are not built yet (`renderPlaceholder`) | neutral | 120 / 96 px |
| `Loading…` | focused, chest running; fades in after 0.15 s so a fast load does not flash | 120 / 96 px |
| `#no-runs`, `#no-results` | sleepy | 120 / 96 px |
| `#ranking-empty` on `#/details` | sleepy, beside the sentence | 28 px |
| unknown run, unknown page (`#not-found`), load or render error | confused, chest fail | 120 / 96 px |

- The details tables have none when there is something to rank, and neither has a run's details page.
- `#no-clip` (an attempt without a video) has none, only the robot of the task ("Scenes"): the run card beside it already shows one.
- An unknown address now says "Page not found"; before, it silently showed the latest run. Old `#/play` links still open the runs page.
- The brand's hat tips on hover and on keyboard focus. The mark is one picture, so `web/style.css` draws a second copy of it cut to the hat and rotates that. Off under reduced motion.

Save a new picture at 2x the size it is shown at: a test caps the pictures in `web/mascot/` at 60 KB each.

Tests: `web/tests/mascot-site.spec.mjs`.

## Expressions

An expression is a shape change on the amber eyes, set with `data-expr` on the face SVG. The chest light is set separately with `data-chest`.

| expression | looks like | used when |
|---|---|---|
| neutral / friendly (default) | level pill eyes, blinks | nothing special: the hero, the leaderboard header, the first load |
| focused / thinking | small dot eyes, scanning left and right | an episode is running (`data-chest="running"`), live attempt, `Loading…` |
| happy | upward-curved eyes | the task passed, a solved run, a first-run success |
| confused / oops | one dot eye, one tilted eye | an attempt or run failed, unknown run or route, load error |
| sleepy / idle | thin half-closed eyes, dim | empty states with nothing to do (`#no-runs`, `#no-results`, `#ranking-empty`, `#no-clip`), long idle |
| determined / retry | narrowed level eyes, short underlines | the next attempt starts after a fail; the "Start a new run" prompt after running out of attempts |

## Chest light

| state | `data-chest` | look |
|---|---|---|
| idle | `idle` | neutral amber dot |
| running | `running` | amber dot with a pulsing ring |
| pass | `pass` | green with a check |
| fail | `fail` | red with an x |

The check and the x are shapes, not just colour, so the state reads without colour (this matches the viewer rule that pass and fail never rely on colour alone).

Usual pairings: running = focused + `running`; pass = happy + `pass`; fail = confused + `fail`; retry = determined + `running`; empty = sleepy + `idle`; default = neutral + `idle`.

## Motion spec

Principles: springy but subtle, never in the way of reading results. Easing is `cubic-bezier(.34,1.56,.64,1)` (`--spring`) for movement and `ease-in-out` for loops. Only `transform` and `opacity` are animated (SVG elements use `transform-box: fill-box; transform-origin: center`). Plain CSS keyframes and transitions; no JS animation, no animation library (the 3D foreman and the scenes are the exception: see "3D on the site" and "Scenes"). State changes are one attribute write (`data-expr` / `data-chest`), and CSS does the rest.

| motion | trigger | keyframes | duration, easing |
|---|---|---|---|
| idle bob with wheel micro-roll | whole-body figure, idle | `bob`: 0% / 100% `translateY(0)`, 50% `translateY(-3px)`. The wheel does `roll`: 0% `rotate(0)`, 50% `rotate(6deg)`, 100% `rotate(0)` | 4s, `ease-in-out`, infinite |
| blink | neutral and determined | `blink`: 0%, 92%, 100% `scaleY(1)`; 95% `scaleY(.08)` on the eyes | 4.2s, `ease-in-out`, infinite |
| thinking eye-scan | `data-expr="focused"` while an episode runs | `scan` on the eye group: 0-18% `translateX(-14px)`, 45-62% `translateX(14px)`, 88-100% `translateX(-14px)` (SVG units) | 2.4s, `ease-in-out`, infinite. Chest ring: `ring` 0% `scale(.7)` opacity .9, 100% `scale(1.8)` opacity 0, 1.4s `ease-out`, infinite |
| expression change | any `data-expr` change | eyes `transform` and `opacity` transition | .28s transform with `--spring`; .2s opacity `ease` |
| happy hop, chest turns green | pass | `hop`: 0% `translateY(0)`, 35% `translateY(-10px) scale(1.02, .98)`, 65% `translateY(0) scale(.98, 1.02)`, 100% `translateY(0)`. Chest fill goes green with the check fading in | 0.6s `--spring`, once. Chest fill .3s `ease` |
| sad droop, chest turns red | fail | `droop`: 0% `translateY(0)`, 100% `translateY(3px) rotate(-2deg)` held (`forwards`) on the body. Chest red with the x. The hat does not just follow the body: it has its own `hat-slump` (see the hat table) | 0.45s `--spring`, once, then holds until the state changes |
| determined retry | next attempt begins after a fail | `retry`: 0% `translateY(3px) rotate(-2deg)` (the droop), 40% `translateY(-4px)`, 100% `translateY(0) rotate(0)`; a short nod, then back to the scan. The hat has its own `hat-tug` | 0.5s `--spring`, once |
| hat tip | **hover or keyboard focus only**, not a state motion (when the mascot is interactive or sits inside a link) | rotate -9deg and lift 3px on the `.hat-tip` group (`transform: rotate(-9deg) translateY(-3px)`), origin at the hat's right edge (`80% 100%`); a `transition`, so it reverses on blur | 0.35s `--spring`. Apply only on `:hover` inside `@media (hover: hover)` and on `:focus-visible` |

### Hat motion per state

Every state has its own hat motion, so the states read differently at a glance even without looking at the eyes. The old generic hat tip is no longer a state motion; it stays only as the hover/focus interaction (last row above).

Two nested groups keep the motions from fighting: `.hat-tip` (outer, hover/focus transition) and `.hat-g` (inner, per-state animation, origin `50% 100%`, `transform-box: fill-box`). The hat is drawn after (in front of) the face screen, so it can cover the eyes. The motion is chosen by `data-motion` on the face SVG; when `data-motion` is absent it follows `data-expr` (neutral = idle, focused = thinking, happy = pass, confused = fail, sleepy = sleepy, determined = retry). `running` is only reachable with an explicit `data-motion="running"`.

| state (`data-motion`) | hat does | keyframes | duration, easing |
|---|---|---|---|
| idle (neutral) | slow settle wobble | `hat-settle`: 0% / 100% `rotate(-3deg)`, 50% `rotate(3deg)` | 6.4s, `ease-in-out`, infinite |
| thinking (focused) | tilts to one side, then the other, in sync with the eye scan; the notch antenna blinks amber | `hat-tilt`: 0-18% `rotate(9deg) translateX(2px)`, 45-62% `rotate(-9deg) translateX(-2px)`, 88-100% back to the first pose. `antenna-blink` on an amber copy of the antenna tip: opacity .15 to 1 and `scale(1)` to `scale(1.25)`, two blinks per loop | both 2.4s, `ease-in-out`, infinite (same period as `scan`) |
| running | steady small nod, in rhythm with the wheel micro-roll and body bob | `hat-nod`: 0% / 50% / 100% `translateY(0) rotate(0)`, 25% `translateY(3px) rotate(4deg)`, 75% `translateY(3px) rotate(-4deg)`. On the face-only SVG there is no wheel; the nod still runs | 3.2s, `ease-in-out`, infinite (same period as `roll` and `bob`) |
| pass (happy) | pops up 30px, quarter spin in the air, lands with a small squash and a tiny rebound; chest turns green | `hat-pop`: 0-50% rest, 58% `translateY(2px) scale(1.06,.9)` (wind-up), 68% `translateY(-30px) scale(.97,1.05)`, 78% `translateY(-32px) rotate(90deg)`, 88% `translateY(0) rotate(0) scale(1.1,.82)` (squash), 93% `translateY(-5px) scale(.97,1.05)`, 100% rest | 3.6s `--spring` in the demo loop; once on the site |
| fail (confused) | slumps down over the eyes and holds, then he pushes it back up; chest turns red | `hat-slump`: 0-8% rest, 26-52% `translateY(34px) rotate(-5deg)` (44px on the face-only SVG), 60% about 28px (22px on the body), 68% `translateY(-3px) rotate(1deg)`, 76-100% rest. Full body: the gripper arm does `arm-nudge`: 0-50% `rotate(0)`, 60% `rotate(118deg)` about the shoulder, 68% `rotate(108deg)`, 80-100% `rotate(0)`. Face-only: the hat's own nudge back up stands in for the arm | 4.8s demo loop, once on the site. Hat `ease-in-out`, arm `--spring` |
| retry (determined) | quick brim tug down and back | `hat-tug`: 0-62% rest, 70% `translateY(7px)` (8px on the face-only SVG) `rotate(2deg) scale(1.02,.95)`, 76% `translateY(-1px)`, 82% rest | 3s `--spring` demo loop; once on the site |
| sleepy | slowly slides forward over the eyes, holds, slides back | `hat-slide`: 0-10% rest, 60-85% `translateY(30px) rotate(3deg)` (40px on the face-only SVG), 100% rest | 8s, `ease-in-out`, infinite |

Distances: the full-body figure uses the smaller translate, the face-only SVG the larger one, because the face screen is scaled differently; the hat must cover the eyes in both. All of it is `transform` and `opacity` only. "Once on the site" means `animation-iteration-count: 1` for pass, fail and retry (the demo page loops them so they can be reviewed); idle, thinking, running and sleepy loop.

Loops (bob, blink, scan, ring, and the looping hat motions: settle, tilt, nod, slide) run only while visible. Keep them to the one or two foremans on screen; the small inline mascot (header, favicon-size spots) has no loops, only the chest and expression change, and its hat stays at rest apart from the hover/focus tip.

### prefers-reduced-motion: reduce

```
@media (prefers-reduced-motion: reduce) {
  .foreman, .foreman * { animation: none !important; transition: none !important; }
}
```

All motion is off: no bob, roll, blink, scan, ring pulse, hop, droop, retry, no per-state hat motion (settle, tilt, nod, pop, slump, tug, slide), no antenna blink, no arm nudge, no hat tip, and no expression or chest transitions. In every state the hat is static in its resting position (no transform, so it is never left slumped over the eyes or mid-spin), and the antenna tip copy stays hidden or at rest. State stays visible because it lives in static attributes: the chosen expression's eye shape, the chest colour, the check or x, and the ring drawn at rest. `web/style.css` already has a `prefers-reduced-motion` rule for `.mark-run`, `.dot` and `.btn`; the mascot CSS adds its own block. A test emulates `reduce` and asserts `getAnimations()` is empty on the mascot and that `data-expr` / `data-chest` still render.

### 390 px behavior

- The large hero foreman (docs page, `#/` empty state) scales with its container: `width: min(100%, 200px)` at 390 px (about 260 px on desktop). It sits above the text, centred, not beside it.
- Small mascots (run card, leaderboard heading, `#ranking-empty`) are 28 to 40 px and stay beside their heading or sentence. The page header already wraps under 700 px. The `Runs` drawer toggle and nav stay reachable, and the page must not scroll sideways (page `scrollWidth` <= 390).
- No mascot is allowed to push a result below the fold on a run page. At 390 px the run page shows one 40 px foreman, inline at the start of the run title and without motion (56 px on desktop); only the empty and error views, which have nothing else to show, may use a larger one.
- Each state's hat motion must still read at 390 px wide, where the large hero is about 200 px: tilt (thinking), nod (running), pop with spin (pass), slump over the eyes (fail), brim tug (retry) and slide (sleepy) all move the hat by at least 3 px and are visible at that size; they stay inside the figure's box so nothing overflows (the pass pop rises 30px in SVG units, so leave headroom above the hat in the hero container). The 28 px and 40 px mascots do not play per-state hat motion.
- Touch has no hover: the hat tip is hover/focus only, so it never gates anything. The per-state hat motions are not hover-gated and play on touch, subject to reduced motion.

## Rules

- The mascot is decoration plus state. Every state it shows is also in text or an existing badge, and the SVG has `role="img"` and an `aria-label` that names the state (`foreman, running`), or `aria-hidden="true"` where the text next to it says the same.
- Do not change existing ids, copy or behavior (`#preview-banner`, `#no-runs`, `Loading…`, `No run <id>`, and so on). The mascot is added beside them.
- Keep the preview banner untouched and above any hero.
- No third-party requests; assets are same-origin.
