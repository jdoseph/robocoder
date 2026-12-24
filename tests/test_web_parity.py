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

_SECTION2_RE = re.compile(r"^ {0,3}##\s+2\.\s+Parity\s+audit\b", re.IGNORECASE)
_SECTION_END_RE = re.compile(r"^ {0,3}#{1,2}(?:[ \t]+|$)")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_INDENTED_CODE_RE = re.compile(r"^(?: {4}|\t)")
_TABLE_BREAK_RE = re.compile(
    r"^ {0,3}(?:#{1,6}(?:[ \t]|$)|>|[-*+][ \t]+|\d{1,9}[.)][ \t]+)"
)
_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_LEAD_CONJ_RE = re.compile(r"^(?:and|or)\s+", re.IGNORECASE)
_TOP_LEVEL_CONJ_RE = re.compile(r"\s+(?:and|or)\s+(?=`)", re.IGNORECASE)
_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_GROUP_TOK_RE = re.compile(
    r"^(?:\(([A-Za-z0-9._-]+(?:\|[A-Za-z0-9._-]+)+)\)"
    r"|\{([A-Za-z0-9._-]+(?:\|[A-Za-z0-9._-]+)+)\}"
    r"|([A-Za-z0-9._-]+(?:\|[A-Za-z0-9._-]+)+))$"
)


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


def _comment_still_open(line: str, start: int = 0) -> bool:
    """Return True if an HTML comment open at `start` stays unclosed at EOL."""
    pos = start
    in_c = True
    while True:
        if in_c:
            end = line.find("-->", pos)
            if end == -1:
                return True
            in_c = False
            pos = end + 3
        else:
            nxt = line.find("<!--", pos)
            if nxt == -1:
                return False
            in_c = True
            pos = nxt + 4


def _iter_non_code_state(lines: Iterable[str]) -> Iterable[tuple[str, bool]]:
    """Yield (line, ignored) tracking CommonMark fenced code blocks and HTML comments."""
    in_fence = False
    fence_char = ""
    fence_len = 0
    in_comment = False

    for line in lines:
        if in_fence:
            match = _FENCE_CLOSE_RE.match(line)
            if match and match.group(1)[0] == fence_char and len(match.group(1)) >= fence_len:
                in_fence = False
            yield line, True
            continue

        if in_comment:
            in_comment = _comment_still_open(line, 0)
            yield line, True
            continue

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

        stripped = line.lstrip(" ")
        leading_spaces = len(line) - len(stripped)
        if leading_spaces <= 3 and stripped.startswith("<!--"):
            in_comment = _comment_still_open(stripped, 4)
            yield line, True
            continue

        yield line, False


def _has_unescaped_pipe(line: str) -> bool:
    i = 0
    n = len(line)
    while i < n:
        if line[i] == "\\" and i + 1 < n and line[i + 1] in ("\\", "|"):
            i += 2
            continue
        if line[i] == "|":
            return True
        i += 1
    return False


def _split_md_row(line: str) -> list[str]:
    """Split a GFM table row into stripped cells, respecting \\\\ and \\| escapes."""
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
        if ch == "\\" and i + 1 < n and s[i + 1] == "\\":
            buf.append("\\\\")
            i += 2
            continue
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
    return len(cells) == expected_cols and all(_SEP_CELL_RE.match(c) for c in cells)


