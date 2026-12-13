import os
from pathlib import Path
from robocoder import redact as R


def test_replace_fallback_preserves_mode_and_records(tmp_path, monkeypatch):
    f = tmp_path / "a.txt"
    f.write_text("key SECRETSECRET1")
    f.chmod(0o640)
    orig = Path.write_bytes
    def boom(self, data):
        if self == f:
            raise OSError("ro")
        return orig(self, data)
    monkeypatch.setattr(Path, "write_bytes", boom)
    dropped = []
    n = R.scrub_tree(tmp_path, ["SECRETSECRET1"], dropped=dropped)
    assert n == 1 and dropped == []
    assert f.exists() and "SECRET" not in f.read_text()
    assert f.stat().st_mode & 0o777 == 0o640


def test_unlink_last_resort_recorded(tmp_path, monkeypatch):
    f = tmp_path / "a.txt"
    f.write_text("key SECRETSECRET1")
    monkeypatch.setattr(Path, "write_bytes", lambda self, d: (_ for _ in ()).throw(OSError("x")))
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("x")))
    dropped = []
    R.scrub_tree(tmp_path, ["SECRETSECRET1"], dropped=dropped)
    assert not f.exists() and dropped == [f]
