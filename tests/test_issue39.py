import json
from unittest import mock

from robocoder import cli


def _run(argv, capsys):
    try:
        rc = cli.main(argv)
    except SystemExit as e:
        rc = e.code
    out = capsys.readouterr()
    return rc, out.out, out.err


def _rundir(tmp_path, *names):
    d = tmp_path / "x_agent_arm_reach"
    for n in names:
        (d / n).mkdir(parents=True)
    return d


def test_heldout_round_passed(tmp_path, capsys):
    d = _rundir(tmp_path, "attempt_1")
    from robocoder import heldout
    real = heldout.resolve_heldout_config
    seen = {}

    def spy(**kw):
        seen.update(kw)
        return real(**kw)

    with mock.patch.object(heldout, "resolve_heldout_config", spy):
        rc, _, err = _run(["leak-audit", str(d), "--heldout-round", "2"], capsys)
    assert seen.get("round_id") == "2", err
    assert rc in (0, 1)


def test_unknown_task_clean_error(tmp_path, capsys):
    d = _rundir(tmp_path, "attempt_1")
    rc, _, err = _run(["leak-audit", str(d), "--task", "nope"], capsys)
    assert rc == 2 and "nope" in err and "Traceback" not in err


def test_non_numeric_dirs_ignored(tmp_path, capsys):
    d = _rundir(tmp_path, "attempt_abc", "attempt_1", "agent_error_x")
    rc, out, err = _run(["leak-audit", str(d), "--task", "arm_reach"], capsys)
    assert rc in (0, 1), err
    assert "attempt_abc" not in out and "agent_error_x" not in out


def test_only_non_numeric_dirs_exit_2(tmp_path, capsys):
    d = _rundir(tmp_path, "attempt_abc")
    rc, _, err = _run(["leak-audit", str(d), "--task", "arm_reach"], capsys)
    assert rc == 2 and "Traceback" not in err


def test_json_file_includes_agent_errors(tmp_path, capsys):
    from pathlib import Path
    cands = [p for p in Path("tests/fixtures/legacy_results").glob("*.json")]
    from robocoder.types import RunResult
    run = None
    for p in cands:
        try:
            run = RunResult.from_json(p.read_text())
            break
        except Exception:
            continue
    assert run is not None, "need a tests/fixtures/legacy_results/*.json fixture"
    from robocoder.types import AgentErrorRecord
    import dataclasses
    fields = {f.name for f in dataclasses.fields(AgentErrorRecord)}
    kw = {f.name: ("x" if f.type in (str, "str") else 0) for f in dataclasses.fields(AgentErrorRecord)
          if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING}
    err = AgentErrorRecord(**{**kw, "attempt": 3, "leak_audit": {"status": "flagged", "findings": []}})
    run = dataclasses.replace(run, agent_errors=[err])
    f = tmp_path / "r.json"
    f.write_text(run.to_json())
    rc, out, _ = _run(["leak-audit", str(f), "--json"], capsys)
    data = json.loads(out)
    assert data["agent_errors"] == {"3": {"status": "flagged", "findings": []}} or data["agent_errors"] == {3: {"status": "flagged", "findings": []}}
