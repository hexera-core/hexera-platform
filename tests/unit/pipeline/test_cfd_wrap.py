"""The CFD ladder's last rung (pipeline/cfd_wrap, LAD-cfd-5): reached only when a flow run would end
with no mesh, never for a failure that is not the geometry's, once, and said beside the mesh."""
from __future__ import annotations

import asyncio
import time

import pytest

import meshpipeline.agents.builder.settings as bcfg
from meshpipeline.pipeline import cfd_wrap as cw
from meshpipeline.pipeline.graph import route_after_executor


def _failed(**kw) -> dict:
    st = {"job_id": "j", "purpose": "external_aero", "engine": "cfmesh",
          "engine_source": "suggested_confirmed", "executor_success": False,
          "retry_count": bcfg.MAX_BUILDER_RETRIES + 1, "executor_failed_gate": "finalize",
          "executor_failure_cause": "mesh_quality",
          "executor_failure_facts": {"fatal": ["incorrectly oriented faces"], "meshers_started": 1},
          "intake_patches": [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"}],
          "engine_ladder": {"approved": "cfmesh", "source": "suggested_confirmed",
                            "attempts": [{"attempt": 1, "engine": "cfmesh", "kind": "engine"}]},
          "pipeline_deadline_epoch": time.time() + 10 * 3600}
    st.update(kw)
    return st


@pytest.fixture(autouse=True)
def _flow(monkeypatch):
    # the purpose catalogue is the engines' own; pin the flow the rung reads, not the catalogue
    monkeypatch.setattr(cw, "flow_of_state", lambda s: {"external_aero": "external",
                                                       "internal_flow": "internal"}.get(
                                                           s.get("purpose"), ""))
    monkeypatch.setattr(cw, "rung_steps", lambda s: [] if s.get("engine") == "nowrap"
                        else ["snappy", "cfmesh", "gmsh"])


def test_a_run_that_would_end_with_no_mesh_goes_to_the_wrap():
    assert route_after_executor(_failed()) == "node_cfd_wrap"


def test_an_opening_lost_to_a_narrow_gap_gets_no_wrap():
    # LAD-cfd-12: abc 63401 (c2e8_p30a) - outlet_3 reaches its passage only through a 0.25-0.5 mm slit; the wrap
    # rung's two attempts closed it and failed too
    st = _failed(executor_failure_cause="patch_not_captured",
                 executor_failure_facts={"port_region_dropped": True, "deterministic": True, "meshers_started": 1})
    assert "narrow gap" in cw.why_not(st)
    assert route_after_executor(st) != "node_cfd_wrap"
    assert route_after_executor(_failed(executor_failure_cause="patch_not_captured")) == "node_cfd_wrap"


def test_a_run_that_delivers_never_reaches_it():
    st = _failed(executor_success=True, requirement_caveats=[])
    assert route_after_executor(st) == "node_reviewer"


@pytest.mark.parametrize("cause", ["run_infrastructure", "domain_extent", "boundary_type",
                                   "contract_mismatch", "region_split", "review_incomplete"])
def test_a_failure_that_is_not_the_geometrys_gets_no_wrap(cause):
    assert route_after_executor(_failed(executor_failure_cause=cause)) == "__end__"


def test_the_rung_runs_once():
    st = _failed(cfd_wrap={"tried": True, "engine": "gmsh", "steps": ["snappy", "gmsh"], "step": 1})
    assert route_after_executor(st) == "__end__"
    # ...and a failure on its last step ends the run even with attempts left
    st = _failed(cfd_wrap={"tried": True, "engine": "gmsh", "steps": ["snappy", "gmsh"], "step": 1},
                 retry_count=1)
    assert route_after_executor(st) == "__end__"


def test_switched_off_dispute_and_no_engine_end_as_before(monkeypatch):
    import meshpipeline.settings.policy as pol
    assert route_after_executor(_failed(user_dispute={"why": "x"})) == "__end__"
    assert route_after_executor(_failed(engine="nowrap")) == "__end__"
    assert route_after_executor(_failed(purpose="structural_fea")) == "__end__"
    monkeypatch.setattr(pol, "CFD_WRAP_ENABLED", False)
    assert route_after_executor(_failed()) == "__end__"


def test_the_rung_brings_its_own_time(monkeypatch):
    # a run whose time ran out (the builder stopped on it) still reaches the rung, and the rung
    # starts with CFD_WRAP_TIME_S ahead of it
    import meshpipeline.pipeline.engine_select as es
    import meshpipeline.settings.policy as pol
    from meshpipeline.agents.builder.attempt import STOPPED_TIME_SPENT
    from meshpipeline.pipeline.graph import route_after_builder

    async def _quiet(*a, **k):
        return None
    monkeypatch.setattr(es, "_publish", _quiet)
    st = _failed(pipeline_deadline_epoch=time.time() + 5, builder_stop=STOPPED_TIME_SPENT,
                 executor_failure_cause="engine_timed_out")
    assert cw.why_not(st) == ""
    assert route_after_builder(st) == "node_cfd_wrap"
    out = asyncio.run(cw.node_cfd_wrap(st))
    assert out["pipeline_deadline_epoch"] >= time.time() + pol.CFD_WRAP_TIME_S - 60
    assert out["builder_stop"] == ""


def test_a_failed_step_hands_the_skin_to_the_next_engine(monkeypatch):
    import meshpipeline.pipeline.engine_select as es

    async def _quiet(*a, **k):
        return None
    monkeypatch.setattr(es, "_publish", _quiet)
    st = _failed()
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st["engine"] == "snappy" and st[cw.STATE_KEY]["step"] == 0
    st.update({"executor_success": False, "executor_failure_cause": "mesh_quality",
               "executor_failure_facts": {"fatal": ["negative-volume cells"], "meshers_started": 1}})
    assert route_after_executor(st) == "node_cfd_wrap"
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st["engine"] == "cfmesh" and st[cw.STATE_KEY]["done"][0]["engine"] == "snappy"
    assert route_after_executor(st) == "node_cfd_wrap"
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st["engine"] == "gmsh" and st[cw.STATE_KEY]["degraded"]
    # the last step failing ends the run
    assert route_after_executor(st) == "__end__"
    # ...and a failure that is ours never moves along the rung
    st2 = dict(st)
    st2[cw.STATE_KEY] = {**st[cw.STATE_KEY], "step": 0}
    st2["executor_failure_cause"] = "run_infrastructure"
    assert route_after_executor(st2) == "__end__"


def test_a_setup_the_engines_cannot_build_gets_no_wrap():
    st = _failed(geometry_unsuitable_reason="symmetry", executor_failure_cause="geometry_rejected",
                 executor_failure_facts={"phases": ["declared"]})
    assert "cannot build" in cw.why_not(st)
    st = _failed(geometry_unsuitable_reason="self-intersects",
                 executor_failure_cause="geometry_rejected",
                 executor_failure_facts={"phases": ["measured"], "before_meshing": True})
    assert cw.why_not(st) == ""


def test_the_node_starts_one_fresh_attempt_on_the_wrap_engine(monkeypatch):
    import meshpipeline.pipeline.engine_select as es

    async def _quiet(*a, **k):
        return None
    monkeypatch.setattr(es, "_publish", _quiet)
    st = _failed(geometry_unsuitable_reason="x")
    out = asyncio.run(cw.node_cfd_wrap(st))
    assert out["engine"] == "snappy" and out["builder_mode"] == "initial"
    assert out[cw.STATE_KEY]["steps"] == ["snappy", "cfmesh", "gmsh"]
    assert out["geometry_unsuitable_reason"] == ""
    rec = out[cw.STATE_KEY]
    assert rec["tried"] and rec["rule"] == "LAD-cfd-5" and rec["after"] == ["cfmesh"]
    sw = out["engine_ladder"]["switches"][-1]
    assert sw["to"] == "snappy" and sw["changes"] == ["meshed on a wrapped surface"]


def test_the_request_is_written_only_on_the_rung(tmp_path):
    from meshpipeline.cad.surface_wrap import WRAP_REQUEST_FILE
    assert not cw.write_request(tmp_path, {})
    assert cw.write_request(tmp_path, {"cfd_wrap": {"tried": True, "flow": "internal"}})
    assert cw.read_request(tmp_path)["flow"] == "internal"
    assert not cw.write_request(tmp_path, {})
    assert not (tmp_path / WRAP_REQUEST_FILE).exists()


def test_the_delivery_says_how_far_the_wrap_lies_from_the_cad(tmp_path):
    import json

    from meshpipeline.application import final_result as fr
    from meshpipeline.cad.surface_wrap import WRAP_REPORT_FILE, summary_words
    rep = {"distance_m": 0.0002, "cube_m": 8e-5, "max_m": 0.0011, "p95_m": 0.0001,
           "max_on_cad_m": 0.0004, "bridged_spots": 3,
           "spots": [{"centre_m": [0.1, 0.2, 0.3], "patch": "body", "max_m": 0.0011, "area_m2": 1e-6}]}
    rep["words"] = summary_words(rep)
    (tmp_path / WRAP_REPORT_FILE).write_text(json.dumps(rep))
    st = {"cfd_wrap": {"tried": True, "engine": "snappy", "after": ["cfmesh"],
                       "failure": {"reason": "its mesh came out broken"}},
          "openfoam_workspace": str(tmp_path), "executor_success": True}
    out = fr.RunOutcome.from_graph_state(st)
    c = fr.wrapped_surface_caveat(out)
    assert c["kind"] == fr.WRAPPED_SURFACE and c["bridged_spots"] == 3
    text = "\n".join(cw.caveat_lines(c))
    assert "within 0.4 mm of your CAD everywhere except 3 bridged spots" in text
    assert "(100, 200, 300) mm on body" in text and "cfMesh" in text or "cfmesh" in text.lower()
    # a failed mesh carries no such note
    assert fr.wrapped_surface_caveat(fr.RunOutcome.from_graph_state(
        {**st, "executor_success": False})) is None
    # nor any mesh not built on the rung
    assert fr.wrapped_surface_caveat(fr.RunOutcome.from_graph_state(
        {**st, "cfd_wrap": {}})) is None


def test_the_mesh_report_lists_the_wrap():
    from meshpipeline.render.mesh_report import mesh_report_html
    html = mesh_report_html({"wrap": {"words": "meshed on a wrapped surface: within 1 mm",
                                      "distance_m": 0.001, "bridged_spots": 1,
                                      "spots": [{"centre_m": [0, 0, 0], "patch": "body",
                                                 "max_m": 0.002, "area_m2": 1e-6}]}})
    assert "Wrapped surface" in html and "Bridged at" in html
    assert "Wrapped surface" not in mesh_report_html({})


_FIDELITY_WORDS = ("[FIDELITY] the mesh does not follow your CAD: About 55.0% of your CAD surface is not reached by the "
                   "mesh (more than 2 cells away).")


def test_a_judged_refusal_stays_the_final_word_when_the_wrap_leaves_no_mesh(monkeypatch):
    """LAD-cfd-13 (abc 99768, c2e14_p35b): the CAD check refused the built mesh in plain words; the wrap rung then left
    no polyMesh, and ITS failure ("constant/polyMesh is incomplete") became the run's final reason. The judged refusal
    stays the final word; a wrapped mesh that was itself judged keeps its own."""
    import meshpipeline.pipeline.engine_select as es
    from meshpipeline.application.review_delivery import select

    async def _quiet(*a, **k):
        return None
    monkeypatch.setattr(es, "_publish", _quiet)
    facts = {"detail": "the mesh does not follow your CAD: About 55.0% ...", "fidelity": {"verdicts": {}}}
    st = _failed(purpose="internal_flow", executor_failed_gate="cad_fidelity",
                 executor_failure_cause="patch_not_captured", executor_failure_facts=facts,
                 executor_output=_FIDELITY_WORDS)
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st[cw.STATE_KEY]["judged"]["executor_failed_gate"] == "cad_fidelity"
    # every wrap step fails without a mesh; the record is carried from step to step
    unjudged = {"executor_success": False, "executor_failed_gate": "finalize", "executor_failure_cause": "not_built",
                "executor_failure_facts": {}, "executor_output": "[CFMESH] constant/polyMesh is incomplete"}
    st.update(unjudged)
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st[cw.STATE_KEY]["judged"]["executor_output"] == _FIDELITY_WORDS
    st.update(unjudged)
    end = select(st)
    assert end["executor_failed_gate"] == "cad_fidelity" and end["executor_output"] == _FIDELITY_WORDS
    assert end["executor_failure_facts"]["judged_stands"] == cw.RULE_JUDGED_STANDS
    assert "polyMesh is incomplete" in end["executor_failure_facts"]["wrap_failure"]
    # the wrapped mesh was itself judged: its own refusal is the final word
    judged_wrap = {**st, "executor_failed_gate": "quality_floor", "executor_failure_cause": "mesh_quality",
                   "executor_output": "[QUALITY] the wrapped mesh"}
    assert select(judged_wrap)["executor_output"] == "[QUALITY] the wrapped mesh"
    # a run off the rung, or whose earlier failure was never judged, is unchanged
    off = _failed()
    assert cw.with_judged_refusal(off) == off
    assert cw.judged_refusal(_failed()) is None


def test_the_judged_refusal_is_told_as_the_cad_check_s_finding():
    """LAD-cfd-13: the CAD check's refusal reads as that check's finding, never as 'a boundary did not come out'."""
    from meshpipeline.application.final_result import _cause_account
    facts = {"detail": "the mesh does not follow your CAD: About 55.0% of your CAD surface is not reached by the mesh",
             "fidelity": {"verdicts": {"cad_to_mesh": "rebuild"}}}
    cause, what, nxt = _cause_account("cad_fidelity", "patch_not_captured", facts, "cfmesh")
    assert what.startswith("The mesh was not delivered: the mesh does not follow your CAD: About 55.0%")
    assert "boundary" not in what and "finer cells at the walls" in nxt


_OVERLAP = ("the fluid cannot be closed off from this surface: the surface passes through itself - 184 of its faces "
            "lie inside the part's own material, about (-0.2, 0.0, 74.3) mm - so the shells that overlap there need "
            "joining into one closed solid (a CAD repair) before the fluid can be closed off. The openings on the "
            "picture are not the problem.")


def test_a_staging_stop_from_the_file_stays_the_final_word_when_the_wrap_leaves_no_mesh(monkeypatch):
    """INS-46 (abc 140801 on dev-areen, 28 Nov): Netgen, then cfMesh stopped staging on two overlapping shells (a CAD
    repair, said in their recorded stop); the wrap rung's cfMesh and snappyHexMesh steps then ended with no reason, and
    the run closed on "snappyHexMesh stopped while preparing the mesh ... the notes above say what it stopped on". The
    recorded staging stop is the run's final word; a stop on our side, or one with no words, is not kept."""
    import meshpipeline.pipeline.engine_select as es
    from meshpipeline.application.final_result import _cause_account
    from meshpipeline.application.review_delivery import select
    from meshpipeline.cad.internal_surface import STAGING_GATE

    async def _quiet(*a, **k):
        return None
    monkeypatch.setattr(es, "_publish", _quiet)
    stop = {"engine": "cfMesh", "stage": "staging", "reason": _OVERLAP, "deterministic": True, "ours": False,
            "before_meshing": True, "rule": "INS-44"}
    # attempts 1 (Netgen) and 2 (cfMesh): each a staging stop on the file, recorded with its words
    st = _failed(purpose="internal_flow", engine="cfmesh", executor_failed_gate=STAGING_GATE,
                 executor_failure_cause="not_built", executor_failure_facts=dict(stop),
                 executor_output=f"[STAGING_FAILED] cfMesh: {_OVERLAP}")
    st.update(asyncio.run(cw.node_cfd_wrap(st)))                       # attempt 3: the wrap rung, cfMesh
    assert st[cw.STATE_KEY]["judged"]["executor_failed_gate"] == STAGING_GATE
    generic = {"executor_success": False, "executor_failed_gate": "finalize", "executor_failure_cause": "not_built",
               "executor_failure_facts": {"engine": "snappyHexMesh", "meshers_started": 0, "deterministic": True},
               "executor_output": ""}
    st.update(generic)
    st.update(asyncio.run(cw.node_cfd_wrap(st)))                       # attempt 4: the rung's snappyHexMesh step
    st.update(generic)
    end = select(st)
    assert end["executor_failed_gate"] == STAGING_GATE
    assert end["executor_failure_facts"]["judged_stands"] == cw.RULE_STAGING_STANDS
    _cause, what, _next = _cause_account(end["executor_failed_gate"], end["executor_failure_cause"],
                                         end["executor_failure_facts"], "snappy")
    assert "(a CAD repair)" in what and "the notes above" not in what
    # a wrap step that stopped staging in words of its own keeps them
    own = {**st, "executor_failed_gate": STAGING_GATE, "executor_failure_facts": {**stop, "reason": "the wrap's own"}}
    assert select(own)["executor_failure_facts"]["reason"] == "the wrap's own"
    # a stop on our side (disk, memory, time) is never kept as the file's
    ours = _failed(purpose="internal_flow", executor_failed_gate=STAGING_GATE, executor_failure_cause="not_built",
                   executor_failure_facts={**stop, "ours": True})
    assert cw.judged_refusal(ours) is None
    assert cw.judged_refusal(_failed(purpose="internal_flow", executor_failed_gate=STAGING_GATE,
                                     executor_failure_cause="not_built",
                                     executor_failure_facts={**stop, "reason": " "})) is None


# LAD-cfd-29: the rung's time cap after a user-named engine that meshes no wrapped surface failed

def _named(engine="bodyfit", source="user_direct", **kw) -> dict:
    return _failed(engine=engine, engine_source=source,
                   engine_ladder={"approved": engine, "source": source,
                                  "attempts": [{"attempt": 1, "engine": engine, "kind": "engine"}]}, **kw)


def test_the_rung_is_capped_only_after_a_named_engine_that_meshes_no_wrap():
    assert cw.capped(_named())                                   # the CAD-fitted mesher, named, stepped aside
    assert cw.capped(_named("gmsh"))
    assert not cw.capped(_named(source="suggested_confirmed"))   # the system's own pick: full time
    assert not cw.capped(_named("snappy"))                       # a named wrap engine meshes the wrap itself
    assert not cw.capped(_named("cfmesh"))


def test_the_capped_rung_ends_by_its_cap_on_every_step(monkeypatch):
    import meshpipeline.pipeline.engine_select as es
    import meshpipeline.settings.policy as pol

    said = []

    async def _quiet(job_id, note, *a, **k):
        said.append(note)
    monkeypatch.setattr(es, "_publish", _quiet)
    st = _named(builder_deadline_epoch=time.time() + 10 * 3600)
    t0 = time.time()
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    rec = st[cw.STATE_KEY]
    assert rec["cap_rule"] == cw.RULE_CAP == "LAD-cfd-29"
    assert t0 + cw.CAP_AFTER_NAMED_S - 5 <= rec["cap_until"] <= time.time() + cw.CAP_AFTER_NAMED_S
    assert st["pipeline_deadline_epoch"] <= rec["cap_until"] and st["builder_deadline_epoch"] <= rec["cap_until"]
    assert "45 minutes" in said[0]
    # the next step keeps the same cap: it is the whole rung's, not each step's
    st.update({"executor_success": False, "executor_failure_cause": "mesh_quality",
               "executor_failure_facts": {"fatal": ["negative-volume cells"], "meshers_started": 1}})
    st.update(asyncio.run(cw.node_cfd_wrap(st)))
    assert st[cw.STATE_KEY]["cap_until"] == rec["cap_until"] and st["pipeline_deadline_epoch"] <= rec["cap_until"]
    # a rung after the system's own pick keeps its full time
    free = _failed()
    out = asyncio.run(cw.node_cfd_wrap(free))
    assert "cap_until" not in out[cw.STATE_KEY]
    assert out["pipeline_deadline_epoch"] >= time.time() + pol.CFD_WRAP_TIME_S - 60


def test_the_builder_guard_keeps_to_the_cap():
    from types import SimpleNamespace

    from meshpipeline.agents.builder.agent import attempt_guard_s
    budget = SimpleNamespace(attempt_timeout_s=3600, remaining_s=7200)
    capped = {cw.STATE_KEY: {"tried": True, "cap_until": time.time() + 600}}
    assert 590 <= attempt_guard_s(budget, capped) <= 600
    assert attempt_guard_s(budget, {cw.STATE_KEY: {"tried": True}}) >= 3600
    assert attempt_guard_s(budget, {}) == 3600
