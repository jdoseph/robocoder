"""web/play.js TEMPLATES is a hand copy of the registry: it must list every built-in task with its TaskSpec.goal."""
import re
from pathlib import Path

from robocoder.tasks import TASKS

PLAY_JS = Path(__file__).resolve().parents[1] / "web" / "play.js"


def _templates() -> dict[str, str]:
    block = PLAY_JS.read_text(encoding="utf-8").split("export const TEMPLATES = [", 1)[1].split("];", 1)[0]
    return {m.group(1): m.group(2).replace("\\'", "'") for m in re.finditer(r'\["([a-z0-9_]+)", "((?:[^"\\]|\\.)*)"\]', block)}


def test_playground_templates_match_registry() -> None:
    assert _templates() == {name: t.goal for name, t in TASKS.items()}
