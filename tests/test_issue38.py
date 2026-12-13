import os
import threading
from pathlib import Path

from robocoder import suite


def test_prune_does_not_unlink_live_replacement_lock(tmp_path):
    lock_path = suite.job_lock_path(tmp_path, "agent/default/arm_reach/0/a4/public")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("0\n")

    p2_opened = threading.Event()
    allow_p2 = threading.Event()
    orig_open = os.open

    def hooked_open(path, flags, *a, **k):
        fd = orig_open(path, flags, *a, **k)
        if Path(path) == lock_path and flags == os.O_RDWR and not p2_opened.is_set():
            p2_opened.set()
            allow_p2.wait(timeout=5)
        return fd

    suite.os.open = hooked_open
    try:
        t_p2 = threading.Thread(target=suite.prune_locks, args=(tmp_path,))
        t_p2.start()
        assert p2_opened.wait(timeout=5)
    finally:
        suite.os.open = orig_open

    assert suite.prune_locks(tmp_path) == 1
    in_cs, release = threading.Event(), threading.Event()

    def w1():
        with suite._flock(lock_path):
            in_cs.set()
            release.wait(timeout=5)

    t1 = threading.Thread(target=w1)
    t1.start()
    assert in_cs.wait(timeout=5)
    allow_p2.set()
    t_p2.join(timeout=5)
    still_exists = lock_path.exists()

    w2 = threading.Event()

    def w2f():
        with suite._flock(lock_path):
            w2.set()

    t2 = threading.Thread(target=w2f)
    t2.start()
    broken = w2.wait(timeout=1)
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert still_exists
    assert not broken
