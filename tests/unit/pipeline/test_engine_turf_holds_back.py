# Responsibility: Verify a run is never moved on its own to an engine whose declared turf marks the case weak or outside (INT-tmp29).
"""INT-tmp29: the hex core takes a triangle file in internal flow (INT-tmp1) but declares it weak there - no delivered
evidence yet - so a broken cfMesh run on such a file is not moved to it; on a CAD file, where it is at home, it stays
a rung. Synthetic run states only."""
from __future__ import annotations

from tests.unit.pipeline.test_engine_passage_capability import _cfmesh_broke

from meshpipeline.pipeline import engine_fallback as lad

_STEP = {"ref": {"original_filename": "part.step", "suffix_hint": ".step"}}


def test_the_hex_core_is_held_back_on_a_triangle_file_in_internal_flow():
    st = _cfmesh_broke(passages=2)
    assert lad.turf_holds_back("bodyfit", st)
    assert "bodyfit" not in [r.engine for r in lad.ladder(st)]
    assert "bodyfit" not in lad.able_engines(st)


def test_the_hex_core_stays_a_rung_on_a_cad_file_where_it_is_at_home():
    st = _cfmesh_broke(passages=2, geometry=_STEP)
    assert not lad.turf_holds_back("bodyfit", st)
    assert "bodyfit" in [r.engine for r in lad.ladder(st)]
    # asked about another form: what a CAD file of the same request would allow
    assert not lad.turf_holds_back("bodyfit", _cfmesh_broke(passages=2), form="cad")


def test_a_broken_cfmesh_run_on_a_triangle_file_uses_its_own_way_on_first():
    st = _cfmesh_broke(passages=2, tried=("netgen",))
    d = lad.decide(st, record=lad.with_attempt(st, lad.classify(st)), now=0.0)
    assert d.switch_to != "bodyfit" and not d.switch


def test_a_fact_the_request_does_not_carry_says_nothing():
    st = _cfmesh_broke(passages=2, purpose="")
    assert not lad.turf_holds_back("bodyfit", st)
    assert not lad.turf_holds_back("no-such-engine", _cfmesh_broke(passages=2))
