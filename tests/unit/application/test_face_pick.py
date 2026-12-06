# Responsibility: Hold face picking (NOTE-17, application/face_pick) to its contract: the geometry check keeps a face
# map for every upload - a single-body CAD file and a triangle file alike - and the erasure deletes it; a click on the
# skin is answered with the face's engine name, its plain label, its signature and its triangles; a click on nothing
# names nothing; no map, no answer; picked faces sent later are re-read against the map (unknown ids dropped, the
# client's own label never trusted).
# Boundaries: the store and the fetch are stood in for; parts are built in the test.
from __future__ import annotations

import base64
import json
import shutil

import numpy as np
import pytest

from meshpipeline.application import face_pick
from meshpipeline.application import geometry_check as gc
from meshpipeline.contracts import object_storage

pytest.importorskip("OCP.BRepPrimAPI")

SID = "00000000-0000-0000-0000-00000000f1ce"
SOURCE = {"source_id": "src-1", "owner_id": "owner-1", "object_key": "uploads/part", "sha256": "0" * 64,
          "size_bytes": 1, "original_filename": "part.step", "suffix_hint": ".step"}


class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise object_storage.ObjectNotFound(object_key)
        return self.objects[object_key]

    def upload_file(self, *, local_path, object_key, **_):
        from pathlib import Path
        self.objects[object_key] = Path(local_path).read_bytes()


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: s)
    face_pick._cache.clear()
    face_pick._seen.clear()
    face_pick._missed.clear()
    return s


def _serve(monkeypatch, path):
    def fetch(ref, work):
        dest = work / f"upload{path.suffix}"
        shutil.copyfile(path, dest)
        return dest
    monkeypatch.setattr(gc, "_fetch", fetch)


def _checked(store, monkeypatch, path, scale=0.001) -> dict:
    """The face map kept for `path` as the naming keeps it, and the check stored with its facts."""
    _serve(monkeypatch, path)
    stored = {"source": {**SOURCE, "suffix_hint": path.suffix, "original_filename": f"part{path.suffix}"}}
    facts = {"scale_to_m": scale}
    gc.keep_face_map(SID, stored, facts, None)
    store.objects[gc.check_object_key(SID, "scout.json")] = json.dumps({"status": "ready", "facts": facts}).encode()
    return facts


def _plate_step(tmp_path):
    from tests import fea_fixtures as fx
    return fx.write_step(fx.plate_with_hole(), tmp_path / "plate.step")


def test_a_single_body_cad_upload_keeps_its_face_map(store, monkeypatch, tmp_path):
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    kept = facts[face_pick.FACT_KEY]
    assert kept["basis"] == "cad" and kept["faces"] >= 7 and kept["triangles"] > 0 and kept["token"]
    assert gc.check_object_key(SID, "faces.npz") in store.objects


def test_a_click_on_the_bore_answers_its_face_label_and_triangles(store, monkeypatch, tmp_path):
    _checked(store, monkeypatch, _plate_step(tmp_path))
    got = face_pick.face_at(SID, [0.0675, 0.030, 0.002], [1, 0, 0])
    assert got["id"].startswith("Face_") and got["label"].endswith("round Ø15 mm")
    assert got["sig"]["area_m2"] > 0 and len(got["sig"]["centroid_m"]) == 3
    pts = np.frombuffer(base64.b64decode(got["highlight"]["points_b64"]), dtype=np.float32).reshape(-1, 3)
    tris = np.frombuffer(base64.b64decode(got["highlight"]["tris_b64"]), dtype=np.uint32).reshape(-1, 3)
    assert len(tris) and int(tris.max()) < len(pts)
    # every highlighted point is on the bore: 7.5 mm from its axis
    assert np.allclose(np.hypot(pts[:, 0] - 0.060, pts[:, 1] - 0.030), 0.0075, atol=2e-4)


def test_a_click_on_nothing_names_nothing_and_no_map_answers_none(store, monkeypatch, tmp_path):
    assert face_pick.face_at(SID, [0.0, 0.0, 0.0]) is None                     # no check, no map
    _checked(store, monkeypatch, _plate_step(tmp_path))
    assert face_pick.face_at(SID, [0.06, 0.03, 0.5], [0, 0, 1]) == {"id": None}


