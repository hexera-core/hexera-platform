# Responsibility: Verify the header's Settings menu in a real browser - the gear opens it, Light and each colour set
# change the tokens the page and the viewport read, the choice survives a reload, and an open mesh view re-reads its
# backdrop.
# Boundaries: the mesh is the backend's own payload for three unit hexahedra in a row; only the network is stood in
# for. It asserts attributes, computed tokens and what the scene holds, never pixels.
from __future__ import annotations

from pathlib import Path

import pytest
from conftest import assert_clean
from test_heatmap import _open, _payload

pytestmark = pytest.mark.ui

REPO = Path(__file__).parents[2]
JOB = "set-job"
GEAR = "document.getElementById('settings-btn')"
POP = "document.getElementById('settings-pop')"
# THE MENU LEFT THE WORKSPACE (Areen, 18 Dec: "keep our theme only"): the workspace hides the gear and wears Hexera's
# own theme (dark, Charcoal); test_ws_frame checks that. The menu's own tests stay here, skipped, until shell/appearance.js
# goes; the console's first-paint line and the byte-identical copy still hold and still run.
GONE = pytest.mark.skip(reason="the Appearance menu left the workspace (Areen, 18 Dec); see test_ws_frame")


# the colour sets, in the menu's order: (value, name, viewport top, viewport foot, panel background)
# (16 Dec refit, css/refit.css: Charcoal first and the default, its warm light brighter at the foot)
SETS = [
    ("charcoal", "Charcoal", "#0a0a0a", "#3a3935", "#0c0c0c"),
    ("cae", "Classic CAE", "#1b3a5c", "#8aa5c0", "#14171b"),
    ("softblue", "Soft blue", "#121a24", "#46586c", "#0c0c0c"),
    ("neutral", "Neutral", "#0c182a", "#32455a", "#0c0c0c"),
    ("studio", "Studio grey", "#3a3d42", "#a3a8ae", "#0c0c0c"),
    ("teal", "Deep teal", "#0b1c20", "#355258", "#0d1213"),
    ("blueprint", "Blueprint", "#0d2747", "#3d6a96", "#0f1828"),
    ("slate", "Slate", "#222a35", "#5b6b7d", "#1d222a"),
]


def _hex(c: str) -> list[float]:
    return [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]


@pytest.fixture(autouse=True)
def _forget_the_choice(live):
    # the browser is shared by the whole session: a Light left behind would dress every later test in it
    live.evaluate("localStorage.removeItem('hexera.theme'); localStorage.removeItem('hexera.viewport')")
    yield
    live.evaluate("localStorage.removeItem('hexera.theme'); localStorage.removeItem('hexera.viewport')")


