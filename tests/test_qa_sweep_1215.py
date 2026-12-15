"""Adversarial QA sweep 2026-12-15 (lane qasweep): strict-xfail repros of reproduced bugs. Each xfail flips to a
failure (XPASS strict) once the bug is fixed, so the fixer removes the marker."""
from dataclasses import replace

import pytest

from robocoder.agents import ScriptedAgent
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult
from robocoder.verify import verify_result


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    d = tmp_path_factory.mktemp("qasweep")
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 2, d / "runs", d / "results", render=False)
    return run, d / "results"


def _forge_ok(run, res, **changes):
    return verify_result(replace(run, **changes), res).ok


def test_baseline_verifies(solved):
    run, res = solved
    assert verify_result(run, res).ok


@pytest.mark.parametrize("field,value", [
    ("total_wall_seconds", 0.001),
    ("attempts_used", 1),
    ("leak_audit", {"flagged": 0}),
    ("stopped_reason", "forged"),
    ("jail", "none"),
])
def test_forged_row_field_is_mismatch(solved, field, value):
    run, res = solved
    assert not _forge_ok(run, res, **{field: value}), f"verify accepts a forged {field}"


@pytest.mark.parametrize("field,value", [("cost_usd", 0.0001), ("input_tokens", 1), ("output_tokens", 1)])
def test_forged_attempt_cost_is_mismatch(solved, field, value):
    run, res = solved
    forged = replace(run, attempts=[replace(a, **{field: value}) if hasattr(a, field) else a for a in run.attempts])
    assert not verify_result(forged, res).ok


def test_swapped_controllers_file_cannot_make_regraded_row_verify(solved, tmp_path, monkeypatch):
    """regrade prefers results/controllers/<stem>.py over the chained controller_code; a swapped file must not launder a
    verdict through regrade + verify."""
    import shutil

    from robocoder import regrade as R
    from robocoder import taskversion

    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    path = next(p for p in dst.glob("*.json") if p.name != "index.json")
    (dst / "controllers").mkdir(exist_ok=True)
    import robocoder.tasks as T
    good = (__import__('pathlib').Path(T.__file__).parent / 'cartpole_balance' / 'reference_controller.py').read_text()
    (dst / "controllers" / f"{path.stem}.py").write_text(good)
    real = taskversion.task_hash
    fake = lambda t: real(t) + "-v2"  # noqa: E731
    monkeypatch.setattr(R, "task_hash", fake)
    monkeypatch.setattr(taskversion, "task_hash", fake)
    R.regrade_results(dst, out=open("/dev/null", "w"))
    new = RunResult.from_json(path.read_text())
    print("solved after regrade:", new.solved, new.score)
    if new.solved:
        assert not verify_result(new, dst).ok


# ---- redaction holes (scrub_tree) -------------------------------------------------------------------------------
SECRET = "hunter2-supersecret-value"


@pytest.mark.xfail(strict=True, reason="#103 QA sweep: redact_obj rewrites values only, so a secret used as a JSON key survives scrub_tree")
def test_scrub_tree_redacts_secret_json_keys(tmp_path):
    import json

    from robocoder.redact import scrub_tree

    (tmp_path / "out.json").write_text(json.dumps({SECRET: "x"}))
    scrub_tree(tmp_path, [SECRET])
    assert SECRET not in (tmp_path / "out.json").read_text()


@pytest.mark.xfail(strict=True, reason="#104 QA sweep: an oversized file is neither redacted nor reported as dropped")
def test_scrub_tree_oversized_file_is_not_left_with_secret(tmp_path):
    from robocoder import redact

    big = tmp_path / "big.log"
    big.write_bytes(b"A" * (redact.MAX_SCRUB_BYTES + 10) + SECRET.encode())
    dropped: list = []
    redact.scrub_tree(tmp_path, [SECRET], dropped)
    assert not big.exists() or dropped, "file kept with its secret and not reported"


