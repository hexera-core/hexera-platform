# Responsibility: Verify an ECXML upload's check opens as the file's own thermal model in a real
# browser - the parts as the file groups them, coloured as the 3D draws them, picked from either
# side; the air box drawn faint; no stickers, no opening rows; read-only (INFO-ONLY, 17 Dec: no level
# to pick, no "Mesh this model" - it goes on by itself, the chat says the rest). On dev the set-top box
# came up with six "outlet" rows at "60% sure".
# Boundaries: the check and the skin are the ones the scout serves, built here from a real ECXML
# file (tests/unit/cad/ecxml_models) by the real converter, placement and thermal view; only the
# network is stood in for.
from __future__ import annotations

import json
import re

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "thermal-session"
#: The generic check's words that have no place on a thermal model's panel (as words or the start
#: of one: "outlet_2", "Sure" - not the "sure" in "pressure").
FORBIDDEN = re.compile(r"(?<![a-z])(?:inlet|outlet|sure|triangle|sticker)", re.I)


def _served(doc, work, sized=True):
    """One ECXML document's check and skin, as GET /check and /check/skin serve them."""
    from meshpipeline.application import thermal_view as tv
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.cad.ingest.ecxml import read_ecxml
    from meshpipeline.cad.ingest.ecxml_build import read_ecxml_sidecar
    from meshpipeline.cad.ingest.ecxml_place import place, placed_skin

    src = work / "model.ecxml"
    src.write_bytes(doc.xml())
    canonical = canonicalise(src, work / "out", stem="geometry", ecxml_form="placed")
    sidecar = read_ecxml_sidecar(canonical.path)
    placement = place(read_ecxml(src))
    view = tv.thermal_view(sidecar, placement, detail=tv.detail_levels(placement) if sized else None)
    check = {"status": "ready", "named": True, "skin": True, "pictures": [], "check_mode": "thermal",
             "proposal": {"part": view["title"], "input_kind": "solid-assembly", "flow": "internal",
                          "openings": [], "size_mm": view["domain"]["size_mm"], "up_axis": "+z",
                          "unit": "mm", "unit_fixed": True, "scale_to_m": 0.001},
             "thermal": view}
    return check, placed_skin(placement)


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    from tests.unit.cad.ecxml_models import set_top_box

    return _served(set_top_box(), tmp_path_factory.mktemp("thermal"))


@pytest.fixture(scope="module")
def balls(tmp_path_factory):
    """A package with 226 solder balls in one folder - more than a page - the last one named apart."""
    from tests.unit.cad.ecxml_models import Ecxml, standard_materials

    doc = standard_materials(Ecxml("Ball grid"))
    doc.domain((0.0, 0.0, 0.0), (0.02, 0.02, 0.004))
    doc.block("Substrate", (0.001, 0.001, 0.0012), (0.018, 0.018, 0.0004), "FR4 board", 1.0)
    with doc.assembly("Solder balls"):
        for i in range(15):
            for j in range(15):
                doc.block(f"Ball {i}-{j}", (0.0015 + i * 0.0011, 0.0015 + j * 0.0011, 0.0006),
                          (0.0005, 0.0005, 0.0006), "Aluminium 6063")
        doc.block("Corner ball", (0.0185, 0.0185, 0.0006), (0.0004, 0.0004, 0.0006), "Aluminium 6063")
    return _served(doc, tmp_path_factory.mktemp("balls"), sized=False)


def _open(live, served, session=SESSION, go=False):
    check, skin = served
    check = {**check, "go": go}
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(skin)).replace("__CHECK__", json.dumps(check))
       .replace("__S__", session), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{session}']", timeout=90,
                  what="the thermal stage to initialise")


