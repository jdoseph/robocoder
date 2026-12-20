"""Parity guard: every CLI subcommand must be documented in docs/WEB_FIRST.md section 2."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterable
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_FIRST_DOC = REPO_ROOT / "docs" / "WEB_FIRST.md"

_SECTION2_RE = re.compile(r"^##\s+2\.\s+Parity\s+audit\b", re.IGNORECASE)
_H2_RE = re.compile(r"^##\s+")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_CMD_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_BACKTICK_RE = re.compile(r"`([^`]+)`")


class _CapturedParser(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser


def _build_cli_parser() -> argparse.ArgumentParser:
    """Build robocoder's argparse parser without executing any subcommand."""
    from robocoder import cli

    def _capture(self: argparse.ArgumentParser, *args, **kwargs):
        raise _CapturedParser(self)

    with mock.patch.object(argparse.ArgumentParser, "parse_args", _capture):
        try:
            cli.main([])
        except _CapturedParser as exc:
            return exc.parser
    raise AssertionError("robocoder.cli.main() did not call ArgumentParser.parse_args()")


def _collect_subcommands(
    parser: argparse.ArgumentParser,
    prefix: tuple[str, ...] = (),
) -> set[str]:
    """Recursively collect every runnable argparse subcommand path (e.g. 'eval', 'spec check')."""
    sub_actions = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    if not sub_actions:
        return {" ".join(prefix)} if prefix else set()

    commands: set[str] = set()
    for action in sub_actions:
        if (
            prefix
            and not getattr(action, "required", False)
            and parser.get_default("func") is not None
        ):
            commands.add(" ".join(prefix))
        seen_parsers: set[int] = set()
        for name, subparser in action.choices.items():
            if id(subparser) in seen_parsers:
                continue  # skip aliases pointing to the same subparser
            seen_parsers.add(id(subparser))
            commands |= _collect_subcommands(subparser, (*prefix, name))
    return commands


def cli_subcommands() -> set[str]:
    """Return every runnable CLI subcommand registered in robocoder.cli."""
    return _collect_subcommands(_build_cli_parser())


def _split_md_row(line: str) -> list[str]:
    """Split a GFM table row into stripped cells, respecting escaped pipes (\\|)."""
    s = line.strip()
    if not s.startswith("|"):
        raise ValueError(f"not a markdown table row: {line!r}")
    cells: list[str] = []
    buf: list[str] = []
    i = 1  # skip leading '|'
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] in ("|", "\\"):
            buf.append(s[i + 1])
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        cells.append(tail)
    return cells


def _is_separator_row(cells: list[str], expected_cols: int) -> bool:
    return len(cells) == expected_cols and all(
        _SEP_CELL_RE.match(c) and "-" in c for c in cells
    )


def _extract_section2_lines(doc_text: str) -> list[str]:
    """Return lines belonging to '## 2. Parity audit' (up to the next level-2 heading)."""
    lines = doc_text.splitlines()
    in_section = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    collected: list[str] = []

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            if in_section:
                collected.append(line)
            continue

        if not in_fence:
            if not in_section:
                if _SECTION2_RE.match(line):
                    in_section = True
                continue
            if _H2_RE.match(line):
                break
        if in_section:
            collected.append(line)

    if not in_section:
        raise ValueError("section '## 2. Parity audit' not found")
    return collected


def parse_section2_table(doc_text: str) -> list[dict[str, str]]:
    """Parse the parity table inside '## 2. Parity audit' into header-keyed row dicts."""
    sec_lines = _extract_section2_lines(doc_text)
    in_fence = False
    fence_char = ""
    fence_len = 0

    for idx, line in enumerate(sec_lines):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            continue
        if in_fence or not line.strip().startswith("|"):
            continue
        if idx + 1 >= len(sec_lines) or not sec_lines[idx + 1].strip().startswith("|"):
            continue

        headers = _split_md_row(line)
        sep_cells = _split_md_row(sec_lines[idx + 1])
        if not _is_separator_row(sep_cells, len(headers)):
            continue
        lower_headers = [h.lower() for h in headers]
        if "cli today" not in lower_headers:
            continue

        rows: list[dict[str, str]] = []
        for row_line in sec_lines[idx + 2 :]:
            if not row_line.strip().startswith("|"):
                break
            cells = _split_md_row(row_line)
            if len(cells) != len(headers):
                raise ValueError(
                    f"malformed section 2 table row (expected {len(headers)} cells, got {len(cells)}): {row_line!r}"
                )
            rows.append(dict(zip(lower_headers, cells)))
        return rows

    raise ValueError("section 2 parity table with 'CLI today' column not found")


def _commands_from_cli_cell(cell: str) -> set[str]:
    """Extract CLI subcommand names from backtick-quoted spans in a 'CLI today' cell."""
    found: set[str] = set()
    for span in _BACKTICK_RE.findall(cell):
        tokens = span.strip().split()
        if not tokens:
            continue
        if tokens[0] == "robocoder":
            tokens = tokens[1:]
        cmd_tokens: list[str] = []
        for tok in tokens:
            if _CMD_TOKEN_RE.match(tok):
                cmd_tokens.append(tok)
            else:
                break
        if cmd_tokens:
            found.add(" ".join(cmd_tokens))
    return found


