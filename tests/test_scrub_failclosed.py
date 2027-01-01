"""#103 secret as JSON key; #104 oversized files / gzip bombs fail closed (dropped + reported)."""
import gzip
import json

import pytest

from robocoder import redact
from robocoder.redact import scrub_tree

SECRET = "hunter2-supersecret-value"
BIG = b"A" * (redact.MAX_SCRUB_BYTES + 10) + SECRET.encode()


def test_json_key_redacted(tmp_path):
    (tmp_path / "out.json").write_text(json.dumps({SECRET: "x", "n": {SECRET + "z": 1}}))
    scrub_tree(tmp_path, [SECRET])
    assert SECRET not in (tmp_path / "out.json").read_text()


def test_json_gz_key_redacted(tmp_path):
    (tmp_path / "o.json.gz").write_bytes(gzip.compress(json.dumps({SECRET: 1}).encode()))
    scrub_tree(tmp_path, [SECRET])
    assert SECRET.encode() not in gzip.decompress((tmp_path / "o.json.gz").read_bytes())


def test_key_collision_keeps_data():
    out = redact.redact_obj({SECRET + "1": 1, SECRET + "2": 2}, [SECRET], keys=True)
    assert sorted(out.values()) == [1, 2] and len(out) == 2 and SECRET not in "".join(out)


def test_oversized_dropped_and_reported(tmp_path):
    big = tmp_path / "big.log"
    big.write_bytes(b"A" * (redact.MAX_SCRUB_BYTES + 10) + SECRET.encode())
    dropped: list = []
    scrub_tree(tmp_path, [SECRET], dropped)
    assert not big.exists() and dropped == [big]


def test_gzip_bomb_dropped_and_reported(tmp_path):
    p = tmp_path / "bomb.gz"
    p.write_bytes(gzip.compress(b"A" * (redact.MAX_SCRUB_BYTES + 10) + SECRET.encode()))
    dropped: list = []
    scrub_tree(tmp_path, [SECRET], dropped)
    assert not p.exists() and dropped == [p]


def test_small_files_untouched(tmp_path):
    (tmp_path / "a.txt").write_text("fine")
    (tmp_path / "b.gz").write_bytes(gzip.compress(b"fine"))
    dropped: list = []
    assert scrub_tree(tmp_path, [SECRET], dropped) == 0 and dropped == []


def test_key_collision_really_collides():
    out = redact.redact_obj({SECRET: 1, "[REDACTED]": 2}, [SECRET], keys=True)
    assert sorted(out.values()) == [1, 2] and SECRET not in "".join(out)


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_colliding_keys_in_a_file_keep_every_value(tmp_path, suffix):
    """Two secrets as sibling keys, beside keys that already look like the redacted and the suffixed name (#103)."""
    other = "second-supersecret-value"
    obj = {SECRET: 1, "[REDACTED]#2": 2, other: 3, "[REDACTED]": 4, "n": [{SECRET: 5, other: 6}]}
    p = tmp_path / f"o{suffix}"
    raw = json.dumps(obj).encode()
    p.write_bytes(gzip.compress(raw) if suffix.endswith(".gz") else raw)
    dropped: list = []
    scrub_tree(tmp_path, [SECRET, other], dropped)
    text = gzip.decompress(p.read_bytes()).decode() if suffix.endswith(".gz") else p.read_text()
    out = json.loads(text)
    nested = out.pop("n")[0]
    assert "supersecret" not in text and dropped == []
    assert sorted(out.values()) == [1, 2, 3, 4] and sorted(nested.values()) == [5, 6]
    assert out["[REDACTED]#2"] == 2  # a key that needed no redaction keeps its name


def test_unicode_escaped_key(tmp_path):
    (tmp_path / "e.json").write_text('{"\\u0068unter2-supersecret-value": 1}')
    scrub_tree(tmp_path, [SECRET])
    assert "supersecret" not in (tmp_path / "e.json").read_text()