def test_a_thermal_model_opens_as_the_files_own_model(live, served):
    _open(live, served)
    seen = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      return {{thermal: h.thermal, parts: h.parts(), fellBack: !!window.__fellBack,
        rows: [...root.querySelectorAll('.tm-row[data-region]')].map(r => r.dataset.region),
        groups: [...root.querySelectorAll('.tm-group')].map(g => g.dataset.group),
        swatch: root.querySelector('.tm-row[data-region="PCB"] .tm-sw').style.background,
        pcb: h.color('PCB'),
        title: root.querySelector('.tm-title').textContent,
        strip: [...root.querySelectorAll('.tm-tile')].map(t => t.querySelector('b').textContent + ' ' + t.querySelector('span').textContent),
        air: root.querySelector('.tm-air').textContent,
        controls: [...root.querySelectorAll('.tm-panel :is(input, select, textarea, button:not([aria-expanded]))')].length,
        fans: root.querySelector('.tm-list')?.textContent || '',
        generic: root.querySelectorAll('.gc-pin, .gc-table, .gc-form, .gc-legend, .gc-kind, .gc-flow').length,
        airbox: h.airbox(), xray: h.xray(), caseOpacity: h.opacity('Case'), probes: h.probes(),
        button: !!root.querySelector('.tm-mesh, .tm-level'), text: root.querySelector('.tm-panel').innerText}};
    }})()""")
    assert seen["thermal"] is True and seen["fellBack"] is False
    assert seen["rows"] == ["Case", "PCB", "SoC", "DDR_1", "DDR_2", "PMIC", "Bulk_cap", "SoC_heat_sink"]
    assert sorted(seen["parts"]) == sorted(seen["rows"]) and seen["groups"] == ["Housing", "Mainboard"]
    # the list's swatch is the colour the part is drawn in
    r, g, b = (round(v * 255) for v in seen["pcb"])
    assert seen["swatch"] == f"rgb({r}, {g}, {b})"
    assert seen["title"] == "Set-top box, vented"
    assert seen["strip"] == ["8.7 W total power", "8 parts", "5 materials", "35 °C room air"]
    assert seen["air"] == "180 × 150 × 80 mm, open to the room on all six sides."
    # read-only: nothing to pick and nothing to press - the detail level is the chat's to change
    assert seen["controls"] == 0 and seen["button"] is False, seen
    assert "Mesh this model" not in seen["text"] and "Detail level" not in seen["text"], seen["text"]
    assert "Exhaust fan" in seen["fans"] and "blows +x" in seen["fans"]
    # no stickers, no opening rows, no kind or flow questions; the case seen through; the air box faint
    assert seen["generic"] == 0
    assert seen["airbox"] is True and seen["xray"] is True and seen["caseOpacity"] < 0.5
    assert seen["probes"] == 2
    assert_clean(live, "the thermal stage")


def test_a_part_picked_on_either_side_is_lit_on_both(live, served):
    _open(live, served)
    h = f"window._vdbg['gstage:{SESSION}']"
    root = f"document.getElementById('gstage-{SESSION}')"
    # a row: the part lit, the rest faded, a box round it
    lit = live.evaluate(f"""(() => {{
      {root}.querySelector('.tm-row[data-region="PMIC"]').click();
      return {{sel: {h}.selected(), pmic: {h}.opacity('PMIC'), pcb: {h}.opacity('PCB'), outline: {h}.outline(),
               row: {root}.querySelector('.tm-row.sel')?.dataset.region}};
    }})()""")
    assert lit == {"sel": "PMIC", "pmic": 1, "pcb": pytest.approx(0.12), "outline": True, "row": "PMIC"}, lit
    # the same row again puts every part back
    back = live.evaluate(f"""(() => {{
      {root}.querySelector('.tm-row[data-region="PMIC"]').click();
      return {{sel: {h}.selected(), pcb: {h}.opacity('PCB'), rows: {root}.querySelectorAll('.tm-row.sel').length}};
    }})()""")
    assert back == {"sel": None, "pcb": 1, "rows": 0}, back
    # a click on the part in the view, made by the browser's own mouse, selects its row
    x, y = live.evaluate(f"{h}.screenOf({h}.centreOf('DDR_1'))")
    assert live.evaluate(f"{h}.pickAt({x}, {y})") == "DDR_1"
    live.click(x, y)
    live.wait_for(f"{h}.selected() === 'DDR_1'", timeout=10, what="the clicked part to be selected")
    row = live.evaluate(f"{root}.querySelector('.tm-row.sel')?.dataset.region")
    assert row == "DDR_1"
    # "Show all" in the view puts them back
    shown = live.evaluate(f"""(() => {{
      document.getElementById('gs-all-{SESSION}').click();
      return {{sel: {h}.selected(), rows: {root}.querySelectorAll('.tm-row.sel').length, pcb: {h}.opacity('PCB')}};
    }})()""")
    assert shown == {"sel": None, "rows": 0, "pcb": 1}, shown
    assert_clean(live, "picking parts on the thermal stage")


def test_the_model_goes_on_by_itself_with_nothing_to_press(live, served):
    # opened by the user's words (`go`), the model goes on as the file has it: the server knows it is a thermal model
    # from its own stored check and fills the rest; a detail level is the chat's to say
    _open(live, served, go=True)
    live.wait_for("window.__confirmed !== null", timeout=30, what="the confirmation to be sent")
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")
    done = live.evaluate(f"""(() => ({{
      body: window.__confirmed,
      kept: !!document.getElementById('gstage-{SESSION}'),
      panel: !document.querySelector('#gstage-{SESSION} .tm-panel').hidden,
      wb: document.getElementById('app').classList.contains('wb')}}))()""")
    # the server knows it is a thermal model from its own stored check and fills the rest
    assert done["body"] == {"openings": []}, done
    # THE INTAKE'S ONE VIEWER: the model and its one panel stay beside the conversation until the run starts (17 Dec:
    # the same screen before and after the facts went on)
    assert done["kept"] is True and done["panel"] is True and done["wb"] is True, done
    gone = live.evaluate(f"""(async () => {{
      const {{ endIntake }} = await import('/static/js/viewer/intake_view.js');
      endIntake();
      return {{gone: !document.getElementById('gstage-{SESSION}'),
               wb: document.getElementById('app').classList.contains('wb'),
               hook: !!(window._vdbg && window._vdbg['gstage:{SESSION}'])}};
    }})()""")
    assert gone == {"gone": True, "wb": False, "hook": False}, gone


def test_the_panel_never_speaks_of_openings_roles_or_triangles(live, served):
    check, _ = served
    _open(live, served)
    text = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      root.querySelectorAll('details').forEach(d => d.open = true);          // the build report too
      return [root.textContent, ...[...root.querySelectorAll('[title],[aria-label],[placeholder]')]
        .map(e => [e.title, e.getAttribute('aria-label'), e.getAttribute('placeholder')].join(' '))].join(' ');
    }})()""")
    t = check["thermal"]
    own = set()
    for key in ("tree", "fans", "vents", "resistances", "sources", "compact_models", "probes", "materials"):
        for row in t.get(key) or []:
            own.add(str(row.get("name")))
            own.update(str(p) for p in row.get("path") or [])
    for name in sorted(own, key=len, reverse=True):
        text = text.replace(name, " ")
    assert not FORBIDDEN.search(text), FORBIDDEN.findall(text)
    assert "flows through" not in text and "Proceed" not in text


