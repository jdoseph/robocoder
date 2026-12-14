"""Bug 2: a salt that exists must never silently fall back to public-dev."""
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from robocoder import heldout
from robocoder.heldout import resolve_heldout_config

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(heldout.SALT_ENV_VAR, raising=False)


def test_salt_file_found_from_another_cwd(tmp_path, monkeypatch):
    fake_repo = tmp_path / "repo"
    (fake_repo / ".robocoder").mkdir(parents=True)
    (fake_repo / ".robocoder" / "heldout_salt").write_text("abc123\n")
    monkeypatch.setattr(heldout, "REPO_ROOT", fake_repo)
    monkeypatch.chdir(tmp_path)  # not the repo root: the relative default path does not exist here
    cfg = resolve_heldout_config()
    assert cfg.mode == "salted" and cfg.source == "file"


def test_unreadable_or_empty_salt_file_is_an_error_not_public_dev(tmp_path):
    p = tmp_path / "salt"
    p.write_text("   \n")
    with pytest.raises(ValueError, match="empty"):
        resolve_heldout_config(salt_path=p)


def test_no_salt_is_public_dev(tmp_path, monkeypatch):
    monkeypatch.setattr(heldout, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    assert resolve_heldout_config().mode == "public-dev"


def test_init_salt_cli(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    env.pop(heldout.SALT_ENV_VAR, None)
    run = lambda *a: subprocess.run([sys.executable, "-m", "robocoder.cli", "heldout", "init-salt", *a], cwd=tmp_path, env=env, capture_output=True, text=True)
    r = run()
    salt = (tmp_path / ".robocoder" / "heldout_salt").read_text().strip()
    assert r.returncode == 0 and len(salt) == 64 and int(salt, 16) >= 0
    assert salt not in r.stdout + r.stderr and heldout.salt_fingerprint(salt) in r.stdout
    assert stat.S_IMODE((tmp_path / ".robocoder" / "heldout_salt").stat().st_mode) == 0o600
    r2 = run()
    assert r2.returncode != 0 and (tmp_path / ".robocoder" / "heldout_salt").read_text().strip() == salt
    r3 = run("--force")
    assert r3.returncode == 0 and (tmp_path / ".robocoder" / "heldout_salt").read_text().strip() != salt
