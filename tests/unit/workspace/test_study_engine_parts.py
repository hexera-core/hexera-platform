# Responsibility: Verify the study engine's pieces that need no study: the 0029 revision's chain and its values against
#   the contract, the queue route, a worker's own record and first words from its brief, a build's facts from the
#   engineer's record (a key not measured is absent), the cell cap, and the worker's tool and stop hook.
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any, get_args

import pytest

from meshpipeline.settings import study as cfg

REPO = Path(__file__).resolve().parents[3]
REVISION = (REPO / "alembic" / "versions" / "0029_studies.py").read_text()


def _constants() -> dict[str, Any]:
    out = {}
    for n in ast.parse(REVISION).body:
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            try:
                out[n.targets[0].id] = ast.literal_eval(n.value)
            except ValueError:
                continue
    return out


# ------------------------------------------------------------------------------------------------------------ 0029
def test_the_revision_extends_the_chain_after_the_ledger():
    c = _constants()
    assert c["revision"] == "0029_studies" and c["down_revision"] == "0028_part_builds"
    assert c["STUDIES"] == "studies" and c["ROUNDS"] == "study_rounds"


def test_the_revision_s_values_match_the_contract_and_the_store():
    ws = pytest.importorskip("meshpipeline.contracts.workspace")
    from meshpipeline.application.study_store import STATUSES
    c = _constants()
    assert tuple(c["KINDS"]) == get_args(ws.StudyKind) == cfg.STUDY_KINDS
    assert tuple(c["STATUSES"]) == get_args(ws.StudyStatus) == STATUSES
    assert tuple(c["MODES"]) == get_args(ws.WorkerMode) == cfg.WORKER_MODES


def test_the_upgrade_touches_no_existing_row():
    up = REVISION[REVISION.index("def upgrade"):REVISION.index("def downgrade")]
    for unwanted in ("UPDATE ", "DELETE ", "alter_column", "drop_"):
        assert unwanted not in up


def test_the_store_s_tables_carry_every_column_of_the_revision():
    from meshpipeline.application.study_store import _tables
    studies, rounds = _tables()
    up = REVISION[REVISION.index("def upgrade"):REVISION.index("def downgrade")]
    for table, (start, end) in ((studies, ("op.create_table(\n        STUDIES", "op.create_index")),
                                (rounds, ("op.create_table(\n        ROUNDS", "def downgrade"))):
        body = REVISION[REVISION.index(start):]
        body = body[:body.index(end)] if end in body else body
        cols = set(__import__("re").findall(r'sa\.Column\("([a-z_]+)"', body))
        assert cols == {c.name for c in table.columns}, table.name
    assert "workers" in up


# ------------------------------------------------------------------------------------------------------------ queue
def test_the_worker_task_runs_on_the_study_queue():
    from meshpipeline.adapters.pipeline_execution.celery_app import celery_app
    assert celery_app.conf.task_routes[cfg.STUDY_TASK] == {"queue": cfg.STUDY_QUEUE}
    assert cfg.STUDY_QUEUE in celery_app.conf.task_queue_max_priority
    assert cfg.STUDY_POOL == 16


def test_the_fleet_runs_a_study_container_on_the_study_queue_alone():
    worker = REPO / "deploy" / "gcp" / "worker"
    note = (worker / "study_workers.md").read_text()
    assert "--queues study_workers" in note and "applied in startup.sh" in note
    startup = (worker / "startup.sh").read_text()
    start = startup.index("docker run -d --name hexera-study-worker ")
    block = startup[start:startup.index("\n\n", start)]
    assert f"--queues {cfg.STUDY_QUEUE} " in block and "geometry_checks" not in block
    assert '--concurrency "${STUDY_WORKER_SLOTS}"' in block and "--prefetch-multiplier 1" in block
    assert "--hostname study@%h" in block
    # the same image, settings, mounts, healthcheck and restart policy as the geometry container beside it
    for needle in ('"${WORKER_IMAGE}"', "--env-file /etc/hexera/worker.env", '"${HEALTH_FLAGS[@]}"',
                   "-v /var/lib/hexera/workspaces:/srv/workspaces", "-v /var/lib/hexera/data:/srv/data",
                   "--restart always", '--stop-timeout "${GEOMETRY_STOP_TIMEOUT}"'):
        assert needle in block, needle
    # the slots come from the template, default 4, and the template carries them
    assert "md study-worker-slots" in startup and "STUDY_WORKER_SLOTS=4" in startup
    fleet = (REPO / "deploy" / "gcp" / "scripts" / "create-worker-fleet.sh").read_text()
    assert '"study-worker-slots=${STUDY_WORKER_SLOTS}"' in fleet
    assert 'STUDY_WORKER_SLOTS="${STUDY_WORKER_SLOTS:-4}"' in fleet
    # stopped with the VM, and watched like the other two
    assert "hexera-study-worker" in (worker / "shutdown.sh").read_text()
    assert "hexera-study-worker:study:" in (worker / "watchdog.sh").read_text()