def _extract_section2_lines(doc_text: str) -> list[tuple[str, bool]]:
    """Return (line, ignored) pairs inside '## 2. Parity audit' up to the next H1/H2."""
    in_section = False
    collected: list[tuple[str, bool]] = []
    for line, ignored in _iter_non_code_state(doc_text.splitlines()):
        if not ignored:
            if not in_section:
                if _SECTION2_RE.match(line):
                    in_section = True
                continue
            if _SECTION_END_RE.match(line):
                break
        if in_section:
            collected.append((line, ignored))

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
        line, ignored = sec_lines[idx]
        next_line, next_ignored = sec_lines[idx + 1]
        if (
            ignored
            or next_ignored
            or _INDENTED_CODE_RE.match(line)
            or _INDENTED_CODE_RE.match(next_line)
            or _TABLE_BREAK_RE.match(line)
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
            row_line, row_ignored = sec_lines[idx]
            if (
                row_ignored
                or not row_line.strip()
                or _INDENTED_CODE_RE.match(row_line)
                or _TABLE_BREAK_RE.match(row_line)
                or not _has_unescaped_pipe(row_line)
            ):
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


def _find_closing_backticks(text: str, start: int, run: int) -> int:
    """Return end index of the matching exact-length closing backtick run, or -1."""
    i = start
    n = len(text)
    while i < n:
        if text[i] == "`":
            k = i
            while k < n and text[k] == "`":
                k += 1
            if k - i == run:
                return k
            i = k
            continue
        i += 1
    return -1


def _split_top_level_items(cell: str) -> list[str]:
    """Split a cell on ',', ';', '/', <br>, or top-level 'and'/'or' between command spans."""
    items: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(cell)
    paren_depth = 0

    while i < n:
        ch = cell[i]
        if ch == "`":
            j = i
            while j < n and cell[j] == "`":
                j += 1
            run = j - i
            close_end = _find_closing_backticks(cell, j, run)
            if close_end != -1:
                buf.append(cell[i:close_end])
                i = close_end
            else:
                # CommonMark §6.1: an unmatched opening backtick run is literal text.
                buf.append(cell[i:j])
                i = j
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif paren_depth == 0:
            if ch in (",", ";", "/"):
                items.append("".join(buf).strip())
                buf = []
                i += 1
                continue
            if ch == "<":
                br_match = _BR_TAG_RE.match(cell, i)
                if br_match:
                    items.append("".join(buf).strip())
                    buf = []
                    i = br_match.end()
                    continue
            if ch.isspace():
                conj_match = _TOP_LEVEL_CONJ_RE.match(cell, i)
                if conj_match and _leading_backtick_span("".join(buf).strip()) is not None:
                    items.append("".join(buf).strip())
                    buf = []
                    i = conj_match.end()
                    continue
        buf.append(ch)
        i += 1

    items.append("".join(buf).strip())
    cleaned: list[str] = []
    for idx, item in enumerate(items):
        if not item:
            continue
        if idx > 0:
            item = _LEAD_CONJ_RE.sub("", item).strip()
        if item:
            cleaned.append(item)
    return cleaned


def _is_only_parenthetical_notes(text: str) -> bool:
    """Return True if text consists solely of whitespace and balanced (...) parentheticals."""
    i = 0
    n = len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        if text[i] != "(":
            return False
        depth = 0
        while i < n:
            ch = text[i]
            if ch == "`":
                j = i
                while j < n and text[j] == "`":
                    j += 1
                close_end = _find_closing_backticks(text, j, j - i)
                i = close_end if close_end != -1 else j
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        if depth != 0:
            return False
    return True


def _leading_backtick_span(item: str) -> str | None:
    """Return content of a leading CommonMark code span if no non-parenthetical prose follows."""
    if not item.startswith("`"):
        return None
    j = 0
    n = len(item)
    while j < n and item[j] == "`":
        j += 1
    delim_len = j

    close_end = _find_closing_backticks(item, j, delim_len)
    if close_end == -1:
        return None
    close_start = close_end - delim_len
    remainder = item[close_end:].strip()
    if remainder and not _is_only_parenthetical_notes(remainder):
        return None
    return item[delim_len:close_start].strip()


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
    if (
        len(tokens) >= 3
        and tokens[0] in ("python", "python3")
        and tokens[1] == "-m"
        and tokens[2] in ("robocoder", "robocoder.cli")
    ):
        tokens = tokens[3:]
    elif tokens and tokens[0] == "robocoder":
        tokens = tokens[1:]
    if not tokens:
        return []

    variants: list[list[str]] = [[]]
    for pos, tok in enumerate(tokens):
        group_match = _GROUP_TOK_RE.match(tok) if pos < 3 else None
        if group_match:
            inner = group_match.group(1) or group_match.group(2) or group_match.group(3)
            alts = inner.split("|")
            variants = [v + [alt] for v in variants for alt in alts]
        else:
            for v in variants:
                v.append(tok)
    return variants


def _match_cli_cell(cell: str, actual_tuples: set[tuple[str, ...]], max_len: int) -> set[str]:
    """Return every command in actual_tuples matched by top-level spans in a 'CLI today' cell."""
    matched: set[str] = set()
    for span in _extract_top_level_cli_spans(cell):
        for inv in _expand_invocation_tokens(span):
            for length in range(min(len(inv), max_len), 0, -1):
                prefix = tuple(inv[:length])
                if prefix in actual_tuples:
                    matched.add(" ".join(prefix))
                    break
    return matched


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
        for col in ("flow", "web today"):
            if not row[col].strip():
                raise ValueError(
                    f"section 2 table row for {spans!r} has empty {col!r} cell"
                )
        status_cols = [col for col in ("gap", "status") if col in row]
        if not any(row[col].strip() for col in status_cols):
            raise ValueError(
                f"section 2 table row for {spans!r} has empty {'/'.join(status_cols)!r} cell"
            )
        matched |= _match_cli_cell(row["cli today"], actual_tuples, max_len)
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


def _delete_row_for_command(
    doc_text: str,
    target_cmd: str,
    commands: Iterable[str] | None = None,
) -> str:
    """Return a copy of doc_text with the section 2 parity table row documenting target_cmd deleted."""
    actual = cli_subcommands() if commands is None else set(commands)
    actual_tuples = {tuple(cmd.split()) for cmd in actual}
    max_len = max((len(t) for t in actual_tuples), default=0)

    raw_lines = doc_text.splitlines(keepends=True)
    states = list(_iter_non_code_state(doc_text.splitlines()))
    in_sec2 = False
    headers: list[str] | None = None
    in_table = False
    removed = 0
    out: list[str] = []

    idx = 0
    n = len(raw_lines)
    while idx < n:
        raw = raw_lines[idx]
        line, ignored = states[idx]

        if not ignored:
            if not in_sec2:
                if _SECTION2_RE.match(line):
                    in_sec2 = True
            elif _SECTION_END_RE.match(line):
                in_sec2 = False
                in_table = False
                headers = None

        if in_sec2 and not in_table and not ignored and idx + 1 < n:
            next_line, next_ignored = states[idx + 1]
            if (
                not next_ignored
                and not _INDENTED_CODE_RE.match(line)
                and not _INDENTED_CODE_RE.match(next_line)
                and not _TABLE_BREAK_RE.match(line)
                and _has_unescaped_pipe(line)
                and _has_unescaped_pipe(next_line)
            ):
                cand_headers = [_norm_header(h) for h in _split_md_row(line)]
                sep_cells = _split_md_row(next_line)
                if _is_separator_row(sep_cells, len(cand_headers)) and "cli today" in cand_headers:
                    headers = cand_headers
                    in_table = True
                    out.append(raw)
                    out.append(raw_lines[idx + 1])
                    idx += 2
                    continue

        if in_table:
            if (
                ignored
                or not line.strip()
                or _INDENTED_CODE_RE.match(line)
                or _TABLE_BREAK_RE.match(line)
                or not _has_unescaped_pipe(line)
            ):
                in_table = False
                headers = None
            else:
                assert headers is not None
                cells = _split_md_row(line)
                if len(cells) == len(headers):
                    row = dict(zip(headers, cells))
                    if target_cmd in _match_cli_cell(row["cli today"], actual_tuples, max_len):
                        removed += 1
                        idx += 1
                        continue

        out.append(raw)
        idx += 1

    assert removed == 1, (
        f"expected to delete exactly 1 section 2 parity row for {target_cmd!r}, deleted {removed}"
    )
    return "".join(out)


def test_all_cli_subcommands_in_web_first_section_2() -> None:
    assert_web_parity(WEB_FIRST_DOC)


def test_export_lerobot_is_web_covered() -> None:
    rows = parse_section2_table(WEB_FIRST_DOC.read_text(encoding="utf-8"))
    row = next(r for r in rows if r["cli today"].startswith("`export-lerobot"))
    assert "`#/details/run/<id>`" in row["web today"] and "`POST /api/export/lerobot`" in row["web today"]
    assert not row["gap"].startswith("Whole flow")
    # The doc claim is backed by code: the server routes it and the page calls it.
    assert '"/api/export/lerobot"' in (REPO_ROOT / "robocoder" / "serve.py").read_text(encoding="utf-8")
    assert '"/api/export/lerobot"' in (REPO_ROOT / "web" / "pages" / "export.js").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "target_cmd",
    [
        "eval",
        # 'regrade' is also mentioned in another row's 'Gap' column and in prose:
        # deleting its row must still fail.
        "regrade",
        # Nested subcommand also mentioned in section 2 intro prose:
        "spec check",
    ],
)
def test_parity_guard_fails_when_table_row_deleted(
    tmp_path: Path,
    target_cmd: str,
) -> None:
    broken_text = _delete_row_for_command(
        WEB_FIRST_DOC.read_text(encoding="utf-8"), target_cmd
    )
    assert find_undocumented_subcommands(broken_text) == [target_cmd]

    broken_doc = tmp_path / "WEB_FIRST.md"
    broken_doc.write_text(broken_text, encoding="utf-8")
    with pytest.raises(AssertionError, match="missing from") as exc_info:
        assert_web_parity(broken_doc)
    assert target_cmd in str(exc_info.value)


