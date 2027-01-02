"""The models offered for each HTTP provider and each CLI agent that takes one: the only such list.

`GET /api/session` sends it to the New run form, and `robocoder spec draft` takes its default models from it. It is an offer,
not a limit: the run API and `--model` accept any well-formed id, so a model that is newer than this file still works.
To change it, edit MODELS. The first model of each list is the default. Sources, read 2026-12-28:
https://platform.claude.com/docs/en/about-claude/models/overview, https://developers.openai.com/api/docs/models (all four have
/v1/chat/completions; for ids that were shut down see /api/docs/deprecations), https://code.claude.com/docs/en/model-config
(aliases), https://antigravity.google/docs/models/ (`agy models` lists what an account has), https://aistudio.google.com/docs/models,
https://docs.grok.com/developers/models, https://docs.mistral.ai/getting-started/models/models_overview/,
https://api-docs.deepseek.com/quick_start/pricing, https://console.groq.com/docs/models (and /docs/deprecations: the Llama
models are for Enterprise only) and https://openrouter.ai/api/v1/models."""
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
    "google": (
        ("gemini-4-neon", "Gemini 4 Neon"),
        ("gemini-4-carbon", "Gemini 4 Carbon"),
        ("gemini-helium", "Gemini Helium"),
        ("gemini-3.8-flash", "Gemini 3.8 Flash"),
    ),
    "xai": (
        ("grok-4.7", "Grok 4.7"),
        ("grok-4.6", "Grok 4.6"),
        ("grok-4.5", "Grok 4.5"),
        ("grok-4.3", "Grok 4.3"),
    ),
    "mistral": (
        ("mistral-large-4-0", "Mistral Large 4"),
        ("mistral-5-flash", "Mistral 5 Flash"),
        ("mistral-5-nano", "Mistral 5 Nano"),
        ("mistral-small-2603", "Mistral Small 4"),
    ),
    "deepseek": (
        ("deepseek-flash", "DeepSeek Flash"),
        ("deepseek-v4-pro", "DeepSeek V4 Pro"),
    ),
    "groq": (
        ("openai/gpt-oss-120b", "GPT-OSS 120B"),
        ("openai/gpt-oss-20b", "GPT-OSS 20B"),
        ("qwen/qwen3.8-27b", "Qwen3.8 27B (preview)"),
    ),
    "openrouter": (
        ("anthropic/claude-sonnet-5.6", "Claude Sonnet 5.6"),
        ("anthropic/claude-opus-5.6", "Claude Opus 5.6"),
        ("openai/gpt-6.2-sol", "GPT-6.2 Sol"),
        ("google/gemini-4-neon", "Gemini 4 Neon"),
        ("x-ai/grok-4.7", "Grok 4.7"),
        ("deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash"),
        ("qwen/qwen4-max", "Qwen4 Max"),
        ("moonshotai/kimi-k3.1-pro", "Kimi K3.1 Pro"),
        ("z-ai/glm-5.4", "GLM 5.4"),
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
    "grok": (  # `grok models`; always named, because the CLI's own default can change
        ("grok-4.7", "Grok 4.7"),
        ("grok-4.7-build-fast", "Grok 4.7 Build Fast"),
        ("grok-4.6", "Grok 4.6"),
        ("grok-4.5", "Grok 4.5"),
    ),
    "codex": ((CLI_DEFAULT, "Set in Codex"),),
    "gemini": ((CLI_DEFAULT, "Set in Gemini CLI"),),
    "cursor": ((CLI_DEFAULT, "Set in Cursor CLI"),),
    "aider": ((CLI_DEFAULT, "Set in Aider"),),
}


def default_model(name: str) -> str:
    return MODELS[name][0][0]


def resolve_model(agent: str, model: str) -> str:
    """The model of a run: "default" becomes the first one in the list for a CLI that is always given a model."""
    return default_model(agent) if model == CLI_DEFAULT and agent in MODELS else model


def models_payload() -> dict[str, list[dict[str, str]]]:
    """`models` in `GET /api/session`."""
    return {name: [{"id": model, "label": label} for model, label in models] for name, models in MODELS.items()}
