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


def _record():
    return {"status": "scouted", "source": {"sha256": "ab" * 32}, "facts": {"input_kind": "fluid-domain"}}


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