def test_parity_guard_fails_when_multi_command_row_deleted(tmp_path: Path) -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Keep | `list` | none | Whole flow. |\n"
        "| Combined | `heldout init-salt`, `heldout-salt [--new]` | none | Whole flow. |\n"
    )
    cmds = {"list", "heldout init-salt", "heldout-salt"}
    broken_text = _delete_row_for_command(doc, "heldout init-salt", commands=cmds)
    assert find_undocumented_subcommands(broken_text, commands=cmds) == [
        "heldout init-salt",
        "heldout-salt",
    ]
    broken_doc = tmp_path / "WEB_FIRST.md"
    broken_doc.write_text(broken_text, encoding="utf-8")
    with pytest.raises(AssertionError, match="missing from") as exc_info:
        assert_web_parity(broken_doc, commands=cmds)
    assert "heldout init-salt, heldout-salt" in str(exc_info.value)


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
        "First | `alpha\\|gamma` | none | Todo\n\n"
        "### Admin\n"
        "| Flow | CLI today | Web today | Status |\n"
        "|---|---|---|---|\n"
        "| Second | `beta` | none | Todo |\n"
    )
    assert find_undocumented_subcommands(doc, commands={"alpha", "gamma", "beta"}) == []


def test_empty_command_set_is_rejected() -> None:
    with pytest.raises(AssertionError, match="no CLI subcommands"):
        assert_web_parity(WEB_FIRST_DOC, commands=set())