def test_duplicate_keys_do_not_hide_secret(tmp_path):
    (tmp_path / "d.json").write_text('{"x": "%s", "x": "ok"}' % SECRET)
    (tmp_path / "d.json.gz").write_bytes(gzip.compress(('{"x": "%s", "x": "ok"}' % SECRET).encode()))
    scrub_tree(tmp_path, [SECRET])
    assert SECRET not in (tmp_path / "d.json").read_text()
    assert SECRET.encode() not in gzip.decompress((tmp_path / "d.json.gz").read_bytes())


def test_corrupt_or_disguised_gzip_dropped(tmp_path):
    a, b = tmp_path / "trail.gz", tmp_path / "disguised.log"
    a.write_bytes(gzip.compress(SECRET.encode()) + b"garbage!!")
    b.write_bytes(gzip.compress(SECRET.encode()))
    dropped: list = []
    scrub_tree(tmp_path, [SECRET], dropped)
    assert not a.exists() and a in dropped
    assert not b.exists() or SECRET.encode() not in gzip.decompress(b.read_bytes())


def test_unremovable_oversized_not_reported_as_dropped(tmp_path, monkeypatch):
    big = tmp_path / "big.log"
    big.write_bytes(b"A" * (redact.MAX_SCRUB_BYTES + 10))

    def refuse(self, missing_ok=False):
        raise PermissionError("immutable")

    monkeypatch.setattr(type(big), "unlink", refuse)
    dropped: list = []
    assert scrub_tree(tmp_path, [SECRET], dropped) == 0 and dropped == []


@pytest.mark.parametrize("name, data", [("big.log", BIG), ("bomb.gz", gzip.compress(BIG))])
def test_oversized_file_in_a_read_only_dir_is_dropped_and_reported(tmp_path, name, data):
    """An agent can chmod its own directories: a failed unlink must not leave the secret in the run record."""
    sub = tmp_path / "logs"
    sub.mkdir()
    (sub / name).write_bytes(data)
    sub.chmod(0o555)
    dropped: list = []
    try:
        scrub_tree(tmp_path, [SECRET], dropped)
        assert not (sub / name).exists() and dropped == [sub / name]
    finally:
        sub.chmod(0o755)


@pytest.mark.parametrize("mode", [0o000, 0o311, 0o444])
def test_unlistable_dirs_are_opened_and_scrubbed(tmp_path, mode):
    """A directory that cannot be listed or entered hid its files from the scan (and _copy_workdir then raised)."""
    inner = tmp_path / "a" / "b"
    inner.mkdir(parents=True)
    (inner / "x.txt").write_text(SECRET)
    inner.chmod(mode)
    (tmp_path / "a").chmod(mode)
    try:
        scrub_tree(tmp_path, [SECRET])
    finally:
        (tmp_path / "a").chmod(0o755)
        inner.chmod(0o755)
    assert (inner / "x.txt").read_text() == "[REDACTED]"


def test_dir_outside_the_tree_is_not_chmodded_through_a_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o555)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "link").symlink_to(outside)
    scrub_tree(tree, [SECRET])
    assert outside.stat().st_mode & 0o777 == 0o555


def test_nested_gzip_dropped(tmp_path):
    p = tmp_path / "n.json.gz"
    p.write_bytes(gzip.compress(gzip.compress(json.dumps({"k": SECRET}).encode())))
    dropped: list = []
    scrub_tree(tmp_path, [SECRET], dropped)
    assert not p.exists() and dropped == [p]


def test_hardlink_not_written_through(tmp_path):
    outside = tmp_path / "outside" / "o.txt"
    outside.parent.mkdir()
    outside.write_text(f"keep {SECRET}")
    outside.chmod(0o640)
    tree = tmp_path / "tree"
    tree.mkdir()
    link = tree / "l.txt"
    import os
    os.link(outside, link)
    scrub_tree(tree, [SECRET])
    assert SECRET not in link.read_text()
    assert outside.read_text() == f"keep {SECRET}"
    assert outside.stat().st_mode & 0o777 == 0o640
    assert link.stat().st_nlink == 1