def _click_el(live, selector_js: str) -> None:
    x, y = live.evaluate(f"""(() => {{ const r = {selector_js}.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live.click(x, y)


def _choose(live, kind: str, value: str) -> None:
    if live.evaluate(f"{POP}.hidden"):
        _click_el(live, GEAR)
    _click_el(live, f"document.querySelector('#settings-pop button[data-kind=\"{kind}\"][data-value=\"{value}\"]')")
    live.settle(0.2)


def _token(live, name: str) -> str:
    return live.evaluate(f"getComputedStyle(document.documentElement).getPropertyValue('{name}').trim()")


@GONE
def test_the_gear_opens_the_menu_and_esc_closes_it(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert live.evaluate(f"{GEAR}.title") == "Settings"
    assert live.evaluate(f"{POP}.hidden") is True
    _click_el(live, GEAR)
    menu = live.evaluate(f"""(() => ({{hidden: {POP}.hidden, expanded: {GEAR}.getAttribute('aria-expanded'),
      labels: [...{POP}.querySelectorAll('.set-l')].map(e => e.textContent),
      choices: [...{POP}.querySelectorAll('button')].map(b => [b.textContent, b.getAttribute('aria-pressed')])}}))()""")
    assert menu == {"hidden": False, "expanded": "true", "labels": ["Appearance", "Colours"],
                    "choices": [["Dark", "true"], ["Light", "false"]]
                    + [[name, str(v == "charcoal").lower()] for v, name, *_ in SETS]}, menu
    # each swatch is drawn by its own set's tokens: its panel colour, whatever set the page wears
    swatches = live.evaluate(f"""[...{POP}.querySelectorAll('.set-sw')].map(s => [s.dataset.viewport,
      getComputedStyle(s).backgroundColor, getComputedStyle(s).getPropertyValue('--viewer-canvas-top').trim()])""")
    want = [[v, "rgb({}, {}, {})".format(*(int(bg[i:i + 2], 16) for i in (1, 3, 5))), top] for v, _, top, _, bg in SETS]
    assert swatches == want, swatches
    live.press("Escape", code="Escape", vk=27)
    after = live.evaluate(f"({{hidden: {POP}.hidden, focus: document.activeElement.id}})")
    assert after == {"hidden": True, "focus": "settings-btn"}, after
    assert_clean(live, "the Settings menu")


@GONE
def test_light_sets_the_theme_and_changes_the_tokens(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert live.evaluate("document.documentElement.dataset.theme") == "dark"
    assert live.evaluate("document.documentElement.dataset.viewport") == "charcoal"   # nothing saved: Charcoal
    assert _token(live, "--background") == "#0c0c0c"
    _choose(live, "theme", "light")
    assert live.evaluate("document.documentElement.dataset.theme") == "light"
    assert _token(live, "--background") == "#f4f2ed"
    assert live.evaluate("getComputedStyle(document.body).backgroundColor") != "rgb(5, 5, 5)"
    assert live.evaluate("localStorage.getItem('hexera.theme')") == "light"
    pressed = live.evaluate(f"[...{POP}.querySelectorAll('button[aria-pressed=\"true\"]')].map(b => b.textContent)")
    assert pressed == ["Light", "Charcoal"], pressed
    assert_clean(live, "Light")


@GONE
def test_charcoal_is_the_default_and_each_set_paints_its_own_colours(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert live.evaluate("localStorage.getItem('hexera.viewport')") is None
    # nothing saved: Charcoal, the studio light of the 16 Dec refit (Classic CAE is the menu's second)
    assert [_token(live, "--viewer-canvas-top"), _token(live, "--viewer-canvas")] == ["#0a0a0a", "#3a3935"]
    for value, name, top, foot, bg in SETS:
        _choose(live, "viewport", value)
        got = {"attr": live.evaluate("document.documentElement.dataset.viewport"),
               "saved": live.evaluate("localStorage.getItem('hexera.viewport')"),
               "top": _token(live, "--viewer-canvas-top"), "foot": _token(live, "--viewer-canvas"),
               "bg": _token(live, "--background"),
               "pressed": live.evaluate(f"[...{POP}.querySelectorAll('.set-list button[aria-pressed=\"true\"]')]"
                                        ".map(b => b.textContent)")}
        assert got == {"attr": value, "saved": value, "top": top, "foot": foot, "bg": bg, "pressed": [name]}, got
        # the chat sits on the right panel's colour; the input strip is a step lighter
        strip = live.evaluate("""(() => { const c = getComputedStyle(document.documentElement);
          return [getComputedStyle(document.getElementById('app')).backgroundColor,
                  c.getPropertyValue('--background').trim(), c.getPropertyValue('--surface-2').trim()]; })()""")
        assert strip[0] == "rgb({}, {}, {})".format(*(int(bg[i:i + 2], 16) for i in (1, 3, 5))), (value, strip)
        assert strip[2] != strip[1], (value, strip)
    assert_clean(live, "every colour set")


@GONE
def test_blueprint_wears_amber_in_dark_and_light_keeps_its_own_accent(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert _token(live, "--accent") == "#d21319"
    _choose(live, "viewport", "blueprint")
    assert [_token(live, "--accent"), _token(live, "--focus")] == ["#e8a33d", "#f0b45a"]
    _choose(live, "theme", "light")
    assert _token(live, "--accent") == "#d21319"
    assert _token(live, "--focus") == _token(live, "--accent-text") == "#b5161b"
    assert_clean(live, "Blueprint")


@GONE
def test_light_keeps_paper_panels_and_its_own_light_viewport(live):
    live.wait_for(GEAR, what="the Settings gear")
    _choose(live, "theme", "light")
    for value, *_ in SETS:
        _choose(live, "viewport", value)
        warm = value in ("charcoal", "studio")
        want = ["#d9d6d0", "#f1efea"] if warm else ["#c9d3de", "#eef2f6"]
        got = [_token(live, "--viewer-canvas-top"), _token(live, "--viewer-canvas"), _token(live, "--background")]
        assert got == want + ["#f4f2ed"], (value, got)
    assert_clean(live, "Light across the colour sets")


@GONE
@pytest.mark.parametrize("saved,worn,top", [("charcoal", "charcoal", "#0a0a0a"), ("neutral", "neutral", "#0c182a"),
                                            ("ember", "charcoal", "#0a0a0a"), ("cae", "cae", "#1b3a5c")])
def test_an_old_saved_value_still_applies(live, base_url, saved, worn, top):
    live.wait_for(GEAR, what="the Settings gear")
    live.evaluate(f"localStorage.setItem('hexera.viewport', '{saved}')")
    live.open(f"{base_url}/ui", ready="!!document.documentElement.dataset.viewport")
    assert live.evaluate("document.documentElement.dataset.viewport") == worn
    live.wait_for(GEAR, what="the Settings gear after a reload")
    assert _token(live, "--viewer-canvas-top") == top
    _click_el(live, GEAR)
    pressed = live.evaluate(f"[...{POP}.querySelectorAll('.set-list button[aria-pressed=\"true\"]')].map(b => b.dataset.value)")
    assert pressed == [worn], pressed
    assert_clean(live, f"a saved {saved}")


@GONE
def test_the_choice_survives_a_reload_and_is_worn_before_the_page_script(live, base_url):
    live.wait_for(GEAR, what="the Settings gear")
    _choose(live, "theme", "light")
    _choose(live, "viewport", "neutral")
    # the attributes are on <html> as soon as the document exists: the inline script, not main.js, put them there
    live.open(f"{base_url}/ui", ready="!!document.documentElement.dataset.theme")
    early = live.evaluate("[document.documentElement.dataset.theme, document.documentElement.dataset.viewport]")
    assert early == ["light", "neutral"], early
    live.wait_for(GEAR, what="the Settings gear after a reload")
    assert _token(live, "--background") == "#f4f2ed"
    _click_el(live, GEAR)
    pressed = live.evaluate(f"[...{POP}.querySelectorAll('button[aria-pressed=\"true\"]')].map(b => b.textContent)")
    assert pressed == ["Light", "Neutral"], pressed
    assert_clean(live, "a reload in Light and Neutral")


@GONE
def test_an_open_mesh_view_re_reads_its_backdrop_on_a_change(live, tmp_path):
    _open(live, _payload(tmp_path, shear=0.0), JOB)
    live.wait_for(f"window._vdbg['{JOB}'] && window._vdbg['{JOB}'].scene", timeout=30, what="the mesh viewer")
    before = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert before["reads"] == 0
    assert before["top"] == pytest.approx(_hex("#0a0a0a"), abs=2e-3), before      # Charcoal, the default
    assert before["foot"] == pytest.approx(_hex("#3a3935"), abs=2e-3), before
    _choose(live, "viewport", "teal")
    teal = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert teal["reads"] == 1, teal
    assert teal["top"] == pytest.approx(_hex("#0b1c20"), abs=2e-3), teal
    assert teal["foot"] == pytest.approx(_hex("#355258"), abs=2e-3), teal
    _choose(live, "viewport", "charcoal")
    _choose(live, "theme", "light")
    light = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert light["reads"] == 3, light
    assert light["top"] == pytest.approx(_hex("#d9d6d0"), abs=2e-3), light
    assert light["foot"] == pytest.approx(_hex("#f1efea"), abs=2e-3), light
    _choose(live, "viewport", "neutral")
    neutral = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert neutral["reads"] == 4, neutral
    assert neutral["top"] == pytest.approx(_hex("#c9d3de"), abs=2e-3), neutral
    # the snapshot paints the backdrop on screen now, not the one the view opened on
    corner = live.evaluate(f"""(async () => {{ const r = await window._vdbg['{JOB}:tools'].snapshot({{bg: 'scene', scale: '1'}});
      return r.corner.slice(0, 3); }})()""", timeout=60)
    assert corner == pytest.approx([0xc9, 0xd3, 0xde], abs=4), corner
    assert_clean(live, "a mesh view across a Settings change")


def test_the_console_wears_the_same_choice_before_its_first_paint():
    # ui/index.html and the console's dashboard layout carry one and the same line
    page = (REPO / "ui" / "index.html").read_text()
    console = (REPO / "apps" / "console" / "src" / "app" / "_components" / "appearance-script.ts").read_text()
    line = console.split("'")[1]
    assert line in page
    assert "hexera.theme" in line and "hexera.viewport" in line
    # it accepts every set the menu offers, and falls back to Charcoal (16 Dec refit)
    js = (REPO / "ui" / "js" / "shell" / "appearance.js").read_text()
    for value, name, *_ in SETS:
        assert f"|{value}|" in line.replace("(", "|").replace(")", "|"), value
        assert f'["{value}", "{name}"]' in js, value
    assert ':"charcoal"' in line
    layout = (REPO / "apps" / "console" / "src" / "app" / "(dashboard)" / "layout.tsx").read_text()
    assert "APPEARANCE_SCRIPT" in layout


def test_the_console_serves_the_same_bytes_as_ui():
    # the console's static copy of ui/js and ui/css is byte-identical, so both wear the same sets
    for sub in ("js", "css"):
        src, dst = REPO / "ui" / sub, REPO / "apps" / "console" / "public" / "static" / sub
        a = {p.relative_to(src): p.read_bytes() for p in src.rglob("*") if p.is_file()}
        b = {p.relative_to(dst): p.read_bytes() for p in dst.rglob("*") if p.is_file()}
        assert a.keys() == b.keys(), sub
        assert [k for k in a if a[k] != b[k]] == [], sub
