"""`robocoder serve --help` says what `--use-env-keys` covers."""
from __future__ import annotations

import pytest

from robocoder import cli


def test_help_says_that_use_env_keys_covers_runs_and_model_drafts(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "1000")  # one line per option
    with pytest.raises(SystemExit) as done:
        cli.main(["serve", "--help"])
    assert done.value.code == 0
    line, = [x for x in capsys.readouterr().out.splitlines() if x.lstrip().startswith("--use-env-keys")]
    assert line.split(None, 1)[1] == (
        "runs and model drafts without a key use the provider's key in the environment of this process (ANTHROPIC_API_KEY, OPENAI_API_KEY, "
        "GEMINI_API_KEY, XAI_API_KEY, MISTRAL_API_KEY, DEEPSEEK_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY); not with --allow-non-loopback")
