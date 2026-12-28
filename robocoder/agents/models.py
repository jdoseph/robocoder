"""The models offered for each HTTP provider and each CLI agent that takes one: the only such list.

`GET /api/session` sends it to the New run form, and `robocoder spec draft` takes its default models from it. It is an offer,
not a limit: the run API and `--model` accept any well-formed id, so a model that is newer than this file still works.
To change it, edit MODELS. The first model of each list is the default. Sources, read 2026-12-28:
https://platform.claude.com/docs/en/about-claude/models/overview, https://developers.openai.com/api/docs/models (all four have
/v1/chat/completions; for ids that were shut down see /api/docs/deprecations), https://code.claude.com/docs/en/model-config
(aliases) and https://antigravity.google/docs/models/ (`agy models` lists what an account has)."""
from __future__ import annotations

CLI_DEFAULT = "default"  # no --model flag: the CLI uses the model of its own settings

# provider or CLI agent -> (model id, label), the default first
MODELS: dict[str, tuple[tuple[str, str], ...]] = {
    "anthropic": (
        ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ("claude-sonnet-5-6", "Claude Sonnet 5.6"),
        ("claude-opus-5-6", "Claude Opus 5.6"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
        ("claude-fable-5-2", "Claude Fable 5.2"),
        ("claude-haiku-5-5", "Claude Haiku 5.5"),
    ),
    "openai": (
        ("gpt-6.2-sol", "GPT-6.2 Sol"),
        ("gpt-6.3-astra", "GPT-6.3 Astra"),
        ("gpt-6.1-terra", "GPT-6.1 Terra"),
        ("gpt-6-luna", "GPT-6 Luna"),
    ),
    "claude": (
        (CLI_DEFAULT, "Set in Claude Code"),
        ("opus", "Opus, latest"),
        ("sonnet", "Sonnet, latest"),
        ("fable", "Fable, latest"),
        ("haiku", "Haiku, latest"),
    ),
    "agy": (
        (CLI_DEFAULT, "Set in Antigravity CLI"),
        ("gemini-4-neon-high", "Gemini 4 Neon, high thinking"),
        ("gemini-4-neon-xhigh", "Gemini 4 Neon, extra high thinking"),
    ),
}


def default_model(name: str) -> str:
    return MODELS[name][0][0]


def models_payload() -> dict[str, list[dict[str, str]]]:
    """`models` in `GET /api/session`."""
    return {name: [{"id": model, "label": label} for model, label in models] for name, models in MODELS.items()}
