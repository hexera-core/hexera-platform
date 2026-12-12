# Responsibility: Verify a file with no closed solid on the FEA path (SURF-19, SURF-20; dev 11 Dec, sample_hard_top.3dm,
# "FEA on this"): the measuring step casts no wall rays through a sheet and its line says it reads the surface for a
# shell mesh; the body lookup the hot spots use gives the same figures; and the chat's writers - the first reply after
# the check and every later one - are given the check's own fact that the file holds surfaces only, so its FEA mesh is a
# shell, and that a shell mesh is an FEA mesh. Facts only: no sentence is checked for wording beyond the step's guard.
# Boundaries: pure over stored facts and small OpenCASCADE shapes (tests/surface_fixtures); no model call.
from __future__ import annotations

from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.agents.intake import step_ack as SA
from meshpipeline.application import surface_check
from meshpipeline.cad.fea_measure import FACT_KEY

#: THE REAL SCOUT'S SHAPE for the hard top (a Rhino surface model, 7970 x 5625 x 1794 mm): no solid, the CAD check's 8
#: open surfaces, the FEA measurement (and its surface reading) still to come - the part panel then said
#: "No closed solid - reading it as a surface" (fea.blocked_kind "surface_reading")
HARD_TOP = {"source_format": "3dm", "solids": 0, "scale_to_m": 0.001, "size_mm": [7969.89, 5625.37, 1793.91],
            "validity": {"clean": False, "kind": "brep", "summary": "The CAD check found 8 problems: hole or open "
                         "surface (8).", "reasons": [{"code": "open_shell", "severity": "error",
                                                      "message": "hole or open surface"}] * 8}}
SHEET = {"kind": "surface", "why": "it holds no solid and its faces do not close", "faces": 11, "sheets": 1,
         "open_share": 0.74, "free_edges": 14, "unmet_edges": 0, "size_mm": 7970.0}


def _with_reading(reading: dict) -> dict:
    return {**HARD_TOP, FACT_KEY: {"measured": True, "bodies": 0, surface_check.KEY: reading}}


def _user(*words):
    return [{"role": "user", "content": w} for w in words]


# ------------------------------------------------------------------------------- the chat's fact (SURF-20) ----
def test_the_real_pending_shape_gives_the_no_solid_fact():
    from meshpipeline.application import fea_check

    # the same field the panel's line is built from
    assert fea_check.blocker(HARD_TOP, _user("FEA on this"), live=True)[1] == surface_check.PENDING_KIND
    got = surface_check.chat_fact(HARD_TOP, _user("FEA on this"), live=True)
    assert got["no_closed_solid"] is True and got["meshed_as"] == "shell"
    assert "shell" in got["what_that_means"] and "IS an FEA mesh" in got["what_that_means"]
    assert "being read as a surface" in got["surface_reading"]
    assert got["shell_thickness"].startswith("not given yet")


def test_each_reading_says_what_it_is_and_only_a_sheet_is_a_shell():
    sheet = surface_check.chat_fact(_with_reading(SHEET), _user("FEA, 2 mm thick"))
    assert sheet["meshed_as"] == "shell" and sheet["shell_thickness"] == "2 mm, as they said"
    gap = surface_check.chat_fact(_with_reading({**SHEET, "kind": "gap"}), _user("FEA"))
    assert gap["no_closed_solid"] and "meshed_as" not in gap and "gaps" in gap["surface_reading"]
    # faces that close are a solid's mesh; a solid file and a triangle file have no such fact
    assert surface_check.chat_fact(_with_reading({**SHEET, "kind": "closed"})) is None
    assert surface_check.chat_fact({**HARD_TOP, "solids": 1}) is None
    assert surface_check.chat_fact({**HARD_TOP, "source_format": "stl"}) is None
    assert surface_check.chat_fact(None) is None


def test_the_first_reply_is_given_the_shell_and_why():
    fact = surface_check.chat_fact(HARD_TOP, _user("FEA on this"), live=True)
    f = SA.facts(SA.PURPOSE, words="FEA on this", route="fea", the_file=fact)
    assert f["taken"]["mesh"] == "shell" and "no closed solid" in f["taken"]["why_shell"]
    assert f["the_file"]["no_closed_solid"] and "shell" in f["the_file"]["what_that_means"]
    plain = f["plain_version_that_is_exactly_right"]
    assert "shell" in plain and SA.check(plain, f) == ""
    # a reply that leaves the shell out is sent back; the old one is exactly that
    assert SA.check("Okay, an FEA mesh.", f) != ""
    # a solid file, or a file with a gap, is said as before
    before = SA.facts(SA.PURPOSE, words="FEA on this", route="fea")
    assert "mesh" not in before["taken"] and "the_file" not in before
    gap = surface_check.chat_fact(_with_reading({**SHEET, "kind": "gap"}), _user("FEA"))
    assert "mesh" not in SA.facts(SA.PURPOSE, words="FEA on this", route="fea", the_file=gap)["taken"]


def test_every_later_writer_gets_the_fact_with_the_part(monkeypatch):
    from meshpipeline.application import geometry_check, model_spec

    check = {"status": "scouted", "facts": HARD_TOP, "proposal": {}}
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: check)
    monkeypatch.setattr(model_spec, "_facts", lambda sid: {"bodies": []})
    monkeypatch.setattr(RW, "part_seen_of", lambda sid: None)
    got = RW.part_facts("s1")
    assert got["the_file"]["no_closed_solid"] and got["the_file"]["meshed_as"] == "shell"
    # the plan step's and the intake's writers read the part through this block
    assert "no closed solid" in RW._part_block(got)
    # a solid part: nothing added
    check["facts"] = {**HARD_TOP, "solids": 1}
    assert "the_file" not in RW.part_facts("s1")
