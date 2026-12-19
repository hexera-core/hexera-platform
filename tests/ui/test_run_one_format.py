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

SECTIONS = ["Checking your CAD", "Choosing the engine", "Designing the mesh", "Creating the mesh", "Reviewing the mesh"]
STEPS = ["Getting the machine ready", "Meshing the surface", "Filling the volume", "Boundary layers",
         "Improving the elements", "Improving the cells"]
CAPTION = re.compile(r"^(?:[A-Z][^·]* · [\d.,]+[kM]? of (?:about )?[\d.,]+[kM]? [a-z ]+ · \d[\w ]*"
                     r"|Still [a-z][^·]* · \d[\w ]*|(?![A-Z][a-z]+ing\b)[A-Z][^·]* · \d[\w ]*)$")


#: a small stand-in for a reviewer's picture (a plain PNG), so the notes can be seen above the pictures
PICTURE = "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"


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
           {"t": t + 2, "type": "meshed", "stage": "executor", "cells": cells, "unit": unit},
           {"t": t + 2, "type": "narrate", "stage": "executor", "kind": "check", "text": "Running the checks", "n": 0,
            "of": checks + 5, "unit": "checks"}]
    out += [{"t": t + 3 + i, "type": "check", "stage": "executor", "statement": f"Check {i + 1} passes", "ok": True}
            for i in range(checks)]
    out += [{"t": t + 12, "type": "receipt", "stage": "executor", "title": "The mesh",
             "rows": [{"label": k, "value": "", "why": v} for k, v in facts]},
            {"t": t + 14, "type": "stage", "stage": "reviewer"},
            {"t": t + 15, "type": "note", "stage": "reviewer", "text": "Inspecting the mesh against your brief",
             "tone": "info"},
            {"t": t + 30, "type": "screenshot", "stage": "reviewer", "image": PICTURE, "caption": "Mesh, front"},
            {"t": t + 60, "type": "narrate", "stage": "reviewer", "kind": "say",
             "text": "The review checked the mesh against your brief, and it passes."},
            {"t": t + 61, "type": "verdict", "stage": "reviewer", "verdict": "PASS", "summary": ""}]
    return out


HEX = "Mesh engine: Hex core (wall layers + cube core) - its cells follow your CAD closely, with wall layers on every wall"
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
              {"t": 41, "type": "meshing", "stage": "builder", "engine": "gmsh", "budget_s": 5000}]
CFD_DESIGN = [_n(10, "say", "The flow goes around your part, so I'm meshing the space around it."),
              _n(11, "say", "Base cells about 20 mm across, refined down to about 1.2 mm at the walls."),
              _n(12, "say", "5 thin wall layers follow every wall, where the flow changes fastest."),
              {"t": 30, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                  {"label": "Element", "value": "", "why": "Hex-dominant cells, cut and snapped to the wall."},
                  {"label": "Size", "value": "", "why": "About 2.1M cells planned."}]},
              _n(31, "machine", "Meshing on a faster machine (32 cores)"),
              {"t": 31, "type": "meshing", "stage": "builder", "engine": "snappy",
               "budget_s": 3600}]

