# Responsibility: Verify Areen's 19 Dec rule that every build looks at its mesh and fixes its bad spots, on families
#   and studies too: a study left without a mode fixes; untouched (as_set) builds only with the user's own words, and
#   then the card says the bad spots stay; a family's levels are fixed and every level gets the same fix (one shared
#   fix, sizes scaled per level), inside the builds the card said; the budget is said in words; and the lead's reply
#   never promises a later action it has no room or tool for.
# Boundaries: fake study engines (the lead's FakeEngine, package 04's real engine on its memory store), the fake ledger
#   and object store, and a recorded Opus. No mesher: each worker's delivered commands are kept by hand, as the worker
#   keeps them. Public parts only; the numbers are made up for tests.
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from meshpipeline.application import study_lead as LEAD
from meshpipeline.application import study_service as SS
from meshpipeline.application import study_workers as SW
from meshpipeline.application import version_service as VS
from meshpipeline.engineer.ws_tools import lead_promises as LP
from meshpipeline.engineer.ws_tools import study_lead as T

from .test_study_lead_fakes import Lead, says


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
AIM = {"field": "worst_shape", "better": "high"}
LIMITS = [{"field": "cells", "op": "<=", "value": 2_000_000}]


@pytest.fixture
def lead(fake_ledger, fake_session, monkeypatch):
    got = Lead(fake_ledger, fake_session(), monkeypatch)
    yield got
    got.close()


def _propose(s, **kw):
    args = {"name": "Bracket shape", "aim": AIM, "limits": LIMITS,
            "vary": [{"field": "base_size_mm", "from": 2, "to": 6}], "plan": "a map of 3, then up to 9 more",
            "budget": 12, "card_numbers": ["cells", "worst_shape"],
            "points": [{"commands": [{"op": "size", "where": ["all"], "size_mm": 2 + i}]} for i in range(3)], **kw}
    return T.propose_study(s, args)


# ------------------------------------------------------------------------------------------------- the study modes
def test_a_study_left_without_a_mode_looks_at_and_fixes_every_build(lead):
    got = _propose(says(lead.s, "find the best worst shape under 2 M cells"))
    st = lead.engine.studies[got["study"]]
    assert st["worker_mode"] == "fix"
    assert {b["mode"] for b in LEAD.study_meta(got["study"])["first_round"]} == {"fix"}
    rows = dict(lead.cards[-1]["rows"])
    assert rows["Workers"] == "Each build is looked at and its bad spots fixed"
    assert got["budget_words"] == "3 builds first, plus up to 9 more builds"
    assert "3 builds first, plus up to 9 more builds" in got["say"] and lead.s.t["must_say"]["spare"] == 9


def test_untouched_builds_need_the_users_own_words_and_the_card_says_the_bad_spots_stay(lead):
    s = says(lead.s, "find the best worst shape under 2 M cells")
    refused = _propose(s, worker_mode="as_set")
    assert "as_set_said" in refused["refused"] and not lead.engine.studies
    refused = _propose(s, worker_mode="as_set", as_set_said="build each one once, untouched")
    assert "user's own words" in refused["refused"] and not lead.engine.studies

    s = says(lead.s, "Compare base sizes 2 to 6 mm: build each one once, untouched, no fixing")
    got = _propose(s, worker_mode="as_set", as_set_said="build each one once, untouched")
    assert lead.engine.studies[got["study"]]["worker_mode"] == "as_set"
    assert dict(lead.cards[-1]["rows"])["Workers"] == ("As you asked: each build once, untouched; bad spots stay as "
                                                       "they are")
    assert "bad spots stay" in got["say"]


def test_a_point_cannot_build_untouched_in_a_study_that_fixes():
    with pytest.raises(LEAD.Refused, match="only for a study the user asked to be untouched"):
        LEAD.brief({"commands": [], "mode": "as_set"}, {"worker_mode": "fix"})
    assert LEAD.brief({"commands": []}, {"worker_mode": "fix"})["mode"] == "fix"
    assert LEAD.brief({"commands": []}, {})["mode"] == "fix"
    assert LEAD.brief({"commands": [], "mode": "as_set"}, {"worker_mode": "as_set"})["mode"] == "as_set"


