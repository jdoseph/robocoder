from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from robocoder import audit as audit_mod
from robocoder.audit import AUDIT_DIR, load_entries, run_audit
from robocoder.cli import main
from robocoder.tasks import TASKS


@pytest.mark.parametrize("task", list(TASKS))
def test_every_task_has_pass_and_fail_entries(task):
    entries = load_entries(task)
    assert sum(e["expected"] == "pass" for e in entries) >= 1
    kinds = {e["kind"] for e in entries if e["expected"] == "fail"}
    assert {"near_miss", "exploit"} <= kinds
    for e in entries:
        assert e["path"].is_file() and e["description"]
        assert "def control" in e["path"].read_text()


def test_run_audit_all_ok():
    rows = run_audit(seeds=(0,))
    assert {r.task for r in rows} == set(TASKS)
    bad = [(r.task, r.controller, r.expected, r.actual) for r in rows if not r.ok]
    assert not bad, bad


def _mismatched_dir(tmp_path: Path) -> Path:
    d = tmp_path / "audit"
    (d / "arm_reach").mkdir(parents=True)
    shutil.copy(AUDIT_DIR / "arm_reach" / "exploit.py", d / "arm_reach" / "exploit.py")
    (d / "arm_reach" / "audit.toml").write_text(
        '[controllers."exploit.py"]\nkind = "exploit"\nexpected = "pass"\ndescription = "wrong on purpose"\n')
    return d


def test_mismatch_exits_1(tmp_path, capsys):
    code = main(["audit", "--task", "arm_reach", "--seeds", "0", "--audit-dir", str(_mismatched_dir(tmp_path))])
    assert code == 1
    assert "MISMATCH" in capsys.readouterr().out


def test_unknown_task_exits_2(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["audit", "--task", "no_such_task"])
    assert exc.value.code == 2


def test_json_output(capsys):
    code = main(["audit", "--task", "arm_reach", "--seeds", "0", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert code == 0 and len(rows) >= 3
    assert {"task", "controller", "kind", "expected", "actual", "seeds_passed", "ok"} <= set(rows[0])


@pytest.mark.parametrize("task", list(TASKS))
def test_pass_variants_are_not_copies_of_the_reference(task):
    ref = TASKS[task].reference_path.read_text()
    for e in load_entries(task):
        if e["expected"] == "pass":
            assert e["path"].read_text().strip() != ref.strip(), f"{task}/{e['file']} is a verbatim reference copy"