def test_escaped_backslash_before_pipe_splits_gfm_cells() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Windows path C:\\\\| `export-lerobot` | none | Whole flow. |\n"
    )
    assert _has_unescaped_pipe(r"foo\\|bar") is True
    assert _has_unescaped_pipe(r"foo\|bar") is False
    assert _has_unescaped_pipe(r"foo\\\|bar") is False
    rows = parse_section2_table(doc)
    assert rows[0]["flow"] == "Windows path C:\\\\"
    assert find_undocumented_subcommands(doc, commands={"export-lerobot"}) == []


def test_module_cli_invocation_prefix_is_recognized() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Export | `python -m robocoder.cli export-lerobot run_dir` | none | Whole flow. |\n"
    )
    assert find_undocumented_subcommands(doc, commands={"export-lerobot"}) == []


def test_commonmark_exact_backtick_run_lengths() -> None:
    assert _leading_backtick_span("``foo ```bar``") == "foo ```bar"
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Valid double | ``export-lerobot ```arg``` `` | none | Whole flow. |\n"
        "| Unclosed | `ghost`` | none | Whole flow. |\n"
    )
    missing = find_undocumented_subcommands(doc, commands={"export-lerobot", "ghost"})
    assert missing == ["ghost"]


def test_indented_code_block_and_html_comment_tables_are_ignored() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "Example:\n\n"
        "    | Flow | CLI today | Web today | Gap |\n"
        "    |---|---|---|---|\n"
        "    | Fake indented | `ghost-indented` | none | none |\n\n"
        "<!--\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Fake comment | `ghost-comment` | none | none |\n"
        "-->\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Real | `real-cmd` | none | Whole flow. |\n"
        "### Notes: `a | b`\n\n"
        " ## 3. Next section\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Later | `later-cmd` | none | none |\n"
    )
    missing = find_undocumented_subcommands(
        doc,
        commands={"real-cmd", "ghost-indented", "ghost-comment", "later-cmd"},
    )
    assert missing == ["ghost-comment", "ghost-indented", "later-cmd"]


def test_trailing_prose_rejected_and_multi_command_separators_supported() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Run | `run --agent A`; `eval` runs internally | none | Whole flow. |\n"
        "| Future | none yet, `submit` planned in C4 | none | Not a parity gap. |\n"
        "| Slash | `cmd-a` / `cmd-b` | none | Whole flow. |\n"
        "| Comma and | `cmd-c`, and `cmd-d` | none | Whole flow. |\n"
        "| Break | `cmd-e`<br>`cmd-f` | none | Whole flow. |\n"
    )
    missing = find_undocumented_subcommands(
        doc,
        commands={"run", "eval", "submit", "cmd-a", "cmd-b", "cmd-c", "cmd-d", "cmd-e", "cmd-f"},
    )
    assert missing == ["eval", "submit"]


