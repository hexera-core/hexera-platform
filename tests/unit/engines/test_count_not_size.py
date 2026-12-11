# Responsibility: Verify NOTE-44: an element count is not a size. The model spec's size for the whole mesh whose own
# words are only a count the reading already holds ("about 300k elements" read as 2.5 mm) is not taken - so the count
# sizes the mesh and is the one ask told; a spec size typed as a length, or with no count beside it, is taken as before.
# F04 (dev, 11 Dec, cs_00005044, "about 300k elements"): built 170,258, told "0 met, 2 not met".
# Boundaries: hand-made readings and model specs; no model, no mesh.
from __future__ import annotations

from meshpipeline.engines import mesh_requirements as MR


def _spec(mm: float, quote: str) -> dict:
    return {"version": 1, "bodies": {}, "faces": {}, "options": {"global_size_mm": mm},
            "brief": [{"id": "B1", "about": {"kind": "model", "ids": []}, "point": f"{mm} mm", "quote": quote,
                       "status": "applied", "set": [{"path": "options.global_size_mm", "value": mm}]}]}


def _count_reading(quote: str) -> dict:
    req = MR.empty()
    req["rows"] = [{"id": "r1", "field": "cells:target", "asked": "about 300,000 elements", "quote": quote,
                    "strictness": "flexible"}]
    return MR.section("used", requirements=req)


def test_a_count_read_as_a_size_by_the_spec_is_not_taken():
    q = "about 300k elements"
    assert MR.plain_size_mm(q) is None
    got = MR.with_spec(_count_reading(q), {"model_spec": _spec(2.5, q)}, route="fea")
    req = got["requirements"]
    assert req["sizes"]["global_mm"] is None
    assert [r["field"] for r in req["rows"]] == ["cells:target"]


def test_a_size_the_user_typed_is_taken_beside_the_count():
    q = "about 300k elements, 2.5 mm"
    got = MR.with_spec(_count_reading("about 300k elements"), {"model_spec": _spec(2.5, q)}, route="fea")
    assert got["requirements"]["sizes"]["global_mm"] == 2.5
    # no count in the reading: the spec's size stands as before (a document's brief, say)
    got = MR.with_spec(MR.section("none"), {"model_spec": _spec(4.0, "fine mesh please")}, route="fea")
    assert got["requirements"]["sizes"]["global_mm"] == 4.0


def test_count_made_size_reads_only_a_count_quote():
    rows = [{"id": "r1", "field": "cells:target", "quote": "about 300k elements"}]
    assert MR.count_made_size("about 300k elements", rows)
    assert MR.count_made_size("About 300k elements.", rows)
    assert not MR.count_made_size("3 mm overall", rows)
    assert not MR.count_made_size("about 300k elements", [{"id": "r1", "field": "global", "quote": "x"}])
    assert not MR.count_made_size("", rows)
