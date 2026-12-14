import json
from pathlib import Path

from PIL import Image

from robocoder.events import MAX_EVENTS, detect_events, events_markdown
from robocoder.plots import MAX_PANELS, plot_episode
from robocoder.render import choose_frames
from robocoder.types import EpisodeReport, Sample

RANGE = (-1.0, 1.0)


def hist(rows):
    return [Sample(k * 0.02, r) for k, r in enumerate(rows)]


def test_contact_drop_limit_and_fall_events():
    h = hist([{"contact": 0.0, "x": 0}, {"contact": 1.0, "x": 0}, {"contact": 1.0, "x": 0}, {"contact": 0.0, "x": 0}, {"contact": 0.0, "x": 0}])
    cmds = [[0.0], [0.2], [1.0], [0.1]]
    ev = detect_events(h, cmds, RANGE, "block_fell", True)
    assert [e["kind"] for e in ev] == ["first_contact", "first_limit", "contact_lost", "fall"]
    assert [e["step"] for e in ev] == [1, 2, 3, 4]
    assert ev[0]["t"] == 0.02
    assert "first_contact at step 1" in events_markdown(ev)[0]


def test_no_events_when_clean_and_empty():
    assert detect_events([], [], RANGE, None, False) == []
    assert detect_events(hist([{"x": 0}, {"x": 1}]), [[0.0]], RANGE, None, False) == []
    assert events_markdown(None) == []


def test_non_fall_failure_and_anticheat_skipped():
    h = hist([{"x": 0}, {"x": 1}])
    assert detect_events(h, [[0.0]], RANGE, "timeout", True)[-1]["kind"] == "failure"
    assert detect_events(h, [[0.0]], RANGE, "anti_cheat", True) == []


def test_events_bounded_and_failure_survives():
    h = hist([{"contact": float(i % 2)} for i in range(12)])
    ev = detect_events(h, [[5.0]] * 11, RANGE, "pole_fell", True)
    assert len(ev) <= MAX_EVENTS and ev[-1]["kind"] == "fall"


def test_choose_frames_events_first_bounded():
    ev = [{"kind": "first_contact", "step": 40}, {"kind": "fall", "step": 99}]
    names = choose_frames(100, ev)
    assert names[40] == "first_contact" and names[99] == "fall"
    assert len(names) == 6 and list(names) == sorted(names)
    assert len(choose_frames(3, ev)) <= 3 and max(choose_frames(3, ev)) <= 2
    assert len(choose_frames(100, None)) == 6


def test_plots_written_bounded_png(tmp_path):
    h = hist([{f"s{j}": float(i * j) for j in range(10)} for i in range(1000)])
    cmds = [[2.0 if i % 3 == 0 else 0.0] * 8 for i in range(999)]
    paths = plot_episode(h, cmds, RANGE, [{"kind": "fall", "step": 999, "t": 19.98}], tmp_path)
    assert [Path(p).name for p in paths] == ["signals.png", "actions.png"]
    for p in paths:
        im = Image.open(p)
        assert im.format == "PNG" and im.height <= 110 * MAX_PANELS and Path(p).stat().st_size < 200_000
    assert plot_episode(h[:1], [], RANGE, [], tmp_path) == []


def test_real_episode_feedback(tmp_path):
    from robocoder.episode import evaluate, report_markdown
    from robocoder.tasks import get_task
    src = "def control(obs, t):\n    return [1000.0]\n"
    p = tmp_path / "c.py"
    p.write_text(src)
    task = get_task("cartpole_balance")
    rep = evaluate(task, p, [0], tmp_path / "out", render=True)
    s = rep.seeds[0]
    assert s.events and s.events[-1]["kind"] in ("fall", "failure")
    assert any(e["kind"] == "first_limit" for e in s.events)
    assert s.diagnostics["clipping"]
    assert [Path(x).name for x in s.plots] == ["signals.png", "actions.png"]
    assert all(Path(x).exists() for x in s.plots)
    assert "Events:" in report_markdown(rep)
    assert EpisodeReport.from_json(rep.to_json()).seeds[0].events == s.events
    assert len(s.frames) <= 6
    old = json.loads(rep.to_json())
    del old["seeds"][0]["events"], old["seeds"][0]["plots"]  # reports from before this feature still load
    o = EpisodeReport.from_json(json.dumps(old)).seeds[0]
    assert o.events is None and o.plots == []


def test_cancelled_is_not_a_failure_event():
    assert detect_events(hist([{"x": 0}, {"x": 1}]), [[0.0]], RANGE, "cancelled", True) == []


def test_contact_already_present_at_start_is_reported():
    h = hist([{"contact": 1.0}, {"contact": 1.0}, {"contact": 0.0}, {"contact": 0.0}])
    ev = detect_events(h, [[0.0]] * 3, RANGE, "block_fell", True)
    assert [e["kind"] for e in ev] == ["first_contact", "contact_lost", "fall"]
    assert ev[0]["step"] == 0
