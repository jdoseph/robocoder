"""CLI agents get an allowlisted environment, not a copy of os.environ (BUG 6)."""
import json
import sys
from pathlib import Path

from robocoder.agents.base import run_cli_ex

DUMP = "import os, json; print(json.dumps(dict(os.environ)))"
SECRETS = {
    "GH_TOKEN": "gh-secret", "OPENAI_API_KEY": "oa-secret", "AWS_SECRET_ACCESS_KEY": "aws-secret",
    "ROBOCODER_HELDOUT_SALT": "salt", "ROBOCODER_HELDOUT_REPORTS_DIR": "/x",
    "ANTHROPIC_API_KEY": "an-key", "CLAUDE_CODE_OAUTH_TOKEN": "cc-token",
}


def _dump(tmp_path: Path, monkeypatch, **kw) -> dict:
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    run = run_cli_ex([sys.executable, "-c", DUMP], tmp_path, 30, jail="none", **kw)
    assert run.ok, run.output
    return json.loads(run.output.splitlines()[0])


def test_unrelated_secrets_are_dropped(tmp_path, monkeypatch):
    env = _dump(tmp_path, monkeypatch)
    for name in ("GH_TOKEN", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "ROBOCODER_HELDOUT_SALT",
                 "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        assert name not in env
    for name in ("PATH", "HOME", "LANG", "LC_ALL", "HTTPS_PROXY"):
        assert name in env
    assert env["PWD"] == str(tmp_path.resolve())


def test_env_allow_exact_and_prefix_but_never_heldout(tmp_path, monkeypatch):
    env = _dump(tmp_path, monkeypatch, env_allow=("ANTHROPIC_*", "CLAUDE_CODE_*", "ROBOCODER_*", "OPENAI_API_KEY"))
    assert env["ANTHROPIC_API_KEY"] == "an-key" and env["CLAUDE_CODE_OAUTH_TOKEN"] == "cc-token"
    assert env["OPENAI_API_KEY"] == "oa-secret"
    assert "GH_TOKEN" not in env and "AWS_SECRET_ACCESS_KEY" not in env
    assert "ROBOCODER_HELDOUT_SALT" not in env and "ROBOCODER_HELDOUT_REPORTS_DIR" not in env


def test_builtin_agents_grant_only_their_own_keys():
    from robocoder.agents import agy, claude
    assert "ANTHROPIC_API_KEY" in claude.CLAUDE_ENV_ALLOW and "CLAUDE_CODE_OAUTH_TOKEN" in claude.CLAUDE_ENV_ALLOW
    assert not any(p.startswith(("GEMINI", "OPENAI")) for p in claude.CLAUDE_ENV_ALLOW)
    assert "AGY_*" in agy.AGY_ENV_ALLOW and "GEMINI_API_KEY" in agy.AGY_ENV_ALLOW
    assert not any(p.startswith("ANTHROPIC") for p in agy.AGY_ENV_ALLOW)


def test_generic_agent_passes_toml_env_names(tmp_path, monkeypatch):
    import robocoder.agents.generic as generic
    seen = {}
    real = generic.run_cli_ex

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(generic, "run_cli_ex", spy)
    src = tmp_path / "a.toml"
    src.write_text(
        'name = "envtest"\ndescription = "d"\ndocs_url = "https://x"\n'
        f'command = ["{sys.executable}", "-c", "import os,json;print(json.dumps(dict(os.environ)))", "{{prompt}}"]\n'
        'prompt_via = "arg"\nenv = ["OPENAI_API_KEY"]\n'
    )
    cfg = generic.load_config_file(src)
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    work = tmp_path / "w"
    work.mkdir()
    generic.GenericAgent(cfg, jail="none").write_controller(work, "hi")
    assert tuple(seen["env_allow"]) == ("OPENAI_API_KEY",)
    env = json.loads((work / "agent.log").read_text().splitlines()[0])
    assert env["OPENAI_API_KEY"] == "oa-secret" and "GH_TOKEN" not in env


# --- agy review finding 3: allowlist too broad ---
import pytest

from robocoder.agents.agy import AGY_ENV_ALLOW
from robocoder.agents.base import filtered_env
from robocoder.agents.claude import CLAUDE_ENV_ALLOW

FAKE_HOST = {
    "PATH": "/usr/bin", "HOME": "/home/u",
    "GOOGLE_APPLICATION_CREDENTIALS": "/x.json", "GOOGLE_CLIENT_SECRET": "s", "GOOGLE_OAUTH_ACCESS_TOKEN": "t",
    "ANTHROPIC_ADMIN_API_KEY": "a", "CLAUDE_INTERNAL_WEBHOOK_SECRET": "w",
    "XDG_SESSION_COOKIE": "c", "XDG_ACTIVATION_TOKEN": "t", "XDG_RUNTIME_DIR": "/run/user/1000",
    "XDG_CONFIG_HOME": "/home/u/.config", "XDG_DATA_DIRS": "/usr/share",
    "ROBOCODER_HELDOUT_SALT": "s", "ROBOCODER_HELDOUT_ROUND": "r2",
    "ANTHROPIC_API_KEY": "k", "CLAUDE_CONFIG_DIR": "/c", "AGY_AUTH_CODE": "ac", "GEMINI_API_KEY": "g",
}
LEAKS = ("GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_ACCESS_TOKEN",
         "ANTHROPIC_ADMIN_API_KEY", "CLAUDE_INTERNAL_WEBHOOK_SECRET", "XDG_SESSION_COOKIE",
         "XDG_ACTIVATION_TOKEN", "XDG_RUNTIME_DIR", "ROBOCODER_HELDOUT_ROUND", "ROBOCODER_HELDOUT_SALT")


@pytest.mark.parametrize("allow", [(), CLAUDE_ENV_ALLOW, AGY_ENV_ALLOW])
def test_no_broad_leaks(allow):
    env = filtered_env(allow, Path("/tmp/w"), FAKE_HOST)
    assert not [k for k in LEAKS if k in env]
    assert env["XDG_CONFIG_HOME"] and env["XDG_DATA_DIRS"]


def test_agent_credentials_still_pass():
    assert "ANTHROPIC_API_KEY" in filtered_env(CLAUDE_ENV_ALLOW, Path("/w"), FAKE_HOST)
    assert "CLAUDE_CONFIG_DIR" in filtered_env(CLAUDE_ENV_ALLOW, Path("/w"), FAKE_HOST)
    e = filtered_env(AGY_ENV_ALLOW, Path("/w"), FAKE_HOST)
    assert "AGY_AUTH_CODE" in e and "GEMINI_API_KEY" in e


def test_heldout_blocked_even_if_requested():
    env = filtered_env(("ROBOCODER_HELDOUT_ROUND", "ROBOCODER_HELDOUT_*"), Path("/w"), FAKE_HOST)
    assert not [k for k in env if k.startswith("ROBOCODER_HELDOUT_")]


@pytest.mark.parametrize("pat", ["*", ""])
def test_bare_wildcard_rejected(pat):
    with pytest.raises(ValueError):
        filtered_env((pat,), Path("/w"), FAKE_HOST)
