# Responsibility: Verify PLAN-fea-36 on a change request (VER-9) - "finer" asked on a DELIVERED mesh at marked faces is
#       half the size that mesh had there (not the mesh round them), "coarser" twice it, a typed size still wins, only
#       those faces change, the plan step's reading A is unchanged, the note carries the run it was asked on, and
#       what is said back is truthful.
# Boundaries: the filleted bracket built in the test (tests/fea_fixtures.py: a 4 mm inside fillet), measured and planned
#       in-process; no model, no mesher.
from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.application import change_request as CR
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR

PARENT = "0f0f0f0f-1111-4222-8333-444455556666"


# the stamp: written by the change path, kept with the note, carried to the picked entry

def test_the_change_path_stamps_its_note_with_the_finished_run():
    faces = [{"id": "Face_100", "label": "Face 100 · round Ø4 mm", "sig": {"area": 1.0, "c": [0, 0, 0]}}]
    note = CR.change_note("make the mesh finer around this hole only, nowhere else", faces, of_job_id=PARENT)
    assert note["change_of"] == PARENT and UN.RULE_CHANGE_OF == "VER-9"
    kept = UN.clean([note])
    assert kept[0]["change_of"] == PARENT
    assert "change_of" not in UN.clean([UN.make("finer here", source=UN.SOURCE_CHAT, faces=faces)])[0]
    req = {"rows": [{"id": "r1", "field": "local", "quote": "make the mesh finer around this hole only"}],
           "local": [{"id": "r1", "where": "this hole", "what": "finer",
                      "quote": "make the mesh finer around this hole only"}]}
    got = MR.bind_picks(req, kept)
    assert got["local"][0]["faces"] == ["Face_100"] and got["local"][0]["change_of"] == PARENT
    # the same words typed with a pick at the plan step carry no stamp
    plain = MR.bind_picks({"rows": [], "local": [{"id": "r1", "what": "finer", "quote": "finer here"}]},
                          UN.clean([UN.make("finer here", source=UN.SOURCE_CHAT, faces=faces)]))
    assert "change_of" not in plain["local"][0]


# the reply when the change is accepted: the size change in plain words, nothing invented

@pytest.mark.parametrize("words,step", [
    ("make the mesh finer around this hole only, nowhere else", CR.SIZE_STEP_FINER),
    ("coarser here", CR.SIZE_STEP_COARSER), ("0.1 mm on this hole", ""), ("this looks odd", "")])
def test_the_size_step_of_the_words(words, step):
    assert CR.size_step(words) == step


def test_the_accepted_reply_says_the_size_change_and_that_the_rest_is_measured():
    f = CR.ChangeFacts(kind=CR.KIND_CHANGE, words="make the mesh finer around this hole only, nowhere else",
                       faces=[{"id": "Face_100", "label": "Face 100"}], marks=1, spots=1, last_run_minutes=3,
                       size_change=CR.SIZE_STEP_FINER)
    assert CR.plain_reply(f) == ("Finer on Face 100 only, about half the size the last mesh had there. "
                                 "The rest should stay as it is; I'll measure it and tell you if it moved. "
                                 "It's on the card: press Proceed to start it; the last run took 3 min.")
    d = f.as_dict()
    assert d["size_change_there"] == CR.SIZE_STEP_FINER
    from meshpipeline.agents.intake import change_reply
    assert change_reply.check(CR.plain_reply(f), d) == ""


def test_the_asked_against_built_row_says_it_against_the_last_mesh():
    req = {"rows": [{"id": "r1", "field": "local", "asked": "finer"}],
           "local": [{"id": "r1", "where": "", "what": "finer", "quote": "finer around this hole"}]}
    row = {"id": "Pick_1", "quote": "finer around this hole", "faces": ["Face_3"], "target_mm": 0.26,
           "there_mm": 0.52, "there_low_mm": 0.52, "around_mm": 3.0, "yours": True, "changed": True, "change": True}
    mesh = SimpleNamespace(faces={}, node_ids=[], xyz=[])
    got = FR._finer_row(req["rows"][0], req, [row], mesh, face_tags=None, mm_per_unit=1000.0)
    assert got["delivered"] == "made about 0.26 mm there, half the 0.52 mm the last mesh had there"


# the plan: half the size the delivered mesh had at the marked faces

gmsh = pytest.importorskip("gmsh")


