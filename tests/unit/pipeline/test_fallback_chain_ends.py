"""The fallback chain ends with the best mesh it built (ENG-tmp3..7, docs/RULES.md).

A real run of 4 Dec on a defect-ridden external body: a sound 4.89 M-cell mesh refused for its wall-function layer was
dropped, a wrap rung rebuilt the same refusal, a third engine's builder ran the mesher ten times into the same size stop
and never ended, and its notes put tool and function names on screen. Each step of that is pinned here."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

import meshpipeline.agents.builder.settings as bcfg
from meshpipeline.contracts import narration as N
from meshpipeline.engines import size_brake as SB
from meshpipeline.engines.gates import GateCtx, GateSpec, refuse
from meshpipeline.pipeline import cfd_wrap as cw
from meshpipeline.pipeline import engine_fallback as lad
from meshpipeline.pipeline.executor import rest_deliverable


def _refused(**kw) -> dict:
    st = {"job_id": "j", "purpose": "external_cfd", "engine": "snappy", "engine_source": "suggested_confirmed",
          "executor_success": False, "retry_count": bcfg.MAX_BUILDER_RETRIES + 1,
          "executor_failed_gate": "wall_function_layer", "executor_failure_cause": "mesh_quality",
          "executor_failure_facts": {"under_jump_pct": 58.0, "first_m": 0.002672},
          "intake_patches": [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"}],
          "engine_ladder": {"approved": "bodyfit", "source": "suggested_confirmed",
                            "attempts": [{"attempt": 1, "engine": "bodyfit", "kind": "engine"},
                                         {"attempt": 2, "engine": "snappy", "kind": "engine"}]},
          "pipeline_deadline_epoch": time.time() + 10 * 3600}
    st.update(kw)
    return st


def test_the_purposes_read_as_their_flows():
    from meshpipeline.engines.capability import flow_of
    assert flow_of("external_cfd") == "external" and flow_of("internal_cfd") == "internal"


# ENG-tmp3: a rung runs only when what it changes bears on the refusal

def test_a_wall_layer_refusal_gets_no_wrap_on_any_flow():
    for purpose in ("external_cfd", "internal_cfd"):
        why = cw.why_not(_refused(purpose=purpose))
        assert "wall-layer check" in why and "a wrap changes nothing" in why, why
    # ...while a mesh that never came out still gets its wrap, as before
    other = _refused(executor_failed_gate="finalize", executor_failure_cause="engine_crashed",
                     executor_failure_facts={"fatal": ["open cells"], "meshers_started": 1})
    assert "wall-layer" not in cw.why_not(other)


def test_a_wall_layer_refusal_a_later_check_also_refused_still_gets_its_wrap():
    """fb3 lab, 4 Dec: the mesh refused for its wall layer missed 10% of the CAD too, so nothing was held - the wrap
    is the one way left to a mesh, and it runs."""
    st = _refused(executor_failure_facts={"under_jump_pct": 56.7, "first_m": 0.00267,
                                          "not_deliverable": {"gate": "cad_fidelity", "why": "10.4% not reached"}})
    assert "wall-layer" not in cw.why_not(st)


def test_on_the_wrap_an_external_wall_layer_refusal_moves_to_no_other_engine():
    on_wrap = {"tried": True, "engine": "snappy", "steps": ["snappy", "cfmesh", "gmsh"], "step": 0}
    assert not cw.next_step(_refused(cfd_wrap=on_wrap))
    # an internal flow's refusal still goes on to the engine that splits its wall cell (CFDREQ-27)
    assert cw.next_step(_refused(purpose="internal_cfd", cfd_wrap=on_wrap))


def test_the_degraded_step_never_runs_over_a_sound_mesh_held(monkeypatch):
    on_wrap = {"tried": True, "engine": "cfmesh", "steps": ["snappy", "cfmesh", "gmsh"], "step": 1}
    st = _refused(engine="cfmesh", executor_failed_gate="finalize", executor_failure_cause="engine_crashed",
                  executor_failure_facts={"meshers_started": 1}, cfd_wrap=on_wrap)
    monkeypatch.setattr(cw, "_holds_sound", lambda s: True)
    assert not cw.next_step(st)
    monkeypatch.setattr(cw, "_holds_sound", lambda s: False)
    assert cw.next_step(st)


# ENG-tmp4: a sound mesh refused twice on deliverable refusals is kept, with both said

def _gate(key: str, ok: bool, **facts) -> GateSpec:
    return GateSpec(key=key, check=lambda ctx: (True, "") if ok else (False, refuse(f"{key} said no", "mesh_quality",
                                                                                     **facts)))


def test_a_later_deliverable_refusal_keeps_the_mesh_with_its_concern(tmp_path):
    q = {"layer_coverage_basis": "height"}
    gates = (_gate("layer_stack", False, coverage_pct=41.0, layers=4), _gate("cad_fidelity", True))
    ok, key, _why, also = rest_deliverable(gates, GateCtx(workspace=tmp_path), q)
    assert ok and not key
    assert [c["gate"] for c in also] == ["layer_stack"]
    assert "41% of the wall" in also[0]["words"]


def test_a_later_refusal_that_is_not_deliverable_still_drops_it(tmp_path):
    gates = (_gate("layer_stack", False, coverage_pct=41.0, layers=4), _gate("patch_contract", False))
    ok, key, _why, also = rest_deliverable(gates, GateCtx(workspace=tmp_path), {})
    assert not ok and key == "patch_contract" and len(also) == 1


def test_no_later_refusal_keeps_it_with_nothing_more(tmp_path):
    ok, key, _why, also = rest_deliverable((_gate("cad_fidelity", True),), GateCtx(workspace=tmp_path), {})
    assert ok and not key and also == []


def test_the_wall_layer_refusal_is_one_a_sound_mesh_is_delivered_on():
    c = lad.deliverable_refusal("wall_function_layer", {}, {"under_jump_pct": 58.0})
    assert c is not None and "58% of the wall" in c["words"]
    assert "wall_function_layer" in lad.EXTERNAL_STAYS


# ENG-tmp5: the same failure, bounded

class _Pub:
    def __init__(self):
        self.notes: list[tuple[str, str]] = []

    async def anote(self, text, tone="info", op_id=""):
        self.notes.append((text, tone))


def _policy():
    from meshpipeline.agents.builder.loop_policy import BuilderLoopPolicy
    from meshpipeline.contracts.agent_loop import LoopLimits

    class _Exec:
        publish = _Pub()
    return BuilderLoopPolicy(engine="cfmesh", mode="initial", executor=_Exec(),
                             limits_=LoopLimits(max_rounds=60, total_timeout_s=3600.0, no_progress_threshold=4))


OVERSIZE = {"success": False, "oversize": {"stage": "from the octree", "cells": 1828785, "budget": 622895}}


def test_runs_stopped_the_same_way_end_the_attempt_after_a_warning():
    from meshpipeline.agents.builder.loop_policy import SAME_CAUSE_RUNS_MAX
    assert SAME_CAUSE_RUNS_MAX == 4
    p = _policy()
    for _ in range(SAME_CAUSE_RUNS_MAX - 1):
        assert p.repeat_stop("run_mesh", OVERSIZE) == ""
        assert p.repeat_stop("configure_mesh", {"success": True}) == ""   # a setting changed in between
    assert "One more stop like it ends this attempt" in (p._pending_note or "")
    said = p.repeat_stop("run_mesh", OVERSIZE)
    assert said.startswith("The mesher stopped the same way 4 times in a row") and "planned" in said
    assert not N.leaks(said)


def test_an_identical_run_is_left_to_the_no_progress_count():
    p = _policy()
    for _ in range(5):
        assert p.repeat_stop("run_mesh", OVERSIZE, identical=True) == ""


def test_another_cause_or_a_mesh_starts_the_count_again():
    p = _policy()
    for _ in range(3):
        p.repeat_stop("run_mesh", OVERSIZE)
    assert p.repeat_stop("run_mesh", {"success": False, "timed_out": True}) == ""
    assert p.repeat_stop("run_mesh", {"mesh_ok": True}) == ""
    assert p.repeat_stop("run_mesh", OVERSIZE) == "" and p.same_cause_runs == 1


def test_handing_in_nothing_twice_ends_the_attempt():
    p = _policy()
    assert p.repeat_stop("submit_mesh", {"success": False}) == ""
    assert "no mesh from this attempt" in p.repeat_stop("submit_mesh", {"success": False})


def test_the_loop_ends_on_the_fourth_same_stop_whatever_changed():
    from meshpipeline.agents.builder.executor import BuilderToolResult
    p = _policy()
    calls = iter(range(10))

    async def _run(tool, parsed, call_index=0):
        # each run with another setting (the model changed one between runs), each stopped the same way
        return BuilderToolResult(tool=tool, accepted=True, args={"try": next(calls)}, result=dict(OVERSIZE),
                                 content=json.dumps(OVERSIZE))
    p.executor.run = _run

    class _Inv:
        tool, parsed, call_index = "run_mesh", {}, 0
    outs = [asyncio.run(p.execute(_Inv())) for _ in range(4)]
    assert [o.ends_loop for o in outs] == [False, False, False, True]
    assert p.stopped_repeating and p.executor.publish.notes[-1][1] == "warn"


# ENG-tmp6: a model's words pass the same guard

NOTES_4_DEC = [
    "I checked for a deliverable and called `submit_mesh()`. No `mesh.msh` exists, and submission was rejected "
    "because no completed, validated `run_mesh()` result is available.\n\nThe remaining meshing attempts are blocked "
    "by cfMesh’s octree oversize guard before validation. The surface resolution is already constrained by thin "
    "geometry.",
    "Changed the strategy and reran cfMesh with a finer background (`max_cell_factor` increased from 3.831 to 12) "
    "while retaining one layer and the coarsest permitted wall request.\n\nThe run again stopped at the octree guard:"
    "\n\n- Octree: 1,828,785 cells\n- Guarded planned count: 622,895 cells\n- No `mesh.msh` was created",
    "Meshing pass 1 of 3 - Body-fitted hex-dominant snappyHexMesh for low-speed external flow",
]


@pytest.mark.parametrize("text", NOTES_4_DEC)
def test_no_tool_function_setting_or_file_name_reaches_the_user(text):
    said = N.model_note(text)
    for word in ("snappyHexMesh", "cfMesh", "submit_mesh", "run_mesh", "max_cell_factor", "mesh.msh", "guard", "`"):
        assert word not in said, (word, said)


def test_the_plain_sentences_of_a_note_are_kept():
    said = N.model_note(NOTES_4_DEC[1])
    assert "- Octree: 1,828,785 cells" in said
    assert N.model_note("Submitted.") == "Submitted."
    assert N.model_note("`submit_mesh()`") == ""


def test_the_plan_line_names_no_mesher():
    from meshpipeline.engines.snappy.drivers import _approach_words
    assert _approach_words({"approach": "Body-fitted hex-dominant snappyHexMesh for external flow"}) == \
        "the plan for your part"
    assert _approach_words({"approach": "pass 2"}) == "the plan for your part"
    assert _approach_words({"approach": "Finer cells round the nose and in the wake"}) == \
        "Finer cells round the nose and in the wake"


# ENG-tmp7: a case that comes out the same size again is built

def _log(tmp: Path, cells: int) -> Path:
    p = tmp / "cartesianMesh.log"
    p.write_text(f"Creating octree\n{cells} cells\n")
    return p


def test_a_case_stopped_once_is_built_when_it_comes_out_that_size_again(tmp_path):
    first = SB.SizeBrake(_log(tmp_path, 4476598), 1_300_000, counts=SB.CFMESH_COUNTS,
                         release=SB.release_band(tmp_path, 8_000_000))
    assert first() and first.tripped
    SB.note_trip(tmp_path, first.tripped)
    assert SB.release_band(tmp_path, 8_000_000) == (int(0.8 * 4476598), 8_000_000)
    again = SB.SizeBrake(_log(tmp_path, 4476553), 1_300_000, counts=SB.CFMESH_COUNTS,
                         release=SB.release_band(tmp_path, 8_000_000))
    assert again() is None and again.tripped is None
    assert again.released and again.released["rule"] == SB.RELEASE_RULE


def test_a_smaller_re_plan_and_a_count_past_one_job_are_still_stopped(tmp_path):
    SB.note_trip(tmp_path, {"stage": "from the octree", "cells": 4_476_598, "budget": 1_300_000})
    band = SB.release_band(tmp_path, 8_000_000)
    smaller = SB.SizeBrake(_log(tmp_path, 1_403_954), 513_752, counts=SB.CFMESH_COUNTS, release=band)
    assert smaller() and smaller.tripped                       # the re-plan did make it smaller: stopped as before
    past = SB.SizeBrake(_log(tmp_path, 9_000_000), 1_300_000, counts=SB.CFMESH_COUNTS, release=band)
    assert past() and past.tripped                             # past what one job builds: stopped
    assert SB.release_band(tmp_path / "none", 8_000_000) is None


def test_a_cfmesh_case_stopped_at_the_same_size_is_built_past_the_standard_machine(tmp_path):
    """ENG-tmp7 (fb3 lab, 4 Dec): the wrapped vehicle's octree read 8.69 M cells on a 4.4 M plan, and the rules plan's
    run read 8.69 M again - stopped twice, no mesh, because the release stopped at the standard machine's 8 M. It now
    reaches the cells a flow mesh is built to without asking."""
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.engines.cfmesh import native as NV
    SB.note_trip(tmp_path, {"stage": "from the octree", "cells": 8_690_038, "budget": 4_221_998, "ratio": 2.06})
    band = SB.release_band(tmp_path, NV.release_ceiling())
    assert band is not None and band[0] <= 8_690_038 <= band[1]
    assert NV.release_ceiling() <= polcfg.CELL_BUILD_WITHOUT_ASKING
