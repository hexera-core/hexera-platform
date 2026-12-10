"""AI-fea-10: a change on a delivered mesh keeps the AI's zone choices that mesh was built with."""
import io
import json
import tarfile

from meshpipeline.engines import fea_ai as FA
from meshpipeline.engines import mark_measure as MM


def _used(zones, features=None, **extra):
    d = {"analysis": "static", "matters": "", "zones": zones, "features": features or {}, "joints": [], "words": [],
         **extra}
    return FA.section(d, [], status="used", key="k")


def test_previous_refines_kept_when_the_change_run_answers_for_the_mark_alone():
    # dev 10 Dec: the base run refined both holes; the change run's answer named no zone, the holes went 1.12 -> 1.87 mm
    prev = _used({"H3": {"priority": "refine", "reason": "hole"}, "H4": {"priority": "refine", "reason": "hole"}})
    now = _used({}, notes_remark="refined the marked face")
    got = FA.carried(now, prev, zone_ids={"H3", "H4", "F9"})
    assert got["decision"]["zones"]["H3"]["priority"] == "refine"
    assert got["decision"]["zones"]["H4"]["priority"] == "refine"
    assert got["carried"] == ["H3", "H4"]
    assert got["decision"]["notes_remark"] == "refined the marked face"   # this run's own words stay


def test_previous_choice_wins_over_this_runs_for_the_same_zone_and_new_zones_are_added():
    prev = _used({"H3": {"priority": "refine", "reason": "hole"}})
    now = _used({"H3": {"priority": "standard", "reason": ""}, "F9": {"priority": "refine", "reason": "mark"}})
    got = FA.carried(now, prev, zone_ids={"H3", "F9"})
    assert got["decision"]["zones"]["H3"]["priority"] == "refine"
    assert got["decision"]["zones"]["F9"]["priority"] == "refine"


def test_no_answer_now_takes_the_previous_one_and_unknown_zones_are_dropped():
    prev = _used({"H3": {"priority": "refine", "reason": ""}, "Z99": {"priority": "refine", "reason": ""}},
                 notes_remark="old words")
    now = FA.section(None, [], status="failed", note="no model")
    got = FA.carried(now, prev, zone_ids={"H3"})
    assert got["status"] == "used" and got["source"] == "previous run"
    assert set(got["decision"]["zones"]) == {"H3"}
    assert "notes_remark" not in got["decision"]


def test_nothing_to_carry_leaves_the_answer_as_it_was():
    now = _used({"F9": {"priority": "refine", "reason": ""}})
    assert FA.carried(now, None) == now
    assert FA.carried(now, FA.section(None, [], status="off")) == now
    assert FA.carried(now, {"status": "used", "decision": "not a dict"}) == now


def _bundle(names_first):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in names_first:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf


def test_plan_read_from_a_bundle_in_either_order():
    plan = {"ai": {"status": "used", "decision": {"zones": {"H3": {"priority": "refine"}}}}}
    raw = json.dumps(plan).encode()
    for order in ([("gmsh_case/fea_plan.json", raw), ("gmsh_case/mesh.inp", b"x" * 1000)],
                  [("gmsh_case/mesh.inp", b"x" * 1000), ("gmsh_case/fea_plan.json", raw)]):
        assert MM._plan_from_tar(_bundle(order)) == plan
    assert MM._plan_from_tar(_bundle([("gmsh_case/mesh.inp", b"x")])) is None


def test_previous_plan_kept_beside_the_previous_mesh_and_never_raises(tmp_path):
    d = tmp_path / MM.PREV_DIR / "job1"
    d.mkdir(parents=True)
    (d / MM.PLAN).write_text(json.dumps({"ai": {"status": "used"}}))
    assert MM.previous_plan(tmp_path, "job1") == {"ai": {"status": "used"}}
    assert MM.previous_plan(tmp_path, "") is None
    assert MM.change_job_of({"user_notes": [{"text": "a"}, {"text": "b", "change_of": "job1"}]}) == "job1"
    assert MM.change_job_of({"user_notes": [{"text": "a"}]}) == ""
