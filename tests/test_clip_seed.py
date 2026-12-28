from robocoder.loop import pick_clip_seed
from robocoder.types import AttemptRecord, EpisodeReport, SeedResult


def _seed(n: int, passed: bool, gif: str | None = "x.gif") -> SeedResult:
    return SeedResult(seed=n, passed=passed, failure_reason=None if passed else "timeout", message="",
                      metrics={}, sim_time=1.0, steps=1, gif=gif)


def _report(*seeds: SeedResult) -> EpisodeReport:
    return EpisodeReport(task="t", controller_sha256="0", passed=all(s.passed for s in seeds), seeds=list(seeds),
                         wall_seconds=1.0, isolation="x")


def test_first_failing_seed_chosen():
    r = _report(_seed(0, True), _seed(1, True), _seed(2, False), _seed(3, False))
    assert pick_clip_seed(r).seed == 2


def test_seed_zero_when_all_pass():
    assert pick_clip_seed(_report(_seed(0, True), _seed(1, True))).seed == 0


def test_fallback_when_failing_seed_has_no_gif():
    r = _report(_seed(0, True), _seed(1, False, gif=None), _seed(2, False))
    assert pick_clip_seed(r).seed == 2
    r = _report(_seed(0, True), _seed(1, False, gif=None))
    assert pick_clip_seed(r).seed == 0


def test_no_gifs_returns_none():
    assert pick_clip_seed(_report(_seed(0, True, gif=None))) is None


def test_attempt_record_clip_seed_optional():
    a = AttemptRecord(attempt=1, passed=False, failure_reasons=[], agent_seconds=0.0, eval_seconds=0.0)
    assert a.clip_seed is None


def test_attempt_record_clip_seed_passed_optional():
    a = AttemptRecord(attempt=1, passed=False, failure_reasons=[], agent_seconds=0.0, eval_seconds=0.0)
    assert a.clip_seed_passed is None


class _FixedAgent:
    name, model, jail = "test", "default", "none"

    def __init__(self, code):
        self.code = code

    def write_controller(self, workdir, prompt):
        from robocoder.agents.base import AgentCallResult
        (workdir / "controller.py").write_text(self.code)
        log = workdir / "agent.log"
        log.write_text("ok")
        return AgentCallResult(True, 0.0, log)


def _solve(tmp_path, code, **patches):
    from contextlib import nullcontext
    from unittest.mock import patch
    from robocoder.loop import solve
    from robocoder.tasks import get_task
    task = get_task("cartpole_balance")
    code = code if code is not None else task.reference_path.read_text()
    with patch("robocoder.loop.evaluate_heldout_scored", **patches) if patches else nullcontext():
        return solve(task, _FixedAgent(code), max_attempts=1, out_dir=tmp_path / "out",
                     results_dir=tmp_path / "results", render=True, jail="none").attempts[0]


def test_heldout_failure_clip_seed_passed(tmp_path):
    from robocoder.heldout import HeldoutEval
    a = _solve(tmp_path, None, return_value=HeldoutEval(failed=1, total=10, mean_score=0.5, report=None))
    if a.clip is None:
        import pytest
        pytest.skip("no ffmpeg")
    assert a.passed is False and a.heldout_passed is False
    assert a.clip_seed == 0 and a.clip_seed_passed is True


def test_fallback_clip_seed_passed(tmp_path):
    from robocoder.tasks import get_task
    ref = get_task("cartpole_balance").reference_path.read_text()
    a = _solve(tmp_path, "def reset(seed):\n    if seed == 1:\n        raise RuntimeError('boom')\n" + ref)
    if a.clip is None:
        import pytest
        pytest.skip("no ffmpeg")
    assert a.passed is False
    assert a.clip_seed == 0 and a.clip_seed_passed is True


def _broken_imageio_ffmpeg(monkeypatch):
    """#141: the package is installed, but without its binary."""
    import sys
    from types import SimpleNamespace

    def get_ffmpeg_exe():
        raise RuntimeError("No ffmpeg exe could be found. Install ffmpeg on your system, or set the IMAGEIO_FFMPEG_EXE environment variable.")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(get_ffmpeg_exe=get_ffmpeg_exe))


def test_imageio_ffmpeg_without_a_binary_gives_no_clip(tmp_path, monkeypatch):
    from robocoder import loop

    _broken_imageio_ffmpeg(monkeypatch)
    monkeypatch.setattr(loop.shutil, "which", lambda name: None)
    assert loop.make_clip(_report(_seed(0, True)), tmp_path / "c.mp4") is False


def test_imageio_ffmpeg_without_a_binary_uses_the_ffmpeg_on_the_path(tmp_path, monkeypatch):
    from robocoder import loop

    exe = tmp_path / "ffmpeg"
    exe.write_text('#!/bin/sh\nfor last; do :; done\necho made > "$last"\n')
    exe.chmod(0o755)
    _broken_imageio_ffmpeg(monkeypatch)
    monkeypatch.setattr(loop.shutil, "which", lambda name: str(exe) if name == "ffmpeg" else None)
    assert loop.make_clip(_report(_seed(0, True)), tmp_path / "c.mp4") is True
    assert (tmp_path / "c.mp4").read_text() == "made\n"
