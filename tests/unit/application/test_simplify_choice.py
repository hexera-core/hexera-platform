# Responsibility: Verify CAD simplification's per-run choice end to end on the host: the FEA stage offers the box only
# where the deployment has simplification on, the confirmation stores the tick, the run reads it back as True only for
# a stored `simplify: true`, and the declaration says so in words.
# Boundaries: the object store is stood in for; no database, no worker, no browser (tests/ui/test_fea_stage_simplify.py
# drives the box itself).
from __future__ import annotations

import asyncio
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
    assert conf.confirmed_simplify_choice(SID)[0] is asked


def test_no_session_or_no_record_is_not_asked(monkeypatch):
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store({}))
    assert conf.confirmed_simplify_choice(SID)[0] is False
    assert conf.confirmed_simplify_choice("")[0] is False


def test_the_declaration_says_it_only_when_ticked():
    assert "Simplify: on" in conf.simplify_sentence(True) and "0.1%" in conf.simplify_sentence(True)
    # the budget is the removed features' total, never each one's (verify.verify_package)
    assert "together under 0.1%" in conf.simplify_sentence(True)
    assert "together under 0.1%" in conf.simplify_sentence(True, own_load=True)
    assert conf.simplify_sentence(False) == ""
    assert conf.simplify_sentence(False, own_load=True) == ""


def test_with_both_roles_marked_the_declaration_never_names_the_standard_load():
    # the marked-faces sentence that follows says the check solves under the customer's load: this one must agree
    said = conf.simplify_sentence(True, own_load=True)
    assert said.startswith("Simplify: on") and "0.1%" in said
    assert "standard" not in said and "you marked" in said
    assert "standard test load" in conf.simplify_sentence(True)


