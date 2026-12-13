# Responsibility: Pin NOTE-spec19 (11 Dec): every solid element of an analysis model is measured (scaled Jacobian at its corners, edge ratio, face corner angles, face warp) against written limits and Nastran's own checks; a folded element is a failure, an element past a target is a note with its place, and the check's words say exactly what was measured.
# Boundaries: plain arrays and records; no mesher runs.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import model_deck as md
from meshpipeline.engines import shell_delivery as SD
from meshpipeline.engines import solid_shape as SS

CUBE = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
HEX = np.arange(8)[None, :]
H = math.sqrt(3.0) / 2.0
WEDGE = np.array([[0, 0, 0], [1, 0, 0], [0.5, H, 0], [0, 0, 1], [1, 0, 1], [0.5, H, 1]], float)
TET = np.array([[0, 0, 0], [1, 0, 0], [0.5, H, 0], [0.5, H / 3.0, math.sqrt(2.0 / 3.0)]], float)
PYRAMID = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0.5, 0.5, 1.0 / math.sqrt(2.0)]], float)


def _one(x, kind):
    m = SS.element_measures(np.asarray(x, float), np.arange(len(x))[None, :], kind)
    return {k: float(v[0]) for k, v in m.items()}


def test_a_perfect_element_of_each_kind_reads_one():
    cube = _one(CUBE, "CHEXA")
    assert cube["scaled_jacobian"] == pytest.approx(1.0) and cube["aspect"] == pytest.approx(1.0)
    assert (cube["min_angle_quad"], cube["max_angle_quad"]) == pytest.approx((90.0, 90.0))
    assert cube["warp_deg"] == pytest.approx(0.0, abs=1e-5) and math.isnan(cube["min_angle_tria"])
    wedge = _one(WEDGE, "CPENTA")
    assert wedge["scaled_jacobian"] == pytest.approx(1.0) and wedge["min_angle_tria"] == pytest.approx(60.0)
    tet = _one(TET, "CTETRA")
    assert tet["scaled_jacobian"] == pytest.approx(1.0, abs=1e-9) and math.isnan(tet["min_angle_quad"])
    assert _one(PYRAMID, "CPYRAM")["scaled_jacobian"] == pytest.approx(1.0)


def test_a_stretched_a_sheared_and_a_warped_brick_read_as_they_are():
    long = _one(CUBE * [1, 1, 3], "CHEXA")
    assert long["aspect"] == pytest.approx(3.0) and long["scaled_jacobian"] == pytest.approx(1.0)
    sheared = CUBE.copy()
    sheared[4:, 0] += 1.0                                   # the top slid one edge along X: 45-degree corners
    s = _one(sheared, "CHEXA")
    assert s["scaled_jacobian"] == pytest.approx(math.sqrt(0.5))
    assert (s["min_angle_quad"], s["max_angle_quad"]) == pytest.approx((45.0, 135.0))
    warped = CUBE.copy()
    warped[6, 2] += 0.5                                     # one top corner lifted: its faces are no longer flat
    w = _one(warped, "CHEXA")
    assert w["warp_deg"] > 10.0 and w["warp_cos"] < 1.0 and w["scaled_jacobian"] > 0


def test_a_folded_brick_is_invalid_and_past_nastrans_own_check():
    folded = CUBE.copy()
    folded[[4, 6]] = folded[[6, 4]]                         # two top corners swapped
    assert _one(folded, "CHEXA")["scaled_jacobian"] <= 0
    m = md.Model()
    ids = m.add_nodes(np.vstack([CUBE, folded + [5, 0, 0]]))
    pid = m.new_pid({"kind": "PSOLID"})
    m.blocks.append(md.Block("CHEXA", np.array([ids[:8], ids[8:]]), pid, "Part_1"))
    q = SS.measure(m)
    assert (q["elements"], q["invalid"], q["nastran_past"]["HEX_DETJ"], q["within_nastran"]) == (2, 1, 1, False)
    quality = SD.quality_of({"made": True, "model_route": True, "elements": 2, "counts": {"CHEXA": 2},
                             "solid_quality": q})
    assert quality["fea_inverted"] == 1 and quality["fatal"] == ["1 solid elements are folded or flat"]


def _model():
    """Three bricks in a row (the third sheared to 45 degrees) and one regular tetrahedron."""
    sheared = CUBE.copy()
    sheared[4:, 0] += 1.0
    m = md.Model()
    pid = m.new_pid({"kind": "PSOLID"})
    a, b, c = m.add_nodes(CUBE), m.add_nodes(CUBE + [3, 0, 0]), m.add_nodes(sheared + [6, 0, 0])
    m.blocks.append(md.Block("CHEXA", np.array([a, b, c]), pid, "Part_1"))
    m.blocks.append(md.Block("CTETRA", np.array([m.add_nodes(TET + [0, 5, 0])]), pid, "Part_2"))
    return m