def test_the_workers_words_say_look_and_fix_and_untouched_says_the_spots_stay():
    assert SW.MODE_WORDS["fix"].startswith("LOOK AND FIX") and "under the quality floor" in SW.MODE_WORDS["fix"]
    assert "they stay as they are" in SW.MODE_WORDS["as_set"]
    assert LEAD.MODES[0] == LEAD.DEFAULT_MODE == "fix"


# -------------------------------------------------------------------------------------------- the reply guard
@pytest.mark.parametrize("words", [
    "Two levels keep a few bad elements. I'll come back to those.",
    "I will fix them later.",
    "We'll revisit the fillet once the fine mesh is done.",
    "Let me get back to you on the slot.",
    "I'll look at the coarse mesh again after that.",
])
def test_a_later_action_of_the_leads_own_is_a_promise(words):
    assert LP.promises(words)


@pytest.mark.parametrize("words", [
    "A later build could fix them: one more build per level; say if you want it.",
    "I'll tell you when the round ends.",
    "Press Proceed on the card to start it.",
    "The fine mesh has 3 elements under the floor at the slot end.",
])
def test_plain_facts_and_offers_are_no_promise(words):
    assert LP.promises(words) == []


def test_a_promise_with_nothing_building_is_sent_back_once_then_taken_out(lead):
    s = says(lead.s, "how did the family go?")
    msg = "Every level has 0 under the floor except the fine one, 3 at the slot. I'll come back to those."
    got = LP.reply_check(s, msg)
    assert "nothing wakes you later" in got["refused"] and "one more build per level" in got["refused"]
    again = LP.reply_check(s, msg)
    assert again == {"message": "Every level has 0 under the floor except the fine one, 3 at the slot."}


def test_a_promise_while_a_round_is_building_with_builds_left_goes_as_it_is(lead):
    s = says(lead.s, "start it")
    got = _propose(s)
    lead.press(got["study"])
    assert LP.building_now(lead.sid) == {"name": "Bracket shape", "left": 9}
    assert LP.reply_check(says(lead.s, "and then?"), "I'll come back to the worst spot once the round is done.") \
        is None
    # every build of the budget used: a fix promised for later has no room
    lead.engine.studies[got["study"]]["budget"]["used"] = 12
    refused = LP.reply_check(says(lead.s, "and then?"), "I'll fix the fillet later.")
    assert "no builds are left" in refused["refused"]


def test_the_reply_must_say_the_builds_past_the_first_round(lead):
    s = says(lead.s, "coarse medium fine please")
    LP.must_say(s, "3 meshes at once, plus up to 3 more builds", spare=3)
    assert "say the budget in words" in LP.reply_check(s, "The family is on the card. Press Proceed.")["refused"]
    s = says(lead.s, "coarse medium fine please")
    LP.must_say(s, "3 meshes at once, plus up to 3 more builds", spare=3)
    assert LP.reply_check(s, "3 meshes, plus up to three more builds to put the same fix on every level.") is None
    # a worker never talks to the user
    s.role = "worker"
    assert LP.reply_check(s, "I'll come back to those.") is None


