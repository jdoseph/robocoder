"""#97: the spec gate rejects randomize ranges the rig's own reference controller cannot pass."""
import json

import pytest

from robocoder.spec import CustomTaskSpec, SpecError, validate_gate

ARM = {"rig": "arm_reach", "goal": "reach", "target": [0.5, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0}


def spec(ranges):
    return CustomTaskSpec.from_json(json.dumps({**ARM, "randomize": {"ranges": ranges}}))


def test_gate_rejects_ranges_the_reference_fails():
    with pytest.raises(SpecError, match="reference controller fails"):
        validate_gate(spec({"latency_steps": [2, 2], "actuator_gain_scale": [2.0, 2.0]}))


def test_gate_accepts_mild_ranges():
    validate_gate(spec({"body_mass_scale": [0.9, 1.1]}))