def test_a_long_folder_shows_a_page_and_a_part_is_picked_from_the_keyboard(live, balls):
    _open(live, balls, session="balls")
    root = "document.getElementById('gstage-balls')"
    h = "window._vdbg['gstage:balls']"
    first = live.evaluate(f"""(() => {{
      const g = [...{root}.querySelectorAll('.tm-group')].find(x => x.dataset.group === 'Solder balls');
      return {{folded: g.classList.contains('folded'), drawn: g.querySelectorAll('.tm-row').length,
               more: g.querySelector('.tm-more')?.textContent, search: !!{root}.querySelector('.tm-search')}};
    }})()""")
    # 227 parts: folded, one page drawn, the rest a click away - no search box: the chat finds a part by its name
    assert first["folded"] is True and first["search"] is False and first["drawn"] == 200, first
    assert first["more"] == "Show 26 more"
    # the part past the first page is drawn when the rest is asked for
    found = live.evaluate(f"""(() => {{
      const g = [...{root}.querySelectorAll('.tm-group')].find(x => x.dataset.group === 'Solder balls');
      if (g.classList.contains('folded')) g.querySelector('.tm-fold').click();     // opened, as a person would
      g.querySelector('.tm-more').click();
      return !!{root}.querySelector('.tm-row[data-region="Corner_ball"]');
    }})()""")
    assert found is True
    # Enter on a row picks it once, and it stays picked
    live.evaluate(f"{root}.querySelector('.tm-row[data-region=\"Corner_ball\"]').focus()")
    live.press("Enter", code="Enter", vk=13)
    live.settle()
    picked = live.evaluate(f"({{sel: {h}.selected(), row: {root}.querySelector('.tm-row.sel')?.dataset.region}})")
    assert picked == {"sel": "Corner_ball", "row": "Corner_ball"}, picked
