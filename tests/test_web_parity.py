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
_SECTION_END_RE = re.compile(r"^#{1,2}\s+")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_GROUP_TOK_RE = re.compile(r"^[A-Za-z0-9._-]+(?:\|[A-Za-z0-9._-]+)+$")


class _CapturedParser(BaseException):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser


def _build_cli_parser() -> argparse.ArgumentParser:
    """Build robocoder's argparse parser without executing any subcommand."""
    from robocoder import cli

    orig_parse_args = argparse.ArgumentParser.parse_args

    def _capture(self: argparse.ArgumentParser, *args, **kwargs):
        if self.prog == "robocoder":
            raise _CapturedParser(self)
        return orig_parse_args(self, *args, **kwargs)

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


def _iter_with_fence_state(lines: Iterable[str]) -> Iterable[tuple[str, bool]]:
    """Yield (line, in_fence) following CommonMark fenced code block rules."""
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in lines:
        if not in_fence:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                marker, info = match.group(1), match.group(2)
                # CommonMark: backtick fence info strings cannot contain backticks.
                if marker[0] == "~" or "`" not in info:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    yield line, True
                    continue
            yield line, False
        else:
            match = _FENCE_CLOSE_RE.match(line)
            if match and match.group(1)[0] == fence_char and len(match.group(1)) >= fence_len:
                in_fence = False
            yield line, True


def _has_unescaped_pipe(line: str) -> bool:
    i = 0
    n = len(line)
    while i < n:
        if line[i] == "\\" and i + 1 < n and line[i + 1] == "|":
            i += 2
            continue
        if line[i] == "|":
            return True
        i += 1
    return False


def _split_md_row(line: str) -> list[str]:
    """Split a GFM table row into stripped cells, respecting escaped pipes (\\|)."""
    s = line.strip()
    if not _has_unescaped_pipe(s):
        raise ValueError(f"not a markdown table row: {line!r}")
    cells: list[str] = []
    buf: list[str] = []
    i = 1 if s.startswith("|") else 0
    n = len(s)
    saw_trailing_pipe = False
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            if i == n:
                saw_trailing_pipe = True
            continue
        buf.append(ch)
        i += 1
    if not saw_trailing_pipe:
        cells.append("".join(buf).strip())
    return cells


def _norm_header(cell: str) -> str:
    return re.sub(r"[*_`]+", "", cell).strip().lower()


def _is_separator_row(cells: list[str], expected_cols: int) -> bool:
    return len(cells) == expected_cols and all(
        _SEP_CELL_RE.match(c) and "-" in c for c in cells
    )


def _extract_section2_lines(doc_text: str) -> list[tuple[str, bool]]:
    """Return (line, in_fence) pairs inside '## 2. Parity audit' up to the next H1/H2."""
    in_section = False
    collected: list[tuple[str, bool]] = []
    for line, in_fence in _iter_with_fence_state(doc_text.splitlines()):
        if not in_fence:
            if not in_section:
                if _SECTION2_RE.match(line):
                    in_section = True
                continue
            if _SECTION_END_RE.match(line):
                break
        if in_section:
            collected.append((line, in_fence))

    if not in_section:
        raise ValueError("section '## 2. Parity audit' not found")
    return collected