def test_a_unit_confirmed_after_the_map_was_made_is_followed(store, monkeypatch, tmp_path):
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    # the user confirmed inches: the skin and the facts were rescaled by 25.4, the map was not
    facts["scale_to_m"] = 0.0254
    store.objects[gc.check_object_key(SID, "scout.json")] = json.dumps({"status": "ready", "facts": facts}).encode()
    got = face_pick.face_at(SID, [0.0675 * 25.4, 0.030 * 25.4, 0.002 * 25.4], [1, 0, 0])
    assert got["label"].endswith("round Ø15 mm")         # the label says the map's own millimetres
    assert got["sig"]["centroid_m"][0] == pytest.approx(0.060 * 25.4, rel=1e-3)


def test_a_triangle_upload_keeps_its_regions(store, monkeypatch, tmp_path):
    from tests import fea_fixtures as fx

    from meshpipeline.cad.stl_io import write_stl_binary

    tris = fx.stl_triangles(fx.plate_with_hole()) / 1000.0        # written in metres, read at scale 1
    stl = tmp_path / "plate.stl"
    write_stl_binary(stl, [(t[0].tolist(), t[1].tolist(), t[2].tolist()) for t in tris])
    facts = _checked(store, monkeypatch, stl, scale=1.0)
    assert facts[face_pick.FACT_KEY]["basis"] == "triangles"
    got = face_pick.face_at(SID, [0.010, 0.010, 0.004], [0, 0, 1])
    assert got["id"].startswith("Region_") and got["label"].endswith("flat 120 × 60 mm")


def test_picked_faces_are_reread_against_the_map(store, monkeypatch, tmp_path):
    _checked(store, monkeypatch, _plate_step(tmp_path))
    hit = face_pick.face_at(SID, [0.010, 0.010, 0.004], [0, 0, 1])
    kept, dropped = face_pick.verify(SID, [{"id": hit["id"], "label": "made up"}, {"id": hit["id"], "label": "again"},
                                           {"id": "Face_999", "label": "Face 999 · gone"}])
    assert [f["id"] for f in kept] == [hit["id"]] and kept[0]["label"] == hit["label"]
    assert kept[0]["sig"] == hit["sig"] and dropped == ["Face 999 · gone"]


def test_faces_picked_with_notes_are_read_now_in_the_unit_in_force(store, monkeypatch, tmp_path):
    # NOTE-17 picks for the simplification to keep: each checked against the signature the note stored, then signed
    # again from the map with the diagonal they are measured against - a unit confirmed after the note moves both
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    bore = face_pick.face_at(SID, [0.0675, 0.030, 0.002], [1, 0, 0])
    top = face_pick.face_at(SID, [0.010, 0.010, 0.004], [0, 0, 1])
    notes = [{"text": "0.2 mm here", "faces": [{"id": bore["id"], "label": "x", "sig": bore["sig"]}]},
             {"text": "and here", "faces": [{"id": bore["id"], "sig": bore["sig"]}, {"id": "Face_999", "sig": {}}]}]
    faces, diag_m, lost = face_pick.noted_faces(SID, notes)
    assert faces == [{"id": bore["id"], "sig": bore["sig"]}]               # once; the gone one left out...
    assert lost == 1                                                       # ...and counted: the run refuses over it
    assert diag_m == pytest.approx(face_pick.diag_on(*face_pick.current(SID)))
    # the check ran again and numbered the faces anew: the face the note picked is found by what it is, never the
    # face that now has its number
    renumbered = [{"text": "fine", "faces": [{"id": top["id"], "sig": bore["sig"]}]}]
    assert face_pick.noted_faces(SID, renumbered)[0] == [{"id": bore["id"], "sig": bore["sig"]}]
    # ...and a later pick of that same face under its own number is the same face, listed once
    both = renumbered + [{"text": "here too", "faces": [{"id": bore["id"], "sig": bore["sig"]}]}]
    assert face_pick.noted_faces(SID, both)[0] == [{"id": bore["id"], "sig": bore["sig"]}]
    stale = [{"text": "fine", "faces": [{"id": bore["id"], "sig": {"area_m2": 1.0, "centroid_m": [9, 9, 9]}}]}]
    assert face_pick.noted_faces(SID, stale)[::2] == ([], 1)               # no face is that one: none guessed
    facts["scale_to_m"] = 0.0254                                           # inches confirmed after the note
    store.objects[gc.check_object_key(SID, "scout.json")] = json.dumps({"status": "ready", "facts": facts}).encode()
    inch_faces, inch_diag, _ = face_pick.noted_faces(SID, notes)
    assert [f["id"] for f in inch_faces] == [bore["id"]]                   # matched under the unit it was signed in
    assert inch_diag == pytest.approx(diag_m * 25.4)
    assert inch_faces[0]["sig"]["centroid_m"][0] == pytest.approx(faces[0]["sig"]["centroid_m"][0] * 25.4)
    assert face_pick.noted_faces(SID, [{"text": "fine mesh"}]) == ([], 0.0, 0)