@pytest.fixture(scope="module")
def bracket(tmp_path_factory):
    from tests import fea_fixtures as fx

    from meshpipeline.engines import fea_driver as FD

    ws = tmp_path_factory.mktemp("bracket")
    src = fx.write_step(fx.bracket(4.0), ws / "upload.step")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCScaling", 0.001)
        gmsh.model.occ.importShapes(str(src))
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.write(str(ws / "geometry.brep"))
    finally:
        gmsh.finalize()
    return FD.measure_staged(ws)


def _global(mm: float) -> dict:
    req = MR.empty()
    req["sizes"]["global_mm"] = mm
    return MR.section("used", requirements=req)


def _fillets(record: dict, entry: dict | None = None) -> dict:
    spot = next(h for h in record.get("hot_spots") or [] if h.get("type") == "fillet")
    return {"status": "used", "features": {"Pick_1": list(spot["faces"])},
            "parts": [{"id": "Pick_1", "feature": True, "name": "the fillets"}],
            "entries": [entry or {"ask": "refine", "parts": ["Pick_1"], "quote": "finer around the fillets",
                                  "change_of": PARENT}]}


def _plan(record, surface, diag, asked, parts):
    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_part_sizes as PS

    sizes, scaled, _controls = FD.requirement_sizes(record, asked, parts, diag)
    rec = {**record, FA.SETTLED_KEY: PS.settled(scaled)} if PS.finer_outcomes(scaled) else record
    return FD.choose_plan(rec, surface, diag, sizes=sizes or None), PS.finer_outcomes(scaled)


def _zone(plan: dict, zid: str) -> float:
    return next(float(z["size_m"]) for z in plan["zones"] if z["id"] == zid)


def _held(plan: dict, record: dict) -> float:
    """The size the plan holds on the marked faces: the finest zone lying on them (VER-mark32: a place asked finer on a
    delivered mesh is held by its own zone there; the rules' zones on it keep their sizes)."""
    marked = set(_fillets(record)["features"]["Pick_1"])
    return min(float(z["size_m"]) for z in plan["zones"]
               if z.get("kind") != "part" and set(z.get("faces") or []) and set(z["faces"]) <= marked)


def test_finer_on_a_change_request_is_half_what_the_last_mesh_had_there(bracket):
    """The live case: 3 mm overall, then on the delivered mesh "finer" at a place the rules already make finer than
    half of 3 mm. At the plan step it keeps its size (reading A); on a change request it is half what was built."""
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)            # the finished run
    plan, finer = _plan(record, surface, diag, _global(3.0), _fillets(record))
    was = _zone(last, "H1")
    assert _held(plan, record) == pytest.approx(0.5 * was, rel=1e-3)
    # VER-mark32: the fillet's own zone keeps the size and reach it had; the place's own zone holds the half
    assert _zone(plan, "H1") == was
    (row,) = finer
    assert row["change"] and row["changed"] and row["there_mm"] == pytest.approx(was * 1e3, rel=1e-3)
    assert row["words"] == (f"You asked for finer elements at the fillets: the last mesh had about "
                            f"{float(f'{was * 1e3:.2g}'):g} mm there; this one has about "
                            f"{float(f'{0.5 * was * 1e3:.2g}'):g} mm.")
    assert row["words"] in plan["words"]
    assert plan["estimate"]["elements"] > last["estimate"]["elements"]


def test_the_same_words_at_the_plan_step_keep_reading_a(bracket):
    record, surface, diag = bracket
    from meshpipeline.engines import fea_driver as FD
    entry = {"ask": "refine", "parts": ["Pick_1"], "quote": "finer around the fillets"}
    plan, finer = _plan(record, surface, diag, _global(3.0), _fillets(record, entry))
    rules = FD.choose_plan(record, surface, diag)
    assert _zone(plan, "H1") == _zone(rules, "H1") and [r["changed"] for r in finer] == [False]
    assert "already about" in finer[0]["words"] and not finer[0]["change"]


def test_only_there_nothing_else_changes(bracket):
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    plan, _finer = _plan(record, surface, diag, _global(3.0), _fillets(record))
    marked = set(_fillets(record)["features"]["Pick_1"])
    for z in last["zones"]:
        if not marked & set(z.get("faces") or []):
            assert _zone(plan, z["id"]) == float(z["size_m"]), z["id"]
    assert plan["base_size_m"] == last["base_size_m"]


def test_coarser_on_a_change_request_is_twice_what_the_last_mesh_had_there(bracket):
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    entry = {"ask": "coarsen", "parts": ["Pick_1"], "quote": "coarser around the fillets", "change_of": PARENT}
    plan, finer = _plan(record, surface, diag, _global(3.0), _fillets(record, entry))
    assert _zone(plan, "H1") == pytest.approx(2.0 * _zone(last, "H1"), rel=1e-3)
    assert finer[0]["words"].startswith("You asked for coarser elements at the fillets: the last mesh had about")


