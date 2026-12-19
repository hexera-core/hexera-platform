# Responsibility: The FEA solid route end to end with recorded model replies on synthetic parts: look, echo, build on gmsh, self-check, checker, report, and changes sent back through the same engineer.
# Boundaries: real gmsh builds in a child process; the models are recorded replies.
# Collaborates with: meshpipeline.engineer.session, tests/unit/engineer/recorded.py, tests/unit/engineer/synthetic_parts.py.
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.recorded import (  # noqa: E402
    QUALITY,
    checker_always_fails,
    checker_passes,
    decide,
    derived,
    measured,
    result,
    session,
    user,
)

from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402


def _first_mesh(plate_mm: float, boxes_mm: float):
    """Turn 1: 'plate 3 mm, the boxes 1 mm'."""
    return [
        reply(("look_parts", {})),
        reply(("set_size", {"where": ["P1"], "size_mm": plate_mm, "sources": {"size_mm": user("plate 3 mm")}}),
              ("set_size", {"where": ["P2", "P3"], "size_mm": boxes_mm, "sources": {"size_mm": user("boxes 1 mm")}}),
              ("state_plan", {"message": "Plate at 3 mm, the two boxes at 1 mm. Engine: gmsh. Expect between 50k "
                                         "and 70k elements.", "expect_elements": [50000, 70000],
                              "acceptance": [
                                  {"id": "A1", "says": "plate about 3 mm", "kind": "asked",
                                   "measure": {"what": "element_size", "where": ["P1"]}, "target": plate_mm,
                                   "tolerance_pct": 30},
                                  # gmsh's tets on the 1 mm boxes measure 1.2995-1.3015 mm median from run to
                                  # run: a 30% bar sat on that edge and failed about 4 runs in 10 (14 Dec)
                                  {"id": "A2", "says": "boxes about 1 mm", "kind": "asked",
                                   "measure": {"what": "element_size", "where": ["P2", "P3"]}, "target": boxes_mm,
                                   "tolerance_pct": 40}, *QUALITY]})),
        reply(("build", {})),
        reply(("look_mesh_sizes", {"where": ["P1", "P2", "P3"]})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),
        reply(("report", {"message": "Done: plate 3 mm, boxes 1 mm."})),
    ]


def _boxes_like_plate():
    """Turn 2: 'make the boxes on top of the plate coarser, same size as the plate below'."""
    def set_from_measurement(messages):
        got = result(messages, "look_mesh_sizes")
        plate = next(s for s in got["sizes"] if s["where"] == "P1")["median"]
        return reply(
            ("set_size", {"where": ["P2", "P3"], "size_mm": plate,
                          "sources": {"size_mm": measured(got["look"])}}),
            ("state_plan", {"message": f"The two boxes on top go to the plate's size, {plate:.2g} mm. Plate "
                                       "unchanged. Engine: gmsh.",
                            "acceptance": [
                                {"id": "A1", "says": "boxes the same size as the plate", "kind": "asked",
                                 "measure": {"what": "size_ratio", "where": ["P2", "P3"], "to": ["P1"]},
                                 "target": 1.0, "tolerance_pct": 30},
                                {"id": "A2", "says": "plate unchanged", "kind": "asked",
                                 "measure": {"what": "element_size", "where": ["P1"]}, "target": plate,
                                 "tolerance_pct": 15}, *QUALITY]}))
    return [
        reply(("look_parts", {"camera": "user"})),
        reply(("look_mesh_sizes", {"build": "delivered", "where": ["P1", "P2", "P3"]})),
        set_from_measurement,
        reply(("build", {"note": "boxes to the plate's measured size"})),
        reply(("look_picture", {"show": "mesh", "label": "parts"})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),
        reply(("report", {"message": "Boxes now match the plate."})),
    ]