def test_a_face_read_names_the_map_it_was_read_on(store, monkeypatch, tmp_path):
    # a mark sent back carries it: the confirmation refuses it on any other map (geometry._marked_faces)
    _checked(store, monkeypatch, _plate_step(tmp_path))
    token = face_pick.snapshot(SID)[2]
    hit = face_pick.face_at(SID, [0.010, 0.010, 0.004], [0, 0, 1])
    assert token and hit["map"] == token
    assert face_pick.face_by_id(SID, hit["id"])["map"] == token


def test_a_noted_face_is_searched_for_over_the_map_only_in_the_unit_in_force(monkeypatch):
    # under another unit only the same id is taken: a search of the whole map at every ratio could fit an unrelated
    # face, protected in place of the one the note picked
    from meshpipeline.cad import face_map as FM
    scales: list = []

    def find(fm, fid, sig, *, scale=1.0, taken=frozenset()):
        scales.append(scale)
        return None if scale == 2.0 else "Face_9"
    monkeypatch.setattr(FM, "find_face", find)
    monkeypatch.setattr(FM, "same_face", lambda fm, fid, sig, *, scale=1.0: scale == pytest.approx(2.0 * 25.4))
    assert face_pick._still_there(object(), "Face_3", {}, 2.0, frozenset()) == "Face_3"
    assert scales == [2.0]                                   # the whole-map search ran once, in the unit in force
    monkeypatch.setattr(FM, "same_face", lambda fm, fid, sig, *, scale=1.0: False)
    assert face_pick._still_there(object(), "Face_3", {}, 2.0, frozenset()) is None


def test_a_noted_face_is_found_again_after_any_change_of_unit_the_part_can_take(monkeypatch):
    # metres to centimetres (100) and metres to inches (39.37) were missing from a hand-listed set: the face was lost
    # and a ticked run refused. Every pair of the units a part can be read in is tried now
    from meshpipeline.cad import face_map as FM
    from meshpipeline.contracts.geometry_units import SCALE_TO_METRES
    monkeypatch.setattr(FM, "find_face", lambda fm, fid, sig, *, scale=1.0, taken=frozenset(): None)
    for a in SCALE_TO_METRES.values():
        for b in SCALE_TO_METRES.values():
            if a == b:
                continue
            monkeypatch.setattr(FM, "same_face",
                                lambda fm, fid, sig, *, scale=1.0, want=a / b: scale == pytest.approx(want))
            assert face_pick._still_there(object(), "Face_3", {}, 1.0, frozenset()) == "Face_3", (a, b)


def test_noted_faces_with_no_map_are_all_lost(store, monkeypatch):
    monkeypatch.setattr(face_pick, "current", lambda sid: (None, 1.0))
    notes = [{"text": "fine", "faces": [{"id": "Face_1", "sig": {}}, {"id": "Face_2", "sig": {}}]}]
    assert face_pick.noted_faces(SID, notes) == ([], 0.0, 2)


