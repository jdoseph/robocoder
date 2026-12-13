import json
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.tasks import get_task

GOOD = "def control(obs,t):\n return [0.0]\n"


def test_quote_secret_replay_is_not_no_replay_data(tmp_path):
    tr = lambda *a: (200, json.dumps({"content": [{"type": "text", "text": f"```python\n{GOOD}```"}]}).encode())
    run = solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", '"', transport=tr), 1,
                tmp_path / "out", tmp_path / "res", render=False)
    rep = run.attempts[0].replay
    assert rep and rep["status"] == "verified", rep


def test_scrub_tree_gz_redacts_values_and_stays_valid(tmp_path):
    import gzip
    from robocoder.redact import scrub_tree
    clean, dirty = tmp_path / "clean.json.gz", tmp_path / "dirty.json.gz"
    clean.write_bytes(gzip.compress(json.dumps({"obs": [[0.1, 2.0]]}).encode()))
    dirty.write_bytes(gzip.compress(json.dumps({"obs": [[0.1]], "msg": 'a"b secret-abcdefgh'}).encode()))
    before = clean.read_bytes()
    scrub_tree(tmp_path, ('"', "secret-abcdefgh"))
    assert clean.read_bytes() == before
    d = json.loads(gzip.decompress(dirty.read_bytes()))
    assert d["obs"] == [[0.1]] and '"' not in d["msg"] and "secret-abcdefgh" not in d["msg"]
