"""NODE-2: a shell-route stop before meshing hands the part to the solid engineer, said, once - never a dead end."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


@pytest.fixture()
def FD():
    # (imported at call time: importing the engineer at collection changes the tool registry other tests read)
    from meshpipeline.engines import fea_driver
    return fea_driver


def _wire(FD, monkeypatch, tmp_path: Path, *, staged: bool = True):
    from meshpipeline.engines import fea_engineer as FE
    seen: dict = {"cites": [], "remarks": [], "said": []}
    monkeypatch.setattr(FD, "staged_solid", lambda ws: (tmp_path / "geometry.step") if staged else None)
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: seen["cites"].extend(entries))

    async def fake_drive(ws, state, **kw):
        seen["state"] = state
        return True, "", "outcome"
    monkeypatch.setattr(FE, "drive", fake_drive)
    import meshpipeline.contracts.narration as N
    import meshpipeline.contracts.user_notes as UN

    async def asay(publish, words, **kw):
        seen["said"].append(words)
    monkeypatch.setattr(N, "asay", asay)
    monkeypatch.setattr(UN, "record_remark", lambda ws, words, **kw: seen["remarks"].append(words))
    return seen


def _go(FD, tmp_path, state):
    return asyncio.run(FD.solid_instead(tmp_path, state, why="the part could not be measured (ValueError)",
                                        job_id="j1", publish=None, run=None))


def test_a_shell_stop_is_meshed_as_a_solid_and_said(FD, monkeypatch, tmp_path):
    seen = _wire(FD, monkeypatch, tmp_path)
    got = _go(FD, tmp_path, {"fea_mesh_as": "shell"})
    assert got == (True, "", "outcome")
    assert seen["state"]["fea_mesh_as"] == "solid" and seen["state"][FD.SOLID_INSTEAD]
    assert seen["cites"][0]["rule"] == "NODE-2" and seen["cites"][0]["inputs"]["asked"] == "shell"
    assert seen["said"] and "meshes the part as a solid instead" in seen["said"][0] and seen["remarks"]


def test_never_handed_twice(FD, monkeypatch, tmp_path):
    seen = _wire(FD, monkeypatch, tmp_path)
    assert _go(FD, tmp_path, {"fea_mesh_as": "shell", FD.SOLID_INSTEAD: "before"}) is None
    assert "state" not in seen


def test_no_staged_solid_keeps_the_stop(FD, monkeypatch, tmp_path):
    seen = _wire(FD, monkeypatch, tmp_path, staged=False)
    assert _go(FD, tmp_path, {"fea_mesh_as": "shell"}) is None
    assert "state" not in seen


def test_the_words_say_why_and_the_way_back(FD):
    w = FD.solid_instead_words("the assembly could not be staged (OSError)")
    assert "the assembly could not be staged" in w and "solid instead" in w and "tell me what to change" in w
