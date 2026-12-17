# Responsibility: The addendum's proof A: the plate chat of the 14 Dec dev trial replayed through one engineer and its job record (talk before Proceed, build turns, changes after each run), with recorded model replies that read every number from the record - and the checks that every number said is the record's, each change went the asked way, and the panel says what the chat said.
# Boundaries: real gmsh builds of a synthetic 60 x 4 x 60 mm plate with five 5.5 mm holes; the models are recorded replies (a live model run is the integration session's).
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.numbers, meshpipeline.engines.fea_engineer, tests/unit/engineer/recorded.py.
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.recorded import checker_passes, decide, derived, result, session  # noqa: E402

from meshpipeline.engineer import numbers as NUM  # noqa: E402
from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402

PROCEED = "[The user pressed Proceed: build the plan you told them.]"
SAY = [
    "Mesh this for a stress analysis, solid elements.",
    "chill, this is way finer than I need, make it about twice as coarse overall",
    "can you make the mesh 3 times coarser than the one we had before this?",
    "then last run, and also i want like the mesh to be very concentrated and fine on the edges and in the holes",
    "can you make global mesh finer though, and make the holes a little more finer too",
    "you decide",
    "what r u doing, whats the plan",
]
#: a point in the plate's body, away from every edge and hole (between the two lower holes, mid-thickness)
BODY = [30.0, 2.0, 15.0]


def _ids(run) -> tuple[list[str], list[str]]:
    """(the five holes' faces, every edge) from the part's scene in the record."""
    scene = json.loads((run / "scene" / "scene.json").read_text())
    holes = [f["id"] for f in scene["faces"] if f["kind"] == "Cylinder"]
    return holes, [e["id"] for e in scene["edges"]]


def _delivered(messages) -> dict:
    rec = result(messages, "look_record")
    bid = rec["delivered_now"]
    return next(b for b in rec["builds"] if b["build"] == bid)


