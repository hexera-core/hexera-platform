# Responsibility: Verify a reused review shows the pictures the review it repeats looked at - this mesh's, never
# another's - and a review that looked at no picture says it was made from the numbers only.
# Boundaries: the real node_reviewer over the live-pictures test's fake renderer, scripted model and recording publisher.
from __future__ import annotations

import asyncio
import contextlib
import re
from pathlib import Path

from tests.unit.agents.reviewer.test_reviewer_live_pictures import (
    _GEOMETRY_SOURCE,
    _MANIFEST,
    _OPENING,
    _Model,
    _picture,
    _Publisher,
    _Renderer,
    _review,
)

import meshpipeline.agents.reviewer.visual as visual
from meshpipeline.contracts import model_inference as llm_router
from meshpipeline.trace import policy as trace_policy

UI = Path(__file__).resolve().parents[4] / "ui" / "js" / "render" / "review_row.js"


def _again(monkeypatch, tmp_path, history, *, manifest=_MANIFEST, rounds=()):
    """The next attempt's review of the mesh in `tmp_path`, after `history`."""
    pub = _Publisher()
    monkeypatch.setattr(visual, "execution_publisher", lambda *a, **k: pub)
    monkeypatch.setattr(llm_router, "call_reviewer_with_tools", _Model([list(r) for r in rounds]))
    out = asyncio.run(visual.node_reviewer({
        "job_id": "e2e", "engine": "cfmesh", "purpose": "", "openfoam_workspace": str(tmp_path),
        "mesh_manifest": manifest, "engine_params": {}, "retry_count": 1, "review_rerun_count": 0,
        "geometry_source": _GEOMETRY_SOURCE, "request_txt": "mesh it", "review_brief_txt": "check it",
        "user_id": "u", "executor_success": True, "review_history": history}))
    return out, pub


def test_a_reused_review_shows_the_pictures_its_review_looked_at(monkeypatch, tmp_path):
    visual._KEPT_PICTURES.clear()
    first, pub1, _ = _review(monkeypatch, tmp_path, [["patch:inlet"], ["patch:wall"]])
    assert first.get("reviewer_verdict") == "PASS", first
    out, pub2 = _again(monkeypatch, tmp_path, first["review_history"])
    assert "identical to the review of attempt 0" in str(out.get("reviewer_result")), out
    # the same three pictures, under this review's own ids, with their words
    assert [b for _, b in pub2.pictures] == [b for _, b in pub1.pictures] == [_OPENING, _picture(1), _picture(2)]
    assert [op for op, _ in pub2.pictures] == ["review-render:1:again:1", "review-render:1:again:2",
                                               "review-render:1:again:3"]
    assert pub2.captions == pub1.captions
    assert not [c for c in pub2.calls if c.get("text") == visual.NUMBERS_ONLY]


def test_a_different_mesh_never_shows_another_meshs_pictures(monkeypatch, tmp_path):
    visual._KEPT_PICTURES.clear()
    first, _, _ = _review(monkeypatch, tmp_path, [["patch:inlet"]])
    # another mesh: its evidence differs, so it is judged afresh and only its own pictures are shown
    other = {**_MANIFEST, "quality": {"max_non_ortho": 55.0}}
    out, pub = _again(monkeypatch, tmp_path, first["review_history"], manifest=other, rounds=[["patch:wall"]])
    assert "identical" not in str(out.get("reviewer_result"))
    assert all(not re.search(r":again:", op) for op, _ in pub.pictures)
    assert [op for op, _ in pub.pictures][0] == "opening-render:1"


def test_a_reused_review_with_no_kept_pictures_shows_none(monkeypatch, tmp_path):
    visual._KEPT_PICTURES.clear()
    first, _, _ = _review(monkeypatch, tmp_path, [["patch:inlet"]])
    visual._KEPT_PICTURES.clear()             # another worker took the run over: nothing kept in this one
    out, pub = _again(monkeypatch, tmp_path, first["review_history"])
    assert "identical" in str(out.get("reviewer_result")) and pub.pictures == []


def _numbers_only(pub) -> list:
    return [c for c in pub.calls if c.get("text") == visual.NUMBERS_ONLY]


def test_numbers_only_is_said_only_when_the_review_looked_at_no_picture(monkeypatch, tmp_path):
    # a review that looked at pictures never says it, even where the page was not given them (a mode, a cap)
    visual._KEPT_PICTURES.clear()
    out, pub, _ = _review(monkeypatch, tmp_path, [["patch:inlet"]])
    assert out.get("reviewer_verdict") == "PASS" and not _numbers_only(pub)
    out, pub, _ = _review(monkeypatch, tmp_path / "safe", [["patch:inlet"]], mode=trace_policy.SAFE)
    assert pub.pictures == [] and not _numbers_only(pub)

    # a review with no picture at all reaches no verdict here (its findings cite no evidence): it does not say it either
    class _Blind(_Renderer):
        async def initial_context(self):
            import dataclasses
            return dataclasses.replace(await super().initial_context(), initial_screenshot_b64=None)

    @contextlib.asynccontextmanager
    async def _open(spec, ctx):
        yield _Blind()

    monkeypatch.setattr(visual, "open_runtime", _open)
    out, pub = _again(monkeypatch, tmp_path / "blind", [], rounds=[])
    assert out.get("api_failure") and pub.pictures == [] and not _numbers_only(pub)


def test_the_count_of_pictures_looked_at_holds_whatever_the_page_is_shown(monkeypatch):
    monkeypatch.setattr(trace_policy, "current_mode", lambda: trace_policy.SAFE)
    pub = _Publisher()
    pictures = visual._LivePictures(pub, "0", limit=1)
    frame = [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_picture(1)}"}}]
    asyncio.run(pictures(frame))
    asyncio.run(pictures([{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_picture(2)}"}}]))
    assert pictures.looked == 2 and pub.pictures == []


def test_the_page_says_the_same_words():
    assert f'NUMBERS_ONLY = "{visual.NUMBERS_ONLY}"' in UI.read_text(encoding="utf-8")
