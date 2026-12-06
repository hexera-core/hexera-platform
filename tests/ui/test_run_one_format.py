# Responsibility: Verify THE ONE FORMAT of the run box in a real browser, route by route (owner, 6 Dec: "for every route
#                 and mesher it's something different"): each route's events, as its engines publish them, replayed
#                 through the one dispatch - the four sections, the same five step names under "Creating the mesh", exactly
#                 one bar while a section runs with the one caption format, a new attempt under its own heading with
#                 its reason, and the same kinds of facts once each section is done.
# Boundaries: the console's own modules in the page, fed through core/events.dispatch; no network. With SHOT_DIR set,
#             a picture of the card mid-run and finished is saved per route (the hand-back's screenshots).
from __future__ import annotations

import base64
import json
import os
import re

import pytest

pytestmark = pytest.mark.ui

SECTIONS = ["Choosing the engine", "Designing the mesh", "Creating the mesh", "Reviewing the mesh"]
STEPS = ["Getting the machine ready", "Meshing the surface", "Filling the volume", "Boundary layers",
         "Improving the elements", "Improving the cells"]
CAPTION = re.compile(r"^(?:[A-Z][^·]* · [\d.,]+[kM]? of [\d.,]+[kM]? [a-z ]+ · \d[\w ]*"
                     r"|Still [a-z][^·]* · \d[\w ]*)$")


def _n(t, kind, text, **kw):
    return {"t": t, "type": "narrate", "stage": "builder", "kind": kind, "text": text, **kw}


def _start(engine_line, check="The repair check found nothing to fix"):
    return [{"t": 0, "type": "stage", "stage": "engine_select"},
            {"t": 1, "type": "note", "stage": "engine_select", "text": engine_line, "tone": "info"},
            {"t": 3, "type": "stage", "stage": "repair"},
            {"t": 6, "type": "note", "stage": "repair", "text": check, "tone": "info"},
            {"t": 8, "type": "attempt", "stage": "builder", "n": 1, "of": 3},
            {"t": 8, "type": "note", "stage": "builder", "text": "Designing the mesh", "tone": "info"}]


def _review(t, cells, unit, facts, checks=6):
    facts = [("Count", f"{cells:,} {unit}")] + [f for f in facts if f[0] != "Count"]
    out = [{"t": t, "type": "stage", "stage": "executor"},
           {"t": t, "type": "note", "stage": "executor", "text": "Checking the mesh", "tone": "info"},
           {"t": t + 2, "type": "meshed", "stage": "executor", "cells": cells, "unit": unit}]
    out += [{"t": t + 3 + i, "type": "check", "stage": "executor", "statement": f"Check {i + 1} passes", "ok": True}
            for i in range(checks)]
    out += [{"t": t + 12, "type": "receipt", "stage": "executor", "title": "The mesh",
             "rows": [{"label": k, "value": "", "why": v} for k, v in facts]},
            {"t": t + 14, "type": "stage", "stage": "reviewer"},
            {"t": t + 15, "type": "note", "stage": "reviewer", "text": "Inspecting the mesh against your brief",
             "tone": "info"},
            {"t": t + 60, "type": "narrate", "stage": "reviewer", "kind": "say",
             "text": "The review checked the mesh against your brief, and it passes."},
            {"t": t + 61, "type": "verdict", "stage": "reviewer", "verdict": "PASS", "summary": ""}]
    return out


HEX = "Mesh engine: CAD-fitted mesh (wall layers + cube core) - its cells follow your CAD closely, with wall layers on every wall"
SNAPPY = "Mesh engine: Cube mesh (cut and snapped to the wall) - it copes with complex shapes and keeps their sharp edges"
GMSH = "Mesh engine: Tetrahedral or shell mesh - it meshes any solid or thin-walled part and keeps its curved surfaces"
GRID = "Mesh engine: Cube mesh, one per part (thermal model) - it meshes every part of a thermal model and the gaps between them"
CFD_FACTS = [("Count", "160,216 cells"), ("Worst element", "Worst cell angle 62° (limit 70°)"),
             ("Wall layers", "5 wall layers on 93% of the walls")]
