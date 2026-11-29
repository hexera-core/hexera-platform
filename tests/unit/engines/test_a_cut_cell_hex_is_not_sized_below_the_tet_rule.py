"""PASSAGE_CELLS_ACROSS = 13 came from a TET mesher, and it still must not be lowered for hexes.

THE QUESTION THIS PINS (asked 2026-11-29, after job af095180's reviewer raised 10 cells across
the 2.112 mm passage against a rule that asks 13). The number's provenance really is tet: it is
2 / VMTK's `edge_length_factor` of 0.15, VMTK meshes through TetGen, and gmsh keeps its own copy
of the same 13. The obvious next step - give cfMesh's cut-cell hexes their own, lower number -
is the one thing the measurements rule out, and all three run the other way from the guess:

  * five dev-side cfMesh parts SIZED AT 13 read 11.0, 11.2, 11.6, 11.6 and 11.6 cells across at
    their narrowest wall and every one was refused at the floor of 12, because a cut-cell wall is
    a staircase and the boundary edge the measure averages is coarser than the planned cell. The
    cut-cell engine is therefore sized at 15 (cfmesh_runner.CFMESH_CELLS_ACROSS), ABOVE 13;
  * 12 across is corroborated on our own cut-cell meshes at 0.123% volume error
    (engines/staircase_error.MEASURED), so the floor is measured and not only cited;
  * and the count is not where a hex's accuracy comes from: the cell-centred FV
    plane-Poiseuille FLOW-RATE error is exactly 2/N^2, 1.18% at 13 and 2.00% at 10. That is a
    different quantity from the coolant VOLUME error the product actually gates on, and it is
    not compared against it here: the volume error at one resolution spans three orders of
    magnitude with wall placement, and 10 across is not a resolution MEASURED holds at all.

So no number changed, and the deliverable of that investigation IS the evidence beside the
constant. These tests are what keeps it there and what catches the change it decided against: a
per-engine cells-across target BELOW the shared rule, or a drifted copy of the rule in an engine
that keeps its own.
"""
from __future__ import annotations

import re

import pytest

from meshpipeline.engines import gap_sizing as G
from meshpipeline.engines import passage as P
from meshpipeline.engines.cfmesh import cfmesh_runner as CF
from meshpipeline.engines.gmsh import driver as GD
from meshpipeline.engines.gmsh import gates as GG
from meshpipeline.engines.vmtk import vmtk_runner as VR


def _rule_evidence() -> str:
    """The comment block the two cells-across constants carry, from the module's own source."""
    import inspect
    src = inspect.getsource(P)
    end = src.index("PASSAGE_CEILING_CELLS")
    start = src.index("PASSAGE_CELLS_ACROSS")
    # back up over the `#:` block that introduces the target, so both constants' notes are in
    head = src[:start].rsplit("\n\n", 1)[-1]
    return head + src[start:end]


def test_the_cut_cell_hex_engine_is_sized_at_or_above_the_shared_tet_rule():
    """A cut-cell fill sized AT 13 read 11.0 to 11.6 at the narrowest wall on five parts and was
    refused at the floor of 12, so the hex engine's own target may sit above the shared rule and
    never below it. This is the assertion that fails if anyone gives hexes a lower number."""
    assert CF.CFMESH_CELLS_ACROSS >= P.PASSAGE_CELLS_ACROSS, (
        f"cfMesh is sized at {CF.CFMESH_CELLS_ACROSS} against a shared rule of "
        f"{P.PASSAGE_CELLS_ACROSS}. A cut-cell wall READS coarser than it is planned (11.0, 11.2, "
        "11.6, 11.6, 11.6 at a planned 13, all refused at the floor of 12), so a cut-cell target "
        "below the shared rule builds meshes the resolution_floor gate then refuses.")
    # ...and its own near-floor detector still leaves the gate's floor reachable
    assert CF.CFMESH_MIN_CELLS_ACROSS > P.PASSAGE_FLOOR_CELLS


