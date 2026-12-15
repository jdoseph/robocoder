"""The web viewer's chain fixtures agree with robocoder.chain: chainfx verifies in Python, chainbad does not."""
import json
from pathlib import Path

from robocoder.chain import verify_chain

FX = Path(__file__).resolve().parent.parent / "web" / "fixtures"


def _problems(name):
    d = FX / name
    run = json.loads((d / "index.json").read_text())[0]
    run.pop("fixture", None)  # viewer-only marker
    if run["chain"].get("digest_version") is None:
        # fixtures predate digest_version 2 (web/ is not edited here): seal them in memory so only the chain is under test
        from robocoder.chain import DIGEST_VERSION, result_digest
        from robocoder.types import RunResult

        run["chain"] = {**run["chain"], "digest_version": DIGEST_VERSION}
        run["chain"]["result_sha256"] = result_digest(RunResult.from_json(json.dumps(run)))
    return verify_chain(run, d)


def test_chainfx_verifies_in_python():
    assert _problems("chainfx") == []


def test_chainbad_is_broken_in_python_for_the_same_reasons_the_viewer_reports():
    p = "\n".join(_problems("chainbad"))
    assert "attempt 2: replay file sha256 mismatch" in p
    assert "attempt 3: controller code does not match controller_sha256" in p