def test_a_model_is_measured_with_the_worst_elements_place():
    q = SS.measure(_model())
    assert q["rule"] == "NOTE-spec19" and q["by_kind"] == {"CHEXA": 3, "CTETRA": 1} and q["invalid"] == 0
    f = q["figures"]
    assert f["scaled_jacobian_brick"]["worst"] == pytest.approx(math.sqrt(0.5)) and f["scaled_jacobian_brick"]["past"] == 0
    assert f["scaled_jacobian_brick"]["at"] == [7.0, 0.5, 0.5] and f["scaled_jacobian_brick"]["body"] == "Part_1"
    assert f["scaled_jacobian_tet"]["worst"] == pytest.approx(1.0) and f["scaled_jacobian_tet"]["kind"] == "CTETRA"
    assert f["min_angle_quad"]["worst"] == pytest.approx(45.0) and f["min_angle_quad"]["past"] == 0   # on the line
    assert q["past_any"] == 0 and q["within_nastran"] and SS.worst_words(q) == ""
    assert SS.measure(md.Model()) == {}


def test_the_verdict_rows_and_words_say_what_was_measured():
    q = SS.measure(_model())
    rec = {"made": True, "model_route": True, "elements": 4, "counts": {"CHEXA": 3, "CTETRA": 1}, "solid_quality": q}
    quality = SD.quality_of(rec)
    keys = [r["key"] for r in SD.limits(quality)]
    # the header's worst-element figure is the bricks' scaled Jacobian; no row speaks of plates nobody measured
    assert keys[0] == SS.HEADER_KEY == "fea_min_scaled_jacobian" and "solid_nastran_past" in keys
    assert "shell_nastran_past" not in keys and "solid_scaled_jacobian_tet" in keys
    assert SD.model_check_words(quality) == "Every element meets the solid shape limits and Nastran's own checks."
    mixed = SD.quality_of({**rec, "counts": {"CHEXA": 3, "CTETRA": 1, "CQUAD4": 50}})
    assert SD.model_check_words(mixed) == ("Every solid element meets the solid shape limits and Nastran's own checks. "
                                           "The shape of the plate elements was not measured.")
    bare = SD.quality_of({k: v for k, v in rec.items() if k != "solid_quality"})          # the measure did not run
    assert "not measured" in SD.model_check_words(bare) and not [k for k in SD.limits(bare) if "solid" in k["key"]]
    # a shell run that is no model: its own rows, as before
    shell = SD.quality_of({"made": True, "elements": 10, "quads": 10})
    assert [r["key"] for r in SD.limits(shell)] == ["shell_nastran_past"]


def test_an_element_past_a_target_is_counted_and_placed():
    flat = CUBE * [1, 1, 0.1]                               # a brick ten times as long as it is thick
    m = md.Model()
    pid = m.new_pid({"kind": "PSOLID"})
    m.blocks.append(md.Block("CHEXA", np.array([m.add_nodes(CUBE), m.add_nodes(flat + [4, 0, 0])]), pid, "Part_1"))
    q = SS.measure(m)
    assert q["figures"]["aspect"]["worst"] == pytest.approx(10.0) and q["figures"]["aspect"]["past"] == 1
    assert (q["past_any"], q["invalid"], q["within_nastran"]) == (1, 0, True)
    assert SS.worst_words(q) == ("1 of 2 solid elements (50%) are past a shape target. "
                                 "The worst is at (4.5, 0.5, 0.05) mm.")
    row = next(r for r in SS.rows(q) if r["key"] == "solid_aspect")
    assert (row["op"], row["limit"], row["measured"], row["past"]) == ("<=", 5.0, pytest.approx(10.0), 1)


def test_a_models_solver_rows_name_its_own_elements(tmp_path):
    (tmp_path / "shell.inp").write_text("x")
    bricks = {"kind": "solid", "bricks": 69504, "wedges": 0, "tetrahedra": 0, "pyramids": 0, "plates": 0}
    rows = SD.model_solvers(tmp_path, {"checks": {"modal_hz": [812.0]}}, bricks, True, False)
    assert [r["solver"] for r in rows] == ["calculix", "abaqus", "nastran"]            # no Ansys file is made
    assert [r["words"] for r in rows] == ["CalculiX: C3D8I.", "Abaqus: C3D8I.", "Nastran (FEMAP): CHEXA."]
    assert not any("plate" in r["words"] or "S4" in r["words"] for r in rows)
    assert rows[0]["tested"] and rows[0]["tested_words"] == "solved in CalculiX on this model" and rows[0]["file_ready"]
    assert not rows[1]["tested"] and not rows[1]["file_ready"]
    mixed = {"kind": "mixed", "bricks": 10, "wedges": 4, "tetrahedra": 90, "pyramids": 6, "plates": 50}
    rows = SD.model_solvers(tmp_path, {}, mixed, False, False)                         # CalculiX did not run here
    assert rows[0]["words"] == "CalculiX: C3D8I / C3D6 / C3D4 / C3D4, two for each pyramid / S4 / S3."
    assert not rows[0]["tested"] and rows[0]["tested_words"] == "not solved in this solver here"
    assert rows[2]["outcome"] == "warnings" and rows[2]["words"].endswith("(some elements past its own checks).")


