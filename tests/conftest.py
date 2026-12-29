import pytest


@pytest.fixture(autouse=True)
def _private_heldout_reports(tmp_path_factory, monkeypatch):
    """Keep held-out reports written by solve() out of the checkout during tests."""
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path_factory.mktemp("heldout_reports")))


@pytest.fixture(autouse=True)
def _no_provider_keys_of_the_host(monkeypatch):
    """A key in the developer's environment must not change a result or reach a provider."""
    from robocoder.specdraft import KEY_ENV

    for _, var in KEY_ENV:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _no_stored_key_of_the_host(tmp_path_factory, monkeypatch):
    """`Connect OpenRouter` keeps a key in the keychain or the config directory of the user: tests neither use nor change it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("config")))
    monkeypatch.setenv("ROBOCODER_KEYCHAIN", "off")  # servers that a test starts get it too


@pytest.fixture(autouse=True)
def _episode_wall_limit_is_not_a_host_speed_test(monkeypatch):
    """The 30 s per-episode wall limit is a production safety net, not something reference-controller tests
    should measure: on a loaded box (parallel lanes, CI shards) a correct controller can take several times
    longer in wall time and fail with wall_timeout. Per-step limits are CPU-based already. Tests that exercise
    the limit itself set episode.WALL_LIMIT_S explicitly (test_r3b_envelope)."""
    import robocoder.episode as ep

    monkeypatch.setattr(ep, "WALL_LIMIT_S", 1200.0)


@pytest.fixture(autouse=True)
def _step_wall_backstop_floor_is_not_a_host_speed_test(monkeypatch):
    """Step limits are CPU seconds; the wall backstop (floor 2 s) only catches hangs. On a box at load average
    40 a starved but correct controller can sit unscheduled for longer than that and be failed as step_timeout.
    Tests that care about the backstop pass step_wall_backstop explicitly."""
    import robocoder.sandbox as sb

    monkeypatch.setattr(sb, "WALL_BACKSTOP_FLOOR_S", 30.0)