FEA_FACTS = [("Count", "1,204,331 elements"), ("Worst element", "Worst element 0.21 (limit 0.1; 1 is perfect)"),
             ("Thinnest wall", "Thinnest wall 3 elements thick")]
FEA_DESIGN = [_n(10, "measure", "Measuring your part", n=120, of=925, unit="faces"),
              _n(14, "check", "Checking for defects"), _n(20, "plan", "Planning the mesh"),
              {"t": 40, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                  {"label": "Size", "value": "", "why": "About 1.2M elements planned."},
                  {"label": "Element", "value": "", "why": "Meshing the solid with 10-node tetrahedra."},
                  {"label": "Base size", "value": "", "why": "Base size 19.7 mm: a tenth of the part's diagonal (197 mm)."},
                  {"label": "Walls", "value": "", "why": "253 wall areas, the finest 0.759 mm."},
                  {"label": "Hot spots", "value": "", "why": "122 hot spot areas round the holes, the finest 0.296 mm."},
                  {"label": "Rounds", "value": "", "why": "20 round areas, the finest 2.84 mm."}]},
              _n(41, "machine", "Meshing on a faster machine (16 cores)"),
              {"t": 41, "type": "meshing", "stage": "builder", "engine": "Tetrahedral or shell mesh", "budget_s": 5000}]
CFD_DESIGN = [_n(10, "say", "The flow goes around your part, so I'm meshing the space around it."),
              _n(11, "say", "Base cells about 20 mm across, refined down to about 1.2 mm at the walls."),
              _n(12, "say", "5 thin wall layers follow every wall, where the flow changes fastest."),
              {"t": 30, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                  {"label": "Element", "value": "", "why": "Hex-dominant cells, cut and snapped to the wall."},
                  {"label": "Size", "value": "", "why": "About 2.1M cells planned."}]},
              _n(31, "machine", "Meshing on a faster machine (32 cores)"),
              {"t": 31, "type": "meshing", "stage": "builder", "engine": "Cube mesh (cut and snapped to the wall)",
               "budget_s": 3600}]

