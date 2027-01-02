"""The generated docs page on a phone and in a browser tab: scrollable tables, icons; plus the README mascot."""
import re
import struct
from pathlib import Path

import pytest
from PIL import Image

from robocoder.leaderboard import render_html

REPO = Path(__file__).resolve().parents[1]
MASCOT = REPO / "web" / "mascot"
TABLE = (["agent"], [["claude"]])
REGION = r'<div class="scroll" role="region" aria-label="([^"]+)" tabindex="0"><table>.*?</table></div>'
COMMITTED = (REPO / "docs" / "index.html").read_text(encoding="utf-8")


def test_every_table_sits_in_a_named_focusable_scroll_region() -> None:
    page = render_html(TABLE, TABLE, (["agent"], [["claude"]], 1), ranking=TABLE, web_rel="../web")
    assert re.findall(REGION, page, re.S) == ["Ranking table", "Overall table", "Per task table", "Trials table"]
    assert page.count("<table>") == 4
    assert ".scroll{overflow-x:auto" in page


def test_page_is_laid_out_at_the_phone_width() -> None:
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in render_html(TABLE, TABLE)


def test_page_links_the_foreman_icons_only_when_it_has_a_web_directory() -> None:
    page = render_html(TABLE, TABLE, web_rel="../web")
    assert '<link rel="icon" type="image/png" sizes="32x32" href="../web/mascot/favicon-32.png">' in page
    assert '<link rel="apple-touch-icon" href="../web/mascot/favicon-180.png">' in page
    assert "data:," not in page
    assert '<link rel="icon" href="data:,">' in render_html(TABLE, TABLE)


def test_committed_docs_page_has_the_generated_head_and_scroll_regions() -> None:
    head = re.search(r"<!doctype.*?</head>", render_html(TABLE, TABLE, web_rel="../web"), re.S).group(0)
    assert COMMITTED.startswith(head)
    assert len(re.findall(REGION, COMMITTED, re.S)) == COMMITTED.count("<table>") >= 2  # Overall and Per task; Trials is there only when the board has rows


@pytest.mark.parametrize("size", [32, 180])
def test_icons_are_small_square_pngs(size: int) -> None:
    data = (MASCOT / f"favicon-{size}.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (size, size)
    assert len(data) < 20_000


def test_readme_picture_has_no_box_on_github_in_light_or_dark_mode() -> None:
    picture = Image.open(MASCOT / "pose-front.png")
    assert (picture.mode, picture.size) == ("RGBA", (240, 240))  # twice the 120 px it is shown at
    alpha = picture.getchannel("A")
    assert [alpha.getpixel(at) for at in ((0, 0), (239, 0), (0, 239), (239, 239))] == [0, 0, 0, 0]
    assert alpha.getpixel((120, 120)) == 255  # foreman himself is there


def test_readme_opens_with_a_small_foreman_above_the_title() -> None:
    top = (REPO / "README.md").read_text(encoding="utf-8").split("\n# robocoder\n")[0]
    assert re.fullmatch(r'<img src="web/mascot/pose-front\.png" width="120" alt="[^"]{0,40}">\n', top)
