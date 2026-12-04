# Responsibility: Verify a native crash or hang in the review's renderer costs the review, never the worker process, and the run still delivers.
# Boundaries: real child processes (sandbox/render_child) with scripted renderers; the review node over a renderer that segfaults.
"""dev, 3 Dec: the review's renderer died with signal 11 inside native VTK/EGL code, on a thread of the
worker process - and took the worker with it. The run sat dead for forty minutes on a mesh that had
passed every measured gate. The renderer now runs in a child process; these tests kill that child
the same way and check what the worker sees."""
from __future__ import annotations

import asyncio
import os
import time

import pytest
from _render_child_fakes import (
    CrashingRenderer,
    CrashOnOpenRenderer,
    ScriptedRenderer,
    pid_of_this_process,
)

from meshpipeline.contracts.review_evidence import (
    ReviewEvidenceFailure,
    ReviewRenderError,
)
from meshpipeline.sandbox import render_child
from meshpipeline.sandbox.render_child import ChildRenderSession, RenderChildError, exit_words


@pytest.fixture
def child_on(monkeypatch):
    monkeypatch.setattr(render_child, "ENABLED", True)


def _open(renderer=None, **kw):
    return ChildRenderSession.start(renderer or ScriptedRenderer(), None, {}, **kw)


def test_the_session_lives_in_another_process_and_answers():
    s = _open()
    try:
        caps = s.capabilities()
        assert caps[0] == "caps" and caps[1] == s.pid != os.getpid()
        assert s.execute("iso") == ("drew", "iso")
        assert s.call(pid_of_this_process) == s.pid          # a native function runs there too
    finally:
        s.close()
    assert s._proc.poll() is not None                          # closed means gone


def test_a_segfault_in_the_renderer_is_a_render_failure_that_names_the_signal():
    s = _open()
    t0 = time.monotonic()
    with pytest.raises(ReviewRenderError) as err:
        s.execute("crash")
    assert err.value.category is ReviewEvidenceFailure.RENDERER_UNAVAILABLE
    assert "signal 11 (SIGSEGV)" in err.value.detail and "execute" in err.value.detail
    assert time.monotonic() - t0 < 15                          # seen at once, not at a time limit
    # this process is untouched, and the dead session refuses at once from here on
    with pytest.raises(ReviewRenderError, match="SIGSEGV"):
        s.capabilities()
    s.close()                                                  # closing a dead session never raises


def test_a_segfault_while_opening_is_a_render_failure_too():
    with pytest.raises(ReviewRenderError) as err:
        _open(CrashOnOpenRenderer())
    assert err.value.category is ReviewEvidenceFailure.RENDERER_UNAVAILABLE
    assert "SIGSEGV" in err.value.detail and "open" in err.value.detail


def test_a_renderer_that_does_not_answer_is_stopped_at_its_limit():
    s = _open(call_limit_s=1.5)
    pid = s.pid
    with pytest.raises(ReviewRenderError) as err:
        s.execute("hang")
    assert err.value.category is ReviewEvidenceFailure.RENDERER_UNAVAILABLE
    assert "did not answer" in err.value.detail and "2 s" in err.value.detail
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)                                        # the stuck child was killed and reaped


def test_the_renderers_own_failures_come_back_as_they_were():
    s = _open()
    try:
        with pytest.raises(ReviewRenderError) as err:
            s.execute("render_error")
        assert err.value.category is ReviewEvidenceFailure.EVIDENCE_MISSING
        assert err.value.detail == "no volume to slice"
        with pytest.raises(RenderChildError, match="ValueError: a bad camera value"):
            s.execute("value_error")
        assert s.execute("top") == ("drew", "top")             # an exception is not a dead child
    finally:
        s.close()


def test_a_child_whose_worker_is_gone_ends_by_itself():
    s = _open()
    pid = s.pid
    s._send.close()                                            # what the worker's death does to the pipe
    for _ in range(100):
        if s._proc.poll() is not None:
            break
        time.sleep(0.1)
    assert s._proc.poll() == 0
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.parametrize("code, words", [(-11, "signal 11 (SIGSEGV)"), (-9, "signal 9 (SIGKILL)"),
                                         (1, "exit code 1"), (None, "still running")])
