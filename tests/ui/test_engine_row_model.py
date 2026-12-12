# Responsibility: Verify in a real browser that the engine row of a run box follows the engine line said LAST before the
# mesh is built - a hex run's "Hex mesh (hexahedra where the part sweeps)" in place of the engine's own first line.
# Boundaries: the events are fed to the stage as the stream would bring them; nothing is fetched.
"""NOTE-spec28 (dev, 11 Dec): every brick run said "Choosing the engine: Tetrahedral or shell mesh - Why: it meshes any
solid or thin-walled part ...", then the result "Engine: Swept hex mesh (bricks)". The server now says the engine line
again once the model is read (application/model_spec.run_engine_line)."""
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

FIRST = "Mesh engine: Tetrahedral or shell mesh - it meshes any solid or thin-walled part and keeps its curved surfaces"

PLAY = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount();
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  Stage.ensureProc();
  ev({type:'stage', stage:'engine_select'});
  ev({type:'note', stage:'engine_select', text:__FIRST__, tone:'info'});
  ev({type:'note', stage:'engine_select', text:__SECOND__, tone:'info'});
  ev({type:'stage', stage:'builder'});
  ev({type:'meshing', stage:'builder', engine:'gmsh', budget_s:600});
  ev({type:'meshed', stage:'builder', cells:7775, unit:'elements'});
  const n = [...document.querySelectorAll('#tl .tl-node')].find(x => x.querySelector('.nm').textContent === 'Choosing the engine');
  return [...n.querySelectorAll('.rr-said .rr-facts li:not(.rr-count):not(.rr-more), .rr-said .rr-line')].map(p => p.textContent);
"""


def test_the_engine_row_of_a_hex_run_names_the_brick_engine(live):
    from meshpipeline.application.model_spec import run_engine_line

    second = run_engine_line({"bodies": {"Part_1": {"treatment": "solid_hex"}}})
    said = live.evaluate("(async () => {" + PLAY.replace("__FIRST__", json.dumps(FIRST))
                         .replace("__SECOND__", json.dumps(second)) + "})()", timeout=60)
    assert said[:2] == ["Hex mesh (hexahedra where the part sweeps)",
                        "Why: you asked for hexahedra; a part that cannot be hexahedra is meshed with tetrahedra."], said
    assert not any("Tetrahedral or shell" in s for s in said), said
    assert_clean(live, "the run box of a hex run")