def test_the_engineers_reply_tool_runs_the_check(tmp_path, fake_ledger, monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session

    import meshpipeline.settings.providers as provcfg
    from meshpipeline.engineer import ws_registry as WS
    from meshpipeline.engineer.ports import Recorded, reply
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")
    assert "reply_check" in WS.HOOKS
    lead = Lead(fake_ledger, _Bare(), monkeypatch)       # (the engine port: no study of the part is building)
    try:
        eng = Recorded([reply(("reply", {"message": "The shape is fine. I'll come back to the holes later."})),
                        reply(("reply", {"message": "The shape is fine. One more build would refine the holes; say "
                                                    "if you want it."}))])
        s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
        out = asyncio.run(s.talk("how is it?"))
        assert out.messages[-1].endswith("say if you want it.")
        assert "I'll come back" not in " ".join(out.messages)
    finally:
        lead.close()


class _Bare:
    session_id = "s_bare"
    role = "lead"
    t: dict = {}


# ----------------------------------------------------------------------------------- the family: the same fix
@pytest.fixture
def env(monkeypatch, fake_ledger):
    e = S.install(monkeypatch, fake_ledger)
    SS.reset()
    e.study_store = SS.use_memory()
    SS.configure(pusher=lambda *a: None, hooks=lambda *a: None, starter=lambda **k: None,
                 owner=lambda sid: ("u1", None), history=lambda *a: None)
    monkeypatch.setattr(VS, "_studies", lambda: SS)
    monkeypatch.setattr(SW, "_store", lambda: e.objects)
    yield e
    SS.reset()


PLAN = [{"op": "size", "where": ["all"], "size_mm": 4.0}, {"op": "growth", "rate": 1.2}]
OPTIMISE = {"op": "optimise", "method": "netgen", "passes": 4}


def _local(mm):
    return {"op": "size", "where": ["F12"], "size_mm": mm}


def _deliver(env, study, build, extra=(), *, cells, under, worst):
    """The worker's delivered mesh: its brief's commands and what it added, kept as the worker keeps them."""
    brief = SS.worker_brief(study, build)["brief"]
    SW.keep_commands({"id": study}, build, brief["commands"], [*brief["commands"], *extra])
    env.build(build, facts={**S.CAR_FACTS, "cells": cells, "under_floor": under, "worst_shape": worst},
              files=S.CAR_FILES)


async def test_every_level_is_fixed_and_then_gets_the_same_fix(env):
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000)
    rows = dict(got["card"]["rows"])
    assert rows["Bad spots"] == "Each mesh looked at and fixed, the same fix on every level"
    assert got["spare"] == 3 and "plus up to 3 more builds (one per level)" in got["budget_words"]
    started = await VS.start_family(SID, got["study"])
    workers = env.study_store.rounds(got["study"])[0]["workers"]
    assert {w["brief"]["mode"] for w in workers} == {"fix"}
    assert all("every level gets the SAME fix" in w["brief"]["note"] for w in workers)
    b = started["builds"]
    # each level's worker fixed its own bad spots, differently: the coarse a shape pass, the medium a local size
    _deliver(env, got["study"], b["coarse"], [OPTIMISE], cells=380_000, under=0, worst=0.21)
    _deliver(env, got["study"], b["medium"], [_local(0.5)], cells=1_040_000, under=0, worst=0.24)
    _deliver(env, got["study"], b["fine"], [], cells=2_860_000, under=2, worst=0.07)
    said = await VS.family_facts(got["study"])
    assert "coarse: #" in said and "its fix: optimise netgen passes 4" in said and "2 under the quality floor" in said
    assert "not fixed the same way" in said and "Lacking part of it: coarse, medium, fine" in said
    assert "fix_family with roles ['coarse', 'medium', 'fine']" in said and "3 of the 3 build(s) left" in said

    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"])
    assert roles == ["coarse", "medium", "fine"]
    for brief, scale in zip(briefs, (1.4, 1.0, 1 / 1.4), strict=True):
        local = next(c for c in brief["commands"] if c["op"] == "size" and c["where"] == ["F12"])
        assert local["size_mm"] == pytest.approx(0.5 * scale, rel=1e-3), "the local size scales with its level"
        assert {k: v for k, v in next(c for c in brief["commands"] if c["op"] == "optimise").items()
                if k != "sources"} == OPTIMISE
        assert brief["mode"] == "fix" and "shared fix is already in your commands" in brief["note"]
    rnd = SS.start_round(got["study"], why="The same fix on every level.", briefs=briefs)
    new = [w.build for w in rnd.workers]
    await VS.family_fix_started(SID, got["study"], roles, new)
    for n, cells in zip(new, (390_000, 1_070_000, 2_940_000), strict=True):
        _deliver(env, got["study"], n, cells=cells, under=0, worst=0.22)
    said = await VS.family_facts(got["study"])
    assert "Every level carries the same fix" in said and "The ratio is met and the levels are comparable" in said
    assert "under the quality floor after" not in said
    sent = await VS.study_ended(got["study"])
    done = dict(sent[0][1]["rows"])
    assert "0 under the floor" in done["Fine"] and "a shape pass" in done["Same fix"]
    assert "a finer size" in done["Same fix"] and "F12" not in done["Same fix"]


