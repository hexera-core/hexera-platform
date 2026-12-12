# Responsibility: Verify LOOSE-3 (dev, 11 Dec, the yacht as external CFD: "Input: Solid body" and "Hex core can mesh
# this part for External CFD" on a model whose faces are 99% in no solid): a model that is mostly loose surfaces says
# so on the plan card's Input row, its Checked line says how flow around it is meshed (hex core wraps the surfaces
# into one closed wall first; with the wrap off, what happens instead; another flow engine meshes them as drawn), and
# the chat's facts carry the same words.
# Boundaries: the brief's checks and labels from a brief dict; the check record stubbed; no CAD, no model.
from __future__ import annotations

import pytest

from meshpipeline.application import intake_brief as IB
from meshpipeline.application import loose_surface as LS

YACHT = {"rule": "LOOSE-2", "faces": 20641, "loose": 20437, "solids": 28}


def _brief(engine: str, purpose: str = "external_cfd", **more) -> dict:
    return {"purpose": purpose, "engine": engine, "input_kind": "solid-body", "dimensionality": "3d",
            "requirements_text": "x", "review_brief_text": "y", "loose_surfaces": LS.mostly_loose(
                {"loose_faces": YACHT}), **more}


@pytest.fixture
def supported(monkeypatch):
    from meshpipeline.agents.intake import validation
    monkeypatch.setattr(validation, "check_engine_compatibility", lambda e, p, k: {"result": "supported"})


def _engine_row(brief: dict) -> dict:
    return next(c for c in IB.build_checks(brief) if c["id"] == "engine_compatible")


def test_only_a_model_mostly_of_loose_surfaces_counts():
    assert LS.mostly_loose({"loose_faces": YACHT}) == {"faces": 20641, "loose": 20437, "solids": 28}
    assert LS.mostly_loose({"loose_faces": {"faces": 100, "loose": 7, "solids": 36}}) is None     # a stray sheet
    assert LS.mostly_loose({}) is None and LS.mostly_loose(None) is None


def test_hex_core_says_it_wraps_the_surfaces_first(supported, monkeypatch):
    monkeypatch.setattr(LS, "wrap_on", lambda: True)
    row = _engine_row(_brief("bodyfit"))
    assert row["status"] == "pass"
    assert "wraps the loose surfaces into one closed wall first, then meshes the flow around" in row["label"]
    assert "can mesh this part" not in row["label"]


def test_with_the_wrap_off_the_card_says_what_happens_instead(supported, monkeypatch):
    monkeypatch.setattr(LS, "wrap_on", lambda: False)
    row = _engine_row(_brief("bodyfit"))
    assert "the wrap is off here" in row["label"] and "standard mesher meshes the surfaces as drawn" in row["label"]


def test_another_flow_engine_meshes_them_as_drawn_and_wraps_only_when_that_fails(supported, monkeypatch):
    monkeypatch.setattr(LS, "wrap_on", lambda: True)
    row = _engine_row(_brief("snappy"))
    assert "meshes the flow around the loose surfaces as drawn" in row["label"] and "wrapped into one closed" in \
        row["label"]


def test_a_solid_model_or_internal_flow_keeps_the_card_as_it_was(supported):
    plain = _brief("bodyfit")
    plain.pop("loose_surfaces")
    assert _engine_row(plain)["label"].endswith("can mesh this part for External CFD")
    assert "can mesh this part" in _engine_row(_brief("snappy", purpose="internal_cfd"))["label"]


def test_the_input_row_says_loose_surfaces_never_solid_body():
    brief = _brief("bodyfit")
    IB._add_display_labels(brief)
    assert brief["input_kind_label"] == "Loose surfaces (20,437 of 20,641 faces are in no solid)"
    plain = _brief("bodyfit")
    plain.pop("loose_surfaces")
    IB._add_display_labels(plain)
    assert plain["input_kind_label"] != brief["input_kind_label"]


def test_the_brief_reads_the_count_from_the_part_check(monkeypatch):
    from meshpipeline.application import geometry_check
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {"facts": {"loose_faces": YACHT}})
    assert LS.of_session("s-yacht") == {"faces": 20641, "loose": 20437, "solids": 28}
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: (_ for _ in ()).throw(RuntimeError("down")))
    assert LS.of_session("s-yacht") is None


def test_the_chat_gets_the_cards_words(monkeypatch):
    monkeypatch.setattr(LS, "wrap_on", lambda: True)
    fact = LS.chat_count_fact({"loose_faces": YACHT})
    assert fact["the_model_is"] == LS.input_words(LS.mostly_loose({"loose_faces": YACHT}))
    how = fact["how_it_is_meshed_for_flow_around_it"]
    assert how["with hex core"] == LS.meshed_words("bodyfit") and "wraps" in how["with hex core"]
    assert "as drawn" in how["with snappyHexMesh or cfMesh"]
    assert LS.chat_count_fact({"loose_faces": {"faces": 100, "loose": 7, "solids": 36}}) is None
    # through the reply writer's part facts: a flow model with no bodies still carries it
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.application import model_spec as SPEC
    monkeypatch.setattr(SPEC, "_facts", lambda sid: {})
    monkeypatch.setattr(RW, "part_seen_of", lambda sid: None)
    monkeypatch.setattr(RW, "_check_facts", lambda sid: {"mostly_loose_surfaces": fact})
    assert RW.part_facts("s-yacht") == {"mostly_loose_surfaces": fact}