def parse_section2_table(doc_text: str) -> list[dict[str, str]]:
    """Parse every parity table inside '## 2. Parity audit' into header-keyed row dicts."""
    sec_lines = _extract_section2_lines(doc_text)
    all_rows: list[dict[str, str]] = []
    found_table = False
    idx = 0
    n = len(sec_lines)

    while idx + 1 < n:
        line, in_fence = sec_lines[idx]
        next_line, next_in_fence = sec_lines[idx + 1]
        if (
            in_fence
            or next_in_fence
            or not _has_unescaped_pipe(line)
            or not _has_unescaped_pipe(next_line)
        ):
            idx += 1
            continue

        headers = [_norm_header(h) for h in _split_md_row(line)]
        sep_cells = _split_md_row(next_line)
        if not _is_separator_row(sep_cells, len(headers)) or "cli today" not in headers:
            idx += 1
            continue

        found_table = True
        missing_cols = {"flow", "cli today", "web today"} - set(headers)
        if missing_cols:
            raise ValueError(f"section 2 table missing required columns: {sorted(missing_cols)}")
        if not ({"gap", "status"} & set(headers)):
            raise ValueError("section 2 table missing required 'gap' or 'status' column")

        idx += 2
        table_rows = 0
        while idx < n:
            row_line, row_in_fence = sec_lines[idx]
            if row_in_fence or not row_line.strip() or not _has_unescaped_pipe(row_line):
                break
            cells = _split_md_row(row_line)
            if len(cells) != len(headers):
                raise ValueError(
                    f"malformed section 2 table row (expected {len(headers)} cells, got {len(cells)}): {row_line!r}"
                )
            all_rows.append(dict(zip(headers, cells)))
            table_rows += 1
            idx += 1
        if table_rows == 0:
            raise ValueError("section 2 parity table has no data rows")

    if not found_table:
        raise ValueError("section 2 parity table with 'CLI today' column not found")
    return all_rows


def _split_top_level_items(cell: str) -> list[str]:
    """Split a cell on ',' or ';' outside backtick code spans and parentheses."""
    items: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(cell)
    paren_depth = 0
    tick_delim = 0

    while i < n:
        ch = cell[i]
        if ch == "`":
            j = i
            while j < n and cell[j] == "`":
                j += 1
            run = j - i
            if tick_delim == 0:
                tick_delim = run
            elif run == tick_delim:
                tick_delim = 0
            buf.append(cell[i:j])
            i = j
            continue
        if tick_delim == 0:
            if ch == "(":
                paren_depth += 1
            elif ch == ")" and paren_depth > 0:
                paren_depth -= 1
            elif ch in (",", ";") and paren_depth == 0:
                items.append("".join(buf).strip())
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1

    items.append("".join(buf).strip())
    return [item for item in items if item]


def _leading_backtick_span(item: str) -> str | None:
    """If item starts with a backtick code span, return its content; otherwise None."""
    if not item.startswith("`"):
        return None
    j = 0
    n = len(item)
    while j < n and item[j] == "`":
        j += 1
    delim = item[:j]
    end = item.find(delim, j)
    if end == -1:
        return None
    return item[j:end].strip()


def _extract_top_level_cli_spans(cell: str) -> list[str]:
    """Extract only leading backticked command invocations from top-level items in 'CLI today'."""
    spans: list[str] = []
    for item in _split_top_level_items(cell):
        span = _leading_backtick_span(item)
        if span:
            spans.append(span)
    return spans


def _expand_invocation_tokens(span: str) -> list[list[str]]:
    """Normalize a CLI invocation span into token sequences, expanding subcommand groups like check|draft."""
    tokens = span.strip().split()
    if tokens and tokens[0] == "$":
        tokens = tokens[1:]
    if len(tokens) >= 3 and tokens[0] in ("python", "python3") and tokens[1] == "-m" and tokens[2] == "robocoder":
        tokens = tokens[3:]
    elif tokens and tokens[0] == "robocoder":
        tokens = tokens[1:]
    if not tokens:
        return []

    variants: list[list[str]] = [[]]
    for pos, tok in enumerate(tokens):
        if pos < 3 and _GROUP_TOK_RE.match(tok):
            alts = tok.split("|")
            variants = [v + [alt] for v in variants for alt in alts]
        else:
            for v in variants:
                v.append(tok)
    return variants


def section2_cli_commands(
    doc_text: str,
    commands: Iterable[str] | None = None,
) -> set[str]:
    """Return every CLI subcommand from `commands` documented in the section 2 'CLI today' column."""
    actual = cli_subcommands() if commands is None else set(commands)
    actual_tuples = {tuple(cmd.split()) for cmd in actual}
    max_len = max((len(t) for t in actual_tuples), default=0)

    rows = parse_section2_table(doc_text)
    matched: set[str] = set()
    for row in rows:
        spans = _extract_top_level_cli_spans(row["cli today"])
        if not spans:
            continue
        status_col = "gap" if "gap" in row else "status"
        for col in ("flow", "web today", status_col):
            if not row[col].strip():
                raise ValueError(
                    f"section 2 table row for {spans!r} has empty {col!r} cell"
                )
        for span in spans:
            for inv in _expand_invocation_tokens(span):
                for length in range(min(len(inv), max_len), 0, -1):
                    prefix = tuple(inv[:length])
                    if prefix in actual_tuples:
                        matched.add(" ".join(prefix))
                        break
    return matched


