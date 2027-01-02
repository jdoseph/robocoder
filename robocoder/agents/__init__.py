from robocoder.agents.agy import AgyAgent
from robocoder.agents.base import BUILTIN_AGENT_NAMES, Agent, AgentCallResult
from robocoder.agents.claude import ClaudeAgent
from robocoder.agents.generic import AgentConfig, AgentConfigError, GenericAgent, load_all
from robocoder.agents.grok import GrokAgent
from robocoder.agents.models import resolve_model
from robocoder.agents.scripted import ScriptedAgent
from robocoder.webrules import refusal


def available_agent_names() -> tuple[str, ...]:
    """Built-ins plus every valid agents/*.toml, read fresh on each call."""
    configs, _ = load_all()
    return BUILTIN_AGENT_NAMES + tuple(n for n in sorted(configs) if n not in BUILTIN_AGENT_NAMES)


def __getattr__(name: str):
    if name == "AGENT_NAMES":  # dynamic: TOML agents appear without code changes
        return available_agent_names()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def make_agent(name: str, model: str, timeout: float | None = None, jail: str = "auto", egress: str = "allowlist", no_web: bool = False) -> Agent:
    if no_web and (why := refusal(name)):
        raise ValueError(why)
    builtin_timeout = 600.0 if timeout is None else timeout
    if name == "claude":
        return ClaudeAgent(model, builtin_timeout, jail=jail, egress=egress, no_web=no_web)
    if name == "agy":
        return AgyAgent(model, builtin_timeout, jail=jail, egress=egress, no_web=no_web)
    if name == "grok":
        return GrokAgent(resolve_model(name, model), builtin_timeout, jail=jail, egress=egress, no_web=no_web)
    if name == "scripted":
        return ScriptedAgent(model=model, jail=jail, egress=egress, no_web=no_web)
    configs, problems = load_all()
    if name in configs:
        return GenericAgent(configs[name], model, timeout, jail=jail, egress=egress)
    invalid = [msg for _, msg in problems if f"{name}.toml" in msg]
    hint = f" (config problem: {invalid[0]})" if invalid else ""
    raise KeyError(f"unknown agent {name!r}; available: {', '.join(available_agent_names())}{hint}")


__all__ = [
    "AGENT_NAMES", "Agent", "AgentCallResult", "AgentConfig", "AgentConfigError", "AgyAgent", "ClaudeAgent",
    "GenericAgent", "GrokAgent", "ScriptedAgent", "available_agent_names", "make_agent",
]