def test_first_mesh_then_boxes_same_size_as_the_plate(tmp_path):
    cad = SP.plate_with_boxes(tmp_path)
    eng = Recorded(_first_mesh(3.0, 1.0) + _boxes_like_plate())
    s = session(tmp_path, cad, eng, checker_passes())
    one = asyncio.run(s.turn("plate 3 mm, boxes 1 mm"))
    assert one.messages[0].startswith("Plate at 3 mm") and one.messages[-1] == "Done: plate 3 mm, boxes 1 mm."
    assert one.delivered == "b1" and one.mesh_path.endswith("mesh.msh")
    b1 = s.s["builds"]["b1"]
    assert b1["ok"] and b1["scores"]["A1"] == 0 and b1["scores"]["A2"] == 0

    two = asyncio.run(s.turn("make the boxes on top of the plate coarser, same size as the plate below",
                             camera={"eye": [50, -150, 120], "target": [50, 30, 5], "up": [0, 0, 1]}))
    assert two.delivered == "b2"
    b2 = s.s["builds"]["b2"]
    # before -> after on the same lines: the boxes' ratio to the plate rose to about 1, the plate held
    assert b2["before"]["A1"] < 0.6 and 0.7 < b2["measured"]["A1"] < 1.3
    assert abs(b2["measured"]["A2"] / b2["before"]["A2"] - 1) < 0.15
    # the number came from a measurement, and the source says which look
    c = next(c for c in s.s["controls"] if c["where"] == ["P2", "P3"] and c["sources"]["size_mm"]["from"] == "measured")
    assert c["sources"]["size_mm"]["look"] in s.s["looks"]
    # the reasoning behind each decision is recorded in the run
    assert all(d["why"] and d["how_far_off"] for t in s.s["turns"] for d in t["decisions"])
    saved = json.loads((tmp_path / "run" / "session.json").read_text())
    assert saved["delivered"] == "b2" and len(saved["turns"]) == 2


def test_a_number_without_a_source_is_refused_and_the_quote_must_be_the_users(tmp_path):
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 4, "sources": {"size_mm": user("4 mm please")}})),
        reply(("set_size", {"where": ["all"], "size_mm": 4, "sources": {"size_mm": derived("20 mm block / 5")}}),
              ("build", {})),
        reply(("ask_user", {"question": "Fine like this?"})),
    ])
    s = session(tmp_path, cad, eng, checker_passes())
    out = asyncio.run(s.turn("something reasonable"))
    first = [m for m in eng.requests[1][0] if m.get("role") == "tool"]
    assert "not in the user's words" in first[-1]["content"]
    second = [m for m in eng.requests[2][0] if m.get("role") == "tool"]
    assert json.loads(second[-2]["content"])["set"] == "C1"
    assert "state_plan" in json.loads(second[-1]["content"])["refused"]      # no build before the plan is said
    assert out.asked and out.messages == ["Fine like this?"]


def test_a_checker_that_always_complains_still_ends_within_the_caps_and_keeps_the_best(tmp_path):
    cad = SP.two_blocks(tmp_path)
    # (2.2 mm, 3%: none of the sizes tried lands on it - since 19 Dec a size asked lands, so 3 mm would pass at once)
    sizes = iter([6.0, 3.0, 5.0, 4.0, 2.5, 2.0])
    line = {"id": "A1", "says": "blocks about 2.2 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 2.2, "tolerance_pct": 3}

    def rebuild(_messages):
        size = next(sizes)
        return reply(("look_views", {"show": ["iso"]}), decide("rebuild", "the checker failed A1"),
                     ("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": derived(f"the last build missed 2.2 mm, so try {size} mm")}}),
                     ("build", {}))

    script = [reply(("set_size", {"where": ["all"], "size_mm": next(sizes),
                                  "sources": {"size_mm": derived("first try, 6 mm")}}),
                    ("state_plan", {"message": "Blocks at about 2.2 mm. Engine: gmsh.", "acceptance": [line]}),
                    ("build", {}))]
    for _ in range(12):
        script += [reply(("look_views", {"show": ["iso"]}), decide("deliver")), rebuild]
    eng = Recorded(script, when_empty=reply(("report", {"message": "Best I could do."})))
    s = session(tmp_path, cad, eng, checker_always_fails(), rebuilds=4, checker_sendbacks=2)
    out = asyncio.run(s.turn("blocks about 2.2 mm"))
    t = s.s["turns"][-1]
    assert out.delivered is not None and t["rebuilds"] <= 4 and t["sendbacks"] <= 2
    assert 3 <= len(t["builds"]) <= 5      # it really rebuilt, and stopped at the caps
    # the delivered mesh is the best one seen: no build measured closer to 2.2 mm on A1
    misses = {b: s.s["builds"][b]["scores"]["A1"] for b in t["builds"] if s.s["builds"][b].get("scores")}
    assert misses[out.delivered] == min(misses.values())
    assert t["decisions"] and all(d.get("why") for d in t["decisions"])
