# Responsibility: Verify the lead against package 04's REAL study engine (application/study_service.py on its memory
#   store, study_workers.run_worker with a fake runner in place of the worker's Opus turn) and the real worker tool
#   report_to_lead, not stand-ins: the card, Proceed, a round's builds recorded by the engine, the engine's own
#   study_round_done hook waking the lead through the real registry, the round's facts carrying each worker's
#   report_to_lead summary and kept pictures, the best ended through the engine's Best contract; and the swarm's trial
#   brief as the engine stores it, taken by 04's as_worker_record onto its base build (rework_of).
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import study_workers as SW  # noqa: E402
from meshpipeline.engineer.ws_tools import region_swarm as RT  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402
from meshpipeline.engineer.ws_tools import worker as WT  # noqa: E402

from .test_study_lead_fakes import Lead, check, says  # noqa: E402

LIMITS = [{"field": "cells", "op": "<=", "value": 20_000_000}, {"field": "worst_shape", "op": ">=", "value": 0.1}]
AIM = {"field": "worst_shape", "better": "high", "tolerance": 0.01}


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 18, 9, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


class _Store:
    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type):
        self.held[object_key] = local_path.read_bytes()

    def get_bytes(self, *, object_key):
        return self.held[object_key]


@pytest.fixture
def real(fake_ledger, fake_session, monkeypatch, tmp_path):
    """The lead on 04's engine. `outcome[build]` is what that worker's turn delivers; `run(round)` runs every worker
    the engine handed to its queue, each one calling the real report_to_lead first and keeping its whole record and
    every picture under the study as the engineer runner does (application/worker_records)."""
    from meshpipeline.application import worker_records as WR
    from meshpipeline.contracts import object_storage as OS
    store = _Store()
    monkeypatch.setattr(OS, "get_object_store", lambda: store)
    SS.reset()
    lead = Lead(fake_ledger, fake_session(), monkeypatch)       # (catches chat_push.publish_event: cards + pushes)
    started: list[tuple[str, int]] = []
    SS.use_memory()
    SS.configure(ledger=fake_ledger, starter=lambda study_id, build: started.append((study_id, build)),
                 owner=lambda sid: ("u1", None), history=lambda engine, purpose: {"p90_s": 300, "n": 20},
                 pool=16, clock=Clock())          # pusher and hooks: None - the real chat_push and ws_registry
    lead.LEAD.set_ports(engine=SS)
    outcome: dict[int, dict[str, Any]] = {}

    def runner(*, study, build, round_n, brief, doing):
        doing("Building the mesh", step=2, of=4)
        got = dict(outcome.get(build) or {})
        worker = fake_session(role="worker", session_id=f"w{build}", brief={"study_id": study["id"], "build": build})
        if got.get("status") != "not_delivered":
            said = WT.report_to_lead(worker, {"summary": got.pop("report", f"Build {build} done."),
                                              "found": [f"#{build}: slivers at the flap root F12"],
                                              "fixed": [f"#{build}: F12 improve_quality"],
                                              "left": [f"#{build}: a size jump at F3"],
                                              "pictures": [{"look": "L1", "caption": "Flap root, coloured by shape"}]})
            assert said["kept"] is True
            here = tmp_path / f"w{build}"
            (here / "pictures").mkdir(parents=True)
            for name in ("L1.png", "L2_1.png", "L2_2.png"):
                (here / "pictures" / name).write_bytes(b"png")
            looks = {"L1": {"tool": "look_picture", "args": {}}, "L2": {"tool": "look_bad_elements", "args": {}}}
            report = SS.worker_report_of(study["id"], build)
            kept = WR.keep_all_pictures(here, study, build, looks, report.get("pictures"))
            got.setdefault("pictures", WR.build_pictures(kept))
            WR.keep_record({"delivered": "b1", "report_to_lead": report, "pictures": kept,
                            "bad_spots": {"spots": [{"id": "S1", "kind": "worst element", "label": ["F12"]}]},
                            "tries": [{"id": "b1", "kept": True, "worst_shape": got["facts"]["worst_shape"]}]},
                           study, build)
        return got
    old = SW.use_runner(runner)

    def run() -> list[int]:
        done = []
        while started:
            study_id, build = started.pop(0)
            SW.run_worker(study_id, build)
            done.append(build)
        return done
    lead.run, lead.outcome = run, outcome
    yield lead
    SW.use_runner(old)
    SS.reset()
    lead.close()


