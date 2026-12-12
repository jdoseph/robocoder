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

## What robocoder does differently

- **It benchmarks whole coding-agent CLIs as black boxes.** The unit under test is `claude -p` or `agy -p` with its own tools and loop, not a model behind a fixed prompt. We measure the agent as someone would use it.
- **Low-level control at 50 Hz.** The controller outputs torques or forces every 20 ms from raw state. There are no grasp or move-to primitives to lean on.
- **The controller is process-isolated from the simulator.** The check runs in the parent and the controller sees only observations, so it cannot edit the predicate or read simulator state. The limits of this isolation are in ARCHITECTURE.md.
- **CPU only.** No GPU and no large simulator install: stock MuJoCo, numpy, and EGL rendering.
- **Seconds per evaluation.** An episode takes a second or two of wall time, so an agent gets several feedback rounds and the suite runs on a laptop.

## What we do not have

Their scale: CaP-Bench has over 100 tasks and we have two. We have no perception, no training loop, no hosted leaderboard, and no published results yet. The differences above are design choices. They matter only once the suite and the runs exist.