def _measured_plan(record, surface, diag, asked, parts, measured_m: float):
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_part_sizes as PS

    seen = []

    def measure(job, faces, spot):
        seen.append((job, tuple(faces), spot))
        return measured_m * 1e3
    sizes, scaled, _controls = FD.requirement_sizes(record, asked, parts, diag, measure=measure)
    return FD.choose_plan(record, surface, diag, sizes=sizes or None), PS.finer_outcomes(scaled), seen


def test_finer_on_a_change_is_finer_than_what_the_delivered_mesh_really_had(bracket):
    """VER-mark23, the hazard: the last mesh had the fillets finer than the rules make them (an AI refinement there,
    0.4 of the rules' size). Half the RULES' size would have made them coarser; measured, they go to half of what they
    really were, and the row says the measured size."""
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    was = _zone(last, "H1")
    really = 0.4 * was
    plan, finer, seen = _measured_plan(record, surface, diag, _global(3.0), _fillets(record), really)
    assert seen and seen[0][0] == PARENT and seen[0][2] is None
    assert _held(plan, record) == pytest.approx(0.5 * really, rel=1e-3) and _held(plan, record) < really
    (row,) = finer
    assert row["there_mm"] == pytest.approx(really * 1e3, rel=1e-3) and row["changed"]


def test_finer_on_a_change_never_over_the_rules_half(bracket):
    """Measured coarser than the rules' size there (a size the mesher did not reach): "finer" keeps the rules' half,
    the finer of the two - never a step back from what the change asked before."""
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    was = _zone(last, "H1")
    plan, _finer, _seen = _measured_plan(record, surface, diag, _global(3.0), _fillets(record), 3.0 * was)
    assert _held(plan, record) == pytest.approx(0.5 * was, rel=1e-3)


def test_coarser_on_a_change_is_twice_what_the_delivered_mesh_really_had(bracket):
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    was = _zone(last, "H1")
    entry = {"ask": "coarsen", "parts": ["Pick_1"], "quote": "coarser around the fillets", "change_of": PARENT}
    plan, _finer, _seen = _measured_plan(record, surface, diag, _global(3.0), _fillets(record, entry), 0.6 * was)
    assert _zone(plan, "H1") == pytest.approx(1.2 * was, rel=1e-3)


def test_not_measured_keeps_the_rules_size(bracket):
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    plan, _finer, _seen = _measured_plan(record, surface, diag, _global(3.0), _fillets(record), 0.0)
    assert _held(plan, record) == pytest.approx(0.5 * _zone(last, "H1"), rel=1e-3)


def _finest_line(plan: dict) -> str:
    from meshpipeline.engines import fea_plan as P
    return next(w for w in P.user_words(plan) if "nothing in them finer than" in w)


def test_the_finest_size_line_says_what_the_change_run_built(bracket):
    """The live slip: on the change request's run the line "... and nothing in them finer than X mm" still said the
    last run's X - the marked place's zones are held under the area's own key, so the part's line never counted them -
    although the change made that place finer. It says the new run's finest size now, and where it is."""
    record, surface, diag = bracket
    last, _ = _plan(record, surface, diag, _global(3.0), None)
    plan, _finer = _plan(record, surface, diag, _global(3.0), _fillets(record))
    was, now = _finest_line(last), _finest_line(plan)
    finest = min(float(z["size_m"]) for z in plan["zones"] if z.get("kind") != "part")
    assert f"nothing in them finer than {finest * 1e3:.3g} mm (at the fillets, where you asked for finer)" in now
    assert now != was and "where you asked" not in was
    # the last run's line is unchanged: it says that run's own finest size
    last_finest = min(float(z["size_m"]) for z in last["zones"] if z.get("kind") != "part")
    assert f"nothing in them finer than {last_finest * 1e3:.3g} mm" in was


def test_a_typed_size_still_wins_on_a_change_request(bracket):
    record, surface, diag = bracket
    typed = {"ask": "size", "parts": ["Pick_1"], "min_mm": 0.2, "max_mm": 0.2, "quote": "0.2 mm here",
             "change_of": PARENT}
    plan, finer = _plan(record, surface, diag, _global(3.0), _fillets(record, typed))
    assert _zone(plan, "H1") == 0.0002 and finer == []
