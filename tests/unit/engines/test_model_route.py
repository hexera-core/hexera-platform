# Responsibility: Verify NOTE-spec4's model route in small pieces: which specs it takes (bolts, supports, loads, hex),
# the intake's keys read by the builder's adapter (options, places, names, gravity = a static deck too), what each ask
# became (applied, or the next best with why), and the viewer's mesh file (one group per body, metres).
# Boundaries: no CAD and no mesher - the model is built by hand here; the whole route runs in test_body_treatment.
from __future__ import annotations

import numpy as np

from meshpipeline.contracts import model_spec as MS
from meshpipeline.engines import model_route as MR
from meshpipeline.engines import model_spec as SA


def _spec(**bodies) -> dict:
    spec = MS.empty()
    spec["bodies"] = {k: {"treatment": v} for k, v in bodies.items()}
    return spec


def test_the_route_takes_what_only_the_builder_makes():
    assert not MR.wanted(None) and not MR.wanted(_spec(Part_1="shell", Part_2="solid"))
    assert MR.wanted(_spec(Part_1="solid_hex"))
    for key, val in (("connections", [{"kind": "bolt"}]), ("constraints", [{"kind": "spc"}]),
                     ("loads", [{"kind": "grav"}])):
        assert MR.wanted({**_spec(Part_1="shell"), key: val})


def test_the_adapter_reads_the_intakes_keys():
    raw = {**_spec(Part_1="solid_hex", Part_2="shell"), "analysis": ["modal"], "options": {"modes": 20},
           "loads": [{"kind": "grav", "g": 1.0, "axes": ["x", "y", "z"], "separate_subcases": True}],
           "places": {"Feature_1": {"name": "24 holes", "part": "Part_1", "ring": True, "ring_diameter_mm": 400.0,
                                    "centre_mm": [7.5, 300.0, 300.0], "count": 24}}}
    raw["bodies"]["Part_1"]["name"] = "Bottom plate"
    spec = SA.read_spec(raw)
    assert spec.analysis == ("modal", "static")                 # gravity asked: its cases are a static deck
    assert spec.modes == 20 and spec.fmax_hz is None
    assert spec.places["Feature_1"]["part"] == "Part_1"
    assert spec.bodies["Part_1"].name == "Bottom plate"


def test_the_outcome_says_each_next_best():
    spec = _spec(Part_1="solid_hex", Part_2="shell", Part_3="solid_hex")
    rec = {"labels": {"Part_1": "Bottom plate"}, "bodies": {
        "Part_1": {"mesh": "swept hexahedra", "hexa": 1200, "penta": 40, "hex_share": 0.97},
        "Part_2": {"mesh": "projected shells", "shell_not_projected": "the body is not a prism stack"},
        "Part_3": {"mesh": "swept hexahedra with a local tetrahedra fallback", "hexa": 800, "tetra": 300,
                   "pyramids": 20}}}
    out, told = MR.outcome(spec, rec)
    assert out["bodies"]["Part_1"]["status"] == "applied"
    assert out["bodies"]["Part_2"]["status"] == "next_best" and "prism" in out["bodies"]["Part_2"]["why"]
    assert out["bodies"]["Part_3"]["status"] == "next_best" and "tetrahedra" in out["bodies"]["Part_3"]["why"]
    assert told[0].startswith("Bottom plate: swept hex mesh (1,200 hexahedra")
    # the card's rows then say what was made
    rows = MS.requirements(spec, parts=[{"id": f"Part_{k}"} for k in (1, 2, 3)], outcome=out)
    hexed = [r for r in rows if r["what"] == "3D solid, hex (swept hexahedra)"]
    assert sorted(r["status"] for r in hexed) == ["applied", "next_best"]


def test_a_shell_off_a_flat_plate_goes_on_its_mid_surface_and_solid_only_last():
    spec = _spec(Part_1="shell", Part_2="shell")
    rec = {"labels": {}, "bodies": {
        "Part_1": {"mesh": "mid-surface shell", "mid_surface": "it is 60 mm tall across its 80 mm width"},
        "Part_2": {"mesh": "swept hexahedra", "shell_not_projected": "its mid-surface could not be meshed"}}}
    out, told = MR.outcome(spec, rec)
    assert out["bodies"]["Part_1"]["status"] == "applied"
    assert out["bodies"]["Part_2"]["status"] == "next_best"
    assert any("meshed as a shell on its mid-surface" in t for t in told)
    assert any("as a last fallback it is meshed as a solid" in t for t in told)