def test_the_box_is_offered_only_on_the_fea_stage_with_the_deployment_switch_on(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert route.simplify_offer(fea_check.STAGE_FEA, {}) == {"simplify_available": True, "simplify": False,
                                                             "simplify_budget_pct": 0.1, "simplify_marks": {"held": [], "loaded": []},
                                                "simplify_marks_lost": False, "simplify_can_mark": True}
    assert route.simplify_offer(fea_check.STAGE_FEA, {"simplify": True}) == {"simplify_available": True,
                                                                             "simplify": True,
                                                                             "simplify_budget_pct": 0.1, "simplify_marks": {"held": [], "loaded": []},
                                                "simplify_marks_lost": False, "simplify_can_mark": True}
    assert route.simplify_offer("cfd", {})["simplify_available"] is False
    assert route.simplify_offer(None, None) == {"simplify_available": False, "simplify": False,
                                                "simplify_budget_pct": 0.1, "simplify_marks": {"held": [], "loaded": []},
                                                "simplify_marks_lost": False, "simplify_can_mark": True}
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert route.simplify_offer(fea_check.STAGE_FEA, {"simplify": True})["simplify_available"] is False


@pytest.mark.parametrize("fmt, offered", [("step", True), (".STP", True), ("", True), (None, True), ("iges", False),
                                         ("igs", False), ("brep", False), ("x_t", False), ("stl", False)])
def test_the_box_is_offered_only_for_a_step_upload(monkeypatch, fmt, offered):
    # the run simplifies STEP only; an IGES reaches it as STEP only when the repair converted it, which most do not;
    # a check that did not say is offered (the run says `format` if it is not a STEP)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert route.simplify_offer(fea_check.STAGE_FEA, {}, source_format=fmt)["simplify_available"] is offered


def test_the_confirmation_body_carries_the_tick_and_defaults_to_no():
    assert route.ConfirmIn(input_kind="solid-body", flow="external").simplify is False
    body = route.ConfirmIn(input_kind="solid-body", flow="external", simplify=True)
    # the stored record is the body as dumped, so the run reads back exactly what the form sent
    assert body.model_dump()["simplify"] is True


def test_what_the_form_confirms_is_what_the_run_reads(monkeypatch):
    body = route.ConfirmIn(input_kind="solid-body", flow="external", simplify=True)
    _stored(monkeypatch, {"confirmed_at": 1.0, **body.model_dump()})
    assert conf.confirmed_simplify_choice(SID)[0] is True


MARKED = {"held": [{"id": "Face_1", "label": "a", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}],
          "loaded": [{"id": "Face_2", "label": "b", "sig": {"area_m2": 1e-4, "centroid_m": [0.1, 0, 0]}}],
          "diag_m": 0.2}


def test_the_run_reads_marked_supports_and_loads_only_beside_a_tick(monkeypatch):
    _stored(monkeypatch, {"simplify": True, "simplify_faces": MARKED})
    assert conf.confirmed_simplify_choice(SID)[1] == MARKED
    _stored(monkeypatch, {"simplify": False, "simplify_faces": MARKED})
    assert conf.confirmed_simplify_choice(SID)[1] == {}                 # not ticked: nothing to solve under
    held_only = {**MARKED, "loaded": []}
    _stored(monkeypatch, {"simplify": True, "simplify_faces": held_only})
    assert conf.confirmed_simplify_choice(SID)[1] == held_only          # held alone: kept, under the standard load
    _stored(monkeypatch, {"simplify": True, "simplify_faces": {**MARKED, "held": [], "loaded": []}})
    assert conf.confirmed_simplify_choice(SID)[1] == {}
    _stored(monkeypatch, {"simplify": True})
    assert conf.confirmed_simplify_choice(SID)[1] == {} and conf.confirmed_simplify_choice("")[1] == {}


def _verify_from_map(session_id, faces):
    known = {"Face_1": {"area_m2": 1e-4, "centroid_m": [0, 0, 0], "normal": [-1, 0, 0]},
             "Face_2": {"area_m2": 1e-4, "centroid_m": [0.1, 0, 0], "normal": [1, 0, 0]}}
    kept = [{"id": f["id"], "label": f"Face {f['id'][5:]}", "sig": known[f["id"]]} for f in faces if f["id"] in known]
    return kept, [f.get("label") or f["id"] for f in faces if f["id"] not in known]


MAP = object()


@pytest.fixture
def face_map(monkeypatch):
    # the session kept a map (token "t1"): the marks check reads it once (face_pick.snapshot) and checks against it
    from meshpipeline.application import face_pick
    monkeypatch.setattr(face_pick, "snapshot", lambda sid: (MAP, 1.0, "t1"))
    monkeypatch.setattr(face_pick, "verify_on", lambda fm, scale, faces: _verify_from_map("", faces) if fm is MAP
                        else (_ for _ in ()).throw(AssertionError("another map")))
    monkeypatch.setattr(face_pick, "diag_on", lambda fm, scale: 0.2)


def _body(**kw):
    # each mark made on the fixture's map ("t1", as face_at's answer names it) unless the test says another
    for role in ("simplify_held", "simplify_loaded"):
        if role in kw:
            kw[role] = [{"map": "t1", **f} for f in kw[role]]
    return route.ConfirmIn(input_kind="solid-body", flow="external", simplify=True, **kw)


def test_a_mark_made_on_another_map_refuses_the_confirmation(face_map):
    # the check ran again while the form was open and numbered the faces anew: Face_1 is on the new map too, but may
    # be ANOTHER face - kept, the check would protect and load the wrong one. Refused, to be marked again
    import asyncio

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}],
                                                   simplify_loaded=[{"id": "Face_2", "map": "t0"}])))
    assert err.value.status_code == 409 and err.value.detail == route.MARKS_GONE
    # none at all (a client that never sent one): its own words - a reload would not help, so never MARKS_GONE
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}],
                                                   simplify_loaded=[{"id": "Face_2", "map": ""}])))
    assert err.value.status_code == 422 and err.value.detail == route.MARKS_UNPLACED


def test_marked_supports_and_loads_are_reread_against_the_face_map(face_map, monkeypatch):
    from meshpipeline.application import face_pick
    # ONE read: a second look at the record (a check that kept a new map meanwhile) is never taken
    reads: list = []
    monkeypatch.setattr(face_pick, "snapshot", lambda sid: reads.append(sid) or (MAP, 1.0, "t1"))
    import asyncio
    out = asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1", "label": "client words"}],
                                                     simplify_loaded=[{"id": "Face_2"}])))
    assert [f["id"] for f in out["held"]] == ["Face_1"] and out["held"][0]["label"] == "Face 1"   # the map's words
    assert out["loaded"][0]["sig"]["centroid_m"] == [0.1, 0, 0] and out["diag_m"] == 0.2
    assert out["map"] == "t1"                       # the token of the very map the marks were checked against
    assert reads == [SID]
    assert conf.marked_faces_sentence(out) == ("Simplification solves under the supports and loads marked on the "
                                                "part: 1 held face, 1 loaded face.")


