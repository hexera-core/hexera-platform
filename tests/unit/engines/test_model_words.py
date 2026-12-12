# Responsibility: Pin NOTE-spec18 (11 Dec): an analysis model made of bricks is told as bricks - the count's noun, the engine line's words, the downloads offered, the notes' "not applied" lines less what the model applied, the hex ask's row judged on the delivered mesh, and the sweep's direction in plain words.
# Boundaries: pure records; no mesher runs.
from __future__ import annotations

import json
from pathlib import Path

from meshpipeline.engines import model_route as MRT

ROOT = Path(__file__).resolve().parents[3]

REC = {"made": True, "model_route": True, "elements": 60900, "nodes": 70000,
       "counts": {"CHEXA": 60452, "CPENTA": 448},
       "kept_solid": {"bodies": ["Part_1"], "counts": {"shell_elements": 0, "solid_elements": 60900}},
       "bodies_made": {"Part_1": {"treatment": "solid_hex", "mesh": "swept hexahedra", "hexa": 60452, "penta": 448,
                                  "hex_share": 0.9926}},
       "faces": [{"tag": 1, "name": "Part_1_solid", "part": "Part_1", "part_name": "plate", "elements": 60900,
                  "solid": True}]}
SPEC = {"bodies": {"Part_1": {"name": "plate", "treatment": "solid_hex", "size_mm": 2.0}},
        "said": [{"text": "make the mesh hexahedral", "applied_as": "plate as a hex solid", "status": "applied",
                  "why": ""}]}


def test_a_model_of_bricks_is_said_as_bricks_never_as_a_shell():
    m = MRT.made_of(REC)
    assert (m["kind"], m["noun"], m["engine"]) == ("solid", "elements", "Swept hex mesh (hexahedra)")
    assert m["words"] == "60,452 hexahedra, 448 wedges" and m["rule"] == "NOTE-spec18"
    mixed = MRT.made_of({**REC, "counts": {"CHEXA": 10, "CQUAD4": 5, "CTRIA3": 1}})
    assert (mixed["kind"], mixed["noun"], mixed["plates"]) == ("mixed", "elements", 6)
    plates = MRT.made_of({**REC, "counts": {"CQUAD4": 50}})
    assert (plates["kind"], plates["noun"]) == ("shell", "shell elements")
    part = MRT.made_of({**REC, "counts": {"CHEXA": 10, "CTETRA": 90, "CPYRAM": 4}})
    assert "tetrahedra round the rest" in part["engine"]
    assert MRT.made_of({**REC, "model_route": False}) == {} and MRT.made_of({"model_route": True}) == {}


def test_the_count_noun_and_the_quality_record_follow_the_model():
    from meshpipeline.application.final_result import _quality_noun
    from meshpipeline.contracts.narration import count_noun
    from meshpipeline.engines import shell_delivery as SD

    q = SD.quality_of(REC)
    assert q["fea"]["shell"] is True and q["fea"]["model"]["kind"] == "solid"
    assert count_noun(q) == "elements" and _quality_noun(q, "structural") == "elements"
    plain = SD.quality_of({"made": True, "elements": 10, "quads": 10})          # a shell run: as before
    assert "model" not in plain["fea"] and count_noun(plain) == "shell elements"
    assert _quality_noun(plain, "structural") == "shell elements"


def test_an_ask_the_model_applied_is_not_told_not_applied():
    hexa = 'Not applied: "make the mesh hexahedral" - no mesh setting of ours matches it yet.'
    rows = 'Not applied: "two rows of elements round every hole" - no mesh setting of ours matches it yet.'
    assert MRT.not_taken([hexa, rows], SPEC) == [rows]
    # the model's own record first: any ask it applied, whatever its words
    said = {"bodies": {"Part_1": {"treatment": "shell"}},
            "said": [{"text": "treat the cover as sheet metal", "applied_as": "cover as a shell", "status": "applied"}]}
    cover = 'Not applied: "treat the cover as sheet metal" - no mesh setting of ours matches it yet.'
    assert MRT.not_taken([cover, rows], said) == [rows]
    # the last resort: a hex ask on a model with a hex body, with nothing recorded as said
    bare = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}
    assert MRT.not_taken([hexa, 'Not applied: "all bricks please" - x.', rows], bare) == [rows]
    # no hex body, nothing said: every line stays (NOTE-8)
    assert MRT.not_taken([hexa, rows], {"bodies": {"Part_1": {"treatment": "solid"}}}) == [hexa, rows]
    # a long sentence the model applied one piece of does not swallow another ask inside it
    long = {"bodies": {}, "said": [{"text": "solid FEA with 2 mm elements and two rows of elements round every hole "
                                            "and a fine mesh at the fillet", "applied_as": "2 mm", "status": "applied"}]}
    assert MRT.not_taken([rows], long) == [rows]
    # an ask the model could not apply stays told
    no = {"bodies": {}, "said": [{"text": "two rows of elements round every hole", "applied_as": "",
                                  "status": "not_possible"}]}
    assert MRT.not_taken([rows], no) == [rows]


