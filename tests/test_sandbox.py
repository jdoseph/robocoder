from pathlib import Path

import pytest

from robocoder.sandbox import ControllerFailure, ControllerProcess, isolation_mode


def run_controller(tmp_path: Path, source: str, action_dim: int = 1, steps: int = 3) -> ControllerFailure | list[float]:
    path = tmp_path / "controller.py"
    path.write_text(source)
    try:
        with ControllerProcess(path, action_dim, wall_limit=20.0) as proc:
            proc.reset(0)
            action: list[float] = []
            for k in range(steps):
                action = proc.step({"x": 1.0, "v": [1.0, 2.0]}, k * 0.02)
            return action
    except ControllerFailure as failure:
        return failure


def failure_reason(tmp_path: Path, source: str, **kwargs: int) -> str:
    result = run_controller(tmp_path, source, **kwargs)
    assert isinstance(result, ControllerFailure), f"expected a failure, got action {result}"
    return result.reason


def test_valid_controller_returns_action(tmp_path: Path) -> None:
    source = "import math\nimport numpy as np\ndef control(obs, t):\n    return [obs['x'] + float(np.sum(obs['v']))]\n"
    assert run_controller(tmp_path, source) == [4.0]


def test_reset_hook_and_module_state(tmp_path: Path) -> None:
    source = "n = 0\ndef reset(seed):\n    global n\n    n = 10 + seed\ndef control(obs, t):\n    global n\n    n += 1\n    return [n]\n"
    assert run_controller(tmp_path, source, steps=3) == [13.0]


def test_numpy_array_action_is_accepted(tmp_path: Path) -> None:
    assert run_controller(tmp_path, "import numpy as np\ndef control(obs, t):\n    return np.array([0.5, 1.5])\n", 2) == [0.5, 1.5]


def test_infinite_loop_is_step_timeout(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "def control(obs, t):\n    while True:\n        pass\n") == "step_timeout"


def test_memory_hog_is_memory_limit(tmp_path: Path) -> None:
    source = "def control(obs, t):\n    return [len(bytearray(2 * 1024**3))]\n"
    assert failure_reason(tmp_path, source) == "memory_limit"


def test_mujoco_import_is_blocked(tmp_path: Path) -> None:
    result = run_controller(tmp_path, "import mujoco\ndef control(obs, t):\n    return [0]\n")
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_import_error"
    assert "not allowed" in result.message


def test_robocoder_import_is_blocked(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "import robocoder.types\ndef control(obs, t):\n    return [0]\n") == "controller_import_error"


@pytest.mark.parametrize(
    "body",
    [
        "import socket\n    socket.socket().connect(('127.0.0.1', 9))",
        "import os\n    os.system('true')",
        "import subprocess\n    subprocess.Popen(['true'])",
        "import os\n    os.fork()",
    ],
)
def test_forbidden_operations_are_sandbox_violations(tmp_path: Path, body: str) -> None:
    assert failure_reason(tmp_path, f"def control(obs, t):\n    {body}\n    return [0]\n") == "sandbox_violation"


def test_swallowed_violation_is_still_reported(tmp_path: Path) -> None:
    source = "import os\ndef control(obs, t):\n    try:\n        os.system('true')\n    except BaseException:\n        pass\n    return [0]\n"
    assert failure_reason(tmp_path, source) == "sandbox_violation"


def test_print_does_not_break_protocol(tmp_path: Path) -> None:
    source = "import sys\ndef control(obs, t):\n    print('hello')\n    sys.stdout.write('{\"ok\": false}\\n')\n    return [2.0]\n"
    assert run_controller(tmp_path, source) == [2.0]


@pytest.mark.parametrize(
    "returned",
    ["[0.0, 1.0]", "[]", "[float('nan')]", "[float('inf')]", "['a']", "None", "[True]", "{'a': 1}"],
)
def test_bad_actions(tmp_path: Path, returned: str) -> None:
    assert failure_reason(tmp_path, f"def control(obs, t):\n    return {returned}\n") == "bad_action"


def test_syntax_error_is_import_error(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "def control(obs, t)\n    return [0]\n") == "controller_import_error"


def test_missing_control_function_is_import_error(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "x = 1\n") == "controller_import_error"


def test_exception_reports_traceback_tail(tmp_path: Path) -> None:
    result = run_controller(tmp_path, "def control(obs, t):\n    return [1 / 0]\n")
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_exception"
    assert "ZeroDivisionError" in result.message
    assert "ZeroDivisionError" in result.traceback_tail
    assert "controller.py" in result.traceback_tail


def test_isolation_mode_is_reported() -> None:
    assert isolation_mode() in {"bwrap+audit_hook", "unshare+audit_hook", "audit_hook"}


def test_relative_controller_path_resolves(tmp_path, monkeypatch):
    from robocoder.episode import evaluate
    from robocoder.tasks import get_task

    task = get_task("arm_reach")
    ref = Path(__file__).resolve().parents[1] / "robocoder" / "tasks" / "arm_reach" / "reference_controller.py"
    (tmp_path / "controller.py").write_text(ref.read_text())
    monkeypatch.chdir(tmp_path)
    report = evaluate(task, Path("controller.py"), seeds=[0], out_dir=tmp_path / "out", render=False)
    assert report.passed