async def test_with_too_few_builds_left_the_lead_says_what_it_would_take(env):
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000)
    started = await VS.start_family(SID, got["study"])
    b = started["builds"]
    _deliver(env, got["study"], b["coarse"], [OPTIMISE], cells=380_000, under=0, worst=0.21)
    _deliver(env, got["study"], b["medium"], [], cells=1_040_000, under=1, worst=0.08)
    _deliver(env, got["study"], b["fine"], [], cells=2_860_000, under=3, worst=0.06)
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    members = await VS._members(SID, pay)
    table = VS.family_table(members, 3)
    fixes = VS.level_fixes(got["study"], pay, members)
    lines = " ".join(VS._fix_lines(pay, table, fixes, [], 1))
    assert "Only 1 build(s) are left" in lines and "one more build per level" in lines
    assert "medium, fine would take 2" in lines and "Never promise to come back" in lines
    assert "medium 1, fine 3" in lines


async def test_a_family_the_user_asked_to_be_untouched_says_its_bad_spots_stay(env):
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000, mode="as_set")
    assert dict(got["card"]["rows"])["Bad spots"] == ("As you asked: each mesh built once, bad spots stay as they "
                                                     "are")
    await VS.start_family(SID, got["study"])
    workers = env.study_store.rounds(got["study"])[0]["workers"]
    assert {w["brief"]["mode"] for w in workers} == {"as_set"} and SS.get_study(got["study"]).worker_mode == "as_set"
    assert all("Change nothing else" in w["brief"]["note"] for w in workers)
    with pytest.raises(VS.VersionError, match="fix .the default. or as_set"):
        await VS.propose_family(SID, ratio=1.4, commands=PLAN, cells=1_000_000, mode="free")


async def test_a_familys_commands_written_as_tool_calls_are_read_and_an_unreadable_one_is_refused(env):
    """Lab run 19 Dec: Opus wrote the family's commands as tool calls twice and was told only "give the commands"."""
    for written in ([{"tool": "set_size", "args": {"where": ["all"], "size_mm": 2.5}}],
                    [{"cmd": "set_size", "where": ["all"], "size_mm": 2.5}]):
        got = await VS.propose_family(SID, ratio=1.3, commands=written, cells=50_000)
        assert dict(got["card"]["rows"])["Medium"].startswith("2.5 mm")
    with pytest.raises(VS.VersionError, match="never as a tool call"):
        await VS.propose_family(SID, ratio=1.3, commands=[{"where": ["all"], "size_mm": 2.5}], cells=50_000)


async def test_a_delivered_base_level_is_rebuilt_only_to_take_the_shared_fix(env):
    env.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    base = [{"op": "size", "mm": 4.0}, {"op": "count_target", "elements": 3_000_000}]
    got = await VS.propose_family(SID, base_build=14, ratio=1.3, commands=base, name="Wing")
    started = await VS.start_family(SID, got["study"])
    b = started["builds"]
    _deliver(env, got["study"], b["coarse"], cells=1_550_000, under=0, worst=0.2)
    _deliver(env, got["study"], b["fine"], cells=7_470_000, under=0, worst=0.2)
    with pytest.raises(VS.VersionError, match="as it is"):
        await VS.family_fix_briefs(SID, got["study"], ["medium"])          # no fix to share: the base stays
    _deliver(env, got["study"], b["fine"], [OPTIMISE], cells=7_470_000, under=0, worst=0.2)
    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["medium", "coarse"])
    assert roles == ["medium", "coarse"] and all(any(c["op"] == "optimise" for c in x["commands"]) for x in briefs)
    assert "build #14 again with the family's shared fix" in briefs[0]["note"]


def test_a_levels_fix_reads_in_the_familys_own_sizes_and_a_rework_never_travels():
    base = VS.scaled_commands(PLAN, 1.4, "")
    delivered = [*base, _local(0.7), {"op": "rework", "base": "b1", "tool": "improve_quality"}]
    got = VS.level_fix(base, delivered, 1.4)
    assert got["own_rework"] is True
    assert got["fix"] == [_local(pytest.approx(0.5))]
    shared = VS.shared_fix([[_local(0.5)], [_local(0.4), OPTIMISE]])
    assert _local(0.4) in shared and OPTIMISE in shared and len(shared) == 2, "a size takes the smaller of two"
    assert VS.with_fix(PLAN, [_local(0.4)])[-1] == _local(0.4)


