# Responsibility: Verify NOTE-43: a size typed with faces picked on an ASSEMBLY is for those faces only - the bodies the
# faces lie on keep the whole mesh's size, the faces are one ask (one area, one row) however many times the reader
# read them, and the check before meshing takes off a body entry no body words asked for; words that say the body
# ("this part", its own name) still size the body. F13 (dev, 11 Dec, panels.step, 3 faces on two bodies, "all of
# these at 3mm"): Part_2 and Part_6 were sized whole at 3 mm and the faces listed three times.
# Boundaries: hand-made readings, model specs and planner sizes; no model, no mesh.
from __future__ import annotations

import copy

import pytest

from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import promises as PK

SAID = "all of these at 3mm"
IDS = ["Part_6_Face_6", "Part_6_Face_1", "Part_2_Face_3"]
FACES = [{"id": f, "label": f"{f.replace('_', ' ')} · flat 40 × 40 mm",
          "sig": {"area_m2": 1.6e-3, "centroid_m": [0.2, 0.2, 0.07]}} for f in IDS]
NAMES = {"Part_2": "Y_Panel", "Part_6": "Block"}


def _note(text: str) -> dict:
    return {"text": text, "faces": copy.deepcopy(FACES)}


def _spec(quote: str) -> dict:
    sets = [{"path": f"bodies.{b}.size_mm", "value": 3.0} for b in NAMES]
    return {"version": 1, "faces": {}, "options": {},
            "bodies": {b: {"name": n, "size_mm": 3.0} for b, n in NAMES.items()},
            "brief": [{"id": "B1", "about": {"kind": "body", "ids": list(NAMES)}, "point": "3 mm", "quote": quote,
                       "status": "applied", "set": sets}]}


@pytest.mark.parametrize(("words", "body"), [
    ("all of these at 3mm", False),
    ("make these 3 mm", False),
    ("3 mm on this part's faces", False),
    ("this part at 3 mm", True),
    ("both parts at 3 mm", True),
    ("the block at 3 mm", True),                       # the body's own name
    ("mesh y panel at 3 mm", True),
    ("3mm", False),
])
def test_only_body_words_size_the_body(words, body):
    assert MR.says_body(words, NAMES.values()) is body


def test_three_asks_read_from_one_pick_are_one_ask_with_one_row():
    local = [{"id": f"r{k}", "mm": 3.0, "what": "size", "where": "", "quote": SAID} for k in (1, 2, 3)]
    req = MR.empty()
    req["local"] = local
    req["rows"] = [{"id": f"r{k}", "field": "local", "asked": "", "quote": SAID} for k in (1, 2, 3)]
    got = MR.bind_picks(req, [_note(SAID)])
    (e,) = got["local"]
    assert e["faces"] == IDS and e["mm"] == 3.0
    assert [r["id"] for r in got["rows"]] == ["r1"]
    # a different size on the same faces is a different ask
    req = MR.empty()
    req["local"] = [dict(local[0]), {**local[1], "mm": 1.0}]
    req["rows"] = [{"id": "r1", "field": "local", "quote": SAID}, {"id": "r2", "field": "local", "quote": SAID}]
    assert len(MR.bind_picks(req, [_note(SAID)])["local"]) == 2


def test_a_body_size_read_from_a_picks_words_is_dropped_on_an_assembly_unless_the_words_say_the_body():
    bodies, _ = PS.spec_body_sizes(_spec(SAID), [_note(SAID)], one_part=False)
    assert bodies == {}
    said = "this part at 3 mm"
    bodies, _ = PS.spec_body_sizes(_spec(said), [_note(said)], one_part=False)
    assert bodies == {"Part_2": 3.0, "Part_6": 3.0}
    # named with no pick: the body's, as before
    assert PS.spec_body_sizes(_spec("Block at 3 mm"), [{"text": "Block at 3 mm"}], one_part=False)[0] == \
        {"Part_2": 3.0, "Part_6": 3.0}


def _bound(quote: str) -> dict:
    req = MR.empty()
    req["local"] = [{"id": "r1", "mm": 3.0, "what": "size", "where": "", "quote": quote}]
    req["rows"] = [{"id": "r1", "field": "local", "asked": "", "quote": quote}]
    return MR.bind_picks(req, [_note(quote)])


def _sizes(quote: str) -> dict:
    """What the planner was handed on F13: the pick's area, and the two bodies the model spec sized whole."""
    return {"Pick_1": {"min_m": 0.003, "max_m": 0.003, "faces": list(IDS), "quote": quote},
            "Part_2": {"min_m": 0.003, "max_m": 0.003, "quote": "3 mm (Your model)", "rest": False},
            "Part_6": {"min_m": 0.003, "max_m": 0.003, "quote": "3 mm (Your model)", "rest": False}}


def test_the_check_before_meshing_takes_the_bodies_off_and_keeps_the_faces():
    req = _bound(SAID)
    got = PK.build(req=req, spec=_spec(SAID), notes=[_note(SAID)])
    (p,) = got["promises"]                              # one ask: the faces, the bodies' reading overruled
    assert p["where"]["faces"] == IDS
    results, mended = PK.check_solid(got["promises"], _sizes(SAID), req=req, part_ids=["Part_1", "Part_2", "Part_6"],
                                     body_names=NAMES.values())
    (r,) = results
    assert r["outcome"] == PK.MET and r.get("mended") and r["taken_off"] == 2
    assert set(mended) == {"Pick_1"} and mended["Pick_1"]["faces"] == IDS


def test_the_check_before_meshing_keeps_a_body_the_words_name():
    said = "the block and y panel at 3 mm"
    req = _bound(said)
    got = PK.build(req=req, spec=_spec(said), notes=[_note(said)])
    _results, mended = PK.check_solid(got["promises"], _sizes(said), req=req, part_ids=["Part_1", "Part_2", "Part_6"],
                                      body_names=NAMES.values())
    assert {"Part_2", "Part_6"} <= set(mended)