def _ok(cells, shape, report=None):
    return {"status": "passed", "facts": {"cells": cells, "worst_shape": shape, "base_size_mm": 4},
            **({"report": report} if report else {})}


def test_a_study_runs_on_the_real_engine_from_card_to_best(real):
    s = real.s
    got = T.propose_study(s, {"name": "Best shape under 20 M", "aim": AIM, "limits": LIMITS,
                              "vary": [{"field": "base_size_mm", "from": 2, "to": 8}], "worker_mode": "fix",
                              "plan": "a map of 3, then refine", "budget": 6, "card_numbers": ["cells", "worst_shape"],
                              "points": [{"commands": [{"op": "size", "where": "all", "size_mm": m}],
                                          "note": f"size {m}"} for m in (2, 4, 8)]})
    sid = got["study"]
    card = real.cards[-1]
    assert card["title"].startswith("Study · ") and card["buttons"] == ["proceed"]
    assert SS.get_study(sid).status == "waiting_proceed"
    assert "Proceed" in T.study_round(says(s, "go"), {"why": "map", "points": [{"commands": []}]})["refused"]
    a, b, c = real.press(sid)["builds"]
    assert SS.get_study(sid).status == "running"
    assert [x["round"] for x in real.cards if x.get("round")] == [1]
    real.outcome.update({a: _ok(4_000_000, 0.05, "Slivers at the flap root: worst shape 0.05."),
                         b: _ok(3_400_000, 0.23, "Passed at 3.4 M cells; slivers gone at the flap root."),
                         c: {"status": "not_delivered", "reason": "Layers collapsed at the trailing edge."}})
    real.woken.clear()
    assert real.run() == [a, b, c]
    # 04's engine fired study_round_done once, through the real registry, and the lead was woken once
    assert len(real.woken) == 1 and "round 1" in real.woken[0][1]
    ctx = real.LEAD.turn_context(says(s, real.woken[0][1]))
    assert f"#{b} Passed · cells 3.4 M · worst shape 0.23 · passes every check" in ctx
    assert "slivers gone at the flap root" in ctx                         # the worker's own report_to_lead summary
    # EVERYTHING EACH WORKER FOUND (18 Dec): its found / fixed / left, its spots, its tries, every picture by name,
    # and the call that opens any of it
    for n in (a, b):
        assert f"the worker says it found: #{n}: slivers at the flap root F12" in ctx
        assert f"the worker says it fixed: #{n}: F12 improve_quality" in ctx
        assert f"the worker says it left: #{n}: a size jump at F3" in ctx
        assert f"look_worker(build={n}) opens it" in ctx
    assert "3 pictures: L1.png (Flap root, coloured by shape), L2_1.png … L2_2.png (2: L2 bad-element close-up)" in ctx
    assert "S1 · worst element · at F12" in ctx
    assert f"no full record was kept for #{c}" in ctx
    assert f"#{c} Not delivered" in ctx and "Layers collapsed" in ctx
    assert f"Best so far by worst shape, among builds that pass every check: #{b} 0.23." in ctx
    assert "Budget: 3 of 6 builds used." in ctx
    assert f"#{a} Passed · cells 4.0 M" in ctx or f"#{a} Passed · cells 4 M" in ctx
    assert "misses the study's limit Worst shape ≥ 0.1" in ctx
    assert "Read every worker's results (look_worker opens any build's whole record and every picture" in ctx
    # the end goes through the engine's Best contract
    says(s, "study round")
    assert "does not pass every check" in T.end_study(s, {"best": a, "why": "x"})["refused"]
    real.woken.clear()
    ended = T.end_study(s, {"best": b, "why": "Highest worst shape inside every limit."})
    assert ended["best"]["build"] == b and ended["best"]["passes_every_check"] is True
    st = SS.get_study(sid)
    assert st.status == "ended" and st.best.build == b and st.best.value == 0.23
    # 04's end_study ran hook study_ended at once (no worker out): it does not wake a lead that ended the study
    # itself, and the phone notice goes once
    assert real.woken == []
    assert len(real.notices) == 1 and "has ended" in real.notices[0][1]