def test_two_merges_of_different_faces_are_two_settings_and_both_go_on_every_level():
    """Lab run 19 Dec (shaft coupler): every level merged F9+F10 and F11+F12; the shared fix kept only F11+F12."""
    base = [{"op": "size", "where": ["all"], "size_mm": 0.35}]
    merges = [{"op": "mesh_faces_as_one", "faces": ["F9", "F10"]}, {"op": "mesh_faces_as_one", "faces": ["F12", "F11"]}]
    got = VS.level_fix(base, [*base, *merges, {"op": "optimise", "method": "netgen"}])["fix"]
    assert {tuple(sorted(c.get("faces") or [])) for c in got} == {("F10", "F9"), ("F11", "F12"), ()}
    shared = VS.shared_fix([got, VS.level_fix(base, [*base, *merges])["fix"]])
    assert sorted(tuple(sorted(c["faces"])) for c in shared if c["op"] == "mesh_faces_as_one") == \
        [("F10", "F9"), ("F11", "F12")]
    assert [c for c in VS.with_fix(base + merges[:1], shared) if c["op"] == "mesh_faces_as_one"] == \
        [c for c in shared if c["op"] == "mesh_faces_as_one"]


def test_the_cards_same_fix_row_is_plain_words_and_opus_gets_the_places():
    """Lab run 19 Dec: the card read "mesh faces as one · mesh faces as one · optimise · size size 0.039 mm at {...}"."""
    fix = [{"op": "mesh_faces_as_one", "faces": ["F9", "F10"]}, {"op": "mesh_faces_as_one", "faces": ["F11", "F12"]},
           {"op": "optimise", "method": "netgen"},
           {"op": "size", "where": [{"sphere": [0.07, 1.5, 7.9, 0.2]}, {"sphere": [0.07, -1.5, 7.9, 0.2]}],
            "size_mm": 0.039}]
    assert VS.fix_card_words(fix) == ("faces meshed as one at 2 places · a shape pass · "
                                      "a finer size of 0.039 mm at 2 places")
    said = VS.fix_words(fix)
    assert "F9, F10" in said and "optimise netgen" in said and "size 0.039 mm at within 0.2 mm of (0.07, 1.5, 7.9)" in said
    assert "size size" not in said


@pytest.mark.parametrize("written", [
    {"tool": "set_size", "where": ["all"], "size_mm": 2.0},
    {"tool": "set_size", "args": {"where": ["all"], "size_mm": 2.0}},
    {"cmd": "size", "where": ["all"], "size_mm": 2.0},
    {"function": {"name": "set_size", "arguments": "{\"where\": [\"all\"], \"size_mm\": 2.0}"}},
    {"op": "size", "where": ["all"], "size_mm": 2.0},
])
def test_a_study_points_commands_reach_the_worker_as_the_engineers_commands(written):
    """Lab study run 19 Dec: {"tool": "set_size", ...} reached the worker as a command with no op ("not carried out
    (op None)"), so every build was made at the engine's defaults."""
    got = LEAD.brief({"commands": [written, {"tool": "set_growth", "rate": 1.37},
                                   {"tool": "set_automatic_refinement", "on": True}]}, {"worker_mode": "fix"})
    assert got["commands"] == [{"op": "size", "where": ["all"], "size_mm": 2.0}, {"op": "growth", "rate": 1.37},
                               {"op": "auto_refinement", "on": True}]


def test_a_point_command_that_cant_be_read_is_refused_never_built_at_the_defaults():
    with pytest.raises(LEAD.Refused, match="could not be read"):
        LEAD.brief({"commands": [{"where": ["all"], "size_mm": 2.0}]}, {"worker_mode": "fix"})
    with pytest.raises(LEAD.Refused, match="could not be read"):
        LEAD.brief({"commands": [{"tool": "make_it_nice"}]}, {"worker_mode": "fix"})
    # a group's own "name" is never read as a tool's
    from meshpipeline.application import build_commands as BC
    assert BC.as_command({"name": "inlet", "faces": ["F3"]}) is None


def test_the_point_tools_say_the_command_shape():
    from meshpipeline.engineer import ws_registry as WS
    WS.load_all()
    for name in ("propose_study", "study_round", "propose_family"):
        spec = next(t for t in WS.tools("lead") if t["function"]["name"] == name)
        text = json.dumps(spec)
        assert '"required": ["op"]' in text, name


