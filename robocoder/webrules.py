"""The no-web rule of a round (`no_web` in a suite): the web tools of the agent CLIs are off, and a web call that happens anyway
flags the row. The egress allowlist alone is not enough: the CLIs can search through the host of their own model API."""
from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path
from typing import Any, Sequence

WEB_BLOCK_AGENTS = ("claude", "agy", "grok", "scripted")  # agents for which the rule can be enforced
CLAUDE_WEB_TOOLS = ("WebSearch", "WebFetch")
# search_web, read_url_content, browser_*, open_browser_url, webview_browser, ... and the same names with a prefix
AGY_WEB_TOOLS = r".*(search_web|web_search|read_url|execute_url|download_url|web_fetch|browser).*"
AGY_DENY = ("read_url(*)", "execute_url(*)")  # agy has no such rule for search_web, so a hook refuses that one
# web_search, web_fetch, x_keyword_search, XSearch, open_page, ...
GROK_WEB_TOOLS = r"(?i).*(web_?search|web_?fetch|x_?search|x_(keyword|semantic|user|thread)_|open_?page|browse).*"
GROK_NO_WEB_ARGS = ("--disable-web-search", "--disallowed-tools", "web_search,web_fetch", "--deny", "WebFetch", "--deny", "MCPTool")
DENY_REASON = "Web search and web pages are not allowed in this round. Work with the files in the workspace."


def refusal(agent: str) -> str | None:
    """Why this agent cannot run under the rule, or None."""
    if agent in WEB_BLOCK_AGENTS:
        return None
    return f"no_web: robocoder cannot turn off the web tools of agent {agent!r} (it can for {', '.join(WEB_BLOCK_AGENTS)})"


def policy_record(agent: Any) -> dict[str, Any] | None:
    """What provenance stores about the rule; None when it does not apply."""
    if not getattr(agent, "no_web", False):
        return None
    by = {"claude": [f"--disallowedTools {','.join(CLAUDE_WEB_TOOLS)}"],
          "agy": ["PreToolUse hook: deny", f"--settings permissions.deny: {', '.join(AGY_DENY)}"],
          "grok": [" ".join(GROK_NO_WEB_ARGS)]}.get(agent.name)
    return {"mode": "blocked", "by": by} if by else {"mode": "none", "reason": f"{agent.name} has no web tools"}


def agy_hooks() -> str:
    answer = json.dumps({"decision": "deny", "reason": DENY_REASON})
    handler = {"type": "command", "command": f"echo {shlex.quote(answer)}"}
    return json.dumps({"robocoder-no-web": {"PreToolUse": [{"matcher": AGY_WEB_TOOLS, "hooks": [handler]}]}}, indent=2)


def agy_settings(workdir: Path) -> str:
    """For --settings. agy does not load the hooks of a workspace that is not trusted."""
    return json.dumps({"permissions": {"deny": list(AGY_DENY)}, "trustedWorkspaces": [str(workdir)]})


def agy_config_copy(config: Path, dest: Path) -> None:
    """A copy of agy's user-wide configuration with our hooks in it, to mount over the real one."""
    if config.is_dir():
        shutil.copytree(config, dest, symlinks=True, dirs_exist_ok=True)
    hooks = dest / "hooks.json"
    hooks.unlink(missing_ok=True)
    hooks.write_text(agy_hooks(), encoding="utf-8")


def web_use(calls: dict[str, int], refused: dict[str, int], checked: bool = True) -> dict[str, Any]:
    """Web tool calls of one agent call. `checked` is False when its output cannot show every call."""
    return {"checked": checked, "calls": {k: n for k, n in calls.items() if n}, "refused": {k: n for k, n in refused.items() if n}}


def summarize(uses: Sequence[dict[str, Any] | None]) -> dict[str, Any]:
    """RunResult.web_audit: the web use of all agent calls of a run, numbered from 1 in the order they were made."""
    seen = [u or web_use({}, {}, False) for u in uses]

    def total(key: str) -> dict[str, int]:
        return {t: sum(u[key].get(t, 0) for u in seen) for t in sorted({t for u in seen for t in u[key]})}

    flagged = [i for i, u in enumerate(seen, 1) if u["calls"]]
    unchecked = [i for i, u in enumerate(seen, 1) if not u["checked"]]
    return {"status": "flagged" if flagged else "unchecked" if unchecked else "clean", "calls": total("calls"), "refused": total("refused"),
            "flagged_calls": flagged, "unchecked_calls": unchecked}


def is_web_flagged(run: Any) -> bool:
    return (run.web_audit or {}).get("status") == "flagged"


def calls_text(audit: dict[str, Any]) -> str:
    return ", ".join(f"{t} x{n}" for t, n in audit.get("calls", {}).items())