def test_the_floor_sits_under_the_target_by_the_readings_scatter():
    """The pair is a target with a floor half a cell under it (gap_sizing.FLOOR_SHARE = 12/13):
    a floor at or above the target refuses every mesh built exactly to the rule."""
    assert P.PASSAGE_FLOOR_CELLS < P.PASSAGE_CELLS_ACROSS <= P.PASSAGE_CEILING_CELLS
    # FLOOR_SHARE is GAP_FLOOR_CELLS / GAP_CELLS_ACROSS, both imported from here, so recomputing
    # it proves nothing. What matters is that it leaves a mesh built to the rule room to pass.
    assert 0.0 < G.FLOOR_SHARE < 1.0
    # the narrow detector must reach spots the floor would refuse, or sizing never refines them
    assert P.NARROW_DETECT_CELLS > P.PASSAGE_FLOOR_CELLS


@pytest.mark.parametrize("name, got", [
    ("gmsh.driver.PASSAGE_CELLS_ACROSS", GD.PASSAGE_CELLS_ACROSS),
])
def test_every_engines_own_copy_of_the_target_still_says_the_same_number(name, got):
    """gmsh's driver keeps its OWN LITERAL 13, because it runs as a standalone script inside the
    mesh image and cannot import the package. Two writers of one fact can disagree and a reader
    cannot tell which won, so that copy is guarded here.

    gap_sizing is deliberately NOT in this list. `GAP_CELLS_ACROSS = float(PASSAGE_CELLS_ACROSS)`
    is an import, not a copy, so asserting the two agree compares a value with itself and the
    assert cannot fail - a guard that cannot fail reads as coverage this rule does not have."""
    assert float(got) == float(P.PASSAGE_CELLS_ACROSS), (
        f"{name} is {got} where engines/passage says {P.PASSAGE_CELLS_ACROSS}: the rule has two "
        "writers and they have drifted.")


def test_every_engines_own_copy_of_the_floor_still_says_the_same_number():
    """gmsh/gates holds its own literal 12 and repeats the refusal text to the user, so it is the
    one copy of the floor that can drift. gap_sizing's GAP_FLOOR_CELLS is an import."""
    assert float(GG.PASSAGE_FLOOR_CELLS) == float(P.PASSAGE_FLOOR_CELLS)


def test_the_tet_provenance_the_comment_states_is_still_the_live_vmtk_setting():
    """The comment says 13 IS 2 / VMTK's edge_length_factor. If that factor is retuned the
    sentence goes stale, and the next person to ask where 13 came from gets a wrong answer."""
    elf = float(VR._DEFAULTS["edge_length_factor"])
    assert round(2.0 / elf) == P.PASSAGE_CELLS_ACROSS, (
        f"VMTK now meshes at edge_length_factor {elf} ({2.0 / elf:.2f} cells across), so "
        "engines/passage's note that 13 is 2 / 0.15 needs updating rather than reverting.")


#: What the constants' own comment must still say, with why each one is load-bearing. Tokens, not
#: prose, so the note can be rewritten without rewriting this test.
REQUIRED_EVIDENCE = {
    "TetGen": "where the 13 came from, which is the whole question",
    "11.6": "the five cut-cell readings that refuse a lower hex target",
    "CFMESH_CELLS_ACROSS": "where the cut-cell engine's own HIGHER target lives",
    "0.123%": "the measured corroboration of the floor on our own hexes",
    "2/N^2": "the flow-rate law, and that it is NOT the volume error the product gates on",
    "no log layer": "why the 20-40 RANS citation does not apply to laminar liquid cooling",
}


@pytest.mark.parametrize("token, why", sorted(REQUIRED_EVIDENCE.items()))
def test_the_rule_carries_the_evidence_that_settles_it(token, why):
    """The investigation changed no number, so its whole output is the evidence written beside the
    constant. Without it the next reader sees only a tet mesher's default applied to cut-cell
    hexes, reaches the same wrong conclusion, and lowers it."""
    assert token in _rule_evidence(), (
        f"engines/passage's cells-across note no longer says {token!r}: {why}. It was put there "
        "on 2026-11-29 so the question would not be re-litigated from the provenance alone.")


def test_the_evidence_block_is_attached_to_the_constants_and_not_to_the_module():
    """A note that drifts away from the number it explains stops being read with it."""
    block = _rule_evidence()
    assert re.search(r"PASSAGE_CELLS_ACROSS = 13\b", block)
    assert re.search(r"PASSAGE_FLOOR_CELLS = 12\b", block)