def test_a_family_level_scales_the_meshers_automatic_sizes_too():
    """Lab plate 19 Dec: automatic refinement sized the 5 mm faces at 2.5 mm on the coarse level (base 2.99 mm) and not
    on the medium (base 2.3 mm), so the coarse came out with more cells than the medium."""
    cmds = [{"op": "size", "where": ["all"], "size_mm": 2.3}]
    coarse = VS.level_scaled(VS.scaled_commands(cmds, 1.3, "x"), 1.3, "x")
    assert coarse[0]["op"] == "auto_refinement" and coarse[0]["level_scale"] == 1.3 and coarse[0]["on"] is True
    assert VS.level_scaled(cmds, 1.0, "x") == cmds                       # the reference level is as it is
    assert VS.level_scaled(cmds, 1.3, "x", engine="hexcore") == cmds     # another engine reads its own way
    assert VS.level_scaled(cmds, 1.3, "x", dims=2) == cmds               # a shell takes no set_* commands
    # a level's own fix never counts the family's own level scale
    got = VS.level_fix(VS.scaled_commands(cmds, 1.3, ""), coarse, 1.3)
    assert not [c for c in got["fix"] if c.get("level_scale")]


def test_the_gmsh_sizer_divides_its_automatic_counts_by_the_level_scale():
    from meshpipeline.engineer import gmsh_sizes as GS
    src = open(GS.__file__, encoding="utf-8").read()
    assert "self.ppc, self.through = self.ppc / level_scale, self.through / level_scale" in src


def test_a_familys_cell_ceiling_follows_the_count_its_ratio_asks(env):
    """Lab block 19 Dec: the fine level resized to keep 1.3 needed about 10,300 cells, the study still held builds to
    the card's 7,690, so its clean fix was not kept and the step stayed at 1.20."""
    def make(**kw):
        st = SS.create_study(SID, kind="family", name="Block family v1", aim=None, limits=[], vary=[],
                             worker_mode="fix", plan="", budget_builds=6, card_numbers=["cells"], **kw)
        return str(st["id"] if isinstance(st, dict) else st.id)
    sid = make(user_cells=7_690)
    SS.raise_cell_ceiling(sid, 12_900)
    assert SS.study_record(sid)["user_cells"] == 12_900
    SS.raise_cell_ceiling(sid, 9_000)
    assert SS.study_record(sid)["user_cells"] == 12_900, "never lowered"
    pid = make()
    SS.raise_cell_ceiling(pid, 12_900)
    assert SS.study_record(pid)["user_cells"] is None, "no count of its own: the policy ceiling stands"


def test_a_fix_read_back_at_another_level_is_the_same_fix_whatever_its_number_type():
    """Lab block 19 Dec: every level carried the shared fix, but the medium's face size 3 and the coarse's 3.0 (read back
    through its scale) were two fixes, so Opus told the user two levels lacked it and offered two more builds."""
    med = {"op": "size", "where": ["F2", "F4"], "size_mm": 3}
    coarse = {"op": "size", "where": ["F2", "F4"], "size_mm": 3.89019 / 1.29673}
    assert VS._rounded(med) == VS._rounded(coarse)
    assert VS._rounded({"op": "small_features", "merge": True}) != VS._rounded({"op": "small_features", "merge": 1})


# ------------------------------------------------------------------ a worker's builds keep their fix and their size
def _keeper(role="worker", mode="fix"):
    from types import SimpleNamespace

    from meshpipeline.engineer.session import EngineerSession as E
    lines = [{"id": "A1", "says": "no more than 8,788 elements", "kind": "asked", "measure": {"what": "element_count"},
              "at_most": 8788},
             {"id": "A3", "says": "grading", "kind": "needed", "measure": {"what": "growth", "stat": "max"}},
             {"id": "floor", "says": "scaled Jacobian at least 0.1", "measure": {"what": "min_quality"},
              "at_least": 0.1, "kind": "quality", "product_floor": True}]
    first = {"numbers": {"elements": 11_898, "quality": {"under_limit": 38}}, "health": {"inverted": 0.0}}
    k = SimpleNamespace(role=role, brief={"mode": mode}, s={"builds": {"b1": first}},
                        t={"best": "b1", "lines": lines,
                           "best_scores": {"A1": 0.354, "A3": 0.111, "floor": 0.9727, "product_check": 0.9727}})
    k._nearer_plan = lambda scores, measured: False
    k._worker_fix_gains = lambda rec, scores: E._worker_fix_gains(k, rec, scores)
    k._off_family_step = lambda rec: E._off_family_step(k, rec)
    return k, lambda rec, scores: E._keep_or_undo(k, "b3", rec, scores, {})