def test_noted_faces_on_a_map_that_cannot_be_placed_through_are_all_lost_never_unread(store, monkeypatch):
    # a map read but whose arrays are out of step answers the same every time: every pick unplaced (the simplification
    # refuses as for a lost face) - never raised, which the run start reads again and says as a store that failed
    class _Map:
        xyz = [[0.0, 0.0, 0.0]]
        names = ["Face_1"]
    monkeypatch.setattr(face_pick, "current", lambda sid: (_Map(), 1.0))
    monkeypatch.setattr(face_pick, "_still_there", lambda *a, **k: (_ for _ in ()).throw(IndexError("out of step")))
    notes = [{"text": "fine", "faces": [{"id": "Face_1", "sig": {}}, {"id": "Face_2", "sig": {}}]}]
    assert face_pick.noted_faces(SID, notes) == ([], 0.0, 2)


def test_the_token_names_the_map_in_force_only_while_it_loads(store, monkeypatch, tmp_path):
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    first = face_pick.snapshot(SID)[2]
    assert first == facts[face_pick.FACT_KEY]["token"]
    _checked(store, monkeypatch, _plate_step(tmp_path))                    # the check kept a new map
    assert face_pick.snapshot(SID)[2] not in ("", first)
    face_pick._cache.clear()
    del store.objects[gc.check_object_key(SID, "faces.npz")]                # its object gone
    assert face_pick.snapshot(SID)[2] == ""


def test_a_polled_token_is_answered_without_reading_the_map_again(store, monkeypatch, tmp_path):
    # GET /check is polled every few seconds and the map cache holds 4: a token whose map has loaded is answered
    # from the tokens seen, never by fetching and unpacking the map again
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    face_pick._cache.clear()
    assert face_pick.token_of(SID, facts) == facts[face_pick.FACT_KEY]["token"]
    face_pick._cache.clear()
    monkeypatch.setattr(face_pick, "_load", lambda sid, token, kept=None: (_ for _ in ()).throw(AssertionError("read again")))
    assert face_pick.token_of(SID, facts) == facts[face_pick.FACT_KEY]["token"]
    face_pick._seen.clear()                                                  # one not seen still has to load
    with pytest.raises(AssertionError, match="read again"):
        face_pick.token_of(SID, facts)

    # a map that did not load is not fetched again on every poll either - only once its wait is over
    reads: list = []
    monkeypatch.setattr(face_pick, "_load", lambda sid, token, kept=None: reads.append(token))
    gone = {face_pick.FACT_KEY: {"token": "gone"}}
    assert face_pick.token_of(SID, gone) == "" and face_pick.token_of(SID, gone) == "" and reads == ["gone"]
    face_pick._missed[(SID, "gone")] = 0.0                                   # its wait over
    assert face_pick.token_of(SID, gone) == "" and reads == ["gone", "gone"]


def test_a_token_found_replaced_is_no_longer_answered_from_memory(store, monkeypatch, tmp_path):
    # token_of remembered A's map as loaded; since, a re-check recorded B and another stored C (A is in neither object).
    # Once a read finds that (the confirmation's), the poll no longer says A's map loads - never marks shown again
    # that every confirmation refuses
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    old = facts[face_pick.FACT_KEY]["token"]
    assert face_pick.token_of(SID, facts) == old
    fm = face_pick._load(SID, old)
    _checked(store, monkeypatch, _plate_step(tmp_path))                     # B, recorded
    face_pick.keep(SID, fm)                                                 # C, not yet
    face_pick._cache.clear()                                                # the map cache moved on (it holds 4)
    assert face_pick.token_of(SID, facts) == old                            # still remembered
    assert face_pick._load(SID, old) is None                                # the confirmation's read finds C, B
    assert face_pick.token_of(SID, facts) == ""                             # and the poll says so


def test_a_remembered_token_is_read_afresh_once_its_while_is_over(store, monkeypatch, tmp_path):
    # another process kept a newer map (a re-check) and this one never reads it for a confirmation: once the token's
    # while is over the poll reads the store afresh - not the map cache - and says the marks are lost
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    old = facts[face_pick.FACT_KEY]["token"]
    assert face_pick.token_of(SID, facts) == old
    cached = dict(face_pick._cache)
    fm = face_pick._load(SID, old)
    _checked(store, monkeypatch, _plate_step(tmp_path))                     # B, recorded elsewhere
    face_pick.keep(SID, fm)                                                 # C, kept elsewhere
    face_pick._cache.update(cached)                                         # this process still holds the old map
    assert face_pick.token_of(SID, facts) == old                            # within its while: from memory
    face_pick._seen[(SID, old)] = 0.0                                       # its while over
    assert face_pick.token_of(SID, facts) == ""
    # ...and one pushed out of the remembered tokens while its map is still cached is read afresh too
    face_pick._cache.update(cached)
    face_pick._seen.pop((SID, old), None)
    face_pick._missed.clear()
    assert face_pick.token_of(SID, facts) == ""


