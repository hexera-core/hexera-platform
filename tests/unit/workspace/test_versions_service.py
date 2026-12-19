# Responsibility: Verify application/version_service: a version's files are byte-identical copies of the build's, the
#   diff lists exactly what changed, delete is soft and keeps the build, the link is signed afresh, nothing is tagged by
#   a proposal alone, the family builds three "as set" members with the asked ratio, and a study's winner is offered.
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from meshpipeline.application import version_service as VS


def _support():
    name = "_hexera_versions_support"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("test_versions_support.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


S = _support()
SID = S.SID


@pytest.fixture
def env(monkeypatch, fake_ledger):
    return S.install(monkeypatch, fake_ledger)


async def _tag(env, n=14, *, name="Wing", number="1.0", facts=None, bundle=("all",), keys=("cells", "worst_shape")):
    b = env.ledger.get_build(SID, n)
    if b is None or b.status == "building":
        env.build(n, facts=facts or S.CAR_FACTS, files=S.CAR_FILES)
    got = await VS.propose(SID, name=name, build=n, number=number, note="Study best.", bundle=list(bundle),
                           key_numbers=list(keys))
    return await VS.make(SID, got["proposal"])


async def test_a_proposal_alone_tags_nothing(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    got = await VS.propose(SID, name="Wing", build=14, number="1.2", note="Base 4 mm.", bundle=["all"],
                           key_numbers=["cells", "worst_shape"])
    assert env.records.versions == {}
    assert env.label(14) is None
    assert not any(k.startswith("versions/") for k in env.objects.blobs)
    card = got["card"]
    assert card["kind"] == "version" and card["buttons"] == ["proceed"] and card["ref"] == got["proposal"]
    rows = {r[0]: r[1] for r in card["rows"]}
    assert rows["Version"] == "v1.2" and rows["From"] == "Build #14"
    assert rows["Key numbers"] == "Cells 3.4 M · Worst shape 0.23"
    assert "Ansys Fluent mesh (.msh)" in rows["Bundle"] and "Settings" in rows["Bundle"]


async def test_the_versions_files_are_byte_identical_to_the_builds(env):
    v = await _tag(env)
    row = env.records.versions[v["id"]]
    copied = row["bundle"]["objects"]
    assert {c["from"] for c in copied} == {f"jobs/{env.ledger.get_build(SID, 14).job_id}/{k}.bin"
                                           for k in S.CAR_FILES}
    for c in copied:
        assert c["key"].startswith(f"versions/{v['id']}/files/")
        assert env.objects.blobs[c["key"]] == env.objects.blobs[c["from"]]
    packed = env.objects.unzip(row["bundle_key"])
    for c in copied:
        assert packed[c["name"]] == env.objects.blobs[c["from"]]
    assert "settings.json" in packed and "version.json" in packed
    assert v["bundle"]["bytes"] == len(env.objects.blobs[row["bundle_key"]])
    assert v["created_by"] == "Areen" and v["latest"] and v["number"] == "1.0" and v["build"] == 14
    assert env.label(14) == "Wing v1.0"


async def test_the_files_survive_the_builds_clean_up(env):
    v = await _tag(env)
    for key in [k for k in env.objects.blobs if k.startswith("jobs/")]:
        env.objects.delete_object(object_key=key)
    link = await VS.bundle_link(v["id"])
    key = link["url"].split("https://store.test/")[1].split("?")[0]
    assert key.startswith(f"versions/{v['id']}/") and key in env.objects.blobs


async def test_making_twice_gives_the_one_version(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    got = await VS.propose(SID, name="Wing", build=14, number="1.0", bundle=["mesh"])
    a = await VS.make(SID, got["proposal"])
    b = await VS.make(SID, got["proposal"])
    assert a["id"] == b["id"] and len(env.records.versions) == 1


async def test_a_number_already_used_is_refused_with_the_next_free_one(env):
    await _tag(env, number="1.0")
    with pytest.raises(VS.VersionError, match=r"already exists; the next free number is 1\.1"):
        await VS.propose(SID, name="wing", build=14, number="v1.0", bundle=["all"])


async def test_unmeasured_numbers_and_unknown_files_are_left_out_and_said(env):
    env.build(14, facts={"cells": 3_400_000}, files=S.CAR_FILES)
    got = await VS.propose(SID, name="Wing", build=14, number="1.0", bundle=["Fluent", "a STEP file"],
                           key_numbers=["cells", "y_plus_est_max"])
    assert any("y_plus_est_max" in w for w in got["warnings"])
    assert any("a STEP file" in w for w in got["warnings"])
    text = repr(got["card"])
    for word in ("None", "N/A", "unknown", "TODO", "nan"):
        assert word not in text
    with pytest.raises(VS.VersionError, match="none of the bundle's names matched"):
        await VS.propose(SID, name="Wing", build=14, number="1.1", bundle=["a STEP file"])


async def test_a_build_with_no_delivered_mesh_or_none_at_all_is_refused(env):
    env.build(3, status="not_delivered")
    with pytest.raises(VS.VersionError, match="no delivered mesh"):
        await VS.propose(SID, name="Wing", build=3, number="1.0", bundle=["all"])
    with pytest.raises(VS.NotFound, match="no build #99"):
        await VS.propose(SID, name="Wing", build=99, number="1.0", bundle=["all"])


async def test_the_list_groups_by_name_and_marks_the_newest_latest(env):
    assert await VS.list_versions(SID) == []
    await _tag(env, 8, number="1.0")
    env.build(9, facts={**S.CAR_FACTS, "base_size_mm": 5.0}, files=S.CAR_FILES)
    await _tag(env, 9, name="Bracket", number="1.0")
    await _tag(env, 14, number="1.1")
    got = await VS.list_versions(SID)
    assert [(v["name"], v["number"], v["latest"]) for v in got] == [
        ("Wing", "1.1", True), ("Wing", "1.0", False), ("Bracket", "1.0", True)]
    assert got[0]["follows"] == got[1]["id"]


async def test_the_diff_lists_exactly_what_changed(env):
    env.build(8, facts={**S.CAR_FACTS, "base_size_mm": 5.0, "growth": 1.25, "cells": 4_200_000}, files=S.CAR_FILES)
    await _tag(env, 8, number="1.1")
    v2 = await _tag(env, 14, number="1.2")
    d = await VS.diff(v2["id"])
    assert d == {"from": "1.1", "to": "1.2",
                 "settings": [{"field": "base_size_mm", "old": 5.0, "new": 4.0},
                              {"field": "growth", "old": 1.25, "new": 1.2}],
                 "numbers": [{"field": "cells", "old": 4_200_000, "new": 3_400_000}]}
    first = (await VS.list_versions(SID))[-1]
    with pytest.raises(VS.NotFound, match="first of its name"):
        await VS.diff(first["id"])


async def test_a_measure_present_on_one_side_only_is_a_change(env):
    env.build(8, facts={"cells": 100}, files=S.CAR_FILES)
    env.build(9, facts={"cells": 100, "worst_shape": 0.2}, files=S.CAR_FILES)
    a = await _tag(env, 8, number="1.0")
    b = await _tag(env, 9, number="1.1")
    assert (await VS.diff(b["id"], a["id"]))["numbers"] == [{"field": "worst_shape", "old": None, "new": 0.2}]


async def test_delete_is_soft_and_keeps_the_build(env):
    a = await _tag(env, 14, number="1.0")
    b = await _tag(env, 14, number="1.1")
    assert env.label(14) == "Wing v1.1"
    await VS.delete(b["id"])
    assert [v["id"] for v in await VS.list_versions(SID)] == [a["id"]]
    assert (await VS.list_versions(SID))[0]["latest"]
    row = env.records.versions[b["id"]]
    assert row["deleted_at"] is not None and row["bundle_key"] in env.objects.blobs
    assert env.ledger.get_build(SID, 14) is not None
    assert env.label(14) == "Wing v1.0"
    with pytest.raises(VS.NotFound):
        await VS.get_version(b["id"])
    await VS.delete(a["id"])
    assert env.label(14) is None


async def test_each_bundle_link_is_freshly_signed(env):
    v = await _tag(env)
    one, two = await VS.bundle_link(v["id"]), await VS.bundle_link(v["id"])
    assert one["url"] != two["url"] and one["bytes"] == two["bytes"] == v["bundle"]["bytes"]
    assert "ttl=21600" in one["url"]


async def test_the_shapes_are_the_contracts(env):
    W = S.contract()
    env.build(8, facts={**S.CAR_FACTS, "base_size_mm": 5.0}, files=S.CAR_FILES)
    a = await _tag(env, 8, number="1.0")
    b = await _tag(env, 14, number="1.1")
    W.Version.model_validate(b)
    W.VersionDiff.model_validate(await VS.diff(b["id"], a["id"]))
    env.build(20, facts=S.CAR_FACTS, files=S.CAR_FILES)
    W.Card.model_validate((await VS.propose(SID, name="Wing", build=20, number="2.0", bundle=["all"]))["card"])


# ------------------------------------------------------------------------------------------------------- the family
BASE_COMMANDS = [{"op": "size", "mm": 4.0}, {"op": "layers", "count": 8, "first_mm": 0.012},
                 {"op": "count_target", "elements": 3_000_000}, {"op": "engine", "engine": "hexcore"}]


async def _family(env, ratio=1.3):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    got = await VS.propose_family(SID, base_build=14, ratio=ratio, commands=BASE_COMMANDS,
                                  keep=["first_layer_mm"], name="Wing")
    return got


async def test_a_family_round_a_delivered_build_waits_for_proceed_then_builds_the_other_two(env):
    got = await _family(env)
    st = env.studies.studies[got["study"]]
    assert st["kind"] == "family" and st["status"] == "waiting_proceed" and st["worker_mode"] == "as_set"
    assert st["budget"]["builds"] == 4 and env.studies.rounds == {}      # (the other two, and two more to put right)
    rows = {r[0]: r[1] for r in got["card"]["rows"]}
    assert got["card"]["kind"] == "family" and got["card"]["buttons"] == ["proceed"]
    assert rows["Coarse"] == "every size \u00d7 1.30 \u00b7 about 1.5 M cells" and rows["Fine"].endswith("about 7.5 M cells")
    assert rows["Medium"] == "build #14, as it is \u00b7 3.4 M cells"
    assert rows["Kept fixed"] == "First layer 0.012 mm" and rows["Saved as"] == "Wing family v1"
    started = await VS.start_family(SID, got["study"])
    briefs = env.studies.rounds[got["study"]][0]["briefs"]
    assert [b["mode"] for b in briefs] == ["as_set"] * 2 and {b["parent"] for b in briefs} == {14}
    targets = [b["commands"][-1]["elements"] for b in briefs]
    assert targets == [round(3_400_000 / 1.3 ** 3), round(3_400_000 * 1.3 ** 3)]
    for b in briefs:
        assert sum(c["op"] == "count_target" for c in b["commands"]) == 1
        assert {"op": "layers", "count": 8, "first_mm": 0.012} in b["commands"]
        # the study engine reads a worker's engine from its op: engine command
        assert [c for c in b["commands"] if c["op"] == "engine"] == [{"op": "engine", "engine": "hexcore"}]
    assert st["user_cells"] == round(3_400_000 * 1.3 ** 3)
    assert set(started["builds"]) == {"coarse", "medium", "fine"} and started["builds"]["medium"] == 14
    with pytest.raises(VS.VersionError, match="already started"):
        await VS.start_family(SID, got["study"])


async def test_family_members_keep_the_base_engine_when_its_commands_do_not_name_one(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES, engine="polyhedral")
    got = await VS.propose_family(SID, base_build=14, ratio=1.3, commands=BASE_COMMANDS[:2], name="Wing")
    await VS.start_family(SID, got["study"])
    for w in env.studies.rounds[got["study"]][0]["workers"]:
        assert env.ledger.get_build(SID, w["build"]).engine == "polyhedral"


async def test_a_finished_family_is_saved_as_one_set_with_the_asked_ratio(env):
    got = await _family(env)
    started = await VS.start_family(SID, got["study"])
    for role, cells, ws in (("coarse", 1_540_000, 0.25), ("medium", 3_380_000, 0.23), ("fine", 7_520_000, 0.21)):
        env.build(started["builds"][role], facts={**S.CAR_FACTS, "cells": cells, "worst_shape": ws,
                                                  "mesh_volume_mm3": 2.0e10}, files=S.CAR_FILES)
    env.studies.end(got["study"])
    sent = await VS.study_ended(got["study"])
    assert len(sent) == 1 and sent[0][0] == SID
    card = sent[0][1]
    assert card["kind"] == "family" and card["buttons"] == []
    rows = {r[0]: r[1] for r in card["rows"]}
    assert rows["Saved as"] == "Wing family v1"
    assert "1.5 M cells" in rows["Coarse"] and "h " in rows["Coarse"] and "worst shape 0.25" in rows["Coarse"]
    ratios = [float(x) for x in rows["Ratio"].split(" · ")]
    assert all(abs(r / 1.3 - 1) < 0.05 for r in ratios)
    vs = await VS.list_versions(SID)
    assert sorted(v["family"]["role"] for v in vs) == ["coarse", "fine", "medium"]
    assert {v["family"]["set"] for v in vs} == {"Wing family v1"} and all(v["latest"] for v in vs)
    assert {v["name"] for v in vs} == {"Wing family"}


async def test_a_family_member_that_failed_is_said_and_the_others_kept(env):
    got = await _family(env)
    started = await VS.start_family(SID, got["study"])
    env.build(started["builds"]["coarse"], facts={**S.CAR_FACTS, "cells": 1_500_000}, files=S.CAR_FILES)
    env.build(started["builds"]["medium"], facts=S.CAR_FACTS, files=S.CAR_FILES)
    env.build(started["builds"]["fine"], status="not_delivered")
    env.studies.end(got["study"])
    card = (await VS.study_ended(got["study"]))[0][1]
    rows = {r[0]: r[1] for r in card["rows"]}
    assert "was not delivered" in rows["Fine"] and rows["Saved as"] == "Wing family v1 (2 of 3)"
    assert len(await VS.list_versions(SID)) == 2


async def test_a_family_needs_commands_a_ratio_above_one_and_three_members(env):
    env.build(14, facts=S.CAR_FACTS)
    with pytest.raises(VS.VersionError, match="commands"):
        await VS.propose_family(SID, base_build=14, ratio=1.3, commands=[])
    with pytest.raises(VS.VersionError, match="above 1"):
        await VS.propose_family(SID, base_build=14, ratio=1.0, commands=BASE_COMMANDS)
    with pytest.raises(VS.VersionError, match="three meshes"):
        await VS.propose_family(SID, base_build=14, ratio=1.3, commands=BASE_COMMANDS, count=4)
    low = await VS.propose_family(SID, base_build=14, ratio=1.2, commands=BASE_COMMANDS)
    assert any("below the 1.3" in w for w in low["warnings"])


# ------------------------------------------------------------------------------------------- a study's winner offered
def _study(env, *, best=14, status="ended"):
    st = env.studies.create_study(SID, kind="study", name="Best shape under 20 M", aim=None, limits=[], vary=[],
                                  worker_mode="fix", plan="", budget_builds=12, card_numbers=["cells", "worst_shape"])
    env.studies.end(st["id"], best={"build": best, "value": 0.23, "why": "Highest worst shape that passes."},
                    status=status)
    return st["id"]


async def test_an_ended_studys_winner_is_offered_when_the_turn_ends(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    await _tag(env, 8, number="1.0")
    study = _study(env)
    assert await VS.study_ended(study) == []
    sent = await VS.flush_offers(SID)
    assert len(sent) == 1
    rows = {r[0]: r[1] for r in sent[0][1]["rows"]}
    assert rows["Name"] == "Wing" and rows["Version"] == "v1.1 (follows v1.0)" and rows["From"] == "Build #14"
    assert rows["Note"] == "Highest worst shape that passes."
    assert await VS.flush_offers(SID) == []
    assert len(env.records.versions) == 1          # offered, not saved


async def test_no_offer_when_the_lead_proposed_its_own(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    study = _study(env)
    await VS.study_ended(study)
    await VS.propose(SID, name="Wing", build=14, number="1.0", bundle=["all"])
    assert await VS.flush_offers(SID) == []


async def test_a_stopped_studys_winner_is_offered_at_once(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    sent = await VS.study_ended(_study(env, status="stopped"))
    assert len(sent) == 1 and sent[0][1]["kind"] == "version"


async def test_a_study_with_no_best_offers_nothing(env):
    study = _study(env, best=None)
    assert await VS.study_ended(study) == [] and await VS.flush_offers(SID) == []