@pytest.mark.xfail(strict=True, reason="#104 QA sweep: a small .gz inflating past the cap keeps its secret and is not reported")
def test_scrub_tree_gzip_bomb_with_secret(tmp_path):
    import gzip

    from robocoder import redact

    p = tmp_path / "bomb.gz"
    p.write_bytes(gzip.compress(b"A" * (redact.MAX_SCRUB_BYTES + 10) + SECRET.encode()))
    dropped: list = []
    redact.scrub_tree(tmp_path, [SECRET], dropped)
    if p.exists():
        assert SECRET.encode() not in gzip.decompress(p.read_bytes()) or dropped


# ---- verify trusts the bundle's seed list ------------------------------------------------------------------------
def test_verify_rejects_bundle_with_fewer_than_the_official_seeds(solved, tmp_path):
    import gzip
    import json
    import shutil

    from robocoder import chain, loop

    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    assert verify_result(run, dst).ok
    # forger: drop seeds 1,2 from every bundle and re-chain the hashes (sha256 is unkeyed)
    prev = chain.genesis(run.run_id, run.task_hash)
    entries = []
    for e in run.chain["attempts"]:
        f = dst / e["replay_file"]
        b = json.loads(gzip.decompress(f.read_bytes()))
        b["seeds"] = {k: v for k, v in b["seeds"].items() if int(k) == 0}
        b["report"]["seeds"] = [s for s in b["report"]["seeds"] if s["seed"] == 0]
        blob = chain.encode_bundle(b)
        f.write_bytes(blob)
        e2 = dict(e, report_sha256=chain.sha256_hex(chain.canonical(b["report"])), replay_sha256=chain.sha256_hex(blob), prev=prev)
        e2["hash"] = chain.attempt_hash(prev, e2["attempt"], e2["controller_sha256"], e2["report_sha256"], e2["heldout_report_sha256"], e2["replay_sha256"])
        prev = e2["hash"]
        entries.append(e2)
    forged = replace(run, chain={**run.chain, "attempts": entries, "head": prev})
    forged = replace(forged, chain={**forged.chain, "result_sha256": chain.result_digest(forged)})
    rep = verify_result(forged, dst)
    assert loop.SEEDS == [0, 1, 2]
    assert not rep.ok, f"verified with {rep.seeds_replayed} replayed seeds"


def test_recomputed_digest_does_not_hide_attempts_used_mismatch(solved):
    """A forger who re-seals result_sha256 is still caught by the cross-check attempts_used == len(attempts)."""
    from robocoder import chain

    run, res = solved
    forged = replace(run, attempts_used=1)
    forged = replace(forged, chain={**forged.chain, "result_sha256": chain.result_digest(forged)})
    rep = verify_result(forged, res)
    assert not rep.ok and any("attempts_used" in p for p in rep.problems)


def test_forged_agent_error_cost_is_mismatch(solved):
    from robocoder.types import AgentErrorRecord

    run, res = solved
    forged = replace(run, agent_errors=[AgentErrorRecord(attempt=1, reason="x", message="", agent_seconds=0.0, cost_usd=0.0)])
    assert not verify_result(forged, res).ok


def test_secret_in_agent_error_message_still_verifies_after_save(solved, tmp_path):
    """save_result redacts the JSON; the sealed digest must match the redacted row, not the in-memory one."""
    import shutil

    from robocoder import chain
    from robocoder.loop import save_result
    from robocoder.types import AgentErrorRecord

    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    for old in dst.glob("*.json"):
        old.unlink()
    r = replace(run, agent_errors=[AgentErrorRecord(attempt=1, reason="x", message="boom hunter2-supersecret-value", agent_seconds=0.0)])
    r = replace(r, chain={**r.chain, "result_sha256": chain.result_digest(r)})
    path = save_result(r, "", dst, ["hunter2-supersecret-value"])
    assert "hunter2" not in path.read_text()
    saved = RunResult.from_json(path.read_text())
    assert verify_result(saved, dst, replay=False).ok


def test_regraded_path_rejects_subset_seed_bundle_note():
    from robocoder import verify
    import inspect
    assert "loop.SEEDS" in inspect.getsource(verify._replay_regraded)


def test_nan_cost_does_not_crash_digest(solved):
    from robocoder import chain

    run, _ = solved
    r = replace(run, attempts=[replace(a, cost_usd=float("nan")) for a in run.attempts])
    assert chain.result_digest(r) == chain.result_digest(replace(run, attempts=[replace(a, cost_usd=None) for a in run.attempts]))
