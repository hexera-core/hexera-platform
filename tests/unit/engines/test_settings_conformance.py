"""THE SETTINGS CONFORMANCE GATE, fast half (tests/settings_conformance.py is the table).

The rule: what the user asks for - typed in the notes or saved as the team's meshing setting - is applied; when it
cannot be, the next best is built and the user is told plainly; when nothing is asked, nothing changes.

Every row of the table goes through the product's own reader checks (the model's reading stood in, as the reader's
prompt asks for it), the saved-setting merge, the plan-step lines, and - for the flow route - the body-fitted hex
core's plan on a box. The slow half (real meshes on public parts, measured independently) is the lab runner; see
the table's docstring. A known miss is an xfail(strict=True): it fails the gate the day it is fixed until the mark
is lifted, so the gate only ever ratchets.
"""
from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from tests import settings_conformance as T

from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import meshing_standard as MS

RECORDED = [c for c in T.ALL if c.records]
SAVED = [c for c in RECORDED if c.saved]
UNSUPPORTED = [c for c in T.ALL if not c.supported]


def _notes(words: str) -> str:
    return f"[n1] (typed in the notes box)\n<<<\n{words}\n>>>"


def _close(got, want) -> bool:
    if isinstance(want, float) and isinstance(got, (int, float)):
        return abs(float(got) - want) <= 1e-6 * max(1.0, abs(want))
    return got == want


# #
# RECORDED: the ask lands in the requirement set, typed and saved
# #

@pytest.mark.parametrize("case", RECORDED, ids=lambda c: c.id)
def test_typed_ask_is_recorded(case):
    req, _dropped, _na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    for path, want in case.records:
        assert _close(T.get(req, path), want), f"{case.id}: {path} = {T.get(req, path)!r}, want {want!r}"


@pytest.mark.parametrize("case", SAVED, ids=lambda c: c.id)
def test_saved_ask_is_recorded(case):
    route = T.READER_ROUTE[case.route]
    s = MS.checked(case.arguments(), case.words, route=route, key="k", source="model")
    merged = MS.merge(s, MR.section("none"), route=route)
    req = MR.requirements_of(merged) or {}
    for path, want in case.records:
        assert _close(T.get(req, path), want), f"{case.id} saved: {path} = {T.get(req, path)!r}, want {want!r}"
    assert MR.words(merged), f"{case.id} saved: nothing said at the plan step"


@pytest.mark.parametrize("case", UNSUPPORTED, ids=lambda c: c.id)
def test_unsupported_ask_is_said_plainly(case):
    """No setting of ours for it yet: one plain "Not applied" line quoting the user - never silence."""
    req, dropped, na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    lines = MR.live_words(MR.section("used", requirements=req, dropped=dropped, not_applied=na))
    quote = case.words[:20]
    assert any(ln.startswith("Not applied") and quote in ln for ln in lines), lines


def test_nothing_asked_nothing_said():
    assert MR.words(MR.section("none")) == []
    assert MR.live_words(MR.section("none")) == []


# #
# THE FLOW ROUTE: the hex core's plan on a box, with each ask read as a run reads it
# #

