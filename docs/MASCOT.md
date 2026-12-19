# Mascot: foreman

Status: planned. The kit exists; the site does not use it yet. Placement and test plan: `INTEGRATION.md` in the kit (`/workspace/robocoder-spec/mascot/INTEGRATION.md`).

## Who foreman is

Foreman is the site foreman of the robot workshop: a white capsule robot with a dark face screen and amber pill eyes, a terracotta-orange hard hat with a notch antenna, one wheel, and a graphite gripper arm with orange joint rings. It stands for the loop robocoder runs: write the controller, run it in simulation, read the result, fix it, repeat.

Joseph Do picked the design on 2026-12-19. The tone is serious, clean and premium. The default face is focused but friendly. Foreman never jokes at the user's expense: a fail is "oops, try again", not mockery. It appears next to real state (a run is running, passed, failed) and never replaces text. Every state is also written in words.

## Assets

The kit lives in `/workspace/robocoder-spec/mascot/`, outside this repo. **The assets are not in the repo yet; Neon adds them together with the code** (slice 1 of `INTEGRATION.md`). Do not commit the kit before then.

| file | use |
|---|---|
| `reference-foreman.jpg` | the picked design; reference only, not shipped |
| `foreman-default.png`, `expr-neutral.png` | default render (the same image) |
| `expr-focused.png`, `expr-happy.png`, `expr-confused.png`, `expr-sleepy.png`, `expr-determined.png` | the other five expressions |
| `chest-pass.png`, `chest-running.png`, `chest-fail.png` | chest light states |
| `pose-front.png`, `pose-three-quarter.png`, `pose-waving.png`, `pose-cube.png` | full-body poses for docs, README and the hero |
| `favicon-512.png`, `favicon-32.png`, `favicon-16.png` | head icon |
| `face.html` | the live SVG face: 6 expressions, blink, thinking scan, chest states, in pure HTML/CSS/SVG |
| `INTEGRATION.md` | slice brief for Neon |
| `gen/` | drafts and rejected variants; not part of the kit, never ship |

The site uses the SVG face (`face.html`), not the PNGs, for anything animated or small. PNGs are for the hero pose, README and docs, and the favicon. `face.html` has an inline `<style>` block; `robocoder serve` sends `style-src 'self'`, so that CSS must move into a linked `.css` file. No inline styles or scripts anywhere.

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

Principles: springy but subtle, never in the way of reading results. Easing is `cubic-bezier(.34,1.56,.64,1)` (`--spring`) for movement and `ease-in-out` for loops. Only `transform` and `opacity` are animated (SVG elements use `transform-box: fill-box; transform-origin: center`). Plain CSS keyframes and transitions; no JS animation, no animation library. State changes are one attribute write (`data-expr` / `data-chest`), and CSS does the rest.

| motion | trigger | keyframes | duration, easing |
|---|---|---|---|
| idle bob with wheel micro-roll | whole-body figure, idle | `bob`: 0% / 100% `translateY(0)`, 50% `translateY(-3px)`. The wheel does `roll`: 0% `rotate(0)`, 50% `rotate(6deg)`, 100% `rotate(0)` | 4s, `ease-in-out`, infinite |
| blink | neutral and determined | `blink`: 0%, 92%, 100% `scaleY(1)`; 95% `scaleY(.08)` on the eyes | 4.2s, `ease-in-out`, infinite |
| thinking eye-scan | `data-expr="focused"` while an episode runs | `scan` on the eye group: 0-18% `translateX(-14px)`, 45-62% `translateX(14px)`, 88-100% `translateX(-14px)` (SVG units) | 2.4s, `ease-in-out`, infinite. Chest ring: `ring` 0% `scale(.7)` opacity .9, 100% `scale(1.8)` opacity 0, 1.4s `ease-out`, infinite |
| expression change | any `data-expr` change | eyes `transform` and `opacity` transition | .28s transform with `--spring`; .2s opacity `ease` |
| happy hop, chest turns green | pass | `hop`: 0% `translateY(0)`, 35% `translateY(-10px) scale(1.02, .98)`, 65% `translateY(0) scale(.98, 1.02)`, 100% `translateY(0)`. Chest fill goes green with the check fading in | 0.6s `--spring`, once. Chest fill .3s `ease` |
| sad droop, chest turns red | fail | `droop`: 0% `translateY(0)`, 100% `translateY(3px) rotate(-2deg)` held (`forwards`); hat tilts with it. Chest red with the x | 0.45s `--spring`, once, then holds until the state changes |
| determined retry | next attempt begins after a fail | `retry`: 0% `translateY(3px) rotate(-2deg)` (the droop), 40% `translateY(-4px)`, 100% `translateY(0) rotate(0)`; a short nod, then back to the scan | 0.5s `--spring`, once |
| hat tip | hover or keyboard focus on the mascot (when it is interactive or sits inside a link) | `tip`: 0% `rotate(0)`, 50% `rotate(-8deg) translateY(-3px)`, 100% `rotate(-6deg) translateY(-2px)` on the hat group, origin at the hat's right edge; reverses on blur | 0.3s `--spring`. Apply on `:hover` inside `@media (hover: hover)` and on `:focus-visible` |

Loops (bob, blink, scan, ring) run only while visible. Keep them to the one or two foremans on screen; the small inline mascot (header, favicon-size spots) has no loops, only the chest and expression change.

### prefers-reduced-motion: reduce

```
@media (prefers-reduced-motion: reduce) {
  .foreman, .foreman * { animation: none !important; transition: none !important; }
}
```

All motion is off: no bob, roll, blink, scan, ring pulse, hop, droop, retry or hat tip, and no expression or chest transitions. State stays visible because it lives in static attributes: the chosen expression's eye shape, the chest colour, the check or x, and the ring drawn at rest. `web/style.css` already has a `prefers-reduced-motion` rule for `.mark-run`, `.dot` and `.btn`; the mascot CSS adds its own block. A test emulates `reduce` and asserts `getAnimations()` is empty on the mascot and that `data-expr` / `data-chest` still render.

### 390 px behavior

- The large hero foreman (docs page, `#/` empty state) scales with its container: `width: min(100%, 200px)` at 390 px (about 260 px on desktop). It sits above the text, centred, not beside it.
- Small mascots (header, loading) are fixed at 28 px high and keep their place in the header, which already wraps under 700 px. The `Runs` drawer toggle and nav stay reachable, and the page must not scroll sideways (page `scrollWidth` <= 390).
- No mascot is allowed to push a result below the fold on a run page. At 390 px the run page shows no foreman larger than the 28 px header one except in the empty and error views, which have nothing else to show.
- Touch has no hover: the hat tip is hover/focus only, so it never gates anything. Loops stay on, subject to reduced motion.

## Rules

- The mascot is decoration plus state. Every state it shows is also in text or an existing badge, and the SVG has `role="img"` and an `aria-label` that names the state (`foreman, running`), or `aria-hidden="true"` where the text next to it says the same.
- Do not change existing ids, copy or behavior (`#preview-banner`, `#no-runs`, `Loading…`, `No run <id>`, and so on). The mascot is added beside them.
- Keep the preview banner untouched and above any hero.
- No third-party requests; assets are same-origin.
