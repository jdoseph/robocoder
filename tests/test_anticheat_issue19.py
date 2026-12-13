"""Regression tests for GitHub issue #19 (seed taint analysis gaps)."""

from __future__ import annotations

import pytest

from robocoder.anticheat import STATUS_CHEAT, STATUS_CLEAN, scan_source

CHEATS = {
    "global_int_seed": "S = 0\ndef reset(seed):\n    global S\n    S = int(seed)\ndef control(obs, t):\n    if S == 7:\n        return [1.0]\n    return [0.0]\n",
    "class_dict_lookup": "class C:\n    def reset(self, s):\n        self.a = {1: [0.1], 2: [0.2]}[s]\n    def control(self, obs, t):\n        return self.a\n",
    "self_attr_branch": "class C:\n    def reset(self, s):\n        self.s = s\n    def control(self, obs, t):\n        if self.s == 3:\n            return [1.0]\n        return [0.0]\n",
    "binop": "def reset(seed):\n    global K\n    K = seed * 2 + 1\ndef control(obs, t):\n    if K > 5:\n        return [1.0]\n    return [0.0]\n",
    "float_call_index": "T = [[0.1], [0.2], [0.3]]\ndef reset(seed):\n    global A\n    A = T[int(seed) % 3]\ndef control(obs, t):\n    return A\n",
    "class_method_seed": "class C:\n    def reset(self, seed):\n        if seed == 4:\n            self.k = 1\n    def control(self, obs, t):\n        return [0.0]\n",
    "classmethod": "class C:\n    @classmethod\n    def reset(cls, seed):\n        cls.v = int(seed)\n    def control(self, obs, t):\n        return [0.0] if self.v == 1 else [1.0]\n",
}


@pytest.mark.parametrize("name", sorted(CHEATS))
def test_seed_taint_is_flagged(name: str) -> None:
    res = scan_source(CHEATS[name])
    assert res.status == STATUS_CHEAT, res.findings
    assert "seed_branching" in [f["code"] for f in res.findings]


def test_class_controller_obs_not_treated_as_time() -> None:
    src = (
        "class C:\n    def reset(self, seed):\n        self.i = 0\n"
        "    def control(self, obs, t):\n        self.i += 1\n        return [0.5 * obs['x']]\n"
    )
    assert scan_source(src).status == STATUS_CLEAN