def _box_stl(path: Path, lx=1.0, ly=0.3, lz=0.25) -> None:
    v = np.array([[x, y, z] for x in (0, lx) for y in (0, ly) for z in (0, lz)], float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = np.array([[v[a], v[b], v[c]] for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))])
    with open(path, "wb") as fh:
        fh.write(b"box".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for t in tris:
            n = np.cross(t[1] - t[0], t[2] - t[0])
            n = n / (np.linalg.norm(n) or 1.0)
            fh.write(struct.pack("<12fH", *n, *t.reshape(-1), 0))


@pytest.fixture
def stand_in(monkeypatch):
    """The reader answered with the table's reading for the words it is shown; every other model call refused."""
    from meshpipeline.contracts import decision_cache, execution_guard
    from meshpipeline.contracts import model_inference as mi
    by_words = sorted(((c.words, c.args) for c in (*T.ALL, *T.STANDARDS)), key=lambda x: -len(x[0]))

    async def fake(messages, tools=None, tool_choice="auto", job_id="", user_id="", **_kw):
        name = next(((t.get("function") or {}).get("name") for t in tools or []), "")
        if name != "mesh_requirements":
            raise RuntimeError("no model in this test")
        # the user's message only: the reader's own prompt quotes example asks
        text = " ".join(str(m.get("content")) for m in messages or []
                        if isinstance(m, dict) and m.get("role") != "system")
        hit = next((a for w, a in by_words if w in text), None)
        got = hit if hit is not None else T.reading()
        return SimpleNamespace(tool_calls=[SimpleNamespace(name=name, arguments=json.dumps(got))],
                               failure_marker="", content="")

    async def owner(_where):
        return None
    monkeypatch.setattr(mi, "call_builder_model", fake)
    monkeypatch.setattr(decision_cache, "recorded_answer", lambda *a, **k: None)
    monkeypatch.setattr(execution_guard, "assert_still_owner", owner)


def _bodyfit(tmp_path: Path, case: T.Case | None, mode: str = "typed") -> tuple[dict, dict, str]:
    """(the plan, its rows by status, the lines said) for one ask on a 1 m box."""
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, make
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.bodyfit import driver as BD
    _box_stl(tmp_path / "input.stl")
    state: dict = {"purpose": "external_aero", "flow_topology": "external"}
    if case is not None and mode == "typed":
        state["user_notes"] = [{"id": "n1", **make(case.words, source=SOURCE_CONSOLE)}]
    elif case is not None:
        state["meshing_standard"] = MS.snapshot(case.words, None)
    asyncio.run(CR.read_for_attempt(tmp_path, state, job_id="conform", engine="bodyfit"))
    plan = BD.plan_case(tmp_path, state) or {}
    rows_f = tmp_path / CR.PLAN_FILE
    rows = (json.loads(rows_f.read_text()).get("rows") or {}) if rows_f.exists() else {}
    rem = tmp_path / "user_notes_remarks.json"
    said = " ".join(str(r.get("text") or "") for r in (json.loads(rem.read_text()) if rem.exists() else []))
    return plan, rows, said


#: what the hex core's plan must carry for each flow ask it has a lever for (the lab's planned stage)
_FLOW_PLAN = {
    "cfd.surface": ("wall_m", 0.002), "cfd.base": ("wall_m", 0.02), "cfd.min": ("min_m", 0.001),
    "cfd.layers": ("layers", 8), "cfd.nolayers": ("layers", 0), "cfd.first": ("first_m", 0.0001),
    "cfd.lgrowth": ("layer_growth", 1.2),
}


@pytest.mark.parametrize("cid", sorted(_FLOW_PLAN))
def test_hex_core_plans_the_flow_ask(stand_in, tmp_path, cid):
    plan, rows, _said = _bodyfit(tmp_path, T.BY_ID[cid])
    key, want = _FLOW_PLAN[cid]
    assert _close(plan.get(key), float(want) if isinstance(want, float) else want), (key, plan.get(key), rows)


def test_far_field_cap_holds(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.farfield"])
    assert plan["far_m"] <= 0.1 * 1.0001


@pytest.mark.xfail(strict=True, reason="CFDREQ: y+ built as wall functions is told 'not possible as asked'")
def test_hex_core_y_plus_built_is_told_applied(stand_in, tmp_path):
    plan, _rows, said = _bodyfit(tmp_path, T.BY_ID["cfd.yplus"])
    assert plan.get("first_m") and "not possible as asked" not in said, said


@pytest.mark.xfail(strict=True, reason="a stack thickness with no first layer is never planned (always nearest)")
def test_hex_core_total_layer_thickness(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.ltotal"])
    g, n, f = float(plan["layer_growth"]), int(plan["layers"]), float(plan["first_m"])
    total = f * (g ** n - 1) / (g - 1) if g > 1 else f * n
    assert abs(total - 0.001) <= 0.1 * 0.001, total


@pytest.mark.xfail(strict=True, reason="the hex core has a growth lever (growth_rate) the ask never reaches")
def test_hex_core_volume_growth(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.growth"])
    assert _close(plan.get("growth_rate"), 0.2), plan.get("growth_rate")


@pytest.mark.xfail(strict=True, reason="the hex core has a wake box (wake_m) the ask never reaches")
def test_hex_core_wake_size(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.wake"])
    assert _close(plan.get("wake_m"), 0.005), plan.get("wake_m")


# #
# NOTHING ASKED: our defaults, and a saved standard written for another kind of mesh changes nothing
# #

def test_flow_nothing_asked_changes_nothing(stand_in, tmp_path):
    plan, rows, said = _bodyfit(tmp_path, None)
    assert rows == {} and said == ""
    assert plan["layers"] == 5 and plan["layer_treatment"] == "ours"


@pytest.mark.parametrize("sid", ["std.shell", "std.solid"])
def test_flow_ignores_a_standard_for_another_mesh(stand_in, tmp_path, sid):
    base, _r, _s = _bodyfit(tmp_path / "a", None) if (tmp_path / "a").mkdir() is None else ({}, {}, "")
    plan, rows, said = _bodyfit(tmp_path / "b", T.BY_ID[sid], mode="saved") \
        if (tmp_path / "b").mkdir() is None else ({}, {}, "")
    for k in ("wall_m", "layers", "first_m", "far_m", "growth_rate"):
        assert plan.get(k) == base.get(k), k
    assert "was not applied to this flow mesh" in said, said