class _Block:
    def __init__(self, body, kind, pid, conn):
        self.body, self.kind, self.pid, self.conn = body, kind, pid, np.array(conn)


class _Model:
    def __init__(self):
        g = [(i, j, k) for k in (0, 1) for j in (0, 1) for i in (0, 1)]
        self.nodes = np.array([[i * 10.0, j * 10.0, k * 10.0] for i, j, k in g] + [[0, 0, 50.0], [10, 0, 50.0],
                                                                                     [10, 10, 50.0], [0, 10, 50.0]])
        self.blocks = [_Block("Part_1", "CHEXA", 1, [[1, 2, 4, 3, 5, 6, 8, 7]]),
                       _Block("Part_2", "CQUAD4", 2, [[9, 10, 11, 12]])]
        self.props = {1: {"kind": "solid"}, 2: {"kind": "shell", "t": 2.0}}


def test_the_viewer_mesh_is_one_group_per_body(tmp_path):
    faces = MR.write_msh(tmp_path / "shell.msh", _Model(), {"Part_1": "Bottom plate"})
    assert [f["part"] for f in faces] == ["Part_1", "Part_2"]
    assert faces[0]["solid"] is True and faces[0]["elements"] == 1 and faces[0]["part_name"] == "Bottom plate"
    assert faces[1]["wall_mm"] == 2.0 and "solid" not in faces[1]
    text = (tmp_path / "shell.msh").read_text()
    assert text.startswith("$MeshFormat\n2.2 0 8") and " 0.05\n" in text           # metres
    n_el = int(text.split("$Elements\n")[1].split("\n")[0])
    assert n_el == 6 + 1                                                         # the brick's 6 skin faces + 1 quad


def test_a_chamfer_too_small_for_the_size_is_said_in_plain_words():
    """PLAN-hex18: the builder carries a chamfer smaller than an element on one line of nodes; the user is told so,
    and what to do, with no rule id and no mesher's word. A part with none says nothing of it."""
    import re

    spec = _spec(Part_1="solid_hex", Part_2="solid_hex", Part_3="solid_hex")
    body = {"mesh": "swept hexahedra", "hexa": 1992, "penta": 48, "hex_share": 0.98}
    rec = {"labels": {"Part_1": "Block"}, "bodies": {
        "Part_1": {**body, "tapered_holes": {"kept": True, "small_edges": 4}},
        "Part_2": {**body, "tapered_holes": {"kept": True, "small_edges": 1}},
        "Part_3": {**body, "tapered_holes": {"kept": True, "small_edges": 0}}}}
    _out, told = MR.outcome(spec, rec)
    small = [x for x in told if "smaller than one element" in x]
    assert len(small) == 2, told
    assert small[0].startswith("Block: 4 chamfers are smaller than one element") and "A finer size" in small[0]
    assert "1 chamfer is smaller" in small[1] and "so it is a single line of nodes" in small[1]
    assert not any(re.search(r"PLAN-|NOTE-|brick", x) for x in told)
    # a chamfer mesh that was not kept says nothing
    rec["bodies"]["Part_1"]["tapered_holes"]["kept"] = False
    assert len([x for x in MR.outcome(spec, rec)[1] if "smaller than one element" in x]) == 1