def test_one_role_alone_is_kept_and_said_to_use_the_standard_load(face_map):
    import asyncio
    out = asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}, {"id": "Face_2"}])))
    assert [f["id"] for f in out["held"]] == ["Face_1", "Face_2"] and out["loaded"] == []
    assert conf.marked_faces_sentence(out) == (
        "Simplification keeps every feature on or next to the 2 held faces marked on the part, and solves under the "
        "standard test load (mark where it is loaded too to use your own).")
    out = asyncio.run(route._marked_faces(SID, _body(simplify_loaded=[{"id": "Face_2"}])))
    assert out["held"] == [] and "1 loaded face marked" in conf.marked_faces_sentence(out)


def test_marking_needs_the_tick(face_map):
    import asyncio
    held = [{"id": "Face_1"}]
    assert asyncio.run(route._marked_faces(SID, _body())) == {}
    unticked = route.ConfirmIn(input_kind="solid-body", flow="external", simplify_held=held,
                               simplify_loaded=[{"id": "Face_2"}])
    assert asyncio.run(route._marked_faces(SID, unticked)) == {}


def test_a_face_not_on_the_model_refuses_the_confirmation_to_be_marked_again(face_map, monkeypatch):
    # the check ran again while the form was open: a mark promises its features are kept, so one that is gone - or
    # every one - refuses the confirmation (nothing stored), never a ticked record that protects nothing
    import asyncio

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}],
                                                   simplify_loaded=[{"id": "Face_9", "label": "Face 9"}])))
    assert err.value.status_code == 409 and err.value.detail == route.MARKS_GONE
    from meshpipeline.application import face_pick
    monkeypatch.setattr(face_pick, "verify_on",
                        lambda fm, scale, faces: ([], [str(f.get("label") or f["id"]) for f in faces]))
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1", "label": "Face 1"}])))
    assert err.value.status_code == 409 and err.value.detail == route.MARKS_GONE


def test_marks_with_no_face_map_at_all_refuse_the_confirmation(face_map, monkeypatch):
    # the check re-ran or its map is gone: every mark would be dropped and nothing on the marked faces protected - the
    # confirmation is refused (nothing stored) and the part reloaded, where marking is offered only on a map
    import asyncio

    from fastapi import HTTPException

    from meshpipeline.application import face_pick
    monkeypatch.setattr(face_pick, "snapshot", lambda sid: (None, 1.0, ""))
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}], simplify_loaded=[{"id": "Face_2"}])))
    assert err.value.status_code == 409 and err.value.detail == route.MARKS_NO_MAP
    assert asyncio.run(route._marked_faces(SID, _body())) == {}                   # no marks: nothing to check, fine

    def _down(sid):
        raise OSError("store timeout")
    monkeypatch.setattr(face_pick, "snapshot", _down)
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}])))
    assert err.value.status_code == 503 and err.value.detail == route.MARKS_UNCHECKED


def test_a_face_map_that_cannot_be_read_refuses_the_confirmation_to_be_pressed_again(face_map, monkeypatch):
    # a store timeout or a corrupt map: a mark promises its features are kept, so dropped unchecked the run would remove
    # a feature on a marked face - the confirmation is refused (nothing stored) and confirmed again
    import asyncio

    from fastapi import HTTPException

    from meshpipeline.application import face_pick

    def _down(fm, scale, faces):
        raise OSError("a corrupt map")
    monkeypatch.setattr(face_pick, "verify_on", _down)
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1", "label": "Top face"}],
                                                   simplify_loaded=[{"id": "Face_2"}])))
    assert err.value.status_code == 503 and err.value.detail == route.MARKS_UNCHECKED


