# Responsibility: Verify CAD simplification's per-run choice end to end on the host: the FEA stage offers the box only
# where the deployment has simplification on, the confirmation stores the tick, the run reads it back as True only for
# a stored `simplify: true`, and the declaration says so in words.
# Boundaries: the object store is stood in for; no database, no worker, no browser (tests/ui/test_fea_stage_simplify.py
# drives the box itself).
from __future__ import annotations

import json

import pytest

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.api.v1 import geometry as route
from meshpipeline.application import fea_check
from meshpipeline.application import geometry_confirmation as conf
from meshpipeline.contracts import object_storage

SID = "aaaa1111-2222-4222-b222-aaaaaaaaaaaa"


class _Store:
    def __init__(self, objects: dict):
        self.objects = dict(objects)

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        return self.objects[object_key]


def _stored(monkeypatch, record) -> None:
    from meshpipeline.application.geometry_check import check_object_key
    raw = record if isinstance(record, bytes) else json.dumps(record).encode()
    monkeypatch.setattr(object_storage, "get_object_store",
                        lambda: _Store({check_object_key(SID, "confirmed.json"): raw}))


@pytest.mark.parametrize("record, asked", [
    ({"simplify": True}, True),
    ({"simplify": False}, False),
    ({}, False),
    ({"simplify": "true"}, False),     # only a real boolean is a tick
    ({"simplify": 1}, False),
    (["simplify"], False),
    (b"not json", False),
])
def test_the_run_reads_a_tick_only_from_a_stored_true(monkeypatch, record, asked):
    _stored(monkeypatch, record)
    assert conf.confirmed_simplify(SID) is asked


def test_no_session_or_no_record_is_not_asked(monkeypatch):
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store({}))
    assert conf.confirmed_simplify(SID) is False
    assert conf.confirmed_simplify("") is False


def test_the_declaration_says_it_only_when_ticked():
    assert "Simplify: on" in conf.simplify_sentence(True) and "0.1%" in conf.simplify_sentence(True)
    assert conf.simplify_sentence(False) == ""


def test_the_box_is_offered_only_on_the_fea_stage_with_the_deployment_switch_on(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert route.simplify_offer(fea_check.STAGE_FEA, {}) == {"simplify_available": True, "simplify": False}
    assert route.simplify_offer(fea_check.STAGE_FEA, {"simplify": True}) == {"simplify_available": True,
                                                                             "simplify": True}
    assert route.simplify_offer("cfd", {})["simplify_available"] is False
    assert route.simplify_offer(None, None) == {"simplify_available": False, "simplify": False}
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert route.simplify_offer(fea_check.STAGE_FEA, {"simplify": True})["simplify_available"] is False


def test_the_confirmation_body_carries_the_tick_and_defaults_to_no():
    assert route.ConfirmIn(input_kind="solid-body", flow="external").simplify is False
    body = route.ConfirmIn(input_kind="solid-body", flow="external", simplify=True)
    # the stored record is the body as dumped, so the run reads back exactly what the form sent
    assert body.model_dump()["simplify"] is True


def test_what_the_form_confirms_is_what_the_run_reads(monkeypatch):
    body = route.ConfirmIn(input_kind="solid-body", flow="external", simplify=True)
    _stored(monkeypatch, {"confirmed_at": 1.0, **body.model_dump()})
    assert conf.confirmed_simplify(SID) is True


MARKED = {"held": [{"id": "Face_1", "label": "a", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}],
          "loaded": [{"id": "Face_2", "label": "b", "sig": {"area_m2": 1e-4, "centroid_m": [0.1, 0, 0]}}],
          "diag_m": 0.2}


def test_the_run_reads_marked_supports_and_loads_only_beside_a_tick(monkeypatch):
    _stored(monkeypatch, {"simplify": True, "simplify_faces": MARKED})
    assert conf.confirmed_simplify_faces(SID) == MARKED
    _stored(monkeypatch, {"simplify": False, "simplify_faces": MARKED})
    assert conf.confirmed_simplify_faces(SID) == {}                 # not ticked: nothing to solve under
    _stored(monkeypatch, {"simplify": True, "simplify_faces": {**MARKED, "loaded": []}})
    assert conf.confirmed_simplify_faces(SID) == {}                 # held alone is no load case
    _stored(monkeypatch, {"simplify": True})
    assert conf.confirmed_simplify_faces(SID) == {} and conf.confirmed_simplify_faces("") == {}