def test_a_token_loads_only_its_own_map(store, monkeypatch, tmp_path):
    # a token reads its own map or none - never another numbering under it: A recorded, then B recorded (A moved to
    # the map before), then C stored and not yet recorded. A is in neither object: no map at all, and the client is
    # told so; B (recorded) loads from the map before; C loads once recorded
    import json
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    old = facts[face_pick.FACT_KEY]["token"]
    fm = face_pick._load(SID, old)
    second = _checked(store, monkeypatch, _plate_step(tmp_path))[face_pick.FACT_KEY]["token"]
    record = store.objects[gc.check_object_key(SID, "scout.json")]
    newer = face_pick.keep(SID, fm)
    face_pick._cache.clear()
    face_pick._seen.clear()
    assert face_pick._load(SID, old) is None
    assert face_pick.snapshot(SID)[2] == second                             # the record names B: it still loads
    stored = json.loads(record)
    stored["facts"][face_pick.FACT_KEY] = {**newer}
    stored["facts"][face_pick.FACT_KEY]["token"] = old                      # a record naming a map stored nowhere
    store.objects[gc.check_object_key(SID, "scout.json")] = json.dumps(stored).encode()
    assert face_pick.snapshot(SID) == (None, 1.0, "")
    assert face_pick.face_by_id(SID, "Face_1") is None                     # no map: the client is told so (404)
    stored["facts"][face_pick.FACT_KEY] = newer
    store.objects[gc.check_object_key(SID, "scout.json")] = json.dumps(stored).encode()
    assert face_pick.snapshot(SID)[2] == newer["token"] != old


def test_a_re_check_that_kept_its_map_but_never_recorded_it_leaves_the_map_before_in_force(store, monkeypatch,
                                                                                            tmp_path):
    # a re-check stored its map and then failed (or an older check's record landed last): the record still names the
    # map before, which still loads - its faces still picked, its marks still confirmed - never a session whose faces
    # cannot be picked until it is checked again
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    old = facts[face_pick.FACT_KEY]["token"]
    face_pick._cache.clear()
    newer = face_pick.keep(SID, face_pick._load(SID, old))                 # stored; its record never written
    face_pick._cache.clear()
    fm, _, token = face_pick.snapshot(SID)
    assert fm is not None and token == old
    assert face_pick.face_by_id(SID, "Face_1") is not None
    assert gc.check_object_key(SID, face_pick.PREVIOUS_NAME) in store.objects
    # and the newer map loads under its own token, once recorded
    assert face_pick._load(SID, newer["token"]) is not None


def test_a_first_check_downloads_no_map_before_and_keeps_none(store, monkeypatch, tmp_path):
    # no record names a map yet: the map before is read only under a recorded token, so nothing is fetched to keep it
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    fm = face_pick._load(SID, facts[face_pick.FACT_KEY]["token"])
    store.objects.pop(gc.check_object_key(SID, "scout.json"))              # no record yet
    store.objects.pop(gc.check_object_key(SID, face_pick.PREVIOUS_NAME), None)
    reads: list = []
    real = store.get_bytes
    monkeypatch.setattr(store, "get_bytes", lambda **kw: (reads.append(kw["object_key"]), real(**kw))[1])
    assert face_pick.keep(SID, fm) is not None
    assert gc.check_object_key(SID, face_pick.OBJECT_NAME) not in reads
    assert gc.check_object_key(SID, face_pick.PREVIOUS_NAME) not in store.objects


