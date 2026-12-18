# Responsibility: Verify the run shows its repair check in the box's first row, "Checking your CAD", in sight with the row's steps folded, inside the run card, and the live line naming it while it runs.
# Boundaries: the console's own modules in the page, fed through the one event dispatch; no network. It reads the DOM, never pixels.
from __future__ import annotations

import json
import re

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

PLAY = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch, laneLabel } = await import('/static/js/core/events.js');
  Stage.mount();
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  const rows = () => [...document.querySelectorAll('#tl .tl-node')].map(n => ({
    name: n.querySelector('.nm').textContent,
    // the row's facts in view (render/stage _factsHtml) and any line of its own
    said: [...n.querySelectorAll('.rr-said .rr-facts li:not(.rr-count):not(.rr-more), .rr-said .rr-line')].map(p => p.textContent),
    open: n.classList.contains('open'), mark: [...n.querySelector('.tl-dot').classList].filter(c => c !== 'tl-dot').join(' ') }));
  Stage.ensureProc();
  ev({type:'stage', stage:'engine_select'});
  ev({type:'note', stage:'engine_select', text:'Mesh engine: cfMesh - the usual engine for this kind of run', tone:'info'});
  ev({type:'stage', stage:'repair'});
  const checking = [...document.querySelectorAll('.rr-live')].find(e => !e.hidden).querySelector('.rr-now').textContent;
  ev({type:'note', stage:'repair', text:__LINE__, tone:'__TONE__'});
  ev({type:'stage', stage:'builder'});
  ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:600});
  ev({type:'meshed', stage:'builder', cells:41200});
"""


def _play(live, line: str, tone: str = "info") -> dict:
    return live.evaluate("(async () => {" + PLAY.replace("__LINE__", json.dumps(line)).replace("__TONE__", tone) + """
      return {label: laneLabel('repair'), checking, rows: rows(),
              inCard: !!document.querySelector('.proc .proc-head .proc-title') && !!document.querySelector('.proc #tl .tl-node')};
    })()""", timeout=60)


def test_the_repair_check_is_the_first_row_and_the_engine_follows_it(live):
    out = _play(live, "Repaired 3 defects: closed 2 gaps, flipped 1 face")
    assert out["label"] == "Checking your CAD"
    assert [r["name"] for r in out["rows"]] == ["Checking your CAD", "Choosing the engine", "Designing the mesh",
                                                "Creating the mesh", "Reviewing the mesh"], out
    # the rows sit inside the run's own card, under its "Generating mesh" header
    assert out["inCard"], out
    cad, engine = out["rows"][:2]
    # the check's result and the engine's two facts, each in its own row, in sight with the rows folded
    assert cad["said"] == ["Repaired 3 defects: closed 2 gaps, flipped 1 face"], cad
    assert engine["said"] == ["cfMesh", "Why: the usual engine for this kind of run."], engine
    assert all(not r["open"] and "done" in r["mark"] for r in (cad, engine)), out["rows"]
    # while it runs, the live line in the row says what it is doing
    assert re.match(r"^Still checking your CAD · \d", out["checking"]), out
    assert_clean(live, "the run with a repair check")


def test_defects_left_for_an_engineer_mark_the_row_with_a_warning(live):
    out = _play(live, "2 defects need an engineer's look; meshing your original file", "warn")
    cad = out["rows"][0]
    assert cad["said"][0].startswith("2 defects need an engineer"), cad
    assert "warn" in cad["mark"], cad
