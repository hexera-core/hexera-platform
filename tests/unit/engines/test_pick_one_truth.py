# Responsibility: Verify NOTE-17's one source of truth for a pick (c1, dev 10 Dec): once a face picked with a size is
# applied, the parts reader's own lines on the same words - its "not applied" line ("The selected Face_2 ... but the
# table ...") and its free sentences ("The model data does not map Face_2 to one of the listed features", "I read
# 'here' as the picked large top face") - are never told beside it, and the pick is said by its name, never "Pick_1".
# A pick that is not applied keeps the reader's lines, and the reader's lines on other words always stay.
# Boundaries: one block with a bore built in the test and measured for real (gmsh + OCP, skipped without them).
from __future__ import annotations

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
pytest.importorskip("gmsh")

from tests.unit.engines.test_fea_driver import _stage  # noqa: E402
from tests.unit.engines.test_fea_picked_faces import _block, _bore  # noqa: E402

from meshpipeline.cad import part_words as PW  # noqa: E402

LOCAL = "1 mm here"
OTHER = "2 mm on the rib"


def _reader(face_id: str) -> dict:
    """The reader's own reading before the pick was placed: unsure of the picked words, sure of nothing else."""
    n = face_id.split("_")[-1]
    return {"status": "used", "entries": [], "parts": [{"id": "Part_1", "name": "block"}], "features": {},
            "dropped": [f'"{LOCAL}": it was not clear which parts you meant (The selected {face_id} is an upright '
                        f'flat face but the table lists two), so nothing was applied for it',
                        f'"{OTHER}": this part has no ribs, so nothing was applied for it'],
            "words": [f"The model data does not map {face_id} to one of the two listed upright flat-face features, "
                      "so no feature ID can be assigned reliably.",
                      f"I read 'here' as the picked large top face (Face {n}) and would refine that face."],
            "unsure": [{"phrase": 0, "quote": LOCAL}]}


@pytest.fixture(scope="module")
def picked(tmp_path_factory):
    ws = _stage(_block(), tmp_path_factory.mktemp("block"))
    bore = _bore(ws)
    from meshpipeline.engines import fea_driver as FD
    _record, surface, _diag = FD.measure_staged(ws)
    req = {"local": [{"id": "r1", "where": "the face you picked", "what": "size", "mm": 1.0, "quote": LOCAL,
                      "faces": [bore["id"]], "labels": [bore["label"]], "sigs": [bore["sig"]], "rule": "NOTE-17"}]}
    return bore, surface, req


def test_an_applied_pick_is_the_one_truth_for_its_words(picked):
    bore, surface, req = picked
    ps = PW.with_picks(_reader(bore["id"]), req, surface)
    assert ps["features"] == {"Pick_1": [bore["id"]]} and len(ps["entries"]) == 1
    told = PW.words(ps)
    text = " ".join(told)
    assert "does not map" not in text and "I read 'here'" not in text      # the reader's free sentences: gone
    assert "it was not clear which parts" not in text                      # its not-applied line for the pick: gone
    assert f'Not applied: "{OTHER}": this part has no ribs' in text        # its line on other words: kept
    assert "Pick_1" not in text and bore["id"] not in text                 # the pick said by its name
    assert ps["unsure"] == []


def test_a_pick_not_applied_keeps_the_readers_lines(picked):
    bore, surface, req = picked
    moved = {**req["local"][0], "sigs": [{**bore["sig"], "centroid_m": [0.010, 0.010, 0.002]}]}
    ps = PW.with_picks(_reader(bore["id"]), {"local": [moved]}, surface)
    assert ps["entries"] == []
    assert any("it was not clear which parts" in d for d in ps["dropped"])
    assert any(PW.GONE_WORDS in d for d in ps["dropped"])
    assert len(ps["words"]) == 2
