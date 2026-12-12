from pathlib import Path

from robocoder.episode import evaluate, report_markdown
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, EpisodeReport, RunResult, SeedResult


def make_report() -> EpisodeReport:
    return EpisodeReport(
        task="cartpole_balance",
        controller_sha256="ab" * 32,
        passed=False,
        seeds=[
            SeedResult(0, True, None, "pole stayed up", {"max_angle": 0.2}, 10.0, 500),
            SeedResult(
                1, False, "pole_fell", "pole angle reached 0.41 rad at t=1.84 s (limit 0.35)", {"max_angle": 0.41},
                1.84, 92, traceback_tail="Traceback...\nValueError: boom", frames=["/x/frame_0000.png"],
                contact_sheet="/x/contact_sheet.png", gif=None, render_error=None,
            ),
        ],
        wall_seconds=1.5,
        isolation="audit_hook",
    )


def test_episode_report_json_round_trip() -> None:
    report = make_report()
    assert EpisodeReport.from_json(report.to_json()) == report


def test_run_result_json_round_trip() -> None:
    run = RunResult(
        "scripted", "default", "arm_reach", False, 1, [AttemptRecord(1, False, ["timeout"], 0.1, 2.0)], 3.0,
        "2026-01-01T00:00:00+00:00", "0.1.0", None,
    )
    assert RunResult.from_json(run.to_json()) == run


def test_markdown_has_table_and_messages() -> None:
    md = report_markdown(make_report())
    assert "FAILED (1/2 seeds)" in md
    assert "| 0 | pass | - | 10.00 |" in md
    assert "| 1 | FAIL | pole_fell | 1.84 |" in md
    assert "pole angle reached 0.41 rad at t=1.84 s (limit 0.35)" in md
    assert "ValueError: boom" in md
    assert "/x/frame_0000.png" in md


def test_evaluate_renders_frames_and_writes_report(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    report = evaluate(task, task.reference_path, [0], tmp_path)
    seed = report.seeds[0]
    assert seed.render_error is None
    assert len(seed.frames) == 6
    assert all(Path(f).stat().st_size > 0 for f in seed.frames)
    assert seed.contact_sheet and Path(seed.contact_sheet).stat().st_size > 0
    assert seed.gif and Path(seed.gif).read_bytes().startswith(b"GIF8")
    assert EpisodeReport.from_json((tmp_path / "report.json").read_text()) == report