def test_exit_words(code, words):
    assert exit_words(code) == words


# --- the review over a renderer that segfaults -------------------------------------------------------

GEOMETRY_SOURCE = {"source_id": "11111111-1111-4111-8111-111111111111", "owner_id": "o",
                   "object_key": "sources/11111111-1111-4111-8111-111111111111",
                   "sha256": "1cf0557a718c367ab1cb8e34e7a86a191fbc5f1ff9f1b64f4466c8d2784ba4b8",
                   "size_bytes": 512, "original_filename": "part.step", "suffix_hint": ".step"}


@pytest.fixture
def review_state(monkeypatch, tmp_path, child_on):
    from tests.execution_publisher_double import RecordingExecutionPublisher

    import meshpipeline.agents.reviewer.visual as visual
    import meshpipeline.engines.cfmesh.review_renderer as cfmesh_renderer
    from meshpipeline.engines.manifest import write_manifest
    pub = RecordingExecutionPublisher("job", "reviewer")
    monkeypatch.setattr(visual, "execution_publisher", lambda *a, **k: pub)

    class _NoTrainingLog:
        def __init__(self, *a, **k): pass
        def log(self, *a, **k): pass
    monkeypatch.setattr("meshpipeline.capture.logger.TrainingLogger", _NoTrainingLog)
    # the engine's renderer, as the review loads it, dies in native code on its first call
    monkeypatch.setattr(cfmesh_renderer, "RENDERER", CrashingRenderer())

    (tmp_path / "mesh.msh").write_bytes(b"$MeshFormat\n4.1 0 8\n$EndMeshFormat\n")
    manifest = write_manifest(
        tmp_path, patch_types={"inlet": "patch", "outlet": "patch", "wall": "wall"},
        patch_entities={}, bbox=(0, 0, 0, 1, 1, 1),
        quality={"cells": 10_000, "max_non_ortho": 40.0, "fatal": []},
        body_bbox=None, volume_path=None, mesh_units="m", mesh_mode="cfmesh")
    return {"job_id": "job", "engine": "cfmesh", "purpose": "",
            "openfoam_workspace": str(tmp_path), "mesh_manifest": manifest, "engine_params": {},
            "retry_count": 0, "review_rerun_count": 0, "geometry_source": GEOMETRY_SOURCE,
            "request_txt": "mesh it", "review_brief_txt": "check it", "user_id": "u",
            "executor_success": True}


def test_a_renderer_segfault_skips_the_review_and_the_run_delivers_saying_so(monkeypatch, review_state,
                                                                              caplog):
    import meshpipeline.agents.reviewer.visual as visual
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.application.final_result import _review_caveat_line
    from meshpipeline.contracts import model_inference as llm_router
    from meshpipeline.pipeline.graph import route_after_reviewer

    async def _no_model(**_k):
        raise AssertionError("the model is never asked about a mesh nobody could draw")
    monkeypatch.setattr(llm_router, "call_reviewer_with_tools", _no_model)

    with caplog.at_level("ERROR"):
        out = asyncio.run(visual.node_reviewer(review_state))  # this process survives the segfault
    assert out["api_failure"] == "reviewer_render_unavailable"
    assert not out.get("reviewer_verdict")
    # it was the child's death that stopped the review, and the worker's log names the signal
    assert any("signal 11 (SIGSEGV)" in r.getMessage() for r in caplog.records)
    # the run box hears it in plain words at once
    pub = visual.execution_publisher()
    said = [c["text"] for c in pub.calls if c["method"] == "awarn"]
    assert any("picture review could not run" in t for t in said)

    # the review only adds notes (VER-5): the measured limits decide, and the run ends - delivered
    monkeypatch.setattr(polcfg, "VERDICT_BY_LIMITS", True)
    assert route_after_reviewer({**review_state, **out}) == "__end__"

    # and the delivery says, in plain words, that the picture review could not be done
    line = _review_caveat_line({"marker": out["api_failure"], "reruns": 0})
    assert "review did not finish" in line and "draws the mesh" in line
    for internal in ("reviewer_", "render_unavailable", "SIGSEGV", "VTK", "EGL", "signal"):
        assert internal not in line
