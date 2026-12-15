"""#96: the episode wall limit must not starve long tasks of their per-step budget."""
from robocoder import episode
from robocoder.tasks import TASKS


def test_wall_limit_covers_every_task_at_the_control_period(monkeypatch):
    monkeypatch.setattr(episode, "WALL_LIMIT_S", 30.0)  # conftest raises it for load; test the real value
    for t in TASKS.values():
        steps = t.time_limit * t.control_hz
        assert episode.wall_limit_for(t) / steps >= 1.25 / t.control_hz, t.id  # >= 25 ms of a 20 ms period (old acrobot: 15 ms)


def test_acrobot_is_not_capped_at_30s(monkeypatch):
    monkeypatch.setattr(episode, "WALL_LIMIT_S", 30.0)
    assert episode.wall_limit_for(TASKS["acrobot_swingup"]) >= 60.0