# ------------------------------------------------------------------------------------------------------------ worker
def test_a_worker_record_keeps_the_part_and_starts_from_the_brief_alone(tmp_path):
    from meshpipeline.application.study_workers import as_worker_record
    (tmp_path / "session.json").write_text(json.dumps({
        "purpose": "fea", "engine": "gmsh", "scene_from": {"file": "upload"}, "messages": [{"role": "user"}],
        "chat": [{"role": "user", "text": "hi"}], "controls": [{"id": "C9", "op": "size", "size_mm": 9}],
        "builds": {"b1": {}}, "delivered": "b1", "next_build": 2}))
    as_worker_record(tmp_path, {"commands": [{"op": "size", "where": "all", "size_mm": 4},
                                             {"op": "growth", "rate": 1.2}, {"op": "engine", "engine": "gmsh"}],
                                "engine": "gmsh"})
    s = json.loads((tmp_path / "session.json").read_text())
    assert s["scene_from"] == {"file": "upload"} and s["purpose"] == "fea"
    assert s["messages"] == [] and s["chat"] == [] and s["builds"] == {} and s["delivered"] is None
    assert [(c["id"], c["op"]) for c in s["controls"]] == [("C1", "size"), ("C2", "growth")]
    assert s["next_control"] == 3 and s["next_build"] == 1 and s["engine_as_asked"] is True


def test_a_worker_s_first_words_come_from_the_record():
    from meshpipeline.application.study_workers import brief_words
    words = brief_words({"name": "Best shape", "aim": {"field": "worst_shape", "better": "high"},
                         "limits": [{"field": "cells", "op": "<=", "value": 20000000}], "card_numbers": ["cells"]},
                        {"mode": "as_set", "note": "near #9", "cell_ceiling": 20000000, "held": []}, 7, 2)
    assert "build #7 of round 2" in words and "AS SET" in words and "20,000,000" in words
    assert "near #9" in words and "report_to_lead" in words and "Measure and report: cells." in words


def test_a_build_s_facts_come_from_the_engineer_s_record_and_leave_out_what_was_not_measured():
    from meshpipeline.application.study_workers import facts_of_record
    rec = {"engine": "gmsh", "seconds": 41.26, "elements": 120000,
           "controls": [{"op": "size", "where": ["all"], "size_mm": 4.0}, {"op": "size", "where": ["F3"], "size_mm": 1},
                        {"op": "growth", "rate": 1.2}],
           "numbers": {"elements": 120000, "nodes": 30000, "quality": {"min": 0.23, "under_limit": 0},
                       "size_mm": {"min": 0.4, "median": 3.1, "max": 38.0}, "under_floor": None}}
    got = facts_of_record(rec, [])
    assert got["facts"] == {"base_size_mm": 4.0, "growth": 1.2, "cells": 120000, "nodes": 30000,
                            "worst_shape": 0.23, "under_floor": 0, "size_min_mm": 0.4, "size_median_mm": 3.1,
                            "size_max_mm": 38.0}
    assert got["engine"] == "gmsh" and got["steps"][0]["seconds"] == 41.3
    assert facts_of_record({}, [])["facts"] == {}


def test_the_cell_cap_says_the_count_and_still_delivers():
    # NODE-1: a valid mesh past the ceiling is delivered with notes, its count said - never thrown away
    from meshpipeline.application.study_workers import held_to_ceiling
    out = held_to_ceiling({"status": "passed", "facts": {"cells": 21_000_000}}, 20_000_000)
    assert out["status"] == "notes" and "21,000,000 cells" in out["caveat"]
    assert out["facts"]["past_ceiling"] == 20_000_000 and out["facts"]["cells"] == 21_000_000
    under = {"status": "passed", "facts": {"cells": 19_000_000}}
    assert held_to_ceiling(under, 20_000_000) == under
    same = {"status": "not_delivered", "facts": {"cells": 21_000_000}, "reason": "x"}
    assert held_to_ceiling(same, 20_000_000) == same