def test_a_face_marked_twice_refuses_the_confirmation(face_map):
    import asyncio

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as twice:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}], simplify_loaded=[{"id": "Face_1"}])))
    assert twice.value.status_code == 422 and "both" in twice.value.detail
    with pytest.raises(ValueError):
        _body(simplify_held=[{"id": "Face_1; drop"}])                # the id pattern holds at the edge


def test_the_confirmation_reads_the_marks_before_it_words_the_choice():
    # the declaration's simplify sentence must know whether both roles were marked (it then names the customer's load)
    import inspect
    body = inspect.getsource(route)
    at = body.index("choice_sentences({")
    assert body.rindex("await _marked_faces(", 0, at) > body.rindex("def ", 0, at)
    assert '"simplify_faces": simplify_faces' in body[at:at + 200]


def test_the_words_promise_the_budget_the_deployment_runs(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_BUDGET", 0.005)
    assert "under 0.5% change" in conf.simplify_sentence(True) and "0.1%" not in conf.simplify_sentence(True)
    assert "under 0.5% change" in conf.simplify_sentence(True, own_load=True)
    assert route.simplify_offer(fea_check.STAGE_FEA, {})["simplify_budget_pct"] == 0.5


def test_the_tick_and_its_marks_come_from_one_read(monkeypatch):
    reads = []

    class _Counting(_Store):
        def get_bytes(self, *, object_key):
            reads.append(object_key)
            return super().get_bytes(object_key=object_key)
    from meshpipeline.application.geometry_check import check_object_key
    faces = {"held": [{"id": "Face_1"}], "loaded": [], "diag_m": 0.2}
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Counting(
        {check_object_key(SID, "confirmed.json"): json.dumps({"simplify": True, "simplify_faces": faces}).encode()}))
    assert conf.confirmed_simplify_choice(SID) == (True, faces) and len(reads) == 1
    assert conf.confirmed_simplify_choice("") == (False, {})


def test_the_run_reads_the_choice_once():
    import inspect

    from meshpipeline.application import pipeline_run
    body = inspect.getsource(pipeline_run)
    assert "confirmed_simplify_choice" in body
    from meshpipeline.application import geometry_confirmation
    assert not hasattr(geometry_confirmation, "confirmed_simplify")           # no second reader to pair two reads with


def test_a_face_marked_held_and_loaded_on_a_kept_tick_is_refused_in_plain_words():
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as err:
        asyncio.run(route._marked_faces(SID, _body(simplify_held=[{"id": "Face_1"}],
                                                   simplify_loaded=[{"id": "Face_1"}])))
    assert err.value.status_code == 422 and "both where the part is held and where it is loaded" in err.value.detail


def test_the_offer_shows_the_confirmed_marks_with_the_confirmed_tick(monkeypatch):
    # a form drawn again (a reload, a change of unit) shows them, so confirming again keeps them
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    confirmed = {"simplify": True, "simplify_faces": {
        "held": [{"id": "Face_2", "label": "Face 2", "sig": {"area_m2": 1e-4}}], "loaded": [{"id": "Face_7"}],
        "diag_m": 0.2}}
    offer = route.simplify_offer(fea_check.STAGE_FEA, confirmed)
    # each with the token of the map it was stored against, sent back with it (none stored here: "")
    assert offer["simplify_marks"] == {"held": [{"id": "Face_2", "label": "Face 2", "map": ""}],
                                       "loaded": [{"id": "Face_7", "label": "Face_7", "map": ""}]}
    with_map = {**confirmed, "simplify_faces": {**confirmed["simplify_faces"], "map": "t1"}}
    assert {f["map"] for r in route.simplify_offer(fea_check.STAGE_FEA, with_map)["simplify_marks"].values()
            for f in r} == {"t1"}
    assert route.simplify_offer(fea_check.STAGE_FEA, {**confirmed, "simplify": False})["simplify_marks"] == {
        "held": [], "loaded": []}
    assert route.simplify_offer(fea_check.STAGE_FEA, {})["simplify_marks"] == {"held": [], "loaded": []}
    # no face map kept (the check re-ran without one): shown again, they could never be lit and every confirmation
    # carrying them would be refused (MARKS_NO_MAP) - so none are shown, and the form can be confirmed
    assert route.simplify_offer(fea_check.STAGE_FEA, confirmed, has_faces=False)["simplify_marks"] == {
        "held": [], "loaded": []}
    assert route.simplify_offer(fea_check.STAGE_FEA, confirmed, has_faces=False)["simplify"] is True
    # ...and the form is told, so the tick is never left protecting nothing without a word
    assert route.simplify_offer(fea_check.STAGE_FEA, confirmed, has_faces=False)["simplify_marks_lost"] is True
    assert route.simplify_offer(fea_check.STAGE_FEA, confirmed)["simplify_marks_lost"] is False
    assert route.simplify_offer(fea_check.STAGE_FEA, {"simplify": True}, has_faces=False)["simplify_marks_lost"] is False


