<img src="web/mascot/pose-front.png" width="120" alt="">

# robocoder

AI coding agents write the code that drives a robot. robocoder runs that code in the MuJoCo physics simulator and shows the agent what happened. The agent fixes its code and tries again until the robot passes the task or the attempts run out.

![A gripper lifts a box over a wall](docs/pick_place.gif)

## Quickstart

You need git, Python 3.12 or newer, and a browser. No GPU is needed. On macOS nothing else is needed. On Debian or Ubuntu, also install the graphics libraries and [bubblewrap](https://github.com/containers/bubblewrap), which isolates the agents and their code:

```bash
sudo apt-get install bubblewrap libegl1 libegl-mesa0 libgl1 libgl1-mesa-dri libopengl0
```

1. **Clone.**

   ```bash
   git clone https://github.com/jdoseph/robocoder.git
   cd robocoder
   ```

2. **Install.**

   ```bash
   python3.12 -m venv .venv
   .venv/bin/pip install --upgrade pip
   .venv/bin/pip install -r requirements.lock
   .venv/bin/pip install -e . --no-deps
   ```

3. **Start the web app.** Leave this running and open <http://127.0.0.1:8000/web/index.html>.

   ```bash
   .venv/bin/robocoder serve
   ```

4. **Try the demo.** Press **Try a demo**, then **Try a demo** again on the next page. It needs no account or API key. The demo controller does nothing, so it fails the task. That is expected: it shows you what a run looks like.

5. **Run your first task with an agent.** Press **New run** and choose `cartpole_balance`, the easiest task. Then choose who writes the code:
   - A model of Anthropic, OpenAI, Google Gemini, xAI (Grok), Mistral, DeepSeek, Groq or OpenRouter: pick the provider, then choose a model and enter your API key.
   - OpenRouter without copying a key: press **Connect OpenRouter** and sign in there. The key is saved in two halves: one in your macOS Keychain, one in `~/.config/robocoder/openrouter.json`, a file only you can read. One half alone is useless. On Linux your system keyring takes the place of the Keychain, if you ran `.venv/bin/pip install keyring` and a keyring such as GNOME Keyring is running. Without a keyring the file holds the whole key. The card says which one is used, and **Disconnect** deletes the key.
   - Claude Code, Codex, Antigravity, Gemini CLI, Cursor or Aider: the page shows which ones are ready on this computer. Pick one. If it is not signed in or not installed, its card says what to do. It runs in a [sandbox](#agent-sandbox) on Linux and macOS, and the page shows whether the sandbox is ready.

   Press **Start run**. This uses your API credit or your plan's quota.

   The run page opens by itself. It shows each attempt, whether it passed, and why it failed. Runs started in the browser have no video yet.

6. **Watch an episode.** Open [this recorded run](http://127.0.0.1:8000/web/index.html?data=/results/archive/public-dev-2026-12-13/index.json#/run/a012a578) while the web app is running, and press play. Claude Code fails the first attempt and passes the second. Press **View code changes** to see what it fixed.

7. **See the leaderboard.** Open <http://127.0.0.1:8000/web/index.html#/leaderboard>. It lists published results only, so it can be empty. Your own browser runs are not added to it.

**If the install fails:** check `python3 --version`. A conda `base` environment often has an older Python. Run `conda deactivate`, install Python 3.12 (`brew install python@3.12` on macOS), delete `.venv` and repeat step 2.

**If Claude Code or another coding agent does not start:** see [Agent sandbox](#agent-sandbox).

**If task previews have no pictures:** robocoder draws them with `MUJOCO_GL=egl` on Linux and `MUJOCO_GL=cgl` on macOS. On macOS, try `MUJOCO_GL=glfw`.

## Agent sandbox

Claude Code, Antigravity and the other command line agents run in a sandbox. They can write only to the folder of the attempt and to their own settings, and they can reach only their own provider. Without a sandbox robocoder refuses to start them. A run with an API key starts no agent program, so it does not need this sandbox.

- **macOS:** robocoder uses `sandbox-exec`, which is part of macOS. There is nothing to install. If it does not start, robocoder is probably running inside another sandbox, for example in a terminal inside Claude Code or Codex. Start `robocoder serve` from the Terminal app. Claude Code, Codex and Antigravity can open your login keychain, because a login can be kept there. They cannot get the key of **Connect OpenRouter** there: the keychain has only one half of it, and the sandbox closes the file with the other half. Gemini CLI does not work in this sandbox yet. The code that an agent writes is not sandboxed this way on macOS yet: it runs in a separate process with an audit hook only.
- **Linux:** install bubblewrap, for example with `sudo apt install bubblewrap`, and restart robocoder. Ubuntu 24.04 and later can block it. `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` allows it until the next restart, but turns off a protection for the whole computer.
- **The agent command was not found:** install the agent, log in, check that it runs in a terminal, then restart robocoder.
- **A proxy is set:** unset `HTTPS_PROXY` and the other proxy variables before you start robocoder. The sandbox needs its own proxy.

[What the sandbox enforces](docs/ARCHITECTURE.md#macos-jail) lists the limits.

## Add a task

In the web app, open **Tasks**, press **Create a task** and describe the goal in plain English. Check the draft, confirm it, and run it like any other task. [docs/TASKGEN.md](docs/TASKGEN.md) has the details.

To add a built-in task in code, make a folder in `robocoder/tasks/` and register it in `robocoder/tasks/__init__.py`. See [which files it needs](docs/ARCHITECTURE.md#components), [the task contract](docs/ARCHITECTURE.md#task) and [task versions](docs/ARCHITECTURE.md#task-versions-and-regrade).

## Add an agent or submit a run

Any coding agent with a command line can be added with one small TOML file. Copy [agents/example.toml.disabled](agents/example.toml.disabled) to `agents/<name>.toml` and see [the adapter docs](docs/ARCHITECTURE.md#adapter-layer). Files for Codex, Gemini, Aider and Cursor are already there. The web app lists only those. Start any other agent with `.venv/bin/robocoder run --agent <name> --task cartpole_balance`.

To share a result, open a pull request with a run made by `robocoder run`. Browser runs cannot be submitted. [docs/SUBMISSIONS.md](docs/SUBMISSIONS.md) has the steps.

## Leaderboard

The leaderboard is a preview until every condition below is met. In a ranked run, a controller that passes is tested again on held-out seeds that the agent never sees. Each ranked result has a tamper-evident record, and `robocoder verify` runs the saved code again to check it. The results are in [LEADERBOARD.md](LEADERBOARD.md), and the rules are in [Scoring integrity](docs/ARCHITECTURE.md#scoring-integrity).

<!-- gate:start (generated by `robocoder leaderboard`; do not edit) -->

> **PREVIEW: this leaderboard is not final. Unmet conditions: Only salted held-out seeds are used (10 of 10 results used public-dev seeds); Every agent x task pair has k>=5 trials (10 of 10 agent x task pairs have fewer than 5 ranking-eligible trials); Every row records model, CLI version, budget and a hash-chained replay (10 of 10 rows lack provenance or a hash chain); robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify).**

- met: Every grader audit passes (robocoder audit) (34/34 audit controllers ok)
- UNMET: Only salted held-out seeds are used (10 of 10 results used public-dev seeds)
- UNMET: Every agent x task pair has k>=5 trials (10 of 10 agent x task pairs have fewer than 5 ranking-eligible trials)
- UNMET: Every row records model, CLI version, budget and a hash-chained replay (10 of 10 rows lack provenance or a hash chain)
- met: Step limits are CPU-time based (shipped in 29daac4)
- UNMET: robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify)

<!-- gate:end -->

## More docs

- [Features](docs/FEATURES.md)
- [Architecture](docs/ARCHITECTURE.md) and [web app](docs/FRONTEND.md)
- [Roadmap](docs/HARNESS_ROADMAP.md)
- [Related work](docs/COMPETITORS.md)
- [Testing and QA](docs/QA.md)
- [What a controller may do](docs/ARCHITECTURE.md#controller)
- Command line: `.venv/bin/robocoder --help`

## License

[MIT](LICENSE)
