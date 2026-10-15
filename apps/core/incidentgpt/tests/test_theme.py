"""The console's one visual theme.

Server-rendered HTML can't be unit-tested for how it *looks*, so these
pin the properties that have actually gone wrong or must never:

- the white frame (a page whose <body> had the browser's default margin
  and no background, so a dark panel floated inside a light border);
- a light mode (the old incident pages followed the OS theme and turned
  white);
- a CSS variable the markup uses but the theme never defines (renders as
  "no colour" with no error);
- an external font or script (the console must work offline in a demo
  room);
- text colours too dim to read (the charter audits WCAG 2.2 AA).

How it looks is checked by eye against the running console.
"""
import pathlib
import re

import pytest
from incidentgpt.api import theme, ui

UI_SOURCE = pathlib.Path(ui.__file__).read_text(encoding="utf-8")


def _tokens() -> dict[str, str]:
    root = re.search(r":root\s*\{(.*?)\n\}", theme.THEME_CSS, re.DOTALL).group(1)
    return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", root))


# --- no white frame, no light mode -----------------------------------


def test_html_and_body_have_no_margin_and_a_dark_background():
    rule = re.search(r"html\s*,\s*body\s*\{(.*?)\}", theme.THEME_CSS, re.DOTALL).group(1)
    assert re.search(r"margin:\s*0", rule)
    assert "var(--void)" in rule


def test_the_theme_is_dark_regardless_of_the_system_setting():
    assert "color-scheme: dark" in theme.THEME_CSS
    assert "prefers-color-scheme" not in theme.THEME_CSS


def test_the_page_tells_the_browser_it_is_dark():
    page = theme.document("T", "<p>x</p>")
    assert '<meta name="color-scheme" content="dark">' in page


# --- the theme is self-contained -------------------------------------


def test_every_variable_the_markup_uses_is_defined():
    defined = set(_tokens())
    used = set(re.findall(r"var\((--[a-z0-9-]+)", theme.THEME_CSS))
    used |= set(re.findall(r"var\((--[a-z0-9-]+)", UI_SOURCE))
    assert used - defined == set()


def test_nothing_is_fetched_from_another_host():
    page = theme.document("T", "<p>x</p>")
    login_page = theme.login_document(next_path="/")
    for text in (page, login_page):
        assert "@import" not in text
        assert "<link" not in text
        assert "<script src" not in text
        assert "googleapis" not in text
        assert not re.search(r"url\(\s*['\"]?https?:", text)


def test_motion_can_be_turned_off():
    assert "prefers-reduced-motion: reduce" in theme.THEME_CSS


# --- legible -----------------------------------------------------------


def _luminance(hex_colour: str) -> float:
    value = hex_colour.strip().lstrip("#")
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("text", ["--fg", "--muted", "--dim", "--cyan", "--ok", "--warn", "--bad", "--violet"])
@pytest.mark.parametrize("surface", ["--void", "--panel-solid"])
def test_text_colours_meet_wcag_aa_on_the_surfaces_they_sit_on(text, surface):
    tokens = _tokens()
    assert _contrast(tokens[text], tokens[surface]) >= 4.5


# --- the shell ---------------------------------------------------------


def test_a_page_has_the_hud_with_navigation_and_sign_out():
    page = theme.document("T", "<p>x</p>", active="incidents")
    assert "<header class='hud'>" in page
    assert "action='/logout'" in page
    assert "href='/ui'" in page


def test_the_active_section_is_marked_for_assistive_technology():
    page = theme.document("T", "<p>x</p>", active="incidents")
    assert re.search(r"href='/ui'[^>]*aria-current='page'", page)
    assert not re.search(r"href='/'[^>]*aria-current", page)


def test_a_full_screen_page_can_leave_the_hud_out():
    page = theme.document("T", "<p>x</p>", hud=False)
    assert "class='hud'" not in page


def test_the_title_is_escaped():
    page = theme.document("<script>alert(1)</script>", "<p>x</p>")
    assert "<script>alert(1)</script>" not in page


def test_ui_pages_are_built_on_the_shared_theme():
    response = ui._page("Incident list", "<p>body</p>")
    text = response.body.decode()
    assert "class='hud'" in text
    assert "<div class='wrap'><p>body</p></div>" in text
    assert theme.THEME_CSS in text


# --- the login page ----------------------------------------------------


def test_the_login_page_has_the_form_and_no_hud():
    page = theme.login_document(next_path="/ui")
    assert 'action="/login"' in page
    assert 'name="username"' in page
    assert 'type="password"' in page
    assert 'name="next" value="/ui"' in page
    assert "class='hud'" not in page


def test_the_login_page_labels_its_inputs():
    page = theme.login_document(next_path="/")
    assert 'for="username"' in page and 'id="username"' in page
    assert 'for="password"' in page and 'id="password"' in page


def test_a_refusal_is_announced_to_screen_readers():
    page = theme.login_document(next_path="/", error="Credentials not recognised.")
    assert 'role="alert"' in page
    assert "Credentials not recognised." in page


def test_the_login_page_escapes_what_it_echoes():
    page = theme.login_document(next_path="/", username='"><script>alert(1)</script>')
    assert "<script>alert(1)</script>" not in page


def test_the_login_page_says_when_login_is_not_configured():
    page = theme.login_document(next_path="/", configured=False)
    assert "not configured" in page.lower()
