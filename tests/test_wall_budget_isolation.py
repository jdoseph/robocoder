import robocoder.episode as ep


def test_tests_run_with_a_generous_episode_wall_budget() -> None:
    # guards the conftest fixture: load-sensitive reference tests must not race a 30 s wall clock
    assert ep.WALL_LIMIT_S >= 300.0
