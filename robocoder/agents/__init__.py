from robocoder.agents.agy import AgyAgent
from robocoder.agents.base import Agent, AgentCallResult
from robocoder.agents.claude import ClaudeAgent
from robocoder.agents.scripted import ScriptedAgent

AGENT_NAMES = ("claude", "agy", "scripted")


def make_agent(name: str, model: str, timeout: float, jail: str = "auto") -> Agent:
    if name == "claude":
        return ClaudeAgent(model, timeout, jail=jail)
    if name == "agy":
        return AgyAgent(model, timeout, jail=jail)
    if name == "scripted":
        return ScriptedAgent(model=model, jail=jail)
    raise KeyError(f"unknown agent {name!r}; available: {', '.join(AGENT_NAMES)}")


__all__ = ["AGENT_NAMES", "Agent", "AgentCallResult", "AgyAgent", "ClaudeAgent", "ScriptedAgent", "make_agent"]
