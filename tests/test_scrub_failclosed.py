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
