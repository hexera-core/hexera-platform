# Responsibility: The proof requests of the ai_drives_mesher brief, end to end with recorded model replies on synthetic parts: a camera-relative edge, a picked face, a graded wing with a fine trailing edge, a removal, loose talk judged by eye, and engines chosen by meaning with the plain-yes guard.
# Boundaries: real gmsh builds in a child process; the models are recorded replies that read places and numbers back from the tool results, the way a model would.
# Collaborates with: meshpipeline.engineer.session, tests/unit/engineer/recorded.py, tests/unit/engineer/synthetic_parts.py.
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.recorded import (  # noqa: E402
    QUALITY,
    checker_passes,
    decide,
    derived,
    measured,
    result,
    session,
    user,
)

from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402
from meshpipeline.engineer.routes.gmsh_cfd import GmshCfd  # noqa: E402
from meshpipeline.engineer.routes.gmsh_fea import GmshFea  # noqa: E402
from meshpipeline.engineer.session import Caps, EngineerSession  # noqa: E402

FRONT = {"eye": [30, -200, 60], "target": [30, 5, 5], "up": [0, 0, 1]}


def _plain_first_mesh(size: float, words: str):
    # (50%: these thin plates are mostly sized by automatic refinement - two elements through each wall - so since the
    # volume lands at its sizes (19 Dec) their median is about 0.6 of the body size)
    return [reply(("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": user(words)}}),
                  ("state_plan", {"message": f"Everything at {size:g} mm. Engine: gmsh.",
                                  "acceptance": [{"id": "A1", "says": f"about {size:g} mm", "kind": "asked",
                                                  "measure": {"what": "element_size", "where": ["all"]},
                                                  "target": size, "tolerance_pct": 50}, *QUALITY]}),
                  ("build", {})),
            reply(("look_views", {"show": ["iso"]}), decide("deliver")),
            reply(("report", {"message": f"Done at {size:g} mm."}))]