def _engineer(run) -> Recorded:
    holes_edges: dict = {}

    def ids():
        if not holes_edges:
            holes_edges["h"], holes_edges["e"] = _ids(run)
        return holes_edges["h"], holes_edges["e"]

    def report(messages):
        d = result(messages, "decide")
        if (d.get("refused") or d.get("failed")) and not shape_pass:
            # A MISS IS FIXED, NOT DELIVERED (the audit, 16 Dec: no shape pass runs unasked). gmsh drifts run to run,
            # so the 2 mm plate's worst shape lands at 0.0995-0.1001 against the 0.1 floor: when it misses, the
            # engineer asks for the shape pass it was told of (look_engines: shape_pass) and builds again
            shape_pass.append(True)
            rec.replies[:0] = [views, reply(decide("deliver")), report]
            return reply(decide("rebuild", "the worst shape is under the 0.1 limit: one Netgen shape pass lifts it"),
                         ("set_optimise", {"method": "netgen", "passes": 1}), ("build", {}))
        told = d["delivering"]
        n = told["numbers"]
        return reply(("report", {"message": f"Done: {told['elements']:,} quadratic tets, measured median "
                                            f"{n['size_mm']['median']:.2f} mm, worst shape {n['quality']['min']:.3f} "
                                            "(1 is perfect)."}))

    # --- 1: the first message, talk -> Proceed -> build
    def first_plan(_m):
        return reply(("set_elements", {"kind": "tetrahedra", "order": 2}),
                     ("set_size", {"where": ["all"], "size_mm": 1.0,
                                   "sources": {"size_mm": derived("4 mm plate / 4 elements through it")}}),
                     ("reply", {"message": "Plan: quadratic tets at 1 mm everywhere, 4 through the 4 mm plate. I'll "
                                           "know the element count after the build. Press Proceed when ready.",
                                "plan": "Quadratic tets, 1 mm everywhere (target)"}))

    def build1(_m):
        return reply(("state_plan", {"message": "Building quadratic tets at 1 mm everywhere.", "acceptance": [
            {"id": "A1", "says": "about 1 mm everywhere", "kind": "asked",
             "measure": {"what": "element_size", "where": ["all"]}, "target": 1.0, "tolerance_pct": 30}]}),
                     ("build", {}))

    # --- 2: twice as coarse, from the delivered mesh's own numbers
    def coarser2(m):
        d = _delivered(m)
        return reply(("set_size", {"where": ["all"], "size_mm": 2.0,
                                   "sources": {"size_mm": derived("the delivered mesh's 1 mm setting x 2")}}),
                     ("reply", {"message": f"Twice as coarse: the last mesh is {d['elements']:,} elements at a "
                                           f"measured median of {d['size_mm']['median']:.2f} mm; I'll set 2 mm "
                                           "everywhere (target about 2x its size). I'll know the count after the "
                                           "build.", "plan": "Quadratic tets, 2 mm everywhere (target)"}))

    def build2(m):
        d = result(m, "look_record")
        b1 = next(b for b in d["builds"] if b["build"] == d["delivered_now"])
        return reply(("state_plan", {"message": "Building at 2 mm everywhere, about twice as coarse.",
                                     "acceptance": [
            {"id": "A1", "says": "about twice the last mesh's measured size", "kind": "asked",
             "measure": {"what": "element_size", "where": ["all"]}, "target": round(2 * b1["size_mm"]["median"], 3),
             "tolerance_pct": 25}]}), ("build", {}))

    # --- 3: which mesh? then 3x the last run's, with fine edges and holes
    def which(m):
        rec = result(m, "look_record")
        b1, b2 = rec["builds"][0], rec["builds"][-1]
        return reply(("reply", {"message": f"Which one: mesh 1 ({b1['elements']:,} elements, median "
                                           f"{b1['size_mm']['median']:.2f} mm) or the last run, mesh 2 "
                                           f"({b2['elements']:,} elements, median {b2['size_mm']['median']:.2f} "
                                           "mm)?"}))

    def plan3(m):
        rec = result(m, "look_record")
        b2 = next(b for b in rec["builds"] if b["build"] == rec["delivered_now"])
        holes, edges = ids()
        return reply(("set_size", {"where": ["all"], "size_mm": 6.0,
                                   "sources": {"size_mm": derived("the last run's 2 mm setting x 3")}}),
                     ("set_size", {"where": edges, "size_mm": 0.8,
                                   "sources": {"size_mm": derived("4 mm thickness / 5 across the edges")}}),
                     ("set_size", {"where": holes, "size_mm": 0.8,
                                   "sources": {"size_mm": derived("5.5 mm hole: about 20 elements around it")}}),
                     ("look_mesh_sizes", {"build": "delivered", "points": [BODY]}),
                     ("reply", {"message": f"From the last run ({b2['elements']:,} elements, median "
                                           f"{b2['size_mm']['median']:.2f} mm): the body goes to 6 mm (3x its 2 mm), "
                                           "and every edge and the five holes to 0.8 mm. Targets; I'll know the count "
                                           "after the build.",
                                "plan": "Body 6 mm, edges and holes 0.8 mm (targets)"}))

    def build3(m):
        look = result(m, "look_mesh_sizes")
        before = look["at_points"][0]["size_mm"]
        holes, edges = ids()
        return reply(("state_plan", {"message": "Building: body 6 mm, edges and holes 0.8 mm.", "acceptance": [
            # "coarser" with a margin over the measuring noise: the point sits in a 4 mm plate between holes, where
            # the size is held near the two-through-thickness cap, and a shape pass (when one was needed) evens sizes
            # a little - with Netgen on, it measured 2.58 against mesh 2's 2.46 (1.05x)
            {"id": "A1", "says": "the body coarser than the last run there", "kind": "asked",
             "measure": {"what": "size_at", "point": BODY}, "at_least": round(1.03 * before, 3)},
            {"id": "A2", "says": "holes about 0.8 mm", "kind": "asked",
             "measure": {"what": "element_size", "where": holes}, "target": 0.8, "tolerance_pct": 30},
            {"id": "A3", "says": "edges about 0.8 mm", "kind": "asked",
             "measure": {"what": "element_size", "where": edges}, "target": 0.8, "tolerance_pct": 30}]}),
                     ("build", {}))

    # --- 4: finer body, a little finer holes, edges no coarser
    def ask4(m):
        return reply(("reply", {"message": "How much finer: about 2x on the body and a little on the holes, or "
                                           "something else?"}))

    def plan4(m):
        holes, _edges = ids()
        return reply(("set_size", {"where": ["all"], "size_mm": 3.0,
                                   "sources": {"size_mm": derived("the last run's 6 mm body / 2")}}),
                     ("set_size", {"where": holes, "size_mm": 0.6,
                                   "sources": {"size_mm": derived("the last run's 0.8 mm holes x 0.75")}}),
                     ("reply", {"message": "Body 3 mm (half of 6 mm), holes 0.6 mm, edges stay 0.8 mm. Targets.",
                                "plan": "Body 3 mm, holes 0.6 mm, edges 0.8 mm (targets)"}))

    def what_plan(m):
        rec = result(m, "look_record")
        b3 = next(b for b in rec["builds"] if b["build"] == rec["delivered_now"])
        return reply(("reply", {"message": f"The last run is {b3['elements']:,} elements, median "
                                           f"{b3['size_mm']['median']:.2f} mm, worst shape "
                                           f"{b3['worst_shape']:.3f}. Next: body 6 mm -> 3 mm, holes 0.8 mm -> 0.6 "
                                           "mm, edges stay 0.8 mm, so more elements than "
                                           f"{b3['elements']:,}. Press Proceed to build it."}))

    def build4(m):
        rec = result(m, "look_record")
        b3 = next(b for b in rec["builds"] if b["build"] == rec["delivered_now"])
        holes, edges = ids()
        return reply(("state_plan", {"message": "Building: body 3 mm, holes 0.6 mm, edges 0.8 mm.", "acceptance": [
            {"id": "A1", "says": "more elements than the last run", "kind": "asked",
             "measure": {"what": "element_count"}, "at_least": b3["elements"] + 1},
            {"id": "A2", "says": "holes about 0.6 mm", "kind": "asked",
             "measure": {"what": "element_size", "where": holes}, "target": 0.6, "tolerance_pct": 30},
            {"id": "A3", "says": "edges no coarser than 0.8 mm", "kind": "asked",
             "measure": {"what": "element_size", "where": edges}, "at_most": 1.0}]}),
                     ("build", {}))

    look = reply(("look_record", {}))
    # a mesh is looked at before every decision (Areen, 16 Dec): its worst spot and a whole view
    views = reply(("look_views", {"show": ["S1", "iso"]}))
    shape_pass: list = []      # the report step reads `rec` (below) to rebuild once after a miss
    rec = Recorded([
        reply(("look_faces_edges", {})), first_plan,                       # talk 1
        look, build1, views, reply(decide("deliver")), report,             # Proceed 1
        look, coarser2,                                                    # talk 2
        look, build2, views, reply(decide("deliver")), report,             # Proceed 2
        look, which,                                                       # talk 3a
        look, plan3,                                                       # talk 3b
        reply(("look_mesh_sizes", {"build": "delivered", "points": [BODY]})), build3,
        views, reply(decide("deliver")), report,                           # Proceed 3
        ask4,                                                              # talk 4a
        plan4,                                                             # talk 4b
        look, what_plan,                                                   # talk 4c
        look, build4, views, reply(decide("deliver")), report,             # Proceed 4
    ])
    return rec


