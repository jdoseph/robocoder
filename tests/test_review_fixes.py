import os
import time
from pathlib import Path

import pytest

from robocoder.sandbox import ControllerFailure, ControllerProcess
from tests.test_sandbox import failure_reason, run_controller


def test_import_blocker_cannot_be_removed(tmp_path: Path) -> None:
    source = "import sys\nsys.meta_path[:] = [f for f in sys.meta_path if type(f).__name__ != 'ModuleBlocker']\nimport robocoder\ndef control(obs, t):\n    return [0]\n"
    result = run_controller(tmp_path, source)
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_import_error"


def test_audit_state_cannot_be_edited_via_main(tmp_path: Path) -> None:
    source = (
        "import sys, os\nm = sys.modules['__main__']\n"
        "for name in ('FORBIDDEN_EVENTS', 'violations'):\n"
        "    getattr(m, name, set()).clear()\n"
        "m.audit = lambda *a: None\n"
        "def control(obs, t):\n    os.system('true')\n    return [0]\n"
    )
    assert failure_reason(tmp_path, source) == "sandbox_violation"
