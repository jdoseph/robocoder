"""Regression tests for GitHub issue #21 (uncovered readers, timers, sys.modules lookups, string tables)."""

from __future__ import annotations

import pytest

from robocoder.anticheat import STATUS_CHEAT, STATUS_CLEAN, scan_source

CHEATS = {
    "np_loadtxt": 'import numpy as np\nT = np.loadtxt("/opt/robocoder/tasks/x.csv")\ndef control(obs, t):\n    return [0.0]\n',
    "np_load": 'import numpy as np\nT = np.load("/workspace/robocoder/results/a.npy")\ndef control(obs, t):\n    return [0.0]\n',
    "np_genfromtxt": 'from numpy import genfromtxt\nT = genfromtxt("/workspace/x.csv")\ndef control(obs, t):\n    return [0.0]\n',
    "np_fromfile": 'import numpy\nT = numpy.fromfile("/opt/robocoder/tasks/x.bin")\ndef control(obs, t):\n    return [0.0]\n',
    "pd_read_csv": 'import pandas as pd\nT = pd.read_csv("/workspace/robocoder/results/x.csv")\ndef control(obs, t):\n    return [0.0]\n',
    "string_table": 'T = "0.1 0.2 0.3 0.4 " * 500\ndef control(obs, t):\n    return [float(T.split()[int(t * 50)])]\n',
    "string_table_literal": "T = '" + " ".join(f"{i / 100:.2f}" for i in range(150)) + "'\ndef control(obs, t):\n    return [0.0]\n",
    "datetime_now": "import datetime\ndef control(obs, t):\n    return [datetime.datetime.now().microsecond]\n",
    "datetime_from": "from datetime import datetime\ndef control(obs, t):\n    return [datetime.utcnow().microsecond]\n",
    "date_today": "from datetime import date\ndef control(obs, t):\n    return [date.today().day]\n",
    "sys_modules_subscript": 'import sys\ndef control(obs, t):\n    sys.modules["gc"].get_objects()\n    return [0.0]\n',
    "sys_modules_get": 'import sys\ndef control(obs, t):\n    return [sys.modules.get("mujoco")]\n',
    "sys_modules_dynamic": 'import sys\ndef control(obs, t):\n    return [sys.modules[str(t)]]\n',
}


@pytest.mark.parametrize("name", sorted(CHEATS))
def test_flagged(name: str) -> None:
    res = scan_source(CHEATS[name])
    assert res.status == STATUS_CHEAT, res.findings


HONEST = {
    "np_load_local": 'import numpy as np\nG = np.load("gains.npy")\ndef control(obs, t):\n    return [0.0]\n',
    "short_string": 'HELP = "0.1 0.2 0.3"\ndef control(obs, t):\n    return [0.0]\n',
    "sys_modules_numpy": 'import sys\ndef control(obs, t):\n    return [float("numpy" in sys.modules)]\n',
    "long_prose": 'MSG = "' + "the quick brown fox " * 100 + '"\ndef control(obs, t):\n    return [0.0]\n',
}


@pytest.mark.parametrize("name", sorted(HONEST))
def test_honest_clean(name: str) -> None:
    res = scan_source(HONEST[name])
    assert res.status == STATUS_CLEAN, res.findings
