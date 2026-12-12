# Responsibility: Verify LOOSE-2 - a CAD file whose faces are mostly in no solid is said so on the check's screen
# (dev, 11 Dec, the yacht as external CFD: "File: solid body" on a model whose faces are 99% in no solid): the scout
# counts them, a plain note says it, and the proposal carries the count for the "File" row's words.
from __future__ import annotations

import pytest

from meshpipeline.application import geometry_check as GC


def test_a_model_mostly_of_loose_surfaces_is_said_so():
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    # one box (6 faces) and many loose sheets beside it
    sheets = [sx.moved(sx.bracket(), (200.0 * k, 0.0, 0.0)) for k in range(1, 4)]
    facts: dict = {"notes": []}
    GC._note_loose_faces(facts, sx.compound([sx.box_solid(), *sheets]))
    lf = facts[GC.LOOSE_FACES_KEY]
    assert lf["solids"] == 1 and lf["faces"] == 6 + lf["loose"] and lf["loose"] > 6
    assert facts["notes"][-1].startswith("Most of this model is loose surfaces, not closed solids:")
    assert "in none of its 1 solid" in facts["notes"][-1]


def test_a_stray_sheet_or_a_solid_alone_says_nothing_loud():
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    facts: dict = {"notes": []}
    GC._note_loose_faces(facts, sx.box_solid())
    assert GC.LOOSE_FACES_KEY not in facts and facts["notes"] == []
    facts = {"notes": []}
    GC._note_loose_faces(facts, sx.compound([sx.box_solid(), sx.box_solid(), sx.moved(sx.bracket(), (300, 0, 0))]))
    lf = facts[GC.LOOSE_FACES_KEY]
    assert lf["loose"] < lf["faces"] / 2 and facts["notes"] == []
    # a surface file (no solid) is the surface reading's: nothing here (but the count was made - LOOSE-2b: a scout
    # with the mark may be reused for its loose faces)
    from meshpipeline.application.geometry_reuse import LOOSE_COUNTED
    facts = {"notes": []}
    GC._note_loose_faces(facts, sx.bracket())
    assert facts == {"notes": [], LOOSE_COUNTED: True}


def test_the_count_reaches_the_proposal():
    facts = {"openings": [], "size_mm": [1, 2, 3], "notes": [],
             GC.LOOSE_FACES_KEY: {"rule": "LOOSE-2", "faces": 20641, "loose": 20437, "solids": 28}}
    got = GC._proposal(facts, None)
    assert got[GC.LOOSE_FACES_KEY]["loose"] == 20437
