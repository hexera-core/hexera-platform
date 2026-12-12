# Responsibility: Verify INS-45 - a stored part check is reused only under the rulebook it was made by: the same bytes
# under the same rulebook get the same reading again; a check made under an older rulebook is read afresh.
# Boundaries: an in-memory object store; no CAD, no model.
from __future__ import annotations

import pytest

from meshpipeline.application import geometry_reuse as gr
from meshpipeline.contracts.object_storage import ObjectNotFound


class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        return self.objects[object_key]

    def upload_file(self, *, local_path, object_key, content_type=None):
        with open(local_path, "rb") as fh:
            self.objects[object_key] = fh.read()

    def download_file(self, *, object_key, destination):
        with open(destination, "wb") as fh:
            fh.write(self.get_bytes(object_key=object_key))


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(gr, "_store", lambda: s)
    return s


def _record(**more):
    # (the scout tried to keep the upload's face map - NOTE-17b - and kept none)
    return {"status": "scouted", "source": {"sha256": "ab" * 32}, "facts": {"input_kind": "fluid-domain"},
            gr.EARLY_FACES: False, **more}


def test_the_same_file_under_the_same_rulebook_gets_the_same_check(store):
    gr.remember_scout("s1", "owner", _record(), None)
    got = gr.reuse_scout("s2", "owner", {"sha256": "ab" * 32}, None)
    assert got is not None and got["facts"]["input_kind"] == "fluid-domain"


def test_a_check_made_under_an_older_rulebook_is_read_again(store, monkeypatch):
    import meshpipeline.contracts.decision_record as dr

    monkeypatch.setattr(dr, "RULES_VERSION", "137")
    gr.remember_scout("s1", "owner", _record(), None)
    monkeypatch.setattr(dr, "RULES_VERSION", "138")
    assert gr.reuse_scout("s2", "owner", {"sha256": "ab" * 32}, None) is None
    assert "-r138-" in gr.unit_key(None) and "-r137-" not in gr.unit_key(None)


# ------------------------------------------------------ NOTE-17b: the face map goes with the reused scout ----
def test_a_scout_remembered_before_the_face_map_was_kept_is_read_again(store):
    old = _record()
    old.pop(gr.EARLY_FACES)
    gr.remember_scout("s1", "owner", old, None)
    assert gr.reuse_scout("s2", "owner", {"sha256": "ab" * 32}, None) is None


def test_the_face_map_is_copied_with_the_scout_and_a_lost_one_reads_again(store):
    from meshpipeline.application.face_pick import early_name

    name = early_name("ab" * 32)
    gr.remember_scout("s1", "owner", _record(**{gr.EARLY_FACES: True}), None)
    store.objects[f"sessions/s1/geometry_check/{name}"] = b"map"
    got = gr.reuse_scout("s2", "owner", {"sha256": "ab" * 32}, None)
    assert got is not None and store.objects[f"sessions/s2/geometry_check/{name}"] == b"map"
    del store.objects[f"sessions/s1/geometry_check/{name}"]
    assert gr.reuse_scout("s3", "owner", {"sha256": "ab" * 32}, None) is None


# ------------------------------------- LOOSE-2b: a CAD scout from before the loose-face count is read again ----
def test_a_cad_scout_remembered_before_the_loose_faces_were_counted_is_read_again(store):
    # dev, 11 Dec, the yacht as external CFD: session bf9ec240 reused ff8c4899's scout from before LOOSE-2, so the
    # File row said "solid body" and no "Most of this model is loose surfaces" note came
    gr.remember_scout("s1", "owner", _record(facts={"read_as": "cad", "input_kind": "solid-body"}), None)
    assert gr.reuse_scout("s2", "owner", {"sha256": "ab" * 32}, None) is None
    counted = {"read_as": "cad", gr.LOOSE_COUNTED: True,
               "loose_faces": {"rule": "LOOSE-2", "faces": 20641, "loose": 20437, "solids": 28}}
    gr.remember_scout("s3", "owner", _record(facts=counted), None)
    got = gr.reuse_scout("s4", "owner", {"sha256": "ab" * 32}, None)
    assert got is not None and got["facts"]["loose_faces"]["loose"] == 20437


def test_a_surface_mesh_or_a_thermal_model_has_no_loose_faces_to_count():
    assert gr.counted_loose({"facts": {"read_as": "mesh"}})
    assert gr.counted_loose({"facts": {"read_as": "thermal model"}})
    assert gr.counted_loose({"facts": {"read_as": "cad", gr.LOOSE_COUNTED: True}})
    assert not gr.counted_loose({"facts": {"read_as": "cad"}})


def test_the_scout_marks_the_count_made_whatever_it_found(monkeypatch):
    pytest.importorskip("OCP")
    from meshpipeline.application import geometry_check as gc
    from meshpipeline.cad import fea_assembly

    monkeypatch.setattr(fea_assembly, "loose_face_indices", lambda shape: (3, []))
    facts: dict = {}
    gc._note_loose_faces(facts, object())
    assert facts == {gr.LOOSE_COUNTED: True}