def test_a_stored_map_that_will_not_parse_is_no_map_never_a_store_that_failed(store, monkeypatch, tmp_path):
    # truncated or corrupt bytes are the same every read: no map (the marks are not shown again, a confirmation with
    # them is told to mark again) - never an error a confirmation answers 503 "confirm again" to, forever
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    token = facts[face_pick.FACT_KEY]["token"]
    store.objects[gc.check_object_key(SID, face_pick.OBJECT_NAME)] = b"not an archive"
    face_pick._cache.clear()
    face_pick._seen.clear()
    assert face_pick.snapshot(SID) == (None, 1.0, "")
    assert face_pick.token_of(SID, {face_pick.FACT_KEY: {"token": token}}) == ""


def test_two_re_checks_that_never_recorded_still_leave_the_recorded_map(store, monkeypatch, tmp_path):
    # the map before is moved only when it is the recorded one: a second failed re-check never pushes the map the
    # record names out for the orphan the first one left
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    old = facts[face_pick.FACT_KEY]["token"]
    fm = face_pick._load(SID, old)
    face_pick.keep(SID, fm)
    face_pick.keep(SID, fm)                                                 # two orphans
    face_pick._cache.clear()
    face_pick._seen.clear()
    got, _, token = face_pick.snapshot(SID)
    assert got is not None and token == old


def test_a_map_kept_before_the_seal_still_loads_and_a_reader_before_it_reads_a_sealed_map(store, monkeypatch,
                                                                                            tmp_path):
    from meshpipeline.cad import face_map as FM
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    key = gc.check_object_key(SID, "faces.npz")
    token = facts[face_pick.FACT_KEY]["token"]
    sealed = store.objects[key]
    # an API or worker on an image from before the seal reads it with the plain reader: the token is just one more array
    assert len(FM.from_bytes(sealed).names) == facts[face_pick.FACT_KEY]["faces"]
    # and a map written before the seal (the plain archive) loads under any token, as it always did
    store.objects[key] = FM.to_bytes(FM.from_bytes(sealed))
    face_pick._cache.clear()
    fm = face_pick._load(SID, token)
    assert fm is not None and len(fm.names) == facts[face_pick.FACT_KEY]["faces"]


def test_a_map_kept_before_the_seal_is_still_the_map_before_when_a_re_check_never_records(store, monkeypatch,
                                                                                             tmp_path):
    # a session checked before the seal (a plain archive, its record naming T1) is checked again; the re-check stores
    # its sealed map and fails before recording it: the plain map, moved aside, must still load under T1
    from meshpipeline.cad import face_map as FM
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    key = gc.check_object_key(SID, "faces.npz")
    old = facts[face_pick.FACT_KEY]["token"]
    store.objects[key] = FM.to_bytes(FM.from_bytes(store.objects[key]))     # kept before the seal
    face_pick._cache.clear()
    face_pick.keep(SID, face_pick._load(SID, old))                          # stored; its record never written
    face_pick._cache.clear()
    face_pick._seen.clear()
    fm, _, token = face_pick.snapshot(SID)
    assert fm is not None and token == old


def test_an_unsealed_map_another_check_stored_is_never_sealed_as_the_map_before(store, monkeypatch, tmp_path):
    # during a rollout an older image's re-check replaced the map (no seal) and never recorded: the record still names
    # T1 with T1's counts. A new check must not seal that map with T1 and keep it as the map before - read under T1 it
    # would be taken for the recorded map ever after, its faces numbered anew
    from meshpipeline.cad import face_map as FM
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    kept = facts[face_pick.FACT_KEY]
    key = gc.check_object_key(SID, "scout.json")
    stored = json.loads(store.objects[key])
    stored["facts"][face_pick.FACT_KEY] = {**kept, "faces": int(kept["faces"]) + 2}    # not this map's counts
    store.objects[key] = json.dumps(stored).encode()
    fm = FM.from_bytes(store.objects[gc.check_object_key(SID, face_pick.OBJECT_NAME)])
    store.objects[gc.check_object_key(SID, face_pick.OBJECT_NAME)] = FM.to_bytes(fm)    # unsealed
    store.objects.pop(gc.check_object_key(SID, face_pick.PREVIOUS_NAME), None)
    face_pick.keep(SID, fm)                                                            # a new check, never recorded
    assert gc.check_object_key(SID, face_pick.PREVIOUS_NAME) not in store.objects
    face_pick._cache.clear()
    face_pick._seen.clear()
    assert face_pick.snapshot(SID) == (None, 1.0, "")                                  # no map, marks made again


