import pytest


@pytest.fixture(autouse=True)
def _private_heldout_reports(tmp_path_factory, monkeypatch):
    """Keep held-out reports written by solve() out of the checkout during tests."""
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path_factory.mktemp("heldout_reports")))
