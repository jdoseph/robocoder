# Related work

The links came from the project owner. I have not checked every claim against the papers, so the pain points below are our reading, not the authors' words.

## Projects

**Code as Policies** (arxiv.org/abs/2209.07753). Language models write Python policies that call perception and control APIs. It showed the idea works. Pain points for us: it is a method, not a harness, so there is no standard way to compare coding agents on it. The code calls high-level primitives instead of commanding actuators.

**Eureka** (eureka-research.github.io). A model writes reward functions, and an evolutionary loop with RL training improves them. The model's output is a reward, not a controller. Every evaluation needs an RL run, so feedback is slow and usually needs a GPU.

**RoboGen** (robogen-ai.github.io). Generates tasks, scenes and training supervision automatically to produce skills. It is about generating data and curricula. It does not rank coding agents.

**GenSim** (gen-sim.github.io). Language models generate simulation task code to broaden training data for manipulation policies. The model produces tasks, and the product is a dataset or a policy.

**RoboCodeX** (proceedings.mlr.press/v235/mu24a.html). A multimodal code-generation model for robot behavior, with tree-structured reasoning about the scene. It is a model and a method with its own evaluation, not a harness other agents plug into.

**CaP-X / CaP-Bench** (capgym.github.io, arxiv.org/abs/2603.22435). The closest project. Over 100 manipulation tasks on LIBERO-PRO, Robosuite and BEHAVIOR, multi-turn interaction, and RL post-training of the coding model. Pain points for us: the tasks sit on large simulators that are heavy to install and run, and its scope includes training models, not only measuring agents.

**SWE-bench** (swebench.com). Not robotics. It is the general pattern we copy: a fixed task set, an automatic pass or fail check, a harness that runs the candidate's output, and a public leaderboard. The lesson is that the check must be hard to game and the environment reproducible.

## Google DeepMind robotics Antigravity plugin

**robotics-antigravity-plugin** ([github.com/google-deepmind/robotics-antigravity-plugin](https://github.com/google-deepmind/robotics-antigravity-plugin)) is Google DeepMind's Apache-2.0 plugin of robotics skills for Google Antigravity. Based on public summaries (we have not cloned the repo to verify exact skill files or whether any eval scripts are included), it lets coding agents write controllers, test them in MuJoCo simulation, and bring up and run the same code on real arms including the SO-101 (as well as YAM and FR3) with multimodal perception and calibration. A community port, [open-robotics-plugin](https://github.com/eust-w/open-robotics-plugin), packages adapted skills for Claude Code, Codex, Gemini CLI, and Cursor. It is an agent workflow plugin, not a comparative benchmark harness.

**Positioning.** That plugin already lets agents write and run SO-101 robot code, so robocoder's edge is not "agents can write robot code" but the trustworthy scoreboard: jailed trials, held-out seeds, k-trial statistics, grader audits, and reproducible replays.

**Planned experiment (C5, [HARNESS_ROADMAP.md](HARNESS_ROADMAP.md)).** Benchmark agents with vs. without the plugin on the same robocoder tasks and seeds, reported on the leaderboard as separate agent configs (such as `agy` vs. `agy + robotics-antigravity-plugin`).

## What makes robocoder stand out

The thesis, from [HARNESS_ROADMAP.md](HARNESS_ROADMAP.md#a2-what-would-make-robocoder-stand-out): general coding harnesses and eval frameworks do not feed simulated physics back to the agent, and robot-coding projects do not publish results you can check. These are judgments scoped to the sources we read, not a survey of everything that exists.

- **A physics-grounded fix loop.** After each attempt the agent gets time series and frames of what the robot did, not only pass or fail. Eureka feeds back training statistics; none of the coding harnesses we read feed back simulated behavior.
- **A leaderboard you can trust.** Held-out seeds, a verifier the agent cannot reach, tamper checks, repeated trials with intervals (pass@1 with a Wilson 95% interval and pass^k, shipped in roadmap item 2), and a published bundle anyone can rerun. Many leaderboards show bare percentages.
- **Whole coding-agent CLIs, head to head, with cost per success.** The unit under test is `claude -p` or `agy -p` with its own tools and loop, as black boxes, on the same physical tasks.
- **A viewer that explains.** Video, metric traces and the controller diff on one timeline, with typed failure reasons.
- **Tasks others can add.** A Harbor-shaped task directory with versioning and re-grading, so tasks outlive any one agent.

Design choices that keep it cheap to run:

- **Low-level control at 50 Hz.** The controller outputs torques or forces every 20 ms from raw state. There are no grasp or move-to primitives.
- **The controller is process-isolated from the simulator.** The check runs in the parent and the controller sees only observations. The limits of this isolation are in ARCHITECTURE.md.
- **CPU only, seconds per evaluation.** Stock MuJoCo, numpy and EGL rendering. An agent gets several feedback rounds and the suite runs on a laptop.

## What we do not have

Their scale: CaP-Bench has over 100 tasks and we have ten built-in tasks in six difficulty tiers. We have no perception, no training loop, no hosted leaderboard beyond the static pages in this repo, and only a small set of committed results (see `LEADERBOARD.md`). The differences above are design choices. They matter only once the suite and the runs exist.
