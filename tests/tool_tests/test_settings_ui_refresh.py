"""Settings > Runtime "Refresh UI" button (2026-12-16).

The desktop shell is a WebView2 window (no browser reload keys), so the Runtime tab carries
a Refresh UI button that reloads the page from the client files on disk. These assertions
lock the static contract:

  * the button lives INSIDE the Runtime pane (data-pane="runtime") and calls refreshClientUI();
  * runtime-settings.js defines refreshClientUI() and reloads the window (location.reload);
  * the script tag is loaded with a version query (?v=...).
"""
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAIN_PAGE = _REPO_ROOT / "CLIENT/static/main_page"
_SETTINGS_JS = _REPO_ROOT / "CLIENT/static/ui/runtime-settings.js"


def _page():
    """The served page: main_page parts concatenated in sorted order (as Jinja includes them)."""
    return "".join(p.read_text(encoding="utf-8") for p in sorted(_MAIN_PAGE.glob("[0-9]*.html")))


def test_refresh_button_is_inside_the_runtime_pane():
    page = _page()
    pane_start = page.index('id="settingsPaneRuntime"')
    next_pane = page.index('id="settingsPaneMcp"', pane_start)
    button = page.index('id="uiRefreshBtn"', pane_start)

    assert pane_start < button < next_pane
    section = page[button:next_pane]
    assert 'onclick="refreshClientUI()"' in section
    assert "Refresh UI" in section


def test_refresh_function_reloads_the_page():
    script = _SETTINGS_JS.read_text(encoding="utf-8")
    start = script.index("function refreshClientUI()")
    end = script.index("\n}", start)
    body = script[start:end]

    assert "window.location.reload()" in body
    assert "uiRefreshBtn" in body


def test_script_tag_is_versioned():
    includes = (_MAIN_PAGE / "13-script-includes.html").read_text(encoding="utf-8")

    assert "/static/ui/runtime-settings.js?v=20261216a" in includes