@pytest.mark.parametrize(("role", "mode", "cells", "kept"), [
    ("worker", "fix", 12_562, True),            # the lab block's fine level: its fix is kept
    ("worker", "as_set", 12_562, False),        # untouched builds: nothing to fix
    ("lead", "fix", 12_562, False),             # the chat's own rule stays as it was
    ("worker", "fix", 16_000, False),           # a fix may add at most a quarter more cells
])
def test_a_workers_fix_of_its_bad_spots_is_kept_though_its_count_grew(role, mode, cells, kept):
    """Lab block 19 Dec: the fine level's fix took 38 elements under the floor to 22 and its worst shape 0.003 -> 0.030;
    its count line (from the brief's ceiling, already missed) grew, so the first try was delivered."""
    k, keep = _keeper(role, mode)
    rec = {"numbers": {"elements": cells, "quality": {"under_limit": 22}}, "health": {"inverted": 0.0}}
    got = keep(rec, {"A1": 0.429, "A3": 0.0, "floor": 0.698, "product_check": 0.698})
    assert got is kept and (k.t["best"] == "b3") is kept


def test_fewer_elements_under_the_floor_is_the_gain_though_the_worst_reads_lower():
    """Plate study 19 Dec: a fix took 37 elements under the floor to 3 while its worst went 0.0078 -> 0.0047."""
    k, keep = _keeper()
    rec = {"numbers": {"elements": 12_000, "quality": {"under_limit": 3}}, "health": {"inverted": 0.0}}
    assert keep(rec, {"A1": 0.36, "A3": 0.111, "floor": 0.9953, "product_check": 0.9953}) is True
    k, keep = _keeper()
    more = {"numbers": {"elements": 12_000, "quality": {"under_limit": 40}}, "health": {"inverted": 0.0}}
    assert k._worker_fix_gains(more, {"A1": 0.36, "A3": 0.111, "floor": 0.5, "product_check": 0.5}) is False, \
        "more under the floor is never a worker fix gain"


def test_a_workers_fix_that_loses_elsewhere_is_not_kept():
    k, keep = _keeper()
    rec = {"numbers": {"elements": 12_562, "quality": {"under_limit": 38}}, "health": {"inverted": 0.0}}
    assert keep(rec, {"A1": 0.429, "A3": 0.5, "floor": 0.698, "product_check": 0.698}) is False
    assert keep(rec, {"A1": 0.354, "A3": 0.111, "floor": 0.9727, "product_check": 0.9727}) is False   # no gain


def test_a_study_build_says_the_size_it_was_built_at():
    by_part = SW.facts_of_record({"controls": [{"op": "size", "where": ["P1"], "size_mm": 6.0},
                                               {"op": "size", "where": ["F9"], "size_mm": 2.0}]}, [])
    assert by_part["facts"]["base_size_mm"] == 6.0
    whole = SW.facts_of_record({"controls": [{"op": "size", "where": ["all"], "size_mm": 9.0},
                                             {"op": "size", "where": ["P1"], "size_mm": 12.0}]}, [])
    assert whole["facts"]["base_size_mm"] == 9.0, "a whole-part size is the base size"
    assert "base_size_mm" not in SW.facts_of_record({"controls": [{"op": "size", "where": ["F9"], "size_mm": 2}]},
                                                    [])["facts"]


def test_the_lead_is_told_when_a_rounds_builds_came_out_the_same_mesh():
    """Plate study 19 Dec: 6, 9 and 12 mm gave one 2,064-cell mesh three times (automatic refinement at half the
    wall, finer than every size asked)."""
    def b(n, size, cells=2_064, median=3.013):
        return {"number": n, "facts": {"base_size_mm": size, "cells": cells, "size_median_mm": median}}
    got = LEAD.same_mesh_words([b(1, 6.0), b(2, 9.0, 2_065, 3.012), b(3, 12.0, 2_064, 3.012), b(4, 2.0, 9_000, 1.8)])
    assert len(got) == 1 and "#2, #3" in got[0] and "9, 12 mm" in got[0] and "auto_refinement" in got[0]
    assert LEAD.same_mesh_words([b(1, 6.0, 411, 5.4), b(2, 9.0, 283, 6.3)]) == []