def test_gap_and_status_column_combinations_and_validation_errors() -> None:
    # Gap + Status with empty Gap on a completed row must succeed.
    both_cols = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap | Status |\n"
        "|---|---|---|---|---|\n"
        "| Browse tasks | `list` | `#/tasks` | | Done |\n"
    )
    assert find_undocumented_subcommands(both_cols, commands={"list"}) == []

    # Missing required columns
    with pytest.raises(ValueError, match="missing required columns"):
        parse_section2_table(
            "## 2. Parity audit\n\n| CLI today | Gap |\n|---|---|\n| `list` | Whole |\n"
        )
    with pytest.raises(ValueError, match="gap.*status"):
        parse_section2_table(
            "## 2. Parity audit\n\n| Flow | CLI today | Web today |\n|---|---|---|\n| Browse | `list` | none |\n"
        )
    # Wrong cell count
    with pytest.raises(ValueError, match="malformed section 2 table row"):
        parse_section2_table(
            "## 2. Parity audit\n\n| Flow | CLI today | Web today | Gap |\n|---|---|---|---|\n| Browse | `a | b` | none | Whole |\n"
        )
    # Zero data rows
    with pytest.raises(ValueError, match="no data rows"):
        parse_section2_table(
            "## 2. Parity audit\n\n| Flow | CLI today | Web today | Gap |\n|---|---|---|---|\n"
        )
    # Empty cells on a documented-command row
    for bad_row, bad_col in [
        ("| | `list` | none | Whole |", "flow"),
        ("| Browse | `list` | | Whole |", "web today"),
        ("| Browse | `list` | none | |", "gap"),
    ]:
        with pytest.raises(ValueError, match=bad_col):
            section2_cli_commands(
                f"## 2. Parity audit\n\n| Flow | CLI today | Web today | Gap |\n|---|---|---|---|\n{bad_row}\n",
                commands={"list"},
            )


def test_collect_subcommands_handles_optional_parents_and_aliases() -> None:
    root = argparse.ArgumentParser(prog="demo")
    sub = root.add_subparsers(dest="cmd", required=True)

    p_opt_runnable = sub.add_parser("runnable-parent")
    p_opt_runnable.set_defaults(func=lambda args: None)
    p_opt_runnable.add_subparsers(dest="sub", required=False).add_parser("child")

    p_opt_nonrunnable = sub.add_parser("nonrunnable-parent")
    p_opt_nonrunnable.add_subparsers(dest="sub", required=False).add_parser("leaf")

    sub.add_parser("primary", aliases=["p", "prim"])

    assert _collect_subcommands(root) == {
        "runnable-parent",
        "runnable-parent child",
        "nonrunnable-parent leaf",
        "primary",
    }


def test_html_comment_lines_follow_commonmark_and_handle_chained_comments() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "<!-- note --> <!--\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Chained | `ghost-chain` | none | none |\n"
        "-->\n\n"
        "<!-- open\n"
        "--> <!--\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Reopened | `ghost-reopen` | none | none |\n"
        "-->\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Real | `real-cmd` | none | Whole flow. |\n"
        "<!-- comment --> | Fake | `ghost-prefix` | none | Whole flow. |\n"
    )
    missing = find_undocumented_subcommands(
        doc,
        commands={"real-cmd", "ghost-chain", "ghost-reopen", "ghost-prefix"},
    )
    assert missing == ["ghost-chain", "ghost-prefix", "ghost-reopen"]


def test_conjunction_joined_commands_without_comma_and_prose_guard() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Salt | `heldout init-salt` and `heldout-salt [--new]` | none | Whole flow. |\n"
        "| Spec | `spec check SPEC` or `spec draft GOAL` | none | Whole flow. |\n"
        "| Future | none yet or `ghost-future` | none | Not a parity gap. |\n"
    )
    missing = find_undocumented_subcommands(
        doc,
        commands={
            "heldout init-salt",
            "heldout-salt",
            "spec check",
            "spec draft",
            "ghost-future",
        },
    )
    assert missing == ["ghost-future"]


def test_list_item_with_pipe_terminates_section2_table() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Keep | `list` | none | Whole flow. |\n"
        "- Note: see `spec check|draft` above.\n"
    )
    assert find_undocumented_subcommands(doc, commands={"list"}) == []
    assert find_undocumented_subcommands(doc, commands={"list", "spec check"}) == ["spec check"]


def test_parenthesized_and_braced_subcommand_groups_are_expanded() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Spec parens | `spec (check\\|draft) SPEC` | none | Whole flow. |\n"
        "| Heldout braces | `heldout {init-salt\\|rotate-salt}` | none | Whole flow. |\n"
    )
    missing = find_undocumented_subcommands(
        doc,
        commands={"spec check", "spec draft", "heldout init-salt", "heldout rotate-salt"},
    )
    assert missing == []


def test_unclosed_backtick_run_does_not_swallow_following_commands() -> None:
    doc = (
        "## 2. Parity audit\n\n"
        "| Flow | CLI today | Web today | Gap |\n"
        "|---|---|---|---|\n"
        "| Recovery | ``unclosed, `real-cmd` | none | Whole flow. |\n"
    )
    assert find_undocumented_subcommands(doc, commands={"real-cmd"}) == []

