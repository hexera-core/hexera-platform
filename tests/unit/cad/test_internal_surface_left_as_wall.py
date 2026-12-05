"""INT-tmp9: one declared opening that matches no opening of the part is left as wall and told; the rest of the part
is staged in full. Only when no inlet or no outlet would be left does the binding stop the run, as before."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from meshpipeline.cad import internal_surface as IS
from meshpipeline.cad.fluid_passages import openings_not_meshed
from meshpipeline.engines.port_binding import BindError

_spec = importlib.util.spec_from_file_location("_internal_surface_shapes", Path(__file__).with_name(
    "test_internal_surface.py"))
assert _spec is not None and _spec.loader is not None
_shapes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_shapes)
_closed_and_named, _ports, _tube = _shapes._closed_and_named, _shapes._ports, _shapes._tube


def _with_vent(near_mm=(150, 0, 0), role="outlet"):
    p = _ports()
    p.insert(2, {"name": "vent", "type": role, "near_mm": list(near_mm), "diameter_mm": 20.0})
    return p


def test_an_opening_on_no_hole_is_left_as_wall_and_the_rest_is_staged():
    st = IS.stage_triangles(_tube(0.05), intake_patches=_with_vent())
    _closed_and_named(st, {"feed", "exit"})
    said = st.facts["left_as_wall"]["vent"]
    assert "'vent' you placed at (150, 0, 0) mm matches no opening of the part; it was left as wall" in said
    assert "Move it onto an opening on the picture" in said
    assert any(d.get("rule") == IS.RULE_LEFT_AS_WALL for d in st.facts["decisions"])


def test_with_no_outlet_left_the_stop_stands():
    bad = _ports()
    bad[1]["near_mm"] = [150, 0, 0]
    with pytest.raises(BindError, match="matches no open end"):
        IS.stage_triangles(_tube(0.05), intake_patches=bad)


def test_with_no_inlet_left_the_stop_stands():
    bad = _ports()
    bad[0]["near_mm"] = [150, 0, 0]
    with pytest.raises(BindError, match="matches no open end"):
        IS.stage_triangles(_tube(0.05), intake_patches=bad)


def test_the_opening_left_as_wall_is_told_on_the_verdict_and_read_the_same_by_the_wrap(tmp_path):
    st = IS.stage_triangles(_tube(0.05), intake_patches=_with_vent())
    IS.write_staged(st, tmp_path / "_internal_stls")
    # the verdict's one list of openings not meshed holds it, in the words told
    assert openings_not_meshed(tmp_path) == {"vent": st.facts["left_as_wall"]["vent"]}
    # the inside wrap and the passage reading bind the same reduced openings
    assert [p["name"] for p in IS.bound_patches(tmp_path, _with_vent())] == ["feed", "exit", "pipe"]


def test_without_the_problems_record_it_is_said_on_the_verdict(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_module(name, *a, **k):
        if name == "meshpipeline.contracts" and a and a[2] and "problems_to_fix" in a[2]:
            raise ImportError("no problems_to_fix")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_module)
    IS.write_left_as_wall(tmp_path, {"vent": IS.left_as_wall_words("vent", [0.15, 0.0, 0.0])})
    assert IS.openings_as_problems(tmp_path) == []
    assert "vent" in openings_not_meshed(tmp_path)


def test_with_the_problems_record_it_is_a_problem_to_fix_said_once(tmp_path, monkeypatch):
    import sys
    import types

    import meshpipeline.contracts as contracts
    rows: list = []
    fake = types.ModuleType("meshpipeline.contracts.problems_to_fix")
    fake.add = lambda ws, words, label="", where="": rows.append((words, label, where))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "meshpipeline.contracts.problems_to_fix", fake)
    monkeypatch.setattr(contracts, "problems_to_fix", fake, raising=False)
    said = IS.left_as_wall_words("vent", [0.15, 0.0, 0.0])
    IS.write_left_as_wall(tmp_path, {"vent": said})
    assert rows == [("O" + said[1:] + ".", "an opening was left as wall", "vent")]
    assert IS.openings_as_problems(tmp_path) == ["vent"]
    # the verdict still knows it was not meshed (never a missing opening) but does not say it a second time
    assert "vent" in openings_not_meshed(tmp_path)


def test_a_staging_with_every_opening_bound_leaves_no_record(tmp_path):
    IS.write_left_as_wall(tmp_path, {"vent": "x"})
    st = IS.stage_triangles(_tube(0.05), intake_patches=_ports())
    IS.write_staged(st, tmp_path / "_internal_stls")
    assert IS.openings_left_as_wall(tmp_path) == {} and openings_not_meshed(tmp_path) == {}
    assert [p["name"] for p in IS.bound_patches(tmp_path, _ports())] == ["feed", "exit", "pipe"]