ROUTES = {
    "cfd_hexcore": {
        "mid": _start(HEX) + [
            _n(10, "say", "From the flow conditions we assumed: y+ estimate of about 1 at the walls, for water at 2 m/s."),
            _n(12, "say", "The first layer is 0.02 mm high, so the wall is resolved."),
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design",
             "rows": [{"label": "Size", "value": "", "why": "About 192k cells planned."},
                      {"label": "Element", "value": "",
                       "why": "Hexahedral cells: a cube core, with wall layers on every wall."},
                      {"label": "Base size", "value": "",
                       "why": "Base cells 24 mm across, refined down to 0.8 mm at the walls."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "bodyfit",
             "budget_s": 0},
            _n(22, "machine", "Sending your part to the mesh machine"), _n(30, "machine", "Getting the mesher ready"),
            _n(200, "refine", "Meshing the wall"), _n(320, "fill", "Filling the volume"),
            _n(420, "layer", "Building boundary layers")],
        "end": [_n(520, "fill", "Filling the volume again"), _n(560, "check", "Checking the cells")]
        + _review(600, 160216, "cells", CFD_FACTS),
        "total": 700, "layers": True},
    "cfd_snappy": {
        "mid": _start(SNAPPY) + CFD_DESIGN + [
            _n(32, "machine", "Sending your part to the mesh machine"),
            _n(60, "measure", "Finding the sharp edges"), _n(80, "fill", "Laying out the starting cells"),
            _n(120, "fill", "Refining the cells around your part", n=1230000, of=2100000, unit="cells")],
        "end": [_n(400, "fill", "Fitting the cells to your surfaces"), _n(700, "layer", "Building boundary layers"),
             _n(900, "check", "Improving cell quality"), _n(950, "export", "Naming the boundaries")]
        + _review(980, 2054112, "cells", CFD_FACTS),
        "total": 1100, "layers": True},
    "cfd_fallback_wrap": {
        "mid": _start(HEX) + [
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design",
             "rows": [{"label": "Size", "value": "", "why": "About 400k cells planned."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "bodyfit"},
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
        "end": [_n(700, "layer", "Building boundary layers"), _n(900, "check", "Improving cell quality")]
        + _review(950, 1988211, "cells", CFD_FACTS),
        "total": 1060, "layers": True, "attempt": True},
    "fea_gmsh": {
        "mid": _start(GMSH, "The repair check found nothing to fix; 4 tiny edges and 336 sliver faces, meshed as they are")
        + FEA_DESIGN + [
            _n(42, "machine", "Sending your part to the mesh machine"), _n(50, "machine", "Getting the mesher ready"),
            _n(70, "refine", "Meshing the surfaces"), _n(110, "refine", "Setting the element sizes"),
            _n(140, "fill", "Filling the volume", n=420000, of=1200000, unit="elements")],
        "end": [_n(300, "check", "Improving the elements", n=1204331, unit="elements"),
             _n(400, "check", "Curving the elements onto the surface"), _n(450, "export", "Writing the solver files")]
        + _review(470, 1204331, "elements", FEA_FACTS + [
            ("Note", "Element sizes change faster than 1.3x from one element to the next near face 4 (at most 1.8x); "
                     "the mesh is valid")]),
        "total": 560, "layers": False, "outcome": "passed_with_notes",
        "notes": ["Reviewer note: The elements on the fillet near face 9 are stretched along the edge."]},
    "fea_ftetwild": {
        "mid": _start(GMSH) + FEA_DESIGN + [
            _n(42, "machine", "Getting the mesher ready"), _n(60, "refine", "Meshing the surfaces"),
            _n(90, "fill", "Filling the volume", n=1100000, of=1200000, unit="elements"),
            _n(200, "check", "Improving the elements"),
            _n(260, "plan", "5 flat or inside-out elements could not be mended in place · trying again: smaller "
                            "elements where 40 elements in the ribs fell short", n=2, of=3, unit="attempts"),
            _n(261, "machine", "Meshing on a faster machine (16 cores)"), _n(270, "refine", "Meshing the surfaces"),
            _n(300, "fill", "Filling the volume", n=1300000, of=1300000, unit="elements"),
            _n(420, "plan", "1,240 flat or inside-out elements spread through the mesh, too many to mend in place · "
                            "trying again a different way", n=3, of=4, unit="attempts"),
            _n(421, "machine", "Meshing on a faster machine (16 cores)"),
            _n(430, "fill", "Filling the volume a second way"),
            _n(600, "check", "Refining the elements to the sizes asked for", n=6, of=20, unit="rounds")],
        "end": [_n(800, "check", "Improving the elements, round by round", n=20, of=20, unit="rounds"),
             _n(880, "say", "Mended 113 elements in place near face 14", n=113, unit="mended"),
             _n(900, "export", "Naming the faces after your CAD")]
        + _review(920, 1402119, "elements", FEA_FACTS),
        "total": 1010, "layers": False, "attempt": True},
    "shell": {
        "mid": _start(GMSH) + [
            _n(10, "measure", "Measuring your part", n=40, of=227, unit="faces"),
            {"t": 30, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                {"label": "Element", "value": "", "why": "Quad-dominant shell elements on the mid-surface."},
                {"label": "Base size", "value": "", "why": "Base size 3 mm, as your notes asked."},
                {"label": "Holes", "value": "", "why": "A ring of 12 elements round every hole."},
                {"label": "Finest", "value": "", "why": "Finest 1 mm round the 14 holes."},
                {"label": "Size", "value": "", "why": "About 9.4k elements planned."}]},
            _n(31, "machine", "Meshing on this machine (8 cores)"),
            {"t": 31, "type": "meshing", "stage": "builder", "engine": "gmsh", "budget_s": 2400},
            _n(40, "measure", "Making the mid-surface"),
            _n(90, "refine", "Meshing the faces", n=140, of=227, unit="faces")],
        "end": [_n(200, "refine", "First mesh done: 9,412 elements, 96% quads"),
             _n(260, "check", "Using the time left for more quality passes"),
             _n(300, "check", "Quality pass 1: worst warpage 18.2°", n=1, of=6, unit="rounds"),
             _n(500, "check", "Quality pass 6: worst warpage 14.1°", n=6, of=6, unit="rounds")]
        + _review(560, 9388, "shell elements", [("Count", "9,388 shell elements"),
                                                 ("Worst element", "Worst element 0.55 (limit 0.6; 1 is perfect)"),
                                                 ("Thinnest wall", "Thinnest wall 1 element thick")]),
        "total": 640, "layers": False},
    "ecxml_thermal": {
        "mid": _start(GRID) + [
            _n(10, "say", "Standard detail: up to 4M cells."),
            _n(11, "say", "At least 3 cells through every thin layer."),
            _n(12, "say", "2 cells across every gap between parts."),
            {"t": 20, "type": "receipt", "stage": "builder", "title": "The mesh design", "rows": [
                {"label": "Element", "value": "", "why": "Cube cells, one region per part."},
                {"label": "Base size", "value": "", "why": "Base size 2 mm across the board."},
                {"label": "Finest", "value": "", "why": "Finest 0.1 mm through the 35 µm copper films."},
                {"label": "Size", "value": "", "why": "About 3.6M cells planned."}]},
            {"t": 21, "type": "meshing", "stage": "builder", "engine": "snapgrid"},
            _n(22, "machine", "Getting the mesher ready"), _n(60, "fill", "Laying out the starting cells"),
            _n(90, "fill", "Refining the cells around your part", n=2400000, of=3600000, unit="cells")],
        "end": [_n(300, "fill", "Fitting the cells to your surfaces"), _n(400, "check", "Checking the cells")]
        + _review(430, 3488120, "cells", [("Count", "3,488,120 cells"),
                                           ("Worst element", "Worst cell angle 41° (limit 70°)")]),
        "total": 520, "layers": False},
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
    cad: txt('.proc [data-row=repair] .rr-said li:not(.rr-count), .proc [data-row=repair] .rr-said .rr-line'),
    review: txt('.proc [data-row=review] .rr-nums li'),
    noted: txt('.proc [data-row=review] .rr-rv li:not(.rr-count)'),
    notedBeforePics: (() => { const h = [...document.querySelectorAll('.proc [data-row=review] .rr-sub')]
      .find((e) => /reviewer noted/.test(e.textContent)), pics = document.querySelector('.proc [data-row=review] .e-shots');
      return !h || !pics || !!(h.compareDocumentPosition(pics) & Node.DOCUMENT_POSITION_FOLLOWING); })(),
    mended: txt('.proc .rr-mended'),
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
      Stage.final({{pass: true, reviewOutcome: {json.dumps(r.get('outcome', 'passed'))}, notes: {json.dumps(r.get('notes', []))},
                   createdAt: iso(0), endedAt: iso({r['total']}), attempts: 1}});
      document.querySelector('.proc .proc-head').click();""")
    return live.evaluate("(async () => {" + SETUP.replace("__TOTAL__", str(r["total"])) + "const events = "
                         + json.dumps(events) + ";" + body
                         + "await new Promise((res) => setTimeout(res, 1200)); Stage.drawLive(); return card(); })()",
                         timeout=60)


def _said(text: str) -> str:
    """The card's words with each engine's own name (what it builds, as the run box says it) taken out."""
    from meshpipeline.contracts.display_names import MESH_ENGINE_BUILDS
    for name in MESH_ENGINE_BUILDS.values():
        text = text.replace(name, "")
    return text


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
        assert mid["heads"] and re.match(r"^Attempt \d of \d$", mid["heads"][-1]), (route, mid["heads"])
        assert mid["why"] and "·" in mid["why"][-1], (route, mid["why"])
    # never a mesher's own words or an internal name on the card (the events carry the engines' ids); the engine's own
    # name as the run box says it (display_names.MESH_ENGINE_BUILDS, "Hex core (wall layers + cube core)") is the
    # user's word for it, so it is taken out before the card is read for the rest
    assert not re.search(r"snappy|cfMesh|fTetWild|bodyfit|hex core|rung|LAD-|\.json|Traceback", _said(mid["text"]), re.I)

    end = _replay(live, route, "end")
    _shot(live, f"{route}_done")
    assert end["sections"] == SECTIONS
    assert not re.search(r"snappy|cfMesh|fTetWild|bodyfit|gmsh|snapgrid|hex core|rung|LAD-|SICN|\.json|Traceback",
                         _said(end["text"]), re.I), route
    assert end["bars"] == 0 and not end["captions"], (route, end["captions"])
    assert end["steps"] and _in_order(end["steps"]), (route, end["steps"])
    has_layers = "Boundary layers" in end["steps"]
    assert has_layers == ROUTES[route]["layers"] or (not ROUTES[route]["layers"] and route == "ecxml_thermal"
                                                      and has_layers), (route, end["steps"])
    # the same kinds of facts in every finished section
    # the engine row names it by what it builds (display_names.MESH_ENGINE_BUILDS: "CAD-fitted" is only an alias since 9 Dec)
    from meshpipeline.contracts.display_names import MESH_ENGINE_BUILDS
    assert 2 <= len(end["engine"]) <= 4 and end["engine"][0].startswith(tuple(MESH_ENGINE_BUILDS.values())), end
    assert end["engine"][1].startswith("Why: ") and not any("CAD check" in t for t in end["engine"]), end["engine"]
    assert end["cad"], route        # the CAD check's result, in its own row
    assert 2 <= len(end["design"]) <= 4, (route, end["design"])
    assert any(re.search(r"planned|up to", d) for d in end["design"]), (route, end["design"])
    assert end["verdict"] == ["Passed with notes" if ROUTES[route].get("outcome") else "Passed"], end["verdict"]
    # notes say where, and come before the pictures; a mended pass says so in one line
    assert end["notedBeforePics"], route
    if ROUTES[route].get("notes"):
        assert any(" near face " in t for t in end["noted"]) and len(end["noted"]) == 2, end["noted"]
    if route == "fea_ftetwild":
        assert end["mended"] == ["Mended 113 elements in place near face 14"], end["mended"]
    assert 3 <= len(end["review"]) <= 4 and end["review"][0][0].isdigit(), (route, end["review"])
    assert end["review"][-1].startswith("Took "), end["review"]


def test_the_review_counts_its_checks_against_the_total(live):
    """Running the checks · 6 of 11 checks - never "Still running the checks" when the run said how many."""
    evs = ROUTES["fea_gmsh"]["mid"] + ROUTES["fea_gmsh"]["end"][:3] + _review(470, 1204331, "elements", FEA_FACTS)[:10]
    got = live.evaluate("(async () => {" + SETUP.replace("__TOTAL__", "490") + "const events = " + json.dumps(evs)
                        + "; events.forEach(ev); await new Promise((res) => setTimeout(res, 1200)); Stage.drawLive();"
                        " return card(); })()", timeout=60)
    assert got["captions"] and re.match(r"^Running the checks · 6 of 11 checks · ", got["captions"][0]), got["captions"]