ROUTES = {
    "cfd_hexcore": dict(
        mid=_start(HEX) + [
            _n(10, "say", "From the flow conditions we assumed: y+ of about 1 at the walls, for water at 2 m/s."),
            _n(12, "say", "The first layer is 0.02 mm high, so the wall is resolved."),
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design",
             "rows": [{"label": "Size", "value": "", "why": "About 192k cells planned."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "CAD-fitted mesh (wall layers + cube core)",
             "budget_s": 0},
            _n(22, "machine", "Sending your part to the mesh machine"), _n(30, "machine", "Getting the mesher ready"),
            _n(200, "refine", "Meshing the wall"), _n(320, "fill", "Filling the volume"),
            _n(420, "layer", "Building boundary layers")],
        end=[_n(520, "fill", "Filling the volume again"), _n(560, "check", "Checking the cells")]
        + _review(600, 160216, "cells", CFD_FACTS),
        total=700, layers=True),
    "cfd_snappy": dict(
        mid=_start(SNAPPY) + CFD_DESIGN + [
            _n(32, "machine", "Sending your part to the mesh machine"),
            _n(60, "measure", "Finding the sharp edges"), _n(80, "fill", "Laying out the starting cells"),
            _n(120, "fill", "Refining the cells around your part", n=1230000, of=2100000, unit="cells")],
        end=[_n(400, "fill", "Fitting the cells to your surfaces"), _n(700, "layer", "Building boundary layers"),
             _n(900, "check", "Improving cell quality"), _n(950, "export", "Naming the boundaries")]
        + _review(980, 2054112, "cells", CFD_FACTS),
        total=1100, layers=True),
    "cfd_fallback_wrap": dict(
        mid=_start(HEX) + [
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design",
             "rows": [{"label": "Size", "value": "", "why": "About 400k cells planned."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "CAD-fitted mesh (wall layers + cube core)"},
            _n(22, "machine", "Getting the mesher ready"), _n(100, "refine", "Meshing the wall"),
            _n(200, "fill", "Filling the volume"),
            {"t": 260, "type": "stage", "stage": "executor"},
            {"t": 262, "type": "check", "stage": "executor", "statement": "The mesh is structurally sound", "ok": False},
            {"t": 270, "type": "note", "stage": "engine_select", "tone": "info",
             "text": "The CAD-fitted mesh could not mesh this shape: its wall came out open in 2 places · trying a "
                     "cube mesh (cut and snapped to the wall) next"},
            {"t": 271, "type": "attempt", "stage": "builder", "n": 2, "of": 3}] + [dict(e, t=e["t"] + 270)
                                                                                     for e in CFD_DESIGN] + [
            _n(310, "refine", "Wrapping the part in a clean wall"),
            _n(420, "fill", "Refining the cells around your part", n=800000, of=2100000, unit="cells")],
        end=[_n(700, "layer", "Building boundary layers"), _n(900, "check", "Improving cell quality")]
        + _review(950, 1988211, "cells", CFD_FACTS),
        total=1060, layers=True, attempt=True),
    "fea_gmsh": dict(
        mid=_start(GMSH, "The repair check found nothing to fix; 4 tiny edges and 336 sliver faces, meshed as they are")
        + FEA_DESIGN + [
            _n(42, "machine", "Sending your part to the mesh machine"), _n(50, "machine", "Getting the mesher ready"),
            _n(70, "refine", "Meshing the surfaces"), _n(110, "refine", "Setting the element sizes"),
            _n(140, "fill", "Filling the volume", n=420000, of=1200000, unit="elements")],
        end=[_n(300, "check", "Improving the elements", n=1204331, unit="elements"),
             _n(400, "check", "Curving the elements onto the surface"), _n(450, "export", "Writing the solver files")]
        + _review(470, 1204331, "elements", FEA_FACTS),
        total=560, layers=False),
    "fea_ftetwild": dict(
        mid=_start(GMSH) + FEA_DESIGN + [
            _n(42, "machine", "Getting the mesher ready"), _n(60, "refine", "Meshing the surfaces"),
            _n(90, "fill", "Filling the volume", n=1100000, of=1200000, unit="elements"),
            _n(200, "check", "Improving the elements"),
            _n(260, "plan", "The last try missed a quality check · trying again: smaller elements where 40 elements "
                            "in the ribs fell short", n=2, unit="attempts"),
            _n(261, "machine", "Meshing on a faster machine (16 cores)"), _n(270, "refine", "Meshing the surfaces"),
            _n(300, "fill", "Filling the volume", n=1300000, of=1300000, unit="elements"),
            _n(420, "plan", "The first way could not meet every check · trying again a different way", n=3,
               unit="attempts"),
            _n(421, "machine", "Meshing on a faster machine (16 cores)"),
            _n(430, "fill", "Filling the volume a second way"),
            _n(600, "check", "Refining the elements to the sizes asked for", n=6, of=20, unit="rounds")],
        end=[_n(800, "check", "Improving the elements, round by round", n=20, of=20, unit="rounds"),
             _n(900, "export", "Naming the faces after your CAD")]
        + _review(920, 1402119, "elements", FEA_FACTS),
        total=1010, layers=False, attempt=True),
    "shell": dict(
        mid=_start(GMSH) + [
            _n(10, "measure", "Measuring your part", n=40, of=227, unit="faces"),
            {"t": 30, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                {"label": "Element", "value": "", "why": "Quad-dominant shell elements on the mid-surface."},
                {"label": "Base size", "value": "", "why": "Base size 3 mm, as your notes asked."},
                {"label": "Holes", "value": "", "why": "A ring of 12 elements round every hole."},
                {"label": "Finest", "value": "", "why": "Finest 1 mm round the 14 holes."},
                {"label": "Size", "value": "", "why": "About 9.4k elements planned."}]},
            _n(31, "machine", "Meshing on this machine (8 cores)"),
            {"t": 31, "type": "meshing", "stage": "builder", "engine": "Tetrahedral or shell mesh", "budget_s": 2400},
            _n(40, "measure", "Making the mid-surface"),
            _n(90, "refine", "Meshing the faces", n=140, of=227, unit="faces")],
        end=[_n(200, "refine", "First mesh done: 9,412 elements, 96% quads"),
             _n(260, "check", "Using the time left for more quality passes"),
             _n(300, "check", "Quality pass 1: worst warpage 18.2°", n=1, of=6, unit="rounds"),
             _n(500, "check", "Quality pass 6: worst warpage 14.1°", n=6, of=6, unit="rounds")]
        + _review(560, 9388, "shell elements", [("Count", "9,388 shell elements"),
                                                 ("Worst element", "Worst element 0.55 (limit 0.6; 1 is perfect)"),
                                                 ("Thinnest wall", "Thinnest wall 1 element thick")]),
        total=640, layers=False),
    "ecxml_thermal": dict(
        mid=_start(GRID) + [
            _n(10, "say", "Standard detail: up to 4M cells."),
            _n(11, "say", "At least 3 cells through every thin layer."),
            _n(12, "say", "2 cells across every gap between parts."),
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                {"label": "Element", "value": "", "why": "Cube cells, one region per part."},
                {"label": "Base size", "value": "", "why": "Base size 2 mm across the board."},
                {"label": "Finest", "value": "", "why": "Finest 0.1 mm through the 35 µm copper films."},
                {"label": "Size", "value": "", "why": "About 3.6M cells planned."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "Cube mesh, one per part (thermal model)"},
            _n(22, "machine", "Getting the mesher ready"), _n(60, "fill", "Laying out the starting cells"),
            _n(90, "fill", "Refining the cells around your part", n=2400000, of=3600000, unit="cells")],
        end=[_n(300, "fill", "Fitting the cells to your surfaces"), _n(400, "check", "Checking the cells")]
        + _review(430, 3488120, "cells", [("Count", "3,488,120 cells"),
                                           ("Worst element", "Worst cell angle 41° (limit 70°)")]),
        total=520, layers=False),
}

SETUP = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount(); Stage.ensureProc();
  const T0 = Date.now() - (__TOTAL__ + 30) * 1000, iso = (t) => new Date(T0 + t * 1000).toISOString();
  Stage.clock(iso(0));
  let cur = null;
  const ev = (e) => { const {t, ...rest} = e; cur = dispatch({...rest, ts: iso(t)}, Stage, cur); };
  const vis = (el) => !!el && el.offsetParent !== null && !el.closest('[hidden]');
  const txt = (sel) => [...document.querySelectorAll(sel)].filter(vis).map((e) => e.textContent.trim());
  const card = () => ({
    sections: txt('.proc .tl-node.rr .nm'),
    bars: [...document.querySelectorAll('.proc .rr-bar')].filter(vis).length,
    captions: txt('.proc .rr-now'),
    steps: txt('.proc [data-row=build] .rr-steps li .rs-t'),
    heads: txt('.proc .rr-try-h'), why: txt('.proc .rr-try-why'),
    engine: txt('.proc [data-row=engine] .rr-facts li:not(.rr-count)'),
    design: txt('.proc [data-row=design] .rr-facts li:not(.rr-count)'),
    review: txt('.proc [data-row=review] .rr-nums li'),
    verdict: txt('.proc [data-row=review] .rr-verdict-h'),
    text: document.querySelector('.proc').textContent });
  const sc = document.querySelector('#stage .scroll'); if (sc) { sc.style.overflow = 'visible'; sc.style.height = 'auto'; }
"""


def _shot(live, name):
    out = os.environ.get("SHOT_DIR")
    if not out:
        return
    rect = live.evaluate("""(() => { window.scrollTo(0, 0);
      const r = document.querySelector('.proc').getBoundingClientRect();
      return {x: r.left - 12, y: r.top + window.scrollY - 12, w: r.width + 24, h: r.height + 24}; })()""")
    shot = live._send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True,
                                                 "clip": {"x": max(0, rect["x"]), "y": max(0, rect["y"]),
                                                          "width": rect["w"], "height": rect["h"], "scale": 1}})
    with open(os.path.join(out, f"{name}.png"), "wb") as fh:
        fh.write(base64.b64decode(shot["data"]))


def _replay(live, route, part):
    r = ROUTES[route]
    events = r["mid"] if part == "mid" else r["mid"] + r["end"]
    body = "events.forEach(ev);" + ("" if part == "mid" else f"""
      Stage.final({{pass: true, reviewOutcome: 'passed', createdAt: iso(0), endedAt: iso({r['total']}), attempts: 1}});""")
    return live.evaluate("(async () => {" + SETUP.replace("__TOTAL__", str(r["total"])) + "const events = "
                         + json.dumps(events) + ";" + body
                         + "await new Promise((res) => setTimeout(res, 1200)); Stage.drawLive(); return card(); })()",
                         timeout=60)


def _in_order(steps):
    idx = [STEPS.index(s) if s in STEPS else -1 for s in steps]
    return -1 not in idx and idx == sorted(idx)


@pytest.mark.parametrize("route", list(ROUTES))
def test_a_route_runs_in_the_one_format(live, route):
    live._send("Emulation.setDeviceMetricsOverride", {"width": 1000, "height": 1400, "deviceScaleFactor": 1,
                                                       "mobile": False})
    mid = _replay(live, route, "mid")
    _shot(live, f"{route}_mid")
    assert mid["sections"] == SECTIONS, mid["sections"]
    # exactly one bar while a section runs, and one caption in the one format
    assert mid["bars"] == 1, (route, mid["bars"], mid["captions"])
    assert len(mid["captions"]) == 1 and CAPTION.match(mid["captions"][0]), (route, mid["captions"])
    assert mid["steps"] and _in_order(mid["steps"]), (route, mid["steps"])
    if ROUTES[route].get("attempt"):
        assert mid["heads"] and re.match(r"^Attempt \d( of \d)?$", mid["heads"][-1]), (route, mid["heads"])
        assert mid["why"] and "·" in mid["why"][-1], (route, mid["why"])
    # never a mesher's own words or an internal name on the card
    assert not re.search(r"snappy|cfMesh|fTetWild|bodyfit|hex core|rung|LAD-|\.json|Traceback", mid["text"], re.I)

    end = _replay(live, route, "end")
    _shot(live, f"{route}_done")
    assert end["sections"] == SECTIONS
    assert end["bars"] == 0 and not end["captions"], (route, end["captions"])
    assert end["steps"] and _in_order(end["steps"]), (route, end["steps"])
    has_layers = "Boundary layers" in end["steps"]
    assert has_layers == ROUTES[route]["layers"] or (not ROUTES[route]["layers"] and route == "ecxml_thermal"
                                                      and has_layers), (route, end["steps"])
    # the same kinds of facts in every finished section
    assert 2 <= len(end["engine"]) <= 4 and end["engine"][0].startswith(("CAD-fitted", "Cube mesh", "Tetrahedral")), end
    assert end["engine"][1].startswith("Why: ") and end["engine"][2].startswith("CAD check: "), end["engine"]
    assert 2 <= len(end["design"]) <= 4, (route, end["design"])
    assert any(re.search(r"planned|up to", d) for d in end["design"]), (route, end["design"])
    assert end["verdict"] == ["Passed"], end["verdict"]
    assert 3 <= len(end["review"]) <= 4 and end["review"][0][0].isdigit(), (route, end["review"])
    assert end["review"][-1].startswith("Took "), end["review"]
