"""Bug 8: spec._COMPILED is a bounded LRU and temp dirs are reclaimed without breaking in-flight tasks."""

import gc
import json
from pathlib import Path

from robocoder import spec as spec_mod
from robocoder.spec import CustomTaskSpec, compile_task


def make(i: int) -> CustomTaskSpec:
    return CustomTaskSpec.from_json(json.dumps({
        "rig": "arm_reach", "goal": "reach", "target": [0.4 + i * 1e-4, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0}))


def test_cache_is_bounded_and_temp_dirs_are_reclaimed(monkeypatch):
    monkeypatch.setattr(spec_mod, "COMPILED_CACHE_MAX", 8)
    spec_mod._COMPILED.clear()
    dirs = []
    for i in range(110):
        t = compile_task(make(i))
        dirs.append(Path(t.xml_path).parent)
        del t
    gc.collect()
    assert len(spec_mod._COMPILED) <= 8
    alive = [d for d in dirs if d.exists()]
    assert len(alive) <= 8  # evicted + unreferenced dirs are gone
    assert not dirs[0].exists()


def test_inflight_task_keeps_its_dir_after_eviction(monkeypatch):
    monkeypatch.setattr(spec_mod, "COMPILED_CACHE_MAX", 2)
    spec_mod._COMPILED.clear()
    held = compile_task(make(0))
    d = Path(held.xml_path).parent
    for i in range(1, 10):
        compile_task(make(i))
    gc.collect()
    assert d.exists() and Path(held.xml_path).is_file() and Path(held.readme_path).is_file()  # still in use
    del held
    gc.collect()
    assert not d.exists()  # released once nobody holds the task


def test_recompile_after_eviction_works_and_is_equivalent(monkeypatch):
    from robocoder.taskversion import task_hash
    monkeypatch.setattr(spec_mod, "COMPILED_CACHE_MAX", 2)
    spec_mod._COMPILED.clear()
    s0 = make(0)
    first = compile_task(s0)
    h1, name = task_hash(first), first.name
    del first
    for i in range(1, 6):
        compile_task(make(i))
    gc.collect()
    again = compile_task(s0)
    assert again.name == name and Path(again.xml_path).is_file()
    assert task_hash(again) == h1


def test_lru_order_recently_used_survives(monkeypatch):
    monkeypatch.setattr(spec_mod, "COMPILED_CACHE_MAX", 3)
    spec_mod._COMPILED.clear()
    a = compile_task(make(0)); compile_task(make(1)); compile_task(make(2))
    assert compile_task(make(0)) is a  # touch 0 -> most recent
    compile_task(make(3))  # evicts 1, not 0
    assert compile_task(make(0)) is a