def find_undocumented_subcommands(
    doc_text: str,
    commands: Iterable[str] | None = None,
) -> list[str]:
    """Return sorted CLI subcommands missing from the section 2 parity table."""
    actual = cli_subcommands() if commands is None else set(commands)
    documented = section2_cli_commands(doc_text, commands=actual)
    return sorted(actual - documented)


def assert_web_parity(
    doc_path: Path,
    commands: Iterable[str] | None = None,
) -> None:
    """Assert that every CLI subcommand has a row in doc_path's section 2 parity table."""
    actual = cli_subcommands() if commands is None else set(commands)
    if not actual:
        raise AssertionError("cli_subcommands() returned no CLI subcommands")
    doc_text = doc_path.read_text(encoding="utf-8")
    missing = find_undocumented_subcommands(doc_text, commands=actual)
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
        elif in_sec2 and _SECTION_END_RE.match(line):
            in_sec2 = False
        if in_sec2 and _has_unescaped_pipe(line) and needle in line:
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


def test_prose_and_parenthetical_backticks_do_not_hide_missing_commands() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Run an agent | `run --agent A` (default `jail` is `auto`; see `eval`) | none | Whole flow. |\n"
        "| Outside submissions | none yet (planned `submit` in C4/T8) | none | Not a parity gap. |\n"
    )
    missing = find_undocumented_subcommands(
        doc, commands={"run", "eval", "jail", "submit"}
    )
    assert missing == ["eval", "jail", "submit"]


def test_lowercase_metavars_grouped_subcommands_and_prefixes() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Export | `export-lerobot run_dir [--out]` | none | Whole flow. |\n"
        "| Spec | `spec check\\|draft file` | none | Whole flow. |\n"
        "| Prefixed | `python -m robocoder check-V2` | none | Whole flow. |\n"
        "| Sub only | `foo bar` | none | Whole flow. |\n"
    )
    actual = {"export-lerobot", "spec check", "spec draft", "check-V2", "foo", "foo bar"}
    missing = find_undocumented_subcommands(doc, commands=actual)
    # Every documented command matches, while bare 'foo' is NOT falsely satisfied by 'foo bar'.
    assert missing == ["foo"]


def test_commonmark_code_fence_and_heading_boundaries() -> None:
    # A backtick line with backticks in info string is inline code, not a fence opening;
    # inside a real fence, ```markdown is NOT a closing fence and must not expose a fake table.
    doc = (
        "```inline``` starts a prose line before section 2.\n\n"
        "## 2. Parity audit\n\n"
        "```text\n"
        "```markdown\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Fake | `ghost` | none | none |\n"
        "```\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Real | `real-cmd` | none | Whole flow. |\n"
        "\n# Appendix\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Appendix | `appendix-cmd` | none | none |\n"
    )
    missing = find_undocumented_subcommands(
        doc, commands={"real-cmd", "ghost", "appendix-cmd"}
    )
    assert missing == ["appendix-cmd", "ghost"]


def test_multiple_section2_tables_gfm_pipes_and_status_column() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "### Core\n"
        "Flow | **CLI today** | Web today | Status\n"
        "---|---|---|---\n"
        "First | `alpha a \\\\| b` | none | Todo\n\n"
        "### Admin\n"
        "| Flow | CLI today | Web today | Status |\n"
        "|---|---|---|---|\n"
        "| Second | `beta` | none | Todo |\n"
    )
    assert find_undocumented_subcommands(doc, commands={"alpha", "beta"}) == []


def test_empty_command_set_is_rejected() -> None:
    with pytest.raises(AssertionError, match="no CLI subcommands"):
        assert_web_parity(WEB_FIRST_DOC, commands=set())