def test_the_swarm_trial_brief_is_taken_by_04s_worker_onto_its_base(real, tmp_path, monkeypatch):
    import io
    import tarfile

    from meshpipeline.artifact_keys import engineer_chat_key

    from .test_study_engine_rework import _base_folder
    s = real.s
    faces = [{"id": "F1", "box_mm": [0, 0, 0, 10, 10, 0], "neighbours": []},
             {"id": "F9", "box_mm": [300, 0, 0, 310, 10, 0], "neighbours": []}]
    buf = io.BytesIO()
    data = json.dumps({"faces": faces}).encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("scene/scene.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    real.store.data[engineer_chat_key(real.sid, "preread.tar.gz")] = buf.getvalue()
    base = real.add(facts={"cells": 3_000_000, "worst_shape": 0.05, "size_median_mm": 2.0},
                    checks=[check("Worst shape", "worst_shape", ">=", 0.1, 0.05)])
    plan = RT.plan_region_swarm(s, {"base": base, "card_numbers": ["worst_shape"], "regions": [
        {"name": "Flap root", "where": {"faces": ["F1"]}, "tool": "remesh_size", "args": {"size_mm": 1}},
        {"name": "Tip", "where": {"faces": ["F9"]}, "note": "squashed tets"}]})
    sid = plan["study"]
    assert SS.get_study(sid).kind == "region_swarm"
    t1, t2 = real.press(sid)["builds"]
    stored = SS.worker_brief(sid, t1)["brief"]
    assert stored["rework_of"] == base and stored["mode"] == "fix"
    assert stored["commands"][0]["base"] == f"#{base}"
    assert SW.rework_base(stored) == base and SW.rework_base(SS.worker_brief(sid, t2)["brief"]) == base
    # 04's worker takes this very brief onto the base build: every "#n" becomes that build's own id
    here = tmp_path / "w"
    (here / "scene").mkdir(parents=True)
    (here / "scene" / "scene.json").write_text("{}")
    (here / "session.json").write_text(json.dumps({"purpose": "fea", "engine": "gmsh", "builds": {}}))
    SW.as_worker_record(here, stored, "fea", (_base_folder(tmp_path), "b3"))
    rec = json.loads((here / "session.json").read_text())
    assert list(rec["builds"]) == ["b3"]
    assert [c["base"] for c in rec["controls"] if c.get("op") == "rework"][-1] == "b3"


def test_the_users_typed_cell_count_reaches_04s_cell_ceiling(real):
    args = {"name": "Big", "aim": AIM, "limits": LIMITS, "vary": [{"field": "base_size_mm", "from": 1, "to": 2}],
            "worker_mode": "as_set", "plan": "two builds", "budget": 2, "card_numbers": ["cells"],
            "points": [{"commands": []}]}
    plain = T.propose_study(real.s, args)["study"]
    typed = T.propose_study(real.s, {**args, "user_cells": 45_000_000})["study"]
    assert SS.study_record(plain)["user_cells"] is None
    assert SS.study_record(typed)["user_cells"] == 45_000_000
    assert SS.cell_ceiling(SS.study_record(typed)) >= 45_000_000 > SS.cell_ceiling(SS.study_record(plain))


def test_the_samplers_vary_hints_and_a_bad_shape_never_crash_the_card(real):
    vary = [{"field": "base_size_mm", "from": 2, "to": 9, "step": 0.5}, {"field": "growth", "from": 1.1, "to": 1.4,
                                                                         "log": True}]
    assert len(T.look_sample_points(real.s, {"n": 4, "vary": vary})["points"]) == 4
    args = {"name": "Map", "aim": {**AIM, "why": "x"}, "limits": [{**LIMITS[0], "name": "Cells"}], "vary": vary,
            "worker_mode": "as_set", "plan": "a map of 4", "budget": 4, "card_numbers": ["cells"],
            "points": [{"commands": []}]}
    sid = T.propose_study(real.s, args)["study"]                 # the same vary list the sampler took
    assert [v.model_dump(by_alias=True) for v in SS.get_study(sid).vary] == [
        {"field": "base_size_mm", "from": 2, "to": 9}, {"field": "growth", "from": 1.1, "to": 1.4}]
    bad = T.propose_study(real.s, {**args, "limits": [{"field": "cells", "op": "about", "value": 5}]})
    assert "refused" in bad and "Traceback" not in bad["refused"]
