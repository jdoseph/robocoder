"""#103 secret as JSON key; #104 oversized files / gzip bombs fail closed (dropped + reported)."""
import gzip
import json

from robocoder import redact
from robocoder.redact import scrub_tree

SECRET = "hunter2-supersecret-value"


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