def test_a_part_that_cannot_be_read_keeps_no_map_and_never_fails(store, monkeypatch, tmp_path):
    bad = tmp_path / "bad.step"
    bad.write_text("not a step file")
    facts = _checked(store, monkeypatch, bad)
    assert face_pick.FACT_KEY not in facts


def test_the_erasure_deletes_the_face_map():
    from meshpipeline.application import privacy_service
    assert face_pick.OBJECT_NAME in privacy_service._CHECK_RECORDS
    assert face_pick.PREVIOUS_NAME in privacy_service._CHECK_RECORDS


def test_a_renumbered_noted_pick_is_placed_beside_one_still_on_its_own_number(store, monkeypatch):
    # the two halves of a split bore: Face_5 renumbered to Face_12, Face_9 unchanged - both fit Face_5's signature.
    # Searched for before Face_9 was placed, Face_5 had two fits and was counted lost (the simplification refused)
    from meshpipeline.cad import face_map as FM

    class _Map:
        xyz = [[0.0, 0.0, 0.0]]
        names = ["Face_9", "Face_12"]
    monkeypatch.setattr(face_pick, "current", lambda sid: (_Map(), 1.0))
    monkeypatch.setattr(FM, "same_face", lambda fm, fid, sig, *, scale=1.0: fid == "Face_9")

    def find(fm, fid, sig, *, scale=1.0, taken=frozenset()):
        if fid == "Face_9":
            return "Face_9"
        fits = [n for n in ("Face_12", "Face_9") if n not in taken]
        return fits[0] if len(fits) == 1 else None
    monkeypatch.setattr(FM, "find_face", find)
    monkeypatch.setattr(FM, "signature", lambda fm, k, *, scale=1.0: {"k": k})
    monkeypatch.setattr(face_pick, "diag_on", lambda fm, scale: 0.1)
    # two halves: near enough to both fit either, but two faces - what each pick stored differs
    sig5, sig9 = {"area_m2": 1e-5, "centroid_m": [0, 0, 0]}, {"area_m2": 1e-5, "centroid_m": [0, 0, 1e-6]}
    notes = [{"text": "fine", "faces": [{"id": "Face_5", "sig": sig5}, {"id": "Face_9", "sig": sig9}]}]
    faces, diag, lost = face_pick.noted_faces(SID, notes)
    assert lost == 0 and [f["id"] for f in faces] == ["Face_12", "Face_9"]
    # the same face picked twice (renumbered onto one still on its number): one face, never a lost pick
    monkeypatch.setattr(FM, "find_face",
                        lambda fm, fid, sig, *, scale=1.0, taken=frozenset(): "Face_9" if "Face_9" not in taken
                        or fid == "Face_9" else None)
    faces, diag, lost = face_pick.noted_faces(SID, notes)
    assert lost == 0 and [f["id"] for f in faces] == ["Face_9"]


def test_a_map_with_no_seal_is_read_only_while_it_agrees_with_its_record(store, monkeypatch, tmp_path):
    # main's maps carry no seal: still read (every session open at a deploy keeps its picks) - but one another check
    # stored (an older image during a rollout, its record not written) numbers its faces anew, and its counts give it
    # away: no map, never marks checked against the wrong faces
    from meshpipeline.cad import face_map as FM
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    kept = facts[face_pick.FACT_KEY]
    fm = face_pick._load(SID, kept["token"])
    store.objects[gc.check_object_key(SID, face_pick.OBJECT_NAME)] = FM.to_bytes(fm)        # the same map, unsealed
    face_pick._cache.clear()
    face_pick._seen.clear()
    assert face_pick.snapshot(SID)[0] is not None and face_pick.snapshot(SID)[2] == kept["token"]
    key = gc.check_object_key(SID, "scout.json")
    stored = json.loads(store.objects[key])
    stored["facts"][face_pick.FACT_KEY] = {**kept, "faces": int(kept["faces"]) + 3}       # another check's map
    store.objects[key] = json.dumps(stored).encode()
    face_pick._cache.clear()
    face_pick._seen.clear()
    assert face_pick.snapshot(SID) == (None, 1.0, "")
    assert face_pick.token_of(SID, stored["facts"]) == ""


