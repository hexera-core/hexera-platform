# Responsibility: Verify NOTE-34: anything typed with faces picked is for the pick. A place entry is the pick's unless
# its own place words say the whole mesh (a quote holding a here-ask and a rest-ask is split by the reader's entries);
# a paraphrased quote still belongs to the note it was read from; a longest edge there is a size on those faces; any
# other kind no mesher places on some faces is applied nowhere and told not met; the model spec's body size read from a
# pick's words never sizes the only part.
# Boundaries: hand-made readings shaped as engines/mesh_requirements keeps them; no model, no mesh.
from __future__ import annotations

import copy

from tests.unit.engines.test_promise_verdict import _tets

from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR

FACES = [{"id": f"Face_{k}", "label": f"Face {k} · flat 10 × 10 mm", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}
         for k in (3, 4)]


def _note(text: str) -> dict:
    return {"text": text, "faces": copy.deepcopy(FACES)}


def _req(rows: list[dict], **kw) -> dict:
    req = MR.empty()
    req["rows"] = rows
    for k, v in kw.items():
        req[k] = v
    return req


def test_a_quote_with_a_here_ask_and_a_rest_ask_is_split_by_the_readers_entries():
    q = "1 mm here and 5 mm on the rest of the part"
    req = _req([{"id": "r1", "field": "local", "asked": "", "quote": q},
                {"id": "r2", "field": "global", "asked": "global element size 5 mm", "quote": q}],
               local=[{"id": "r1", "mm": 1.0, "what": "size", "where": "here", "quote": q}])
    req["sizes"]["global_mm"] = 5.0
    got = MR.bind_picks(req, [_note(q)])
    (e,) = got["local"]
    assert e["faces"] == ["Face_3", "Face_4"] and e["mm"] == 1.0 and e["rule"] == MR.RULE_PICKED
    assert got["sizes"]["global_mm"] == 5.0                         # the rest-ask stays the whole mesh's


def test_a_paraphrased_quote_still_belongs_to_the_pick():
    said = "on everything ive sslected here, mesh at 0.5mm"
    q = "on everything I've selected here, mesh at 0.5 mm"           # the reader mended the typo
    req = _req([{"id": "r2", "field": "local", "asked": "", "quote": q}],
               local=[{"id": "r2", "mm": 0.5, "what": "size", "where": "everything I've selected here", "quote": q}])
    got = MR.bind_picks(req, [_note(said)])
    assert got["local"][0]["faces"] == ["Face_3", "Face_4"]
    # ...and the parts reader's whole part for those words is never applied (without_picked_words)
    ps = {"status": "used", "features": {}, "dropped": [], "words": [],
          "entries": [{"ask": "size", "min_mm": 0.5, "max_mm": 0.5, "parts": ["Part_1"], "quote": q}]}
    assert PS.without_picked_words(ps, [_note(said)], got)["entries"] == []
    # a note that holds other numbers is no owner
    assert MR.owner_note("2 mm on these", [_note(said)]) is None


def test_a_longest_edge_typed_with_a_pick_is_a_size_on_those_faces_never_a_cap_on_the_whole_mesh():
    q = "keep elements under 1 mm on these"
    req = _req([{"id": "r1", "field": "max_edge", "asked": "longest element edge under 1 mm", "quote": q}])
    req["sizes"]["max_edge_mm"] = 1.0
    got = MR.bind_picks(req, [_note(q)])
    assert got["sizes"]["max_edge_mm"] is None
    (e,) = got["local"]
    assert e["faces"] == ["Face_3", "Face_4"] and e["mm"] == 1.0
    (row,) = got["rows"]
    assert row["field"] == "local" and row["id"] == e["id"]      # one row, measured on those faces


def test_a_count_through_the_wall_typed_with_a_pick_is_applied_nowhere_and_told_not_met():
    q = "4 elements through the wall here"
    req = _req([{"id": "r3", "field": "control:wall_elements", "asked": "at least 4 elements through each wall",
                 "quote": q}], controls={"wall_elements": {"value": 4, "quote": q, "strict": False, "id": "r3"}})
    got = MR.bind_picks(req, [_note(q)])
    assert "wall_elements" not in (got.get("controls") or {})        # never the whole mesh's
    (row,) = got["rows"]
    assert row["field"] == MR.NOT_PLACED + "control:wall_elements" and "faces you picked" in row["asked"]
    assert MR.not_on_route(row["field"], "fea", "solid", row, got) == MR.NOT_PLACED_WHY
    (rep_row,) = FR.report(_tets(5.0), got)["rows"]
    assert MR.bucket(rep_row) == MR.NOT_MET and MR.NOT_PLACED_WHY in rep_row["delivered"]


def test_growth_and_order_with_a_pick_follow_the_same_rule_and_words_that_do_not_point_stay_whole():
    for field, quote, setup in (
            ("growth", "growth 1.1 around these", lambda r: r["sizes"].update(growth=1.1)),
            ("linear", "first order elements here", lambda r: r["kind"].update(order="linear"))):
        req = _req([{"id": "r1", "field": field, "asked": quote, "quote": quote}])
        setup(req)
        got = MR.bind_picks(req, [_note(quote)])
        assert got["rows"][0]["field"] == MR.NOT_PLACED + field
        assert got["sizes"]["growth"] is None and got["kind"]["order"] is None
    req = _req([{"id": "r1", "field": "growth", "asked": "growth 1.2", "quote": "growth 1.2"}])
    req["sizes"]["growth"] = 1.2
    got = MR.bind_picks(req, [_note("growth 1.2")])
    assert got["rows"][0]["field"] == "growth" and got["sizes"]["growth"] == 1.2


def test_a_spec_body_size_from_a_picks_words_never_sizes_the_only_part():
    said = "make these 0.5 mm"
    spec = {"bodies": {"Part_1": {"size_mm": 0.5}},
            "brief": [{"quote": said, "set": [{"path": "bodies.Part_1.size_mm", "value": 0.5}]}]}
    bodies, told = PS.spec_body_sizes(spec, [_note(said)], one_part=True)
    assert bodies == {} and told == []                               # the pick's own floor holds "0.5 mm" (NOTE-32)
    assert PS.spec_body_sizes(spec, [_note(said)], one_part=False)[0] == {"Part_1": 0.5}   # a part of an assembly
    assert PS.spec_body_sizes(spec, [{"text": said}], one_part=True)[0] == {"Part_1": 0.5}   # nothing picked
