# Responsibility: Verify the swarm inside one mesh end to end on a fake study engine (spec 6.8): the plan is a study of
#   kind region_swarm behind a Proceed card; the trials run at once, one rework of the base per region on its own copy;
#   two areas far apart are joined by ONE build that runs both reworks in order on the base, and the joined mesh's
#   check comes back clean; two overlapping areas are refused for one build and joined in order, one build after
#   another.
from __future__ import annotations

import io
import json
import tarfile

import pytest

from meshpipeline.artifact_keys import engineer_chat_key
from meshpipeline.engineer.ws_tools import region_swarm as RT
from meshpipeline.engineer.ws_tools import study_lead as T

from .test_study_lead_fakes import Lead, check, says

FACES = [{"id": "F1", "box_mm": [0, 0, 0, 10, 10, 0], "neighbours": ["F2"]},
         {"id": "F2", "box_mm": [10, 0, 0, 20, 10, 0], "neighbours": ["F1"]},
         {"id": "F9", "box_mm": [300, 0, 0, 310, 10, 0], "neighbours": []}]


@pytest.fixture
def lead(fake_ledger, fake_session, monkeypatch):
    got = Lead(fake_ledger, fake_session(), monkeypatch)
    buf = io.BytesIO()
    data = json.dumps({"faces": FACES}).encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("scene/scene.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    got.store.data[engineer_chat_key(got.sid, "preread.tar.gz")] = buf.getvalue()
    got.base = got.add(facts={"cells": 3_000_000, "worst_shape": 0.05, "size_median_mm": 2.0},
                       checks=[check("Worst shape", "worst_shape", ">=", 0.1, 0.05)])
    yield got
    got.close()


REGIONS = [{"name": "Flap root", "where": {"faces": ["F1"]}, "note": "slivers at the root",
            "tool": "improve_quality"},
           {"name": "Tip", "where": {"faces": ["F9"]}, "note": "squashed tets at the tip"}]


def _clean(lead, n, shape):
    lead.finish(n, facts={"cells": 3_000_000, "worst_shape": shape},
                       checks=[check("Worst shape", "worst_shape", ">=", 0.1, shape),
                               check("Mesh check errors", "check_errors", "<=", 0, 0)])


def test_far_apart_areas_are_tried_at_once_and_joined_by_one_build(lead):
    s = lead.s
    plan = RT.plan_region_swarm(s, {"base": lead.base, "regions": REGIONS, "card_numbers": ["worst_shape"]})
    assert plan["overlaps"] == [] and plan["joining_builds_needed"] == 1
    assert plan["margin_mm"] == 2.0 and plan["margin_from"] == "the base build's median element size"
    sid = plan["study"]
    st = lead.engine.get_study(sid)
    assert st["kind"] == "region_swarm" and st["budget"]["builds"] == 3 and st["status"] == "waiting_proceed"
    assert lead.cards[-1]["title"].startswith("Study · ")
    # nothing runs before Proceed
    assert "Proceed" in T.study_round(says(s, "ok"), {"why": "trials"})["refused"]
    assert "Proceed" in RT.join_reworks(s, {"base": lead.base, "reworks": [
        {"region": "Tip", "tool": "remesh_size", "where": {"faces": ["F9"]}}]})["refused"]
    assert lead.engine.briefs[sid] == []
    trials = lead.press(sid)
    assert len(trials["builds"]) == 2
    briefs = lead.engine.briefs[sid][0]
    assert briefs[0]["commands"] == [{"op": "rework", "base": f"#{lead.base}", "tool": "improve_quality",
                                      "where": {"faces": ["F1"]}}]
    assert briefs[1]["commands"] == [] and "Tip" in briefs[1]["note"]
    assert all(b["rework_of"] == lead.base and b["parent"] == lead.base and b["mode"] == "fix" for b in briefs)
    with pytest.raises(lead.LEAD.Refused):                                     # (the trials run once)
        lead.press(sid)
    t1, t2 = trials["builds"]
    _clean(lead, t1, 0.21)
    _clean(lead, t2, 0.18)
    joined = RT.join_reworks(says(s, "study round"), {
        "base": lead.base,
        "reworks": [{"region": "Flap root", "build": t1, "tool": "improve_quality", "where": {"faces": ["F1"]}},
                    {"region": "Tip", "build": t2, "tool": "remesh_size", "where": {"faces": ["F9"]},
                     "args": {"size_mm": 1.5}}]})
    assert joined["joined"] == ["Flap root", "Tip"] and "then" not in joined
    (join_brief,) = lead.engine.briefs[sid][1]
    assert [c["where"] for c in join_brief["commands"]] == [{"faces": ["F1"]}, {"faces": ["F9"]}]
    assert all(c["op"] == "rework" and c["base"] == f"#{lead.base}" for c in join_brief["commands"])
    assert join_brief["mode"] == "as_set" and join_brief["rework_of"] == lead.base
    # the joined mesh is checked whole, as every build is: here the fake check comes back clean
    (j,) = joined["builds"]
    _clean(lead, j, 0.18)
    got = T.end_study(s, {"best": j, "why": "both areas fixed in one mesh"})
    assert got["best"]["passes_every_check"] is True
    assert lead.engine.get_study(sid)["budget"]["used"] == 3


def test_overlapping_areas_are_refused_for_one_build_and_joined_in_order(lead):
    s = lead.s
    regions = [{"name": "Root", "where": {"faces": ["F1"]}}, {"name": "Fillet", "where": {"faces": ["F2"]}}]
    plan = RT.plan_region_swarm(s, {"base": lead.base, "regions": regions, "card_numbers": ["worst_shape"]})
    assert plan["joining_builds_needed"] == 2 and plan["overlaps"][0]["areas"] == ["Root", "Fillet"]
    sid = plan["study"]
    assert lead.engine.get_study(sid)["budget"]["builds"] == 4
    t1, t2 = lead.press(sid)["builds"]
    _clean(lead, t1, 0.2)
    _clean(lead, t2, 0.2)
    reworks = [{"region": "Root", "build": t1, "tool": "improve_quality", "where": {"faces": ["F1"]}},
               {"region": "Fillet", "build": t2, "tool": "move_nodes", "where": {"faces": ["F2"]}}]
    says(s, "study round")
    refused = RT.join_reworks(s, {"base": lead.base, "reworks": reworks})
    assert "cannot go into one joining build" in refused["refused"]
    assert refused["overlaps"][0]["why"].endswith("are faces that share an edge")
    assert len(lead.engine.briefs[sid]) == 1                     # no joining build was started
    first = RT.join_reworks(s, {"base": lead.base, "reworks": reworks, "in_order": True})
    assert first["joined"] == ["Root"]
    assert first["then"] == [[{"region": "Fillet", "build": t2, "tool": "move_nodes", "where": {"faces": ["F2"]}}]]
    (j1,) = first["builds"]
    _clean(lead, j1, 0.2)
    second = RT.join_reworks(s, {"base": j1, "reworks": first["then"][0]})
    assert second["joined"] == ["Fillet"] and "then" not in second
    (b2,) = lead.engine.briefs[sid][2]
    assert b2["commands"][0]["base"] == f"#{j1}" and b2["rework_of"] == j1


def test_a_swarm_on_a_build_with_no_mesh_or_no_size_is_refused(lead):
    s = lead.s
    bad = lead.add(status="not_delivered")
    assert "no mesh" in RT.plan_region_swarm(s, {"base": bad, "regions": REGIONS, "card_numbers": []})["refused"]
    assert "no build #999" in RT.plan_region_swarm(s, {"base": 999, "regions": REGIONS,
                                                       "card_numbers": []})["refused"]
    bare = lead.add(facts={})
    got = RT.plan_region_swarm(s, {"base": bare, "regions": REGIONS, "card_numbers": []})
    assert "element_mm" in got["refused"]
    got = RT.plan_region_swarm(s, {"base": bare, "regions": [{"name": "a", "where": {}}], "card_numbers": []})
    assert "names no faces" in got["refused"]
