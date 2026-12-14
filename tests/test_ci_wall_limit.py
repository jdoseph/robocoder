"""The suite must not depend on host speed: reference runs get a wall limit far above the 30 s production one."""
import robocoder.episode as ep


def test_suite_runs_with_a_relaxed_episode_wall_limit():
    assert ep.WALL_LIMIT_S >= 600.0


def test_suite_runs_with_a_relaxed_step_wall_backstop_floor():
    import robocoder.sandbox as sb

    assert sb.WALL_BACKSTOP_FLOOR_S >= 20.0