def section2_cli_commands(doc_text: str) -> set[str]:
    """Return every CLI subcommand documented in the 'CLI today' column of section 2."""
    rows = parse_section2_table(doc_text)
    required_cols = {"flow", "cli today", "web today", "gap"}
    commands: set[str] = set()
    for row in rows:
        missing_cols = required_cols - set(row)
        if missing_cols:
            raise ValueError(f"section 2 table missing required columns: {sorted(missing_cols)}")
        cell_cmds = _commands_from_cli_cell(row["cli today"])
        if cell_cmds:
            for col in ("flow", "web today", "gap"):
                if not row[col].strip():
                    raise ValueError(
                        f"section 2 table row for {sorted(cell_cmds)} has empty {col!r} cell"
                    )
            commands |= cell_cmds
    return commands


def find_undocumented_subcommands(
    doc_text: str,
    commands: Iterable[str] | None = None,
) -> list[str]:
    """Return sorted CLI subcommands missing from the section 2 parity table."""
    actual = cli_subcommands() if commands is None else set(commands)
    documented = section2_cli_commands(doc_text)
    return sorted(actual - documented)


def assert_web_parity(
    doc_path: Path,
    commands: Iterable[str] | None = None,
) -> None:
    """Assert that every CLI subcommand has a row in doc_path's section 2 parity table."""
    doc_text = doc_path.read_text(encoding="utf-8")
    missing = find_undocumented_subcommands(doc_text, commands=commands)
    if missing:
        raise AssertionError(
            "CLI subcommand(s) missing from docs/WEB_FIRST.md section 2 parity table: "
            + ", ".join(missing)
            + ". Add a row for each new subcommand under '## 2. Parity audit'."
        )


def _delete_row_containing(doc_text: str, needle: str) -> str:
    """Return a copy of doc_text with the section 2 table row matching needle deleted."""
    lines = doc_text.splitlines(keepends=True)
    in_sec2 = False
    removed = 0
    out: list[str] = []
    for line in lines:
        if _SECTION2_RE.match(line):
            in_sec2 = True
        elif in_sec2 and _H2_RE.match(line):
            in_sec2 = False
        if in_sec2 and line.lstrip().startswith("|") and needle in line:
            removed += 1
            continue
        out.append(line)
    assert removed == 1, f"expected to delete exactly 1 section 2 row matching {needle!r}, deleted {removed}"
    return "".join(out)


def test_all_cli_subcommands_in_web_first_section_2() -> None:
    assert_web_parity(WEB_FIRST_DOC)


@pytest.mark.parametrize(
    ("row_needle", "expected_missing"),
    [
        ("| Evaluate a controller |", ["eval"]),
        # 'regrade' is also mentioned in another row's 'Web today' column and in prose:
        # deleting its row must still fail.
        ("| Regrade |", ["regrade"]),
        # Nested subcommand also mentioned in section 2 intro prose:
        ("| Validate a spec |", ["spec check"]),
        # Single row documenting two commands:
        ("| Held-out salt |", ["heldout init-salt", "heldout-salt"]),
    ],
)
def test_parity_guard_fails_when_table_row_deleted(
    tmp_path: Path,
    row_needle: str,
    expected_missing: list[str],
) -> None:
    broken_doc = tmp_path / "WEB_FIRST.md"
    broken_doc.write_text(
        _delete_row_containing(WEB_FIRST_DOC.read_text(encoding="utf-8"), row_needle),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError) as exc_info:
        assert_web_parity(broken_doc)
    msg = str(exc_info.value)
    for cmd in expected_missing:
        assert cmd in msg


def test_parity_guard_fails_for_unlisted_subcommand() -> None:
    doc_text = WEB_FIRST_DOC.read_text(encoding="utf-8")
    synthetic = cli_subcommands() | {"synthetic-new-cmd", "synthetic-group sub"}
    missing = find_undocumented_subcommands(doc_text, commands=synthetic)
    assert missing == ["synthetic-group sub", "synthetic-new-cmd"]


def test_cli_subcommands_discovers_top_level_and_nested() -> None:
    cmds = cli_subcommands()
    assert {"list", "eval", "run", "serve", "regrade"} <= cmds
    assert {"spec check", "spec draft", "heldout init-salt", "heldout-salt"} <= cmds
    # Parent containers with required subparsers are not runnable leaf commands.
    assert "spec" not in cmds
    assert "heldout" not in cmds


def test_section2_parser_handles_escaped_pipes_and_rejects_broken_doc() -> None:
    doc_text = WEB_FIRST_DOC.read_text(encoding="utf-8")
    # 'run' row contains escaped pipes (\|) inside the CLI today cell.
    assert "run" in section2_cli_commands(doc_text)

    with pytest.raises(ValueError, match="Parity audit"):
        section2_cli_commands("# No section 2 here\n")

    with pytest.raises(ValueError, match="CLI today"):
        section2_cli_commands("## 2. Parity audit\n\nNo table here.\n## 3. Next\n")
