# Responsibility: Verify PLAN-fea-46 - the offers to mesh over small features, with their cost: the groups ("4 holes
# under 5 mm", every one of that kind under the class), the size around them, the thresholds (10% and 2,000 elements),
# the stored saving equal to the two plans' counts, the time budget (only the biggest past 10 s, none past one 30 s
# plan), the stage's view (taken by the user's note), a note taken back, and that pressing the offer is exactly the
# ask a user types with those faces picked.
# Boundaries: made-up parts built with OCC here (an L-bracket with an inner fillet and four small holes), measured and
# planned by the product's own steps; the planner is stood in for only where the thresholds and the clock are tested.
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import fea_feature_offers as FO

pytest.importorskip("OCP")


def _bracket(fillet: float = 1.0, holes: int = 4, d: float = 3.0):
    """A 60 x 40 x 6 mm base and a 6 mm upright, an inner fillet of `fillet` mm where they meet, `holes` holes of
    `d` mm through the base."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    s = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 60.0, 40.0, 6.0).Shape(),
                         BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 6.0, 40.0, 36.0).Shape()).Shape()
    mk = BRepFilletAPI_MakeFillet(s)
    ex = TopExp_Explorer(s, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        c = BRepAdaptor_Curve(e)
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if all(abs(p.X() - 6) < 1e-6 and abs(p.Z() - 6) < 1e-6 for p in (a, b)):
            mk.Add(fillet, e)                       # the inner edge where the upright meets the base
        ex.Next()
    s = mk.Shape()
    for i in range(holes):
        x, y = 20.0 + 10.0 * (i % 4), 10.0 + 20.0 * (i // 4)
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1.0), gp_Dir(0, 0, 1)), d / 2,
                                                        8.0).Shape()).Shape()
    return s


@pytest.fixture(scope="module")
def part():
    from meshpipeline.cad.fea_measure import measure_cad_surface
    from meshpipeline.engines import fea_driver as FD
    record, surface = measure_cad_surface(_bracket(), mm_per_unit=1.0)
    diag = float(surface.diag) * 1e-3
    return record, surface, diag, FD.make_plan(record, surface, diag)


def test_size_classes_are_said_in_the_files_own_unit():
    assert FO.class_edge(0.6) == 1.0 and FO.class_edge(1.0) == 2.0 and FO.class_edge(4.9) == 5.0
    assert FO.class_edge(12.0) == 20.0 and FO.class_edge(0.3) == 0.5
    # a part drawn in inches: 1.2 mm (0.047 in) is under 0.05 in
    assert FO.class_edge(1.2, 25.4) == pytest.approx(0.05 * 25.4)
    assert FO.nice_mm(2.0) == 2.0 and FO.nice_mm(5.04) == 5.0 and FO.nice_mm(1.796) == 1.7


def test_small_features_are_grouped_by_kind_and_class_with_the_size_around_them(part):
    record, surface, _diag, full = part
    got = {g["kind"]: g for g in FO.groups(record, full, surface)}
    assert set(got) == {"hole", "fillet"}, got
    holes, fillet = got["hole"], got["fillet"]
    # every hole under the class: four 3 mm holes are "4 holes under 5 mm"
    assert holes["count"] == 4 and holes["edge_mm"] == 5.0 and FO.words(holes) == "4 holes under {mm:5}"
    assert fillet["count"] == 1 and fillet["edge_mm"] == 2.0 and FO.words(fillet) == "1 fillet under {mm:2}"
    # the size around them is what the plan gives their neighbours (the 6 mm walls: 2 through), never finer than
    # their own fine size
    assert holes["around_mm"] == pytest.approx(2.0, rel=0.05) and holes["finest_mm"] < holes["around_mm"]
    assert fillet["around_mm"] > fillet["finest_mm"] * FO.FINER_BY
    assert FO.ask_text(holes, 2.0) == "Mesh these 4 holes at 2 mm, the size around them"
    assert FO.ask_text(fillet, 3.0) == "Mesh this fillet at 3 mm, the size around it"


def test_each_offer_stores_the_two_plans_counts_and_its_saving(part):
    from meshpipeline.engines import fea_driver as FD
    record, surface, diag, full = part
    got = FO.offers(record, surface, diag, full, full_s=1.0)
    assert got["rule"] == "PLAN-fea-46" and got["groups"] == 2 and got["planned"] == 2 and not got.get("said")
    assert 1 <= len(got["offers"]) <= FO.MAX_OFFERS
    for o in got["offers"]:
        assert o["elements_with"] == full["estimate"]["elements"]
        # "without" is the plan the ask itself makes - the notes path's reading of it, the run's planning
        again = FD.make_plan(record, surface, diag, sizes=FO.sizes_for(o["ask"], o["faces"], o["size_mm"], surface))
        assert o["elements_without"] == again["estimate"]["elements"]
        # the size its faces really get, stored and shown taken: the ask's, or finer where validity holds them (a
        # 1 mm fillet asked 3 mm is held at r x pi/6 = 0.524 mm; the 3 mm holes asked 2 mm at 0.785 mm)
        assert o["held_mm"] == FO.held_mm(again, o["faces"], o["size_mm"]) and o["held_mm"] <= o["size_mm"]
        assert o["held_mm"] == {"fillet": 0.524, "hole": 0.785}[o["kind"]], o
        assert o["saving_pct"] == round(100 * (o["elements_with"] - o["elements_without"]) / o["elements_with"])
        assert o["saving_pct"] >= 10 and o["elements_with"] - o["elements_without"] >= FO.MIN_SAVED
        assert "remov" not in json.dumps(o).lower()
    # biggest saving first
    saved = [o["elements_with"] - o["elements_without"] for o in got["offers"]]
    assert saved == sorted(saved, reverse=True)


def _stub(counts, took=None, clock_box=None):
    """A planner whose counts come in turn (and which moves the stand-in clock by `took` s each plan)."""
    calls = []

    def plan(record, surface, diag, **kw):
        calls.append(kw.get("sizes"))
        if took is not None:
            clock_box[0] += took[len(calls) - 1]
        return {"estimate": {"elements": counts[len(calls) - 1]}}
    return plan, calls


@pytest.fixture()
def two_groups(part, monkeypatch):
    record, surface, diag, full = part
    monkeypatch.setattr(FO, "sizes_for", lambda ask, faces, size, surface: {"Pick_1": {"faces": list(faces)}})
    return record, surface, diag, {**full, "estimate": {"elements": 100_000}}


def test_an_offer_must_save_a_tenth_and_two_thousand_elements(two_groups):
    record, surface, diag, full = two_groups
    plan, _ = _stub([91_000, 89_000])                         # 9% and 11%
    got = FO.offers(record, surface, diag, full, plan=plan)
    assert [o["saving_pct"] for o in got["offers"]] == [11]
    small = {**full, "estimate": {"elements": 15_000}}
    plan, _ = _stub([13_200, 13_400])                         # 12% and 11%, but under 2,000 elements each
    assert FO.offers(record, surface, diag, small, plan=plan)["offers"] == []


def test_past_the_budget_only_the_biggest_group_is_planned_and_said(two_groups):
    record, surface, diag, full = two_groups
    clock = [0.0]
    plan, calls = _stub([60_000, 70_000], took=[6.0, 6.0], clock_box=clock)
    got = FO.offers(record, surface, diag, full, plan=plan, clock=lambda: clock[0])
    assert len(calls) == 1 and got["planned"] == 1 and "only the biggest group" in got["said"]
    assert [o["elements_without"] for o in got["offers"]] == [60_000]
    # within it, both are planned
    clock = [0.0]
    plan, calls = _stub([60_000, 70_000], took=[2.0, 2.0], clock_box=clock)
    got = FO.offers(record, surface, diag, full, plan=plan, clock=lambda: clock[0])
    assert len(calls) == 2 and not got.get("said") and got["seconds"] == 4.0


def test_one_plan_over_thirty_seconds_makes_no_offers(two_groups):
    record, surface, diag, full = two_groups
    clock = [0.0]
    plan, calls = _stub([60_000, 70_000], took=[31.0, 1.0], clock_box=clock)
    got = FO.offers(record, surface, diag, full, plan=plan, clock=lambda: clock[0])
    assert got["offers"] == [] and "31 s" in got["said"] and len(calls) == 1
    plan, calls = _stub([60_000])
    got = FO.offers(record, surface, diag, full, plan=plan, full_s=45.0)
    assert got["offers"] == [] and not calls and "45 s" in got["said"]


def test_pressing_the_offer_is_exactly_the_ask_typed_with_those_faces_picked(part):
    """The button sends the offer's words with its faces picked (the notes box). Read as the run reads a note typed
    with a pick - the reader's local size quoting those words, bound to the note's faces (NOTE-17), placed as an area
    of its own on the run's surface - it gives the very sizes the offer's saving was planned with."""
    from meshpipeline.cad import face_map as FM
    from meshpipeline.cad import part_words as PW
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, make
    from meshpipeline.engines import fea_part_sizes as PS
    from meshpipeline.engines import mesh_requirements as MR
    record, surface, diag, full = part
    o = FO.offers(record, surface, diag, full)["offers"][0]
    fm = FM.from_surface(surface, scale_to_m=1.0)
    faces = [{"id": f, "label": "", "sig": FM.signature(fm, fm.names.index(f))} for f in o["faces"]]
    note = make(o["ask"], source=SOURCE_CONSOLE, faces=faces)          # what the notes box keeps for the press
    answer = json.dumps({"stated_unit": "mm", "local": [{"where": "these", "what": "size", "value": o["size_mm"],
                                                         "unit": "mm", "quote": o["ask"]}]})
    req, _dropped, _other = MR.check(answer, o["ask"])
    req = MR.bind_picks(req, [note])
    typed = PS.sizes_of(PW.with_picks(None, req, surface))
    assert typed == FO.sizes_for(o["ask"], o["faces"], o["size_mm"], surface)
    (area,) = typed.values()
    assert sorted(area["faces"]) == sorted(o["faces"]) and area["min_m"] == area["max_m"] == o["size_mm"] * 1e-3


def test_the_stage_sees_each_offer_and_whether_a_note_took_it():
    from meshpipeline.contracts.user_notes import SOURCE_CHAT, SOURCE_CONSOLE, make
    rec = {"offers": [{"id": "o1", "words": "4 holes under {mm:5}", "short": "Holes under {mm:5}",
                       "ask": "Mesh these 4 holes at 2 mm, the size around them", "faces": ["Face_9", "Face_10"],
                       "saving_pct": 35, "elements_with": 79_044, "elements_without": 51_461, "size_mm": 2.0}]}
    assert FO.view(rec)[0]["taken"] == "" and FO.view(None) == []
    other = make("finer at the fillet", source=SOURCE_CONSOLE, faces=[{"id": "Face_9", "label": ""}])
    pressed = make(rec["offers"][0]["ask"], source=SOURCE_CONSOLE,
                   faces=[{"id": "Face_10", "label": ""}, {"id": "Face_9", "label": ""}])
    assert FO.view(rec, [other, pressed])[0]["taken"] == "n2"
    # a yes in the chat: the user's words, with the offer's ask answered and its faces carried (NOTE-22)
    said = make("yes, coarsen the small holes", source=SOURCE_CHAT, turn=3, answers=rec["offers"][0]["ask"],
                faces=[{"id": "Face_9", "label": ""}, {"id": "Face_10", "label": ""}])
    assert FO.view(rec, [said])[0]["taken"] == "n1"
    # the same words on other faces are not the offer
    assert FO.view(rec, [make(rec["offers"][0]["ask"], source=SOURCE_CONSOLE,
                              faces=[{"id": "Face_9", "label": ""}])])[0]["taken"] == ""
    facts = FO.chat_facts(rec)[0]
    assert facts["features"] == "4 holes under 5 mm" and facts["saving_percent"] == 35
    assert "meshed at the size around them" in facts["what_it_does"] and "nothing is removed" in facts["what_it_does"]
    # what the user gives up is said with every offer (the stage's clause, the chat's sentence)
    assert facts["trade_off"] == FO.TRADE_OFF_CHAT and "less exact" in facts["trade_off"]
    assert FO.TRADE_OFF == "Stress at them will read less exact."


def test_a_note_taken_back_goes_and_every_other_stays_word_for_word():
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, clean, make, without
    notes = clean([make("2 mm overall", source=SOURCE_CONSOLE), make("Mesh these 4 holes at 2 mm", source=SOURCE_CONSOLE,
                                                                     faces=[{"id": "Face_9", "label": ""}]),
                   make("finer at the fillet", source=SOURCE_CONSOLE)])
    kept, found = without(notes, "n2")
    assert found and [n["text"] for n in kept] == ["2 mm overall", "finer at the fillet"]
    assert [n["id"] for n in kept] == ["n1", "n2"]
    assert without(notes, "n9") == (notes, False)
    # with its words given, a note that no longer says them is never the one taken
    assert without(notes, "n2", "something else")[1] is False


def _typed(record, surface, part_id: str, mm: float):
    from meshpipeline.engines import fea_part_sizes as PS
    return PS.section("used", entries=[{"parts": [part_id], "everything_else": False, "min_mm": mm, "max_mm": mm,
                                        "quote": f"{mm:g} mm there", "why": "typed", "confidence": 1.0}],
                      table=PS.part_table(record, surface), source="typed")


def test_the_offers_are_of_the_plan_the_run_will_mesh_with_the_users_typed_sizes(part, monkeypatch):
    """Typed first, offered after: the offers are planned against the plan with the user's notes (application/plan_cost,
    the run's own steps), so their "with" and "without" are of the plan the next run meshes - and an offer that no
    longer saves enough under the typed size is not made (2 mm typed for the whole part: the holes and the fillet are
    already held only at their validity minimum, nothing left to save)."""
    import copy

    from meshpipeline.application import plan_cost as PC
    from meshpipeline.cad import part_words as PW
    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_plan_options as PO
    from meshpipeline.engines import mesh_requirements as MR
    monkeypatch.setattr(FA, "FEA_AI", False)
    record, surface, diag, full = part
    table, _faces, _shown = PW.table_of(record, surface)
    walls = next(r["id"] for r in table if r.get("kind") == "thin wall")
    common = {"asked": MR.section("none"), "user_notes": [], "ai_state": {}, "state": {"fea_plan_choice": ""},
              "kept": {}, "key": "", "offers_unit_mm": 1.0}

    # the walls typed at 1 mm: the plan the run meshes is bigger than the check's, and the offers are of it
    section = _typed(record, surface, walls, 1.0)
    got = PC.planned(copy.deepcopy(record), surface, diag, section=section, **common)
    offers = got["zones"]["offers"]["offers"]
    assert got["side"]["elements"] != full["estimate"]["elements"] and offers, got["zones"]["offers"]
    used = PW.as_run(section, record, surface)
    for o in offers:
        assert o["elements_with"] == got["side"]["elements"]
        # "without": those same typed sizes with the offer's ask added, planned by the run's own steps
        again = PO.requirements_plan(copy.deepcopy(record), surface, diag, asked=MR.section("none"),
                                     part_sizes=FO.with_ask(used, o["ask"], o["faces"], o["size_mm"], surface),
                                     ai={"status": "off"}, state={"fea_plan_choice": "", "user_notes": []},
                                     kept={}, key="")[1]
        assert o["elements_without"] == again["estimate"]["elements"], o
    fillet = next(o for o in offers if o["kind"] == "fillet")
    assert fillet["size_mm"] == 1.0                     # the size around it is the walls' typed 1 mm now, not 3 mm

    # 2 mm typed for the whole part: the check's two offers are gone
    whole = _typed(record, surface, next(r["id"] for r in table if not r.get("kind")), 2.0)
    got = PC.planned(copy.deepcopy(record), surface, diag, section=whole, **common)
    assert got["zones"]["offers"]["groups"] and got["zones"]["offers"]["offers"] == [], got["zones"]["offers"]
    assert len(FO.offers(record, surface, diag, full)["offers"]) == 2


def test_the_stage_is_offered_what_the_next_run_would_save():
    """The stage and the chat are served the offers of the plan the next run meshes: none typed (or nothing that
    costs) - the check's; the notes' plan costed - its own, with those the notes took kept; while it is worked out -
    only the offers already taken (never the check's earlier ones as if they were the plan)."""
    from meshpipeline.application import mesh_lookup as ML
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, make
    o_check = {"id": "o1", "kind": "hole", "ask": "Mesh these 4 holes at 5 mm, the size around them",
               "faces": ["Face_6", "Face_7"], "size_mm": 5.0, "held_mm": 2.09}
    o_fillet = {"id": "o2", "kind": "fillet", "ask": "Mesh this fillet at 5 mm, the size around it",
                "faces": ["Face_3"], "size_mm": 5.0, "held_mm": 2.62}
    check = {"offers": [o_check, o_fillet]}
    pressed = [make(o_check["ask"], source=SOURCE_CONSOLE,
                    faces=[{"id": "Face_6", "label": ""}, {"id": "Face_7", "label": ""}])]
    assert FO.next_run(ML.NOTES_NONE, check, None, []) is None
    assert FO.next_run(ML.NOTES_NOT_COSTED, check, None, []) is None
    # the plan with the notes costed: its own offers (here none left but the fillet's), the holes' taken one kept
    mine = {"offers": {"offers": [{**o_fillet, "elements_with": 13_177}]}}
    got = FO.next_run(ML.NOTES_CURRENT, check, mine, pressed)
    assert [(o["kind"], o["id"]) for o in got["offers"]] == [("fillet", "o1"), ("hole", "o2")]
    assert [o["taken"] for o in FO.view(got, pressed)] == ["", "n1"]
    # while the notes are read or costed: only what they took
    for state in (ML.NOTES_PENDING, ML.NOTES_UNREAD):
        assert [o["kind"] for o in FO.next_run(state, check, mine, pressed)["offers"]] == ["hole"]
        assert FO.next_run(state, check, None, [])["offers"] == []
