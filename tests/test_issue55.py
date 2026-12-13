import os
from robocoder.loop import _copy_workdir


def test_internal_symlinks_kept_relative_external_dropped(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    (src / "sub").mkdir(parents=True)
    (src / "real.txt").write_text("hi")
    (tmp_path / "secret.txt").write_text("S")
    os.symlink(src / "real.txt", src / "sub" / "abs_link")
    os.symlink("../real.txt", src / "sub" / "rel_link")
    os.symlink(tmp_path / "secret.txt", src / "evil")
    os.symlink("../secret.txt", src / "evil2")
    _copy_workdir(src, out)
    for n in ("sub/abs_link", "sub/rel_link"):
        p = out / n
        assert p.is_symlink() and not os.path.isabs(os.readlink(p))
        assert p.read_text() == "hi" and p.resolve().is_relative_to(out.resolve())
    assert not (out / "evil").exists() and not (out / "evil").is_symlink()
    assert not (out / "evil2").is_symlink()