def test_two_told_lines_for_one_part_reach_the_closing_whole_and_say_why_it_has_wedges(tmp_path):
    """NOTE-spec32 - dev, 12 Dec (madeup_ch_small.step, "hex mesh, 4 mm"): the part's two told lines (the swept mesh
    with 48 wedges, and its 4 chamfers smaller than an element) came out as the first sentence alone, and nothing said
    why there were wedges. Every told line, whole, in the closing; the wedges' reason in the line that counts them."""
    from meshpipeline.application import final_result as fr
    from meshpipeline.contracts import user_notes as UN

    spec = _spec(Part_1="solid_hex")
    rec = {"bodies": {"Part_1": {
        "mesh": "swept hexahedra", "hexa": 1992, "penta": 48, "hex_share": 0.9765, "sweep_axis": [0.0, 0.0, 1.0],
        "tapered_holes": {"kept": True, "small_edges": 4,
                          "creases": {"columns": 4, "wedges": 48, "left": 0, "kept": True}}}}}
    _out, told = MR.outcome(spec, rec)
    assert len(told) == 2, told
    assert "The hexahedra are stacked along Z." in told[0]
    assert "The 48 wedges are in the 4 corner columns where two slanted faces meet" in told[0], told[0]
    assert "4 chamfers are smaller than one element" in told[1] and told[1].endswith("a row of their own.")
    MR._keep_outcome(tmp_path, {"made": True}, told)
    base = fr.build_final_result(
        job_id="j", owner_id="u", status=fr.TerminalStatus.succeeded, engine="gmsh",
        purpose="fea_solid", dimensionality="3D", approved_snapshot_id="", executor_success=True,
        reviewer_verdict="PASS", failed_gate="", api_failure="", attempts=1, attempts_max=3,
        required_ready=True, delivered_types=["mesh"], optional_warnings=[])
    msg = fr.render_message(fr.with_notes_remarks(base, UN.read_remarks(tmp_path)))
    line = next(x for x in msg.splitlines() if x.startswith("From your model:"))
    for t in told:
        assert t in line, (t, line)
    # no crease columns, no wedges: nothing said of them; wedges some other way are not given this reason
    plain = {**rec["bodies"]["Part_1"], "penta": 0, "tapered_holes": {"kept": True, "small_edges": 0}}
    assert "wedges are" not in MR.outcome(spec, {"bodies": {"Part_1": plain}})[1][0]
    some = {**rec["bodies"]["Part_1"], "penta": 60}
    assert "48 of the wedges are in the 4 corner columns" in MR.outcome(spec, {"bodies": {"Part_1": some}})[1][0]


def test_what_the_builder_did_is_kept_apart_from_the_rows_with_no_rule_id_path_or_error_in_it(tmp_path):
    """PLAN-hex21: read on dev (12 Dec) - a count differed from the lab's and no delivered file said how the body
    had been built. The record goes in the outcome file under its own key, cleaned."""
    import json
    import re

    from meshpipeline.engines.body_treatment import OUTCOME_FILE

    built = {"bodies": {"Part_1": {
        "treatment": "solid_hex", "mesh": "swept hexahedra", "hexa": 17390, "penta": 0, "size_mm": 2.0,
        "layers": [4, 1, 2], "levels_mm": [0.0, 12.0], "secret_path": "/home/worker/job/x",
        "tapered_holes": {"rule": "PLAN-hex14", "kept": True, "edges": 4, "on_a_level": 0,
                          "mitres": {"corners": 2, "left": 2}, "rows_follow_past": [494, 451, 72, 73]},
        "sweep_notes": ["swept 16960 hexahedra and 0 wedges in 7 layer(s) over 3 slab(s) (layers per slab [4, 1, 2])",
                        "2 corner(s) where two chamfers meet are mitred (PLAN-hex18).",
                        "4 chamfered edge(s) are hexahedra: each is built as a step (PLAN-hex14, PLAN-hex16)",
                        "the fitted try failed (RuntimeError: No corresponding point on periodic surface 1)",
                        "kept beside /home/worker/job/work/fitted_50/mesh.msh"],
        "flat_notes": ["one ring of quads round each of its 4 round hole(s), 36, 36, 36, 36 elements round (PLAN-hex6)."],
    }}}
    got = MR.trace(built)["Part_1"]
    assert got["layers"] == [4, 1, 2] and got["hexa"] == 17390 and got["tapered_holes"]["mitres"]["left"] == 2
    assert got["rules"] == ["PLAN-hex14", "PLAN-hex16", "PLAN-hex18", "PLAN-hex6"]
    assert "secret_path" not in got and "rule" not in got["tapered_holes"]
    body = json.dumps({k: v for k, v in got.items() if k != "rules"})
    assert not re.search(r"PLAN-|NOTE-|/home|RuntimeError|periodic|brick", body), body
    assert got["sweep_notes"][1] == "2 corner(s) where two chamfers meet are mitred." and len(got["sweep_notes"]) == 4
    assert got["flat_notes"][0].endswith("36, 36, 36, 36 elements round.")
    # in the file: its own key, the rows untouched
    MR._keep_outcome(tmp_path, {"made": True, "spec_outcome": {"bodies": {"Part_1": {"status": "applied"}}}},
                      [], built)
    kept = json.loads((tmp_path / OUTCOME_FILE).read_text())
    assert kept["rows"] == {"bodies": {"Part_1": {"status": "applied"}}} and kept[MR.TRACE_KEY]["Part_1"] == got
    # nothing built: no key, and never an error
    MR._keep_outcome(tmp_path, {"made": False}, [], None)
    assert MR.TRACE_KEY not in json.loads((tmp_path / OUTCOME_FILE).read_text())
    assert MR.trace({"bodies": {"Part_1": "not a record"}}) == {}
