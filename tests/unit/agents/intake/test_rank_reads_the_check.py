# Responsibility: Verify CHAT-N7 part 1 - the plan's engine ranking at intake carries what the part check already
#       counted (dev, 12 Dec, Motor_Yacht_probe.3dm, "external CFD": the card said the snapped cube mesh while the
#       check held 20,437 of 20,641 faces in no solid and the run's own measuring put hex core first by ENG-13). A file
#       the check counted loose faces (or open edges, for triangles) in ranks hex core first for external flow; a clean
#       part and a session with no check record rank as before; nothing is fetched or measured in the turn.
# Boundaries: the stores stubbed; the ranking itself is engines/fitness's.
from __future__ import annotations

import asyncio

import pytest

import meshpipeline.agents.intake.agent as intake
from meshpipeline.agents.intake import measured_choice as mc
from meshpipeline.application import geometry_check as GC

YACHT = {"read_as": "cad", "loose_faces": {"rule": "LOOSE-2", "faces": 20641, "loose": 20437, "solids": 3},
         "edge_health": {"open": 81234, "shared": 1200, "branching": 0, "loose_faces": 20437, "faces": 20641,
                         "solids": 3}}
CLEAN = {"read_as": "cad", "edge_health": {"open": 0, "shared": 412, "branching": 0, "loose_faces": 0, "faces": 140,
                                           "solids": 1}}


@pytest.fixture
def turn(monkeypatch):
    """A confirm's turn for external CFD with the check record given; every reader of the upload fails the test."""
    def trap(*_a, **_k):
        raise AssertionError("a chat turn read or measured the upload")

    from meshpipeline.cad import shape_traits as ST
    from meshpipeline.cad.ingest import canonical as C
    monkeypatch.setattr(C, "canonicalise", trap)
    monkeypatch.setattr(ST, "measure_file", trap)
    monkeypatch.setattr(ST, "read_triangles", trap)
    held: dict = {"facts": None, "kept": None}
    monkeypatch.setattr(GC, "read_check", lambda _sid: ({"facts": held["facts"]} if held["facts"] is not None
                                                       else None))
    monkeypatch.setattr(mc, "kept_traits", lambda *_a, **_k: held["kept"])

    def rank(facts=None, kept=None):
        held["facts"], held["kept"] = facts, kept
        state = {"session_id": "sess-n7", "purpose": "external_cfd", "input_kind": "solid-body",
                 "source_ref": {"original_filename": "Motor_Yacht_probe.3dm", "suffix_hint": ".3dm"}}
        return asyncio.run(intake._measured_recommendation(state, [{"role": "user", "content": "external CFD"}]))
    return rank


def test_a_file_the_check_counted_loose_faces_in_ranks_hex_core_first_for_external_flow(turn):
    rec = turn(YACHT)
    assert rec is not None and rec.engine == "bodyfit", rec and rec.ranking
    assert rec.fit_of("bodyfit").rule == "ENG-13"
    assert rec.traits["closed"] is False and mc.FROM_THE_CHECK in rec.traits["notes"]
    # still never said to be a measured shape: the fact is the check's count, said as such
    assert not mc.measured(rec)


def test_a_clean_part_and_a_session_with_no_check_rank_as_before(turn, monkeypatch):
    now = {"missing": turn(None), "clean": turn(CLEAN)}
    # today: the same turns without the check's facts read
    monkeypatch.setattr(mc, "with_check_facts", lambda traits, *_a, **_k: traits)
    today = {"missing": turn(None), "clean": turn(CLEAN)}
    for case in ("missing", "clean"):
        assert now[case] is not None and today[case] is not None
        assert now[case].ranking == today[case].ranking and now[case].engine == today[case].engine, case
        assert now[case].traits.get("closed") is None, case


def test_traits_the_worker_measured_are_never_overwritten_by_the_count():
    from meshpipeline.cad.shape_traits import ShapeTraits
    kept = ShapeTraits(flow="external", input_kind="solid-body", form="cad", closed=True, n_triangles=1000)
    assert mc.facts_from_check(YACHT) == {"closed": False}
    # (with_check_facts reads the check itself; here the fill is checked on its own)
    base = kept.as_dict()
    assert {k: v for k, v in mc.facts_from_check(YACHT).items() if base.get(k) is None} == {}


def test_what_the_check_counts_says_not_closed_and_nothing_else():
    assert mc.facts_from_check(None) == {} and mc.facts_from_check({}) == {}
    assert mc.facts_from_check(CLEAN) == {}
    # a triangle file with open or branching edges is not one closed solid either
    assert mc.facts_from_check({"read_as": "mesh", "edge_health": {"open": 3, "branching": 0}}) == {"closed": False}
    assert mc.facts_from_check({"read_as": "mesh", "edge_health": {"open": 0, "branching": 2}}) == {"closed": False}
    # a CAD file's open B-rep edges alone (seams, unsewn faces) claim nothing: only faces in no solid do
    assert mc.facts_from_check({"read_as": "cad", "edge_health": {"open": 12, "loose_faces": 0}}) == {}


def test_with_no_kept_traits_and_a_loose_count_the_traits_say_not_closed(monkeypatch):
    monkeypatch.setattr(GC, "read_check", lambda _sid: {"facts": YACHT})
    got = mc.with_check_facts(None, "sess", "external", "solid-body")
    assert got.closed is False and got.flow == "external" and not got.measured
    assert mc.NOT_MEASURED in got.notes and mc.FROM_THE_CHECK in got.notes
    monkeypatch.setattr(GC, "read_check", lambda _sid: None)
    assert mc.with_check_facts(None, "sess", "external", "solid-body") is None
