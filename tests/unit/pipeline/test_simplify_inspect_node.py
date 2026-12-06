# Responsibility: Verify the mesh run's simplification inspection records a report without touching the run's geometry, and that every way it can fail is recorded as inconclusive while the run goes on.
from __future__ import annotations

import asyncio

import pytest
from tests._geometry_support import geometry_state

from meshpipeline.cad.simplify.contracts import (
    SimplifyMode,
    SimplifyPolicy,
    SimplifyProfile,
    SimplifyReport,
    SimplifyResult,
    SimplifyStatus,
    SimplifyTarget,
)
from meshpipeline.pipeline.simplify_inspect import node_simplify_inspect


@pytest.fixture(autouse=True)
def _opted_in(monkeypatch):
    """A deployment with simplification on: inspection serves only a run that will use it."""
    import meshpipeline.settings.cad_simplify as scfg
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)


SAID: list = []


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    # the run's progress lines publish only under a bound execution ownership: recorded here instead
    SAID.clear()

    async def say(job_id, line, *, op):
        SAID.append((op, line))
    monkeypatch.setattr("meshpipeline.pipeline.simplify_attempt._progress", say)


def _run(state, requested=True):
    return asyncio.run(node_simplify_inspect({**state, "simplify_requested": requested}))


def _result(status=SimplifyStatus.none):
    from meshpipeline.cad.repair.inspect import repair_input_for
    return lambda geometry, **kw: SimplifyResult(
        status=status,
        input=repair_input_for(geometry),
        policy=SimplifyPolicy(mode=SimplifyMode.inspect, profile=SimplifyProfile.inspect_only,
                              target=kw.get("target", SimplifyTarget.meshing), engine=kw.get("engine", "")),
        report=SimplifyReport(candidates=(), summary="inspected"),
    )


def test_records_the_report_and_leaves_geometry_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features", _result())
    out = _run({"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path)})

    assert out["simplify_status"] == SimplifyStatus.none.value
    assert out["simplify_report"]["report"]["summary"] == "inspected"
    # THE INVARIANT: inspection is diagnostics; the handle admission and the builder read is unchanged
    assert "geometry" not in out


def test_inspects_for_the_chosen_engine_as_a_meshing_intake(tmp_path, monkeypatch):
    seen: dict = {}

    def _capture(geometry, **kw):
        seen.update(kw)
        return _result()(geometry, **kw)

    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features", _capture)
    _run({"job_id": "t", "engine": "snappy", "geometry": geometry_state(tmp_path)})

    assert seen == {"target": SimplifyTarget.meshing, "engine": "snappy"}


def test_an_inspection_that_raises_is_inconclusive_and_names_no_path(tmp_path, monkeypatch):
    def _boom(geometry, **kw):
        raise FileNotFoundError("/worker/local/secret/path.step")

    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features", _boom)
    out = _run({"job_id": "t", "geometry": geometry_state(tmp_path)})

    assert out["simplify_status"] == SimplifyStatus.inconclusive.value
    assert out["simplify_report"] == {"service_failure": "inspection_failed", "error_type": "FileNotFoundError"}


def test_a_file_over_the_size_bound_is_not_inspected_and_says_so(tmp_path, monkeypatch):
    import meshpipeline.settings.cad_simplify as scfg

    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_INSPECT_MAX_BYTES", 10)
    called = []
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features",
                        lambda *a, **k: called.append(1))
    out = _run({"job_id": "t", "geometry": geometry_state(tmp_path)})

    assert not called
    assert out["simplify_status"] == SimplifyStatus.inconclusive.value
    assert out["simplify_report"]["service_failure"] == "not_inspected_too_large"


def test_a_slow_inspection_is_abandoned_on_its_clock(tmp_path, monkeypatch):
    import time

    import meshpipeline.settings.cad_simplify as scfg

    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_INSPECT_TIMEOUT_S", 0.05)
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features",
                        lambda *a, **k: time.sleep(0.5))
    from meshpipeline.contracts import work_limits
    from meshpipeline.engines import determinism as det
    # cited under the simplification's own clock, whatever rule id that clock is given
    monkeypatch.setattr(work_limits, "TIME_SIMPLIFY_CLOCK", "TIME-simplify")
    with det.recording() as rec:
        out = _run({"job_id": "t", "geometry": geometry_state(tmp_path)})

    assert out["simplify_status"] == SimplifyStatus.inconclusive.value
    assert out["simplify_report"]["service_failure"] == "inspection_timed_out"
    assert rec.time_limited[0]["where"] == "cad_simplify_inspect" and rec.time_limited[0]["rule"] == "TIME-simplify"


def test_no_geometry_on_disk_says_nothing(tmp_path):
    assert _run({"job_id": "t"}) == {}


def test_a_run_that_did_not_ask_or_a_deployment_without_it_is_not_inspected(tmp_path, monkeypatch):
    # its one reader, node_simplify_attempt, declines both: a STEP read and feature recognition bought nothing
    calls = []
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features",
                        lambda geometry, **kw: calls.append(1) or _result()(geometry, **kw))
    state = {"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path)}
    assert _run(state, requested=False) == {} and calls == []
    import meshpipeline.settings.cad_simplify as scfg
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert _run(state) == {} and calls == []


def test_a_file_simplification_never_rewrites_is_not_inspected(tmp_path, monkeypatch):
    # the attempt declines anything but STEP as `format`: reading and recognising an IGES first bought nothing
    calls = []
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features",
                        lambda geometry, **kw: calls.append(1) or _result()(geometry, **kw))
    state = {"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path, filename="part.igs")}
    assert _run(state) == {} and calls == []

    from meshpipeline.pipeline.simplify_attempt import node_simplify_attempt
    out = asyncio.run(node_simplify_attempt({**state, "simplify_requested": True}))
    assert out["simplify_attempt"]["outcome"] == "format"


def test_a_geometry_that_cannot_be_materialised_is_inconclusive_never_ends_the_run(monkeypatch):
    # the checks before the inspection ran unguarded: a geometry state that cannot be materialised raised out of the
    # node - evidence, not a gate: recorded as inconclusive, and the run goes on
    def broken(state):
        raise ValueError("no interpretation")
    monkeypatch.setattr("meshpipeline.pipeline.geometry_state.materialized", broken)
    out = _run({"job_id": "j", "engine": "gmsh"})
    assert out["simplify_status"] == SimplifyStatus.inconclusive.value
    assert out["simplify_report"] == {"service_failure": "inspection_failed", "error_type": "ValueError"}


def test_the_inspection_opens_the_simplification_lane_with_a_line(tmp_path, monkeypatch):
    # the inspection is the simplification's first step: its own line, so the run box times it by the
    # simplification's limit and not the engine row's minute; nothing said for a run that does not inspect
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features", _result())
    _run({"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path)})
    assert [op for op, _ in SAID] == ["inspecting"] and SAID[0][1].startswith("Looking for small holes")
    SAID.clear()
    _run({"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path)}, requested=False)
    assert SAID == []


def test_a_file_over_the_size_bound_still_opens_the_lane(tmp_path, monkeypatch):
    # its report is "not inspected", and the attempt then says its ending: the opening line is said first
    import meshpipeline.settings.cad_simplify as scfg
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_INSPECT_MAX_BYTES", 1)
    out = _run({"job_id": "t", "engine": "gmsh", "geometry": geometry_state(tmp_path)})
    assert out["simplify_report"]["service_failure"] == "not_inspected_too_large"
    assert [op for op, _ in SAID] == ["inspecting"]
