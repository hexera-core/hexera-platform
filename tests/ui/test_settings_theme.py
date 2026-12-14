# Responsibility: Verify the header's Settings menu in a real browser - the gear opens it, Light and Neutral change the
# tokens the page and the viewport read, the choice survives a reload, and an open mesh view re-reads its backdrop.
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


def test_the_gear_opens_the_menu_and_esc_closes_it(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert live.evaluate(f"{GEAR}.title") == "Settings"
    assert live.evaluate(f"{POP}.hidden") is True
    _click_el(live, GEAR)
    menu = live.evaluate(f"""(() => ({{hidden: {POP}.hidden, expanded: {GEAR}.getAttribute('aria-expanded'),
      labels: [...{POP}.querySelectorAll('.set-l')].map(e => e.textContent),
      choices: [...{POP}.querySelectorAll('button')].map(b => [b.textContent, b.getAttribute('aria-pressed')])}}))()""")
    assert menu == {"hidden": False, "expanded": "true", "labels": ["Appearance", "Viewport"],
                    "choices": [["Dark", "true"], ["Light", "false"], ["Charcoal", "true"], ["Neutral", "false"]]}, menu
    live.press("Escape", code="Escape", vk=27)
    after = live.evaluate(f"({{hidden: {POP}.hidden, focus: document.activeElement.id}})")
    assert after == {"hidden": True, "focus": "settings-btn"}, after
    assert_clean(live, "the Settings menu")


def test_light_sets_the_theme_and_changes_the_tokens(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert live.evaluate("document.documentElement.dataset.theme") == "dark"
    assert _token(live, "--background") == "#0c0c0c"
    _choose(live, "theme", "light")
    assert live.evaluate("document.documentElement.dataset.theme") == "light"
    assert _token(live, "--background") == "#f4f2ed"
    assert live.evaluate("getComputedStyle(document.body).backgroundColor") != "rgb(5, 5, 5)"
    assert live.evaluate("localStorage.getItem('hexera.theme')") == "light"
    pressed = live.evaluate(f"[...{POP}.querySelectorAll('button[aria-pressed=\"true\"]')].map(b => b.textContent)")
    assert pressed == ["Light", "Charcoal"], pressed
    assert_clean(live, "Light")


def test_neutral_paints_the_viewport_navy_to_slate(live):
    live.wait_for(GEAR, what="the Settings gear")
    assert _token(live, "--viewer-canvas-top") == "#141311"
    _choose(live, "viewport", "neutral")
    assert live.evaluate("document.documentElement.dataset.viewport") == "neutral"
    assert _token(live, "--viewer-canvas-top") == "#0c182a"
    assert _token(live, "--viewer-canvas") == "#32455a"
    # and its light form under Light
    _choose(live, "theme", "light")
    assert _token(live, "--viewer-canvas-top") == "#c9d3de"
    assert_clean(live, "Neutral")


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


def test_an_open_mesh_view_re_reads_its_backdrop_on_a_change(live, tmp_path):
    _open(live, _payload(tmp_path, shear=0.0), JOB)
    live.wait_for(f"window._vdbg['{JOB}'] && window._vdbg['{JOB}'].scene", timeout=30, what="the mesh viewer")
    before = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert before["reads"] == 0
    assert before["top"] == pytest.approx(_hex("#141311"), abs=2e-3), before
    assert before["foot"] == pytest.approx(_hex("#38332e"), abs=2e-3), before
    _choose(live, "theme", "light")
    light = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert light["reads"] == 1, light
    assert light["top"] == pytest.approx(_hex("#d9d6d0"), abs=2e-3), light
    assert light["foot"] == pytest.approx(_hex("#f1efea"), abs=2e-3), light
    _choose(live, "viewport", "neutral")
    neutral = live.evaluate(f"window._vdbg['{JOB}'].scene()")
    assert neutral["reads"] == 2, neutral
    assert neutral["top"] == pytest.approx(_hex("#c9d3de"), abs=2e-3), neutral
    # the snapshot paints the backdrop on screen now, not the one the view opened on
    corner = live.evaluate(f"""(async () => {{ const r = await window._vdbg['{JOB}:tools'].snapshot({{scale: 1}});
      const px = r.canvas.getContext('2d').getImageData(1, 1, 1, 1).data; return [px[0], px[1], px[2]]; }})()""",
                           timeout=60)
    assert corner == pytest.approx([0xc9, 0xd3, 0xde], abs=4), corner
    assert_clean(live, "a mesh view across a Settings change")


def test_the_console_wears_the_same_choice_before_its_first_paint():
    # ui/index.html and the console's dashboard layout carry one and the same line
    page = (REPO / "ui" / "index.html").read_text()
    console = (REPO / "apps" / "console" / "src" / "app" / "_components" / "appearance-script.ts").read_text()
    line = console.split("'")[1]
    assert line in page
    assert "hexera.theme" in line and "hexera.viewport" in line
    layout = (REPO / "apps" / "console" / "src" / "app" / "(dashboard)" / "layout.tsx").read_text()
    assert "APPEARANCE_SCRIPT" in layout