def test_the_top_corner_edge_of_the_block_on_the_left_is_found_from_the_users_camera(tmp_path):
    """'make the top corner edge of the block on the left a little finer' with the camera from the front."""
    cad = SP.two_blocks(tmp_path)
    chosen = {}

    def pick_left_block(messages):
        parts = result(messages, "look_parts")["parts"]
        left = min(parts, key=lambda p: p["on_screen"]["x"])
        chosen["part"] = left["id"]
        return reply(("look_faces_edges", {"of": [left["id"]], "camera": "user", "want": "edges"}),
                     ("look_mesh_sizes", {"build": "delivered", "where": [left["id"]]}))

    def finer_on_top_edge(messages):
        edges = result(messages, "look_faces_edges")["edges"]
        # the top of the screen, then the outermost on the left: the corner edge the user sees there
        top = max(e["on_screen"]["y"] for e in edges)
        cands = [e for e in edges if e["on_screen"]["y"] > top - 0.05 and e["kind"] != "Unknown"]
        edge = min(cands, key=lambda e: e["on_screen"]["x"])
        chosen["edge"] = edge["id"]
        sizes = result(messages, "look_mesh_sizes")
        now = next(s for s in sizes["sizes"] if s["where"] == chosen["part"])["median"]
        size = round(0.6 * now, 3)
        return reply(("set_size", {"where": [edge["id"]], "size_mm": size,
                                   "sources": {"size_mm": derived(f"a little finer: 0.6 of the measured {now} mm "
                                                                  f"({sizes['look']})")}}),
                     ("state_plan", {"message": f"The top left corner edge ({edge['id']}) to {size:g} mm, the rest "
                                                "unchanged. Engine: gmsh.",
                                     "acceptance": [{"id": "A1", "says": "that edge a little finer", "kind": "asked",
                                                     "measure": {"what": "element_size", "where": [edge["id"]]},
                                                     "at_most": round(0.85 * now, 3)}, *QUALITY]}),
                     ("build", {}))

    eng = Recorded(_plain_first_mesh(4.0, "4 mm") + [
        reply(("look_parts", {"camera": "user"})), pick_left_block, finer_on_top_edge,
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "That edge is finer now."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    asyncio.run(s.turn("4 mm everywhere"))
    out = asyncio.run(s.turn("make the top corner edge of the block on the left a little finer", camera=FRONT))
    edge = next(e for e in s.scene.facts["edges"] if e["id"] == chosen["edge"])
    part = next(p for p in s.scene.facts["parts"] if p["id"] == chosen["part"])
    assert part["box_mm"][3] < 21                                         # the block on the left (x 0-20)
    assert edge["box_mm"][3] < 21 and edge["box_mm"][2] > 19.9            # on it, along its top (z 20)
    b = s.s["builds"][out.delivered]
    assert b["measured"]["A1"] < b["before"]["A1"] and b["scores"]["A1"] == 0


def test_three_mm_on_the_picked_face_only(tmp_path):
    """'3 mm on this face' with a pick on the plate's top."""
    cad = SP.plate_with_boxes(tmp_path)
    holder = {}

    def size_on_pick(_messages):
        face = holder["s"].t["picks"][0]["face"]
        holder["face"] = face
        return reply(("set_size", {"where": [face], "size_mm": 3.0, "sources": {"size_mm": user("3 mm")}}),
                     ("state_plan", {"message": f"3 mm on the face you picked ({face}); everything else as it "
                                                "was. Engine: gmsh.",
                                     "acceptance": [{"id": "A1", "says": "3 mm on this face", "kind": "asked",
                                                     "measure": {"what": "element_size", "where": [face]},
                                                     "target": 3.0, "tolerance_pct": 35},
                                                    {"id": "A2", "says": "the boxes unchanged", "kind": "asked",
                                                     "measure": {"what": "element_size", "where": ["P2", "P3"]},
                                                     "target": 6.0, "tolerance_pct": 40}, *QUALITY]}),
                     ("build", {}))

    eng = Recorded(_plain_first_mesh(6.0, "6 mm") + [size_on_pick, reply(("look_views", {"show": ["iso"]}), decide("deliver")),
                                                      reply(("report", {"message": "3 mm on that face."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    holder["s"] = s
    asyncio.run(s.turn("6 mm"))
    out = asyncio.run(s.turn("3 mm on this face", picks=[{"point": [40.0, 30.0, 6.0]}]))
    face = next(f for f in s.scene.facts["faces"] if f["id"] == holder["face"])
    assert abs(face["box_mm"][2] - 6.0) < 1e-6 and abs(face["box_mm"][5] - 6.0) < 1e-6     # the plate's top
    b = s.s["builds"][out.delivered]
    assert b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0


def test_wing_finer_from_the_middle_out_with_a_pretty_fine_trailing_edge(tmp_path):
    cad = SP.wing(tmp_path, chord=100, span=200)

    def plan(messages):
        faces = result(messages, "look_faces_edges")
        te = min(faces["faces"], key=lambda f: f["width_mm"])                  # the blunt trailing edge strip
        te_edges = [e["id"] for e in faces["edges"] if te["id"] in e["faces"] and e["length_mm"] > 150]
        fine = round(te["width_mm"], 3)
        return reply(
            ("set_size", {"where": ["all"], "size_mm": 8.0, "sources": {"size_mm": derived(
                "coarse field: the 100 mm chord over about 12 elements")}}),
            ("set_expression_size", {"expression": "2 + 6*Fabs(y-100)/100", "within": ["all"],
                                     "sources": {"expression": derived(
                                         "2 mm at mid-span growing to 8 mm at both tips (span 200 mm, measured)")}}),
            ("set_size", {"where": [te["id"], *te_edges], "size_mm": fine, "sources": {"size_mm": measured(
                faces["look"])}}),
            ("state_plan", {"message": "Finer in the middle of the span, growing out to the tips, and the trailing "
                                       f"edge at {fine:g} mm (its thickness). Engine: gmsh.",
                            "acceptance": [
                                {"id": "A1", "says": "finer in the middle than at the tips", "kind": "asked",
                                 "measure": {"what": "size_ratio", "where": [{"sphere": [50, 195, 0, 10]}],
                                             "to": [{"sphere": [50, 100, 0, 10]}]}, "at_least": 1.4},
                                {"id": "A2", "says": "trailing edge pretty fine", "kind": "asked",
                                 "measure": {"what": "element_size", "where": [te["id"]]}, "at_most": 0.8},
                                *QUALITY]}),
            ("build", {}))

    eng = Recorded([reply(("look_faces_edges", {"of": ["all"]})), plan, reply(("look_views", {"show": ["iso"]}), decide("deliver")),
                    reply(("report", {"message": "Done."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    out = asyncio.run(s.turn("finer from the middle out to the edges, and make the trailing edge pretty fine"))
    b = s.s["builds"][out.delivered]
    assert b["ok"] and b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0, b["measured"]


def test_a_removal_takes_the_command_away_and_the_mesh_follows(tmp_path):
    cad = SP.plate_with_boxes(tmp_path)

    def remove_box_sizes(_messages):
        ids = [c["id"] for c in holder["s"].s["controls"] if c["where"] == ["P2", "P3"]]
        return reply(("remove_commands", {"ids": ids}),
                     ("state_plan", {"message": "The boxes' 1 mm is gone: they mesh at the 4 mm of the rest. "
                                                "Engine: gmsh.",
                                     "acceptance": [{"id": "A1", "says": "no finer size on the boxes",
                                                     "kind": "asked",
                                                     "measure": {"what": "size_ratio", "where": ["P2", "P3"],
                                                                 "to": ["P1"]}, "at_least": 0.6}, *QUALITY]}),
                     ("build", {}))

    holder = {}
    first = [reply(("set_size", {"where": ["all"], "size_mm": 4.0, "sources": {"size_mm": user("4 mm")}}),
                   ("set_size", {"where": ["P2", "P3"], "size_mm": 1.0, "sources": {"size_mm": user("boxes 1 mm")}}),
                   ("state_plan", {"message": "4 mm, the boxes 1 mm. Engine: gmsh.", "acceptance": QUALITY}),
                   ("build", {})),
             reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Done."}))]
    eng = Recorded(first + [remove_box_sizes, reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Removed."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    holder["s"] = s
    asyncio.run(s.turn("4 mm, boxes 1 mm"))
    out = asyncio.run(s.turn("forget the finer boxes, I don't need them"))
    assert not any(c["where"] == ["P2", "P3"] for c in s.s["controls"])
    b = s.s["builds"][out.delivered]
    assert b["before"]["A1"] < 0.6 <= b["measured"]["A1"]


def test_loose_talk_is_judged_by_eye_and_the_checker_gets_the_pictures(tmp_path):
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 5.0, "sources": {"size_mm": derived(
            "'something decent, nothing crazy': about 4 elements across the 20 mm block")}}),
              ("state_plan", {"message": "A plain, even mesh at about 5 mm. Engine: gmsh.",
                              "acceptance": [{"id": "A1", "says": "looks decent and even", "kind": "asked",
                                              "measure": {"what": "by_eye", "look_for": "even cells, no odd spots"}},
                                             *QUALITY]}),
              ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Done."}))])
    from tests.unit.engineer.test_engineer_looks import _LookingChecker
    chk = _LookingChecker()           # A (16 Dec): the checker chooses its own views, then judges by eye
    s = session(tmp_path, cad, eng, chk)
    asyncio.run(s.turn("something decent, nothing crazy"))
    sent = chk.requests[0][0]
    assert "look_views" in chk.requests[0][1] and "looks decent and even" in str(sent)
    assert chk.looked, "the checker judges a by-eye line from pictures"
    assert "something decent, nothing crazy" in str(sent)            # the user's exact words


def _cfd_session(tmp_path, cad, eng):
    routes = {"gmsh_cfd": GmshCfd(cad), "bodyfit": GmshCfd(cad)}
    return EngineerSession(tmp_path / "run", purpose="cfd", routes=routes, engineer=eng, checker=checker_passes(),
                           caps=Caps())


def test_seven_layers_on_the_whole_wing_wall_with_an_engine_chosen_by_meaning(tmp_path):
    """'tets and prisms only, it goes into a tet solver - 7 layers on the whole wing wall' names no engine."""
    cad = SP.wing(tmp_path, chord=100, span=200)
    eng = Recorded([
        reply(("look_engines", {})),
        reply(("set_engine", {"engine": "gmsh_cfd", "as_asked": True,
                              "meaning": "they want only tetrahedra and prisms: the all-gmsh route"}),
              ("set_size", {"where": ["all"], "size_mm": 6.0, "sources": {"size_mm": derived(
                  "the 100 mm chord over about 16 cells")}}),
              ("set_layers", {"where": ["all"], "count": 7, "first_mm": 0.05, "growth": 1.2,
                              "sources": {"count": user("7 layers"), "first_mm": derived(
                                  "a first layer near 1% of the 6 mm wall cell"), "growth": derived(
                                  "1.2, inside the 1.2-1.5 range")}}),
              ("state_plan", {"message": "Tetrahedra with 7 prism layers on the whole wing wall. "
                                         "Engine: gmsh only, as you asked.",
                              "acceptance": [{"id": "A1", "says": "7 layers on the whole wing wall", "kind": "asked",
                                              "measure": {"what": "layer_count", "where": ["all"]}, "at_least": 7},
                                             {"id": "Q1", "says": "no inverted cells", "kind": "quality",
                                              "measure": {"what": "inverted"}, "at_most": 0}]}),
              ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "7 layers on the whole wall."}))])
    s = _cfd_session(tmp_path, cad, eng)
    out = asyncio.run(s.turn("tets and prisms only please, it goes into a tet solver. 7 layers on the whole wing "
                             "wall"))
    assert "Engine: gmsh only, as you asked" in out.messages[0]
    b = s.s["builds"][out.delivered]
    assert b["engine"] == "gmsh_cfd" and b["scores"]["A1"] == 0 and b["measured"]["A1"] >= 7


def test_the_engineer_is_reminded_of_its_proposal_and_judges_the_yes_itself(tmp_path):
    # the audit, 16 Dec: no word list reads the user's "yes" - the proposal comes back with the choice and the model
    # judges the reply (here it corrects itself to what was agreed)
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([
        reply(("ask_user", {"question": "I'd use gmsh only here: tetrahedra with prism layers. OK?",
                            "proposed_engine": "gmsh_cfd"})),
        reply(("set_engine", {"engine": "bodyfit", "meaning": "the model's own idea"})),
        reply(("set_engine", {"engine": "gmsh_cfd", "as_asked": True, "meaning": "they said yes to it"}),
              ("ask_user", {"question": "Any layers?"})),
    ])
    s = _cfd_session(tmp_path, cad, eng)
    asyncio.run(s.turn("mesh the air around this"))
    asyncio.run(s.turn("yes"))
    told = [m for m in eng.requests[2][0] if m.get("role") == "tool"][-1]["content"]
    assert "refused" not in told and "you_proposed" in told and "gmsh_cfd" in told
    assert s.s["engine"] == "gmsh_cfd"


def test_a_fea_part_named_by_description_and_relative_size(tmp_path):
    """'the plate half the size of the boxes' - parts found by what they are (biggest flat one), size relative."""
    cad = SP.plate_with_boxes(tmp_path)

    def relative(messages):
        parts = result(messages, "look_parts")
        plate = max(parts["parts"], key=lambda p: p["size_mm"][0] * p["size_mm"][1])
        boxes = [p["id"] for p in parts["parts"] if p["id"] != plate["id"]]
        return reply(("set_size", {"where": boxes, "size_mm": 4.0, "sources": {"size_mm": user("boxes at 4 mm")}}),
                     ("set_size", {"where": [plate["id"]], "size_mm": 2.0, "sources": {"size_mm": derived(
                         "half the boxes' 4 mm")}}),
                     ("state_plan", {"message": "Boxes 4 mm, the plate half that, 2 mm. Engine: gmsh.",
                                     # the small boxes blend down to the plate where they sit on it, so the
                                     # ratio is checked as "clearly coarser", the plate at its own 2 mm
                                     "acceptance": [{"id": "A1", "says": "the plate at half the boxes' 4 mm",
                                                     "kind": "asked",
                                                     "measure": {"what": "element_size", "where": [plate["id"]]},
                                                     "target": 2.0, "tolerance_pct": 35},
                                                    {"id": "A2", "says": "boxes coarser than the plate",
                                                     "kind": "asked",
                                                     "measure": {"what": "size_ratio", "where": boxes,
                                                                 "to": [plate["id"]]}, "at_least": 1.15},
                                                    *QUALITY]}),
                     ("build", {}))

    eng = Recorded([reply(("look_parts", {})), relative, reply(("look_views", {"show": ["iso"]}), decide("deliver")),
                    reply(("report", {"message": "Done."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    out = asyncio.run(s.turn("boxes at 4 mm and the big flat plate half that"))
    b = s.s["builds"][out.delivered]
    assert b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0, b["measured"]


def test_fea_routes_are_the_only_ones_offered_for_fea(tmp_path):
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([reply(("set_engine", {"engine": "gmsh_cfd", "meaning": "x"})),
                    reply(("ask_user", {"question": "?"}))])
    s = EngineerSession(tmp_path / "run", purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=eng,
                        checker=checker_passes())
    asyncio.run(s.turn("mesh it"))
    refused = [m for m in eng.requests[1][0] if m.get("role") == "tool"][-1]["content"]
    assert "does not make FEA" in refused


def test_coarser_nominal_size_with_no_specific_refinement_switches_the_automatic_refinement_off(tmp_path):
    """'make the whole mesh coarser, nominal 4 mm, no specific refinement' after a first mesh that refined the holes."""
    cad = SP.bracket_with_holes(tmp_path)
    holes: list[str] = []

    def lines(ratio_bar):
        return [{"id": "A1", "says": "nominal 4 mm", "kind": "asked",
                 "measure": {"what": "element_size", "where": ["all"]}, "target": 4.0, "tolerance_pct": 40},
                {"id": "A2", "says": "no specific refinement on the holes", "kind": "asked",
                 "measure": {"what": "size_ratio", "where": holes, "to": ["all"]}, "at_least": ratio_bar}, *QUALITY]

    def first(messages):
        got = result(messages, "look_faces_edges")
        holes.extend(f["id"] for f in got["faces"] if f["kind"] == "Cylinder")
        return reply(("set_size", {"where": ["all"], "size_mm": 4.0, "sources": {"size_mm": user("4 mm")}}),
                     ("state_plan", {"message": "4 mm, the holes refined as usual. Engine: gmsh.",
                                     "acceptance": lines(0.0)}),
                     ("build", {}))

    def second(_messages):
        return reply(("set_automatic_refinement", {"on": False, "where": ["all"]}),
                     ("state_plan", {"message": "Nominal 4 mm everywhere, with no extra refinement on the holes. "
                                                "Engine: gmsh.", "acceptance": lines(0.6)}),
                     ("build", {}))
    eng = Recorded([reply(("look_faces_edges", {"of": ["all"], "want": "faces"})), first, reply(("look_views", {"show": ["iso"]}), decide("deliver")),
                    reply(("report", {"message": "Done."})),
                    second, reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "No refinement now."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    asyncio.run(s.turn("4 mm"))
    out = asyncio.run(s.turn("make the whole mesh coarser, nominal 4 mm, no specific refinement"))
    b = s.s["builds"][out.delivered]
    assert holes and b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0, b["measured"]
    # the holes were refined before (about half the rest: 0.44 while gmsh's volume came out coarse, 0.51 since it
    # lands at its size), not now; a 10 mm deep, 8 mm hole still holds its cells a little under 4 mm (it is only
    # 25 mm round), which the bar allows
    assert b["before"]["A2"] < 0.55 and b["measured"]["A2"] >= 0.6


def test_way_too_fine_chill_doubles_the_measured_size_and_reports_before_and_after(tmp_path):
    """Loose talk with a relative size: 'this is way too fine, chill - 2x coarser than now'."""
    cad = SP.two_blocks(tmp_path)

    def coarser(messages):
        got = result(messages, "look_mesh_sizes")
        now = next(r for r in got["sizes"] if r["where"] == "all")["median"]
        count = result(messages, "look_mesh_sizes")["summary"]["elements"]
        return reply(("set_size", {"where": ["all"], "size_mm": round(2 * now / 1.2, 3), "sources": {"size_mm": derived(
            f"2x the measured {now} mm ({got['look']}), less the 1.2x a tetrahedron measures over its target")}}),
            ("state_plan", {"message": "About twice as coarse as now. Engine: gmsh.",
                            "acceptance": [{"id": "A1", "says": "2x coarser than now", "kind": "asked",
                                            "measure": {"what": "element_size", "where": ["all"]},
                                            "target": round(2 * now, 3), "tolerance_pct": 25},
                                           {"id": "A2", "says": "way fewer elements", "kind": "asked",
                                            "measure": {"what": "element_count"}, "at_most": count // 3},
                                           *QUALITY]}),
            ("build", {}))

    eng = Recorded(_plain_first_mesh(2.0, "2 mm") + [
        reply(("look_mesh_sizes", {"build": "delivered", "where": ["all"]})), coarser,
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "About twice as coarse now."}))])
    s = session(tmp_path, cad, eng, checker_passes())
    asyncio.run(s.turn("2 mm"))
    out = asyncio.run(s.turn("this is way too fine, chill. 2x coarser than now"))
    b = s.s["builds"][out.delivered]
    assert b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0, b["measured"]
    assert 1.6 < b["measured"]["A1"] / b["before"]["A1"] < 2.5


def test_drop_the_extra_layers(tmp_path):
    cad = SP.two_blocks(tmp_path)

    def plan(count, words):
        return ("state_plan", {"message": f"{words} Engine: gmsh only.",
                               "acceptance": [{"id": "A1", "says": words, "kind": "asked",
                                               "measure": {"what": "kind_share", "kind": "prisms"},
                                               **({"at_least": 10} if count else {"at_most": 0})}]})

    eng = Recorded([
        reply(("set_engine", {"engine": "gmsh_cfd", "meaning": "tetrahedra and prisms"}),
              ("set_size", {"where": ["all"], "size_mm": 4.0, "sources": {"size_mm": user("4 mm")}}),
              ("set_layers", {"where": ["all"], "count": 3, "first_mm": 0.2, "growth": 1.2,
                              "sources": {"count": user("3 layers"), "first_mm": derived("5% of the 4 mm wall cell"),
                                          "growth": derived("1.2, the usual growth")}}),
              plan(3, "3 layers on the wall."), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Done."})),
        reply(("set_layers", {"where": ["all"], "count": 0}), plan(0, "No layers now."), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Layers dropped."}))])
    s = _cfd_session(tmp_path, cad, eng)
    asyncio.run(s.turn("4 mm, 3 layers"))
    out = asyncio.run(s.turn("drop the extra layers"))
    b = s.s["builds"][out.delivered]
    assert b["before"]["A1"] > 10 and b["measured"]["A1"] == 0


def test_finer_cells_in_the_wake_behind_the_wing_with_the_flow_along_the_chord(tmp_path):
    cad = SP.wing(tmp_path, chord=100, span=200)
    wake = {"box": [110, 0, -15, 300, 200, 15]}
    eng = Recorded([
        reply(("set_engine", {"engine": "gmsh_cfd", "meaning": "the user asked for the gmsh only mesh"}),
              ("set_flow", {"direction": "+x", "sources": {"direction": derived(
                  "a wing's flow runs along its chord, which is x (measured 100 mm chord, 200 mm span along y)")}}),
              ("set_size", {"where": ["all"], "size_mm": 6.0, "sources": {"size_mm": derived(
                  "the 100 mm chord over about 16 cells")}}),
              ("set_size", {"where": [wake], "size_mm": 8.0, "sources": {"size_mm": user("8 mm cells")}}),
              ("state_plan", {"message": "8 mm cells in the wake behind the wing, the flow along the chord. "
                                         "Engine: gmsh only.",
                              "acceptance": [{"id": "A1", "says": "8 mm cells in the wake", "kind": "asked",
                                              "measure": {"what": "element_size",
                                                          "where": [{"box": [150, 50, -10, 280, 150, 10]}]},
                                              "target": 8.0, "tolerance_pct": 40},
                                             {"id": "A2", "says": "coarser away from the wake", "kind": "asked",
                                              "measure": {"what": "size_ratio",
                                                          "where": [{"box": [150, 50, 40, 280, 150, 60]}],
                                                          "to": [{"box": [150, 50, -10, 280, 150, 10]}]},
                                              "at_least": 1.5}]}),
              ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": "Done."}))])
    s = _cfd_session(tmp_path, cad, eng)
    out = asyncio.run(s.turn("gmsh only please. refine the wake behind the wing, 8 mm cells"))
    b = s.s["builds"][out.delivered]
    assert b["scores"]["A1"] == 0 and b["scores"]["A2"] == 0, b["measured"]
    assert any("along +x" in n for n in b["notes"])