def test_a_hex_ask_is_judged_on_the_delivered_model():
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import promises as PK

    (row,) = PK.treatment_rows(SPEC, REC)
    assert row["met"] is True and MR.bucket(row) == MR.MET
    assert row["delivered"] == "swept hex mesh: 60,452 hexahedra and 448 wedges (99% hexahedra)"
    assert "10-node tetrahedra" not in MR.line(row) and "could not be made" not in MR.line(row)
    allhex = {**REC, "bodies_made": {"Part_1": {"mesh": "swept hexahedra", "hexa": 69504, "penta": 0}}}
    assert PK.treatment_rows(SPEC, allhex)[0]["delivered"] == "swept hex mesh: 69,504 hexahedra, no wedges"
    part = {**REC, "bodies_made": {"Part_1": {"mesh": "hex + tet fallback", "hexa": 3000, "tetra": 9000,
                                              "pyramids": 120}}}
    (row,) = PK.treatment_rows(SPEC, part)
    assert row["met"] is None and row["differently"] and MR.bucket(row) == MR.DIFFERENTLY
    assert "3,000" in row["delivered"] and "9,000 tetrahedra" in row["delivered"]
    tets = {**REC, "bodies_made": {"Part_1": {"mesh": "tetrahedra (fallback)", "tetra": 9000,
                                              "fallback": "no prism part"}}}
    (row,) = PK.treatment_rows(SPEC, tets)
    assert row["differently"] and row["delivered"] == "meshed with tetrahedra instead: no prism part"
    gone = {**REC, "bodies_made": {"Part_1": {"treatment": "solid_hex"}}}
    assert PK.treatment_rows(SPEC, gone)[0]["met"] is False


def test_the_sweeps_direction_is_said_in_plain_words():
    assert MRT.along_words({"sweep_axis": [0, 0, 1.0]}) == " The hexahedra are stacked along Z."
    turned = MRT.along_words({"sweep_axis": [1.0, 0, 0], "prism_notes": ["Swept along X, not along the largest ..."]})
    assert turned == " The hexahedra are stacked along X, the direction its holes run, so every hole is kept open."
    assert "slanted" in MRT.along_words({"sweep_axis": [0.7, 0.7, 0.14]}) and MRT.along_words({}) == ""
    spec = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}
    built = {"labels": {"Part_1": "plate"},
             "bodies": {"Part_1": {"mesh": "swept hexahedra", "hexa": 60452, "penta": 448, "hex_share": 0.9926,
                                   "sweep_axis": [1.0, 0.0, 0.0], "prism_notes": ["Swept along X, not along ..."]}}}
    _out, told = MRT.outcome(spec, built)
    assert told == ["plate: swept hex mesh (60,452 hexahedra, 448 wedges; 99% hexahedra). The hexahedra are stacked along X, "
                    "the direction its holes run, so every hole is kept open."]


def test_a_models_shell_named_copies_are_not_offered_and_its_plan_has_no_plate_default(tmp_path):
    import uuid

    from meshpipeline.application.artifact_uploader import fea_export_plan
    from meshpipeline.engines import shell_delivery as SD

    ws = tmp_path
    (ws / "shell_run.json").write_text(json.dumps(REC))
    for name in ("shell.bdf", "shell.inp", "shell_abaqus.inp", "shell.msh", "model_sol103_modal.bdf",
                 "model_modal.inp"):
        (ws / name).write_text("x")
    (ws / "mesh_requirements.json").write_text(json.dumps({
        "status": "used", "requirements": {}, "not_applied": ["make the mesh hexahedral"]}))
    (ws / "model_spec.json").write_text(json.dumps(SPEC))
    assert SD.deliver(ws, {**REC, "words": "Analysis model: 60,900 elements."})
    plan = json.loads((ws / "fea_plan.json").read_text())
    assert plan["elements"] == {"from": "model", "kind": "solid", "words": ""}
    assert not any("Quads" in w or "hexahedral" in w for w in plan["words"])
    assert not plan.get("not_applied")
    keys = [p.logical_key for p in fea_export_plan(uuid.uuid4(), ws)]
    assert "export_model_nastran_modal" in keys and "export_model_calculix_modal" in keys
    assert not [k for k in keys if k.startswith("export_shell")]
    (ws / "shell_run.json").write_text(json.dumps({"made": True}))               # a shell run: offered as before
    assert "export_shell_nastran" in [p.logical_key for p in fea_export_plan(uuid.uuid4(), ws)]