def test_the_map_before_is_read_when_no_map_is_in_force(store, monkeypatch, tmp_path):
    # a re-check kept the map before, then failed to store its own: the record's map is still stored - as the map
    # before - and loads under its token, never "no map" (every confirmation with marks refused MARKS_NO_MAP)
    facts = _checked(store, monkeypatch, _plate_step(tmp_path))
    token = facts[face_pick.FACT_KEY]["token"]
    current = gc.check_object_key(SID, face_pick.OBJECT_NAME)
    store.objects[gc.check_object_key(SID, face_pick.PREVIOUS_NAME)] = store.objects.pop(current)
    face_pick._cache.clear()
    face_pick._seen.clear()
    fm, _, got = face_pick.snapshot(SID)
    assert fm is not None and got == token


def test_two_notes_naming_two_faces_by_one_id_place_both(store, monkeypatch):
    # a re-check between two notes numbered the faces anew: both name "Face_5", each a different face - the later one is
    # placed too (or counted lost), never dropped unseen with its face left unprotected
    from meshpipeline.cad import face_map as FM

    class _Map:
        xyz = [[0.0, 0.0, 0.0]]
        names = ["Face_5", "Face_9"]
    monkeypatch.setattr(face_pick, "current", lambda sid: (_Map(), 1.0))
    boss, bore = {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}, {"area_m2": 3e-5, "centroid_m": [0.1, 0, 0]}
    monkeypatch.setattr(FM, "same_face", lambda fm, fid, sig, *, scale=1.0: sig is boss)
    monkeypatch.setattr(FM, "find_face",
                        lambda fm, fid, sig, *, scale=1.0, taken=frozenset(): "Face_5" if sig is boss else "Face_9")
    monkeypatch.setattr(FM, "signature", lambda fm, k, *, scale=1.0: {"k": k})
    monkeypatch.setattr(face_pick, "diag_on", lambda fm, scale: 0.1)
    notes = [{"text": "fine on the boss", "faces": [{"id": "Face_5", "sig": boss}]},
             {"text": "fine in the bore", "faces": [{"id": "Face_5", "sig": bore}]}]
    faces, _, lost = face_pick.noted_faces(SID, notes)
    assert lost == 0 and [f["id"] for f in faces] == ["Face_5", "Face_9"]


def test_one_face_picked_twice_under_two_numbers_is_kept_once_never_matched_to_its_neighbour(store, monkeypatch):
    # the same half of a split bore picked in two notes either side of a re-check: one pick still on its number
    # (Face_9), the other under its old one (Face_5) - both stored the same area and centre. Searched for with Face_9
    # taken, the old one would fit only the sibling half (Face_12) and be placed there: a face nobody picked
    from meshpipeline.cad import face_map as FM

    class _Map:
        xyz = [[0.0, 0.0, 0.0]]
        names = ["Face_9", "Face_12"]
    monkeypatch.setattr(face_pick, "current", lambda sid: (_Map(), 1.0))
    monkeypatch.setattr(FM, "same_face", lambda fm, fid, sig, *, scale=1.0: fid == "Face_9")

    def find(fm, fid, sig, *, scale=1.0, taken=frozenset()):
        if fid == "Face_9":
            return "Face_9"                                              # its own number first, as find_face does
        fits = [n for n in ("Face_9", "Face_12") if n not in taken and n != fid]
        return fits[0] if len(fits) == 1 else None
    monkeypatch.setattr(FM, "find_face", find)
    monkeypatch.setattr(FM, "signature", lambda fm, k, *, scale=1.0: {"k": k})
    monkeypatch.setattr(face_pick, "diag_on", lambda fm, scale: 0.1)
    half = {"area_m2": 2e-5, "centroid_m": [0.01, 0.0, 0.0]}
    notes = [{"text": "fine here", "faces": [{"id": "Face_5", "sig": dict(half)}]},
             {"text": "and here", "faces": [{"id": "Face_9", "sig": dict(half)}]}]
    faces, _, lost = face_pick.noted_faces(SID, notes)
    assert [f["id"] for f in faces] == ["Face_9"] and lost == 0          # never Face_12