def _allowed(s) -> list[float]:
    """Every number the record holds: the user's words, the part, every command, every build's numbers."""
    vals = list(NUM.values(s.s["said"])) + list(NUM.values(s.s["controls"]))
    vals += list(NUM.values({k: v for k, v in s._ensure_scene().facts.items() if k in ("faces", "edges", "box_mm")}))
    for b in s.s["builds"].values():
        vals += list(NUM.values({k: b.get(k) for k in ("elements", "numbers", "measured", "before", "controls")}))
    for t in s.s["turns"]:
        vals += list(NUM.values(t.get("lines") or []))
    counts = [float(b["elements"]) for b in s.s["builds"].values() if b.get("elements")]
    vals += list(NUM.derived([(x, y) for x in counts for y in counts]))
    return vals


def test_the_plate_chat_is_answered_from_the_record(tmp_path):
    from meshpipeline.engines import fea_engineer as FE
    cad = SP.plate_with_holes(tmp_path)
    s = session(tmp_path, cad, _engineer(tmp_path / "run"), checker_passes())
    s.final_check = FE.final_check
    run = asyncio.run

    t1 = run(s.talk(SAY[0]))
    assert "know the element count after the build" in t1.messages[-1] and not s.s["builds"]
    assert s.s["card_plan"].startswith("Quadratic tets, 1 mm")
    m1 = run(s.turn(PROCEED))
    b1 = s.s["builds"][m1.delivered]

    run(s.talk(SAY[1]))
    m2 = run(s.turn(PROCEED))
    b2 = s.s["builds"][m2.delivered]
    # step 2: about twice as coarse, said as done
    ratio = b2["numbers"]["size_mm"]["median"] / b1["numbers"]["size_mm"]["median"]
    assert 1.6 < ratio < 2.4 and b2["elements"] < b1["elements"] and m2.messages[-1].startswith("Done:")

    asked = run(s.talk(SAY[2]))
    assert f"{b2['elements']:,}" in asked.messages[-1]                  # it asked which, with the real numbers
    plan3 = run(s.talk(SAY[3]))
    assert f"{b2['elements']:,}" in plan3.messages[-1]                  # the plan quotes mesh 2's real numbers
    m3 = run(s.turn(PROCEED))
    b3 = s.s["builds"][m3.delivered]
    holes, edges = _ids(tmp_path / "run")
    from meshpipeline.engineer.mesh_facts import MeshFacts

    def sizes(b):
        mesh = MeshFacts(b["facts_path"], b.get("arrays_path"))
        hole = sum(mesh.size_of(h)["median"] for h in holes) / len(holes)
        edge = sum(mesh.size_of(e)["median"] for e in edges if mesh.size_of(e).get("count")) / len(edges)
        return mesh.at_points([BODY])[0]["size_mm"], hole, edge
    body2, hole2, edge2 = sizes(b2)
    body3, hole3, edge3 = sizes(b3)
    # step 3: the body coarser than mesh 2, the edges and the holes finer
    assert body3 > body2 and hole3 < hole2 and edge3 < edge2

    run(s.talk(SAY[4]))
    run(s.talk(SAY[5]))
    plan = run(s.talk(SAY[6]))
    assert f"{b3['elements']:,}" in plan.messages[-1]                   # "what's the plan" quotes mesh 3's numbers
    m4 = run(s.turn(PROCEED))
    b4 = s.s["builds"][m4.delivered]
    body4, hole4, edge4 = sizes(b4)
    # step 4: body and holes finer than mesh 3, edges no coarser, more elements than mesh 3. The body point sits near
    # the plate's through-thickness cap (about 2.5 mm whatever the body size asked), so it is held to 5% of mesh 3's
    # there; the element count carries the "finer"
    assert body4 < body3 * 1.05 and hole4 < hole3 and edge4 <= edge3 * 1.1 and b4["elements"] > b3["elements"]

    # no element under the floor on any delivered mesh, or a note naming it
    for b in (b1, b2, b3, b4):
        assert b["numbers"]["under_floor"] == 0 or "floor" in json.dumps(b.get("notes"))
    # every number said in the conversation is the record's
    allowed = _allowed(s)
    for m in s.s["chat"]:
        if m["role"] == "assistant":
            assert NUM.unknown(m["text"], allowed) == [], m["text"]
    # the panel says what the chat said: the delivered mesh's count and worst shape are in the report
    panel = FE.panel_numbers(b4)
    assert f"{panel['elements']:,}" in m4.messages[-1] and f"{panel['worst_shape']:.3f}" in m4.messages[-1]
    # the chat and the turns are in the record, in order, both sides, with their times
    roles = [m["role"] for m in s.s["chat"]]
    assert roles[0] == "user" and roles.count("user") == len(SAY) + 4
    assert all(m["time"] for m in s.s["chat"])