def test_a_brick_mesh_is_counted_in_bricks_on_the_review_and_the_viewer(tmp_path):
    """NOTE-spec28 (dev, 11 Dec, jobs 992b5b19 / 5b31b186): "Passed - 69,504 shell elements" in the review panel and
    "69,504 shell elements" under the viewer, on a mesh of bricks."""
    from meshpipeline.contracts.narration import count_noun, quality_facts
    from meshpipeline.engines import shell_delivery as SD

    bricks = {**REC, "counts": {"CHEXA": 7775}, "elements": 7775}
    assert MRT.made_of(bricks)["count_noun"] == "hexahedra" and MRT.made_of(REC)["count_noun"] == "elements"
    q = {**SD.quality_of(bricks), "cells": 7775}
    count = next(r for r in quality_facts(q) if r["label"] == "Count")
    assert count["why"] == "7,775 hexahedra"
    assert count_noun(q) == "elements"                            # the run box's word is unchanged
    mixed = {**SD.quality_of({**REC, "counts": {"CHEXA": 1406, "CTETRA": 2131, "CPYRAM": 120}}), "cells": 3657}
    assert next(r for r in quality_facts(mixed) if r["label"] == "Count")["why"] == "3,657 elements"
    plates = {"cells": 685, "fea": {"plan": True, "shell": True}}
    assert next(r for r in quality_facts(plates) if r["label"] == "Count")["why"] == "685 shell elements"
    # the viewer's line reads the block's noun (ui/js/viewer/result_panel.countNoun)
    (tmp_path / "shell_run.json").write_text(json.dumps(bricks))
    block = SD.results(tmp_path, q, {})
    assert block["noun"] == "hexahedra"
    for js in ("ui/js/viewer/result_panel.js", "apps/console/public/static/js/viewer/result_panel.js"):
        src = (ROOT / js).read_text()
        assert "fea.noun" in src and "return own;" in src


def test_the_engine_step_names_the_brick_engine_on_a_hex_ask():
    """NOTE-spec28: every brick run said "Choosing the engine: Tetrahedral or shell mesh - Why: it meshes any solid or
    thin-walled part", and the result "Engine: Swept hex mesh (bricks)"."""
    from meshpipeline.application import model_spec as SPEC_APP

    line = SPEC_APP.run_engine_line(SPEC)
    assert line == ("Mesh engine: Hex mesh (hexahedra where the part sweeps) - you asked for hexahedra; a part that cannot "
                    "be hexahedra is meshed with tetrahedra")
    assert "etrahedral or shell" not in line
    both = {"bodies": {"Part_1": {"treatment": "solid_hex"}, "Part_2": {"treatment": "shell"}}}
    assert SPEC_APP.run_engine_line(both).startswith("Mesh engine: Shell and hex mesh - each part is meshed")
    # the engine's own line stands when every part is tetrahedra, or every part a shell, or nothing is set
    for same in ({"bodies": {"Part_1": {"treatment": "solid"}}}, {"bodies": {"Part_1": {"treatment": "shell"}}}, {}, None):
        assert SPEC_APP.run_engine_line(same) == ""


def test_the_reviewer_is_told_a_brick_model_is_a_solid_mesh_of_bricks(tmp_path):
    """NOTE-spec29 (dev, 11 Dec, job 5b31b186): the reviewer was told "This is a SHELL mesh the user asked for: plate
    elements on the part's mid-surface" about 7,775 bricks, and its notes - shown to the user - said the delivery was
    "shell mid-surfaces rather than the requested solid mesh" and named "Model_Part_1_solid" and "Face_k groups"."""
    from meshpipeline.engines import fea_review
    from meshpipeline.engines import shell_delivery as SD

    bricks = {**REC, "counts": {"CHEXA": 7775}, "elements": 7775, "nodes": 9408}
    q = {**SD.quality_of(bricks), "cells": 7775, "nodes": 9408, "solid_quality": {
        "elements": 7775, "invalid": 0, "past_any": 0, "figures": {
            "scaled_jacobian_brick": {"worst": 0.8364, "limit": 0.5, "op": ">=", "past": 0},
            "max_angle_quad": {"worst": 123.24, "limit": 135.0, "op": "<=", "past": 0}}}}
    (tmp_path / "quality.json").write_text(json.dumps(q))
    (tmp_path / "shell_run.json").write_text(json.dumps(bricks))
    facts = fea_review.facts_text(tmp_path)
    assert "SOLID mesh" in facts and "7,775 hexahedra" in facts and "NOT a shell" in facts
    assert "mid-surface, each carrying" not in facts and "SHELL mesh the user asked for" not in facts
    assert "ONE GROUP PER PART" in facts and "first-order" in facts
    assert "worst scaled Jacobian of a hexahedron 0.836 (limit >= 0.5, 0 past it)" in facts
    assert "largest corner angle of a face, degrees 123 (limit <= 135.0, 0 past it)" in facts
    assert "quads" not in facts and "CQUAD4" not in facts
    # a shell the user asked for is told as before
    (tmp_path / "quality.json").write_text(json.dumps({"cells": 50, "nodes": 60, "fea": {"plan": True, "shell": True},
                                                       "shell_quality": {"quads": 50, "trias": 0}}))
    assert "SHELL mesh the user asked for" in fea_review.facts_text(tmp_path)