# ------------------------------------------------------------------------------------------------------------ tool
@pytest.fixture
def registry(registry_snapshot):
    """The seam's registry with this package's worker module loaded; what it registers is undone after the test."""
    R = registry_snapshot
    R.load_all()
    import meshpipeline.engineer.ws_tools.worker as W
    yield W, R


class _Sess:
    def __init__(self, role="worker", brief=None):
        self.session_id, self.role, self.t, self.brief = "s~w3", role, {}, brief


def test_report_to_lead_is_a_worker_tool_and_keeps_the_report(registry, monkeypatch):
    W, R = registry
    entry = R.registered("report_to_lead")
    assert entry is not None and entry.roles == frozenset({"worker"}) and "act" in entry.lists
    assert "report_to_lead" in [t["function"]["name"] for t in R.tools("worker")]
    assert "report_to_lead" not in [t["function"]["name"] for t in R.tools("lead")]
    assert "STUDY WORKER" in R.prompt_text("worker") and "STUDY WORKER" not in R.prompt_text("lead")
    from meshpipeline.application import study_service as SS
    kept = []
    monkeypatch.setattr(SS, "worker_report", lambda *a, **k: kept.append((a, k)))
    # EVERYTHING FOR THE LEAD (18 Dec): no cap on the pictures; what it found, fixed and left kept as it wrote them
    got = W.report_to_lead(_Sess(brief={"study_id": "st_1", "build": 3}),
                           {"summary": "Built at 4 mm.\nWorst shape 0.23.",
                            "found": ["slivers at the flap root F12: worst shape 0.05", "  "],
                            "fixed": "F12: improve_quality, 0.05 -> 0.23", "left": [],
                            "pictures": [{"look": "L4", "caption": "flap root"}, "L5", {"look": "L6"}, "L7_2"]})
    assert got["kept"] and got["pictures"] == 4 and got["found"] == 1 and got["fixed"] == 1 and got["left"] == 0
    assert kept == [(("st_1", 3, "Built at 4 mm. Worst shape 0.23.",
                      [{"look": "L4", "caption": "flap root"}, {"look": "L5", "caption": ""},
                       {"look": "L6", "caption": ""}, {"look": "L7_2", "caption": ""}]),
                     {"found": ["slivers at the flap root F12: worst shape 0.05"],
                      "fixed": ["F12: improve_quality, 0.05 -> 0.23"], "left": []})]
    assert "refused" in W.report_to_lead(_Sess(role="lead"), {"summary": "x"})
    assert "refused" in W.report_to_lead(_Sess(brief={"study_id": "st_1", "build": 3}), {"summary": " "})


def test_a_worker_of_a_stopped_study_ends_its_turn(registry, monkeypatch):
    W, _R = registry
    from meshpipeline.application import study_service as SS
    monkeypatch.setattr(SS, "stopping", lambda sid: sid == "st_stop")
    assert W.stop_when_study_stops(_Sess(brief={"study_id": "st_stop", "build": 1})) is True
    assert W.stop_when_study_stops(_Sess(brief={"study_id": "st_go", "build": 1})) is False
    assert W.stop_when_study_stops(_Sess(role="lead", brief=None)) is False


def test_a_part_with_no_record_yet_gives_its_worker_a_fresh_one_on_its_purpose_s_engine(tmp_path):
    # lab run 1, 17 Dec: with no record the worker's session had no engine, and every worker stopped on it
    from meshpipeline.application.study_workers import as_worker_record
    from meshpipeline.engineer import catalog as CAT
    as_worker_record(tmp_path, {"commands": [{"op": "size", "where": ["all"], "size_mm": 4}]}, "fea")
    s = json.loads((tmp_path / "session.json").read_text())
    assert s["engine"] == CAT.default_engine("fea") and s["purpose"] == "fea"
    assert s["controls"] == [{"op": "size", "where": ["all"], "size_mm": 4, "id": "C1"}]


def test_the_queue_s_adapter_installs_the_study_engine_s_starter_and_the_engine_imports_no_adapter():
    from meshpipeline.adapters.pipeline_execution import celery as C
    from meshpipeline.application import study_service as SS
    held = SS._ports.starter
    try:
        C._install_study_starter()
        assert SS._ports.starter is C.start_study_worker
    finally:
        SS.configure(starter=held)
    src = (REPO / "src" / "meshpipeline" / "application" / "study_service.py").read_text()
    assert "meshpipeline.adapters" not in src