def test_hardlink_readonly_not_chmodded_outside(tmp_path):
    import os
    outside = tmp_path / "o.txt"
    outside.write_text(SECRET)
    outside.chmod(0o444)
    tree = tmp_path / "t"
    tree.mkdir()
    os.link(outside, tree / "l.txt")
    scrub_tree(tree, [SECRET])
    assert outside.stat().st_mode & 0o777 == 0o444 and outside.read_text() == SECRET


def test_uninspectable_archives_dropped_and_reported(tmp_path):
    """#154: zip, bz2, xz, zstd, 7z (even renamed or wrapped in gzip) cannot be scrubbed, so they are dropped."""
    import bz2
    import lzma
    import zipfile

    zpath = tmp_path / "x.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as f:
        f.writestr("a.txt", SECRET * 9)
    bpath = tmp_path / "x.bz2"
    bpath.write_bytes(bz2.compress(SECRET.encode() * 9))
    xpath = tmp_path / "x.xz"
    xpath.write_bytes(lzma.compress(SECRET.encode() * 9))
    zst = tmp_path / "x.zst"
    zst.write_bytes(b"\x28\xb5\x2f\xfd" + SECRET.encode())
    sev = tmp_path / "x.7z"
    sev.write_bytes(b"7z\xbc\xaf\x27\x1c" + SECRET.encode())
    disguised = tmp_path / "disguised.log"
    disguised.write_bytes(bz2.compress(SECRET.encode() * 9))
    gz_wrapped = tmp_path / "wrapped.gz"
    gz_wrapped.write_bytes(gzip.compress(lzma.compress(SECRET.encode() * 9)))
    keep = tmp_path / "plain.txt"
    keep.write_text("safe text")

    dropped: list = []
    changed = scrub_tree(tmp_path, [SECRET], dropped)
    expected = {zpath, bpath, xpath, zst, sev, disguised, gz_wrapped}
    assert set(dropped) == expected
    assert changed == len(expected)
    assert [p.name for p in tmp_path.iterdir()] == ["plain.txt"]


def test_secret_in_file_and_directory_names_redacted(tmp_path):
    """#154: explicit secrets and key shapes in file/directory names (incl. collisions) are renamed."""
    key_shape = "sk-ant-api03-FakeSecretKey1234567890"
    (tmp_path / SECRET).write_text("a")
    (tmp_path / f"{SECRET}.txt").write_text("b")
    (tmp_path / f"{key_shape}.txt").write_text("c")
    sub = tmp_path / f"dir_{SECRET}"
    sub.mkdir()
    (sub / f"inner_{SECRET}.log").write_text(SECRET)

    dropped: list = []
    changed = scrub_tree(tmp_path, [SECRET], dropped)
    assert changed > 0 and dropped == []
    all_paths = list(tmp_path.rglob("*"))
    for p in all_paths:
        assert SECRET not in p.name and key_shape not in p.name
    # colliding .txt files both preserved
    txt_contents = sorted(p.read_text() for p in tmp_path.glob("*.txt"))
    assert txt_contents == ["b", "c"]
    # nested file had both dir name, file name, and contents scrubbed
    inner = [p for p in all_paths if p.suffix == ".log"]
    assert len(inner) == 1 and inner[0].read_text() == "[REDACTED]"


def test_symlink_with_secret_in_target_or_name(tmp_path):
    """#154: a symlink whose name or target contains a secret does not preserve the secret, and never touches outside."""
    outside = tmp_path / "outside"
    outside.mkdir()
    target_outside = outside / "keep.txt"
    target_outside.write_text(SECRET)

    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / f"link_{SECRET}").symlink_to(target_outside)
    secret_target_link = tree / "dangling_link"
    secret_target_link.symlink_to(f"sub/{SECRET}")

    dropped: list = []
    scrub_tree(tree, [SECRET], dropped)
    assert secret_target_link in dropped and not secret_target_link.is_symlink()
    remaining = list(tree.iterdir())
    assert len(remaining) == 1 and remaining[0].is_symlink() and SECRET not in remaining[0].name
    assert target_outside.read_text() == SECRET  # never followed outside tree