async def test_bad_spots_no_worker_cleared_are_fixed_by_the_lead_never_ended_with_builds_left(env):
    """Lab plate 19 Dec: the sliver merge crashed gmsh on every level, no worker found a fix, and the family was told
    to end - it ended with 31-49 elements under the floor on each level and 3 approved builds unused."""
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Plate", cells=3_000)
    b = (await VS.start_family(SID, got["study"]))["builds"]
    for role, cells, under in (("coarse", 1_400, 31), ("medium", 3_000, 37), ("fine", 6_600, 49)):
        _deliver(env, got["study"], b[role], [], cells=cells, under=under, worst=0.006)
    said = await VS.family_facts(got["study"])
    assert "End the family" not in said and "fix_family with roles ['coarse', 'medium', 'fine'] and `fix`" in said
    assert "Never ask the user's leave" in said
    sliver = {"tool": "set_mesh_faces_as_one", "faces": ["F6", "F3"]}           # (a tool call is read too)
    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"],
                                               [sliver, _local(0.5), {"op": "engine", "engine": "netgen"}])
    assert roles == ["coarse", "medium", "fine"]
    for brief, scale in zip(briefs, (1.3, 1.0, 1 / 1.3), strict=True):
        ops = [c["op"] for c in brief["commands"]]
        assert "mesh_faces_as_one" in ops, "the lead's fix goes on every level"
        local = next(c for c in brief["commands"] if c["op"] == "size" and c["where"] == ["F12"])
        assert local["size_mm"] == pytest.approx(0.5 * scale, rel=0.05), "in the medium's sizes, scaled per level"
        assert not any(c["op"] == "engine" and c.get("engine") == "netgen" for c in brief["commands"])
    with pytest.raises(VS.VersionError, match="could not be read"):
        await VS.family_fix_briefs(SID, got["study"], ["fine"], [{"faces": ["F6"]}])


async def test_the_lead_takes_a_fix_out_of_the_shared_fix_and_no_level_brings_it_back(env):
    """Lab shaft 19 Dec: the coarse level's worker set a finer size on the end chamfers; it joined the shared fix, went on
    every level, and the lead had no way to take it off."""
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Shaft", cells=8_000)
    b = (await VS.start_family(SID, got["study"]))["builds"]
    chamfer = {"op": "size", "where": ["F3"], "size_mm": 0.4}
    _deliver(env, got["study"], b["coarse"], [chamfer, OPTIMISE], cells=3_680, under=0, worst=0.2)
    _deliver(env, got["study"], b["medium"], [], cells=8_000, under=0, worst=0.2)
    _deliver(env, got["study"], b["fine"], [], cells=17_600, under=0, worst=0.2)
    test_notes: list[str] = []
    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"],
                                               remove=[{"op": "size", "where": ["F3"]}], notes=test_notes)
    for brief in briefs:
        assert not any(c["op"] == "size" and c.get("where") == ["F3"] for c in brief["commands"]), "taken off"
        assert any(c["op"] == "optimise" for c in brief["commands"]), "the rest of the shared fix stays"
    assert any("The shared fix is now: optimise" in n for n in test_notes)
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    assert pay["dropped_fix"] and not any(c.get("where") == ["F3"] for c in pay["shared_fix"])
    # the coarse worker's own commands still hold the chamfer size: the next round does not bring it back
    again, _ = await VS.family_fix_briefs(SID, got["study"], ["medium"])
    assert not any(c["op"] == "size" and c.get("where") == ["F3"] for c in again[0]["commands"])
    said = await VS.family_facts(got["study"])
    assert "Lacking part of it: coarse" not in said
    # the lead may put it back with its own fix
    back, _ = await VS.family_fix_briefs(SID, got["study"], ["medium"], [{"op": "size", "where": ["F3"], "size_mm": 0.5}])
    assert any(c["op"] == "size" and c.get("where") == ["F3"] for c in back[0]["commands"])
    # a name that matches nothing is refused with what the shared fix holds
    with pytest.raises(VS.VersionError, match="it holds: .*optimise"):
        await VS.family_fix_briefs(SID, got["study"], ["fine"], remove=[{"op": "size", "where": ["F99"]}])