def test_the_check_shows_marks_again_only_on_the_map_they_were_made_on(monkeypatch):
    # a check run again keeps a new map (a new token), which may number the faces anew: marks shown again there would
    # name other faces. And a token whose map will not load is no map, or the form would loop on 409
    import asyncio
    import inspect

    from meshpipeline.application import face_pick
    confirmed = {"simplify": True, "simplify_faces": {"held": [{"id": "Face_2"}], "loaded": [], "diag_m": 0.2,
                                                      "map": "t1"}}
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: "t1")
    assert asyncio.run(route._has_face_map(SID, confirmed)) is True
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: "t2")             # the check ran again
    assert asyncio.run(route._has_face_map(SID, confirmed)) is False
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: "")               # no map that loads
    assert asyncio.run(route._has_face_map(SID, confirmed)) is False
    no_token = {**confirmed, "simplify_faces": {k: v for k, v in confirmed["simplify_faces"].items() if k != "map"}}
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: "t1")
    assert asyncio.run(route._has_face_map(SID, no_token)) is False               # made on a map nobody named

    def _down(sid, facts):
        raise OSError("store")
    monkeypatch.setattr(face_pick, "token_of", _down)
    assert asyncio.run(route._has_face_map(SID, confirmed)) is True               # unknown: the confirmation decides
    # nothing to show: no read at all
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: (_ for _ in ()).throw(AssertionError("read")))
    assert asyncio.run(route._has_face_map(SID, {"simplify": True})) is True
    assert asyncio.run(route._has_face_map(SID, {**confirmed, "simplify": False})) is True
    # from the record as stored, kept before the payload's facts are popped (behaviour: test_geometry_fea_confirm
    # test_confirmed_marks_come_back_on_the_map_they_were_made_on)
    assert "_has_face_map(str(session_id), mine, stored_facts)" in inspect.getsource(route)


def test_faces_can_be_marked_only_where_a_face_map_loads(monkeypatch):
    # no face map (not kept yet, or never): a "Mark where it's held" button could only fail on every click
    import asyncio
    import inspect

    from meshpipeline.application import face_pick
    seen = []
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: seen.append(facts) or "t1")
    assert asyncio.run(route._can_mark(SID, {"face_map": {"token": "t1"}})) is True
    assert seen == [{"face_map": {"token": "t1"}}]
    monkeypatch.setattr(face_pick, "token_of", lambda sid, facts: "")
    assert asyncio.run(route._can_mark(SID, None)) is False

    def _down(sid, facts):
        raise OSError("store")
    monkeypatch.setattr(face_pick, "token_of", _down)
    assert asyncio.run(route._can_mark(SID, {})) is True                          # unknown: offered, as before
    # asked only where the box is offered (no store read on a flow part's poll), from the facts as stored
    src = inspect.getsource(route)
    assert 'if offer["simplify_available"]:\n            offer["simplify_can_mark"] = await _can_mark(str(session_id), stored_facts)' in src


def test_the_map_s_token_is_read_from_the_facts_already_read(monkeypatch):
    # GET /check is polled: the token comes from the record it read, and the map's load is cached per token
    from meshpipeline.application import face_pick
    monkeypatch.setattr(face_pick, "_load", lambda sid, token, kept=None: object() if token == "t1" else None)
    assert face_pick.token_of(SID, {face_pick.FACT_KEY: {"token": "t1"}}) == "t1"
    assert face_pick.token_of(SID, {face_pick.FACT_KEY: {"token": "t2"}}) == ""      # its map does not load
    assert face_pick.token_of(SID, {}) == "" and face_pick.token_of(SID, None) == ""