def test_an_element_past_two_of_nastrans_checks_is_counted_once():
    # RESULT-4: the GEOMCHECK row's count is elements, each once - the count its places and the panel say
    folded = CUBE.copy()
    folded[[4, 6]] = folded[[6, 4]]                         # folded: past HEX_DETJ, and its faces warped past HEX_WARP
    m = md.Model()
    ids = m.add_nodes(np.vstack([CUBE, folded + [5, 0, 0]]))
    pid = m.new_pid({"kind": "PSOLID"})
    m.blocks.append(md.Block("CHEXA", np.array([ids[:8], ids[8:]]), pid, "Part_1"))
    q = SS.measure(m)
    assert q["nastran_past"]["HEX_DETJ"] == 1 and sum(q["nastran_past"].values()) >= 2, q["nastran_past"]
    row = next(r for r in SS.rows(q) if r["key"] == "solid_nastran_past")
    assert row["measured"] == q["nastran_elements"] == 1
    old = {k: v for k, v in q.items() if k != "nastran_elements"}  # a record from before it: the checks' sum, as it was
    assert next(r for r in SS.rows(old) if r["key"] == "solid_nastran_past")["measured"] == sum(q["nastran_past"].values())


def test_a_worst_value_at_its_limit_is_listed_as_met_by_the_verdict():
    """PLAN-hex18, read on dev (12 Dec, jobs e3465b85 and 4b12a0e1): "measured 45, limit at least 45" and "measured
    135, limit at most 135" stood under "past a limit" with no element past either - the verdict compares the row's
    worst value with its limit again, exactly. A mitre's own corners: 45 and 135 degrees less and more one part in a
    hundred million. The rows now carry the limit itself, and the verdict's own comparison says met."""
    from meshpipeline.contracts.decision_record import limit_met

    tip = 1.0 - 1e-8                                   # the plan corner (2, 0) measures a hair UNDER 45 degrees
    plan = np.array([[0.0, 0.0], [2.0, 0.0], [tip, tip], [0.0, 1.0]])
    hexa = np.vstack([np.c_[plan, np.zeros(4)], np.c_[plan, np.ones(4)]])
    m = md.Model()
    m.blocks.append(md.Block("CHEXA", np.array([m.add_nodes(hexa)]), m.new_pid({"kind": "PSOLID"}), "Part_1"))
    raw = SS.element_measures(hexa, HEX, "CHEXA")
    assert 0.0 < 45.0 - float(raw["min_angle_quad"][0]) < 1e-5 and 0.0 < float(raw["max_angle_quad"][0]) - 135.0 < 1e-5
    q = SS.measure(m)
    f = q["figures"]
    assert f["min_angle_quad"]["worst"] == 45.0 and f["max_angle_quad"]["worst"] == 135.0
    assert f["min_angle_quad"]["past"] == 0 and f["max_angle_quad"]["past"] == 0
    rows = {r["key"]: r for r in SS.rows(q)}
    for key in ("min_angle_quad", "max_angle_quad"):
        r = rows[SS.ROW_KEYS.get(key, f"solid_{key}")]
        assert limit_met(r["measured"], r["op"], r["limit"]) is True, r
    # a value truly past its limit is still past, and still measured as it is
    off = hexa.copy()
    off[[2, 6], :2] = [1.6, 0.6]
    m2 = md.Model()
    m2.blocks.append(md.Block("CHEXA", np.array([m2.add_nodes(off)]), m2.new_pid({"kind": "PSOLID"}), "Part_1"))
    f2 = SS.measure(m2)["figures"]["max_angle_quad"]
    assert f2["past"] == 1 and f2["worst"] > 136.0 and limit_met(f2["worst"], f2["op"], f2["limit"]) is False


def test_a_value_within_a_part_in_a_hundred_thousand_of_its_limit_is_at_it():
    """PLAN-hex29: the two cells a ring's spoke makes of a plate's square corner are 45 degrees each as laid out
    and measure 44.99992 once a countersink beside them has moved its rows. That is AT the limit; 44.99 is past."""
    import numpy as np

    assert SS._past(np.array([44.99992, 45.0, 44.99, 46.0]), "<", 45.0).tolist() == [False, False, True, False]
    assert SS._past(np.array([135.0004, 135.01, 5.00004, 5.001]), ">", 135.0).tolist()[:2] == [False, True]
    assert SS._past(np.array([5.00004, 5.001]), ">", 5.0).tolist() == [False, True]

