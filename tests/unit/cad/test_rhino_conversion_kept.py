# Responsibility: Verify INGEST-3dm-cache - a Rhino model is rebuilt as exact CAD once per upload on a worker, not once
# per check step (dev, 11 Dec: a 20,641-face yacht read in 325 s, then converted again by each naming step - 881 s of
# FEA naming with no model call).
# Boundaries: the conversion itself is stood in for (rhino3dm is the image's); files in a temporary folder.
from __future__ import annotations

from pathlib import Path

from meshpipeline.cad.ingest import canonical as C
from meshpipeline.contracts.intake_formats import GeometryKind


def _fake(calls: list):
    def convert(src: Path, dest: Path):
        calls.append(src.name)
        dest.write_text("ISO-10303-21; " + src.read_text())
        return C.CanonicalGeometry(path=dest, kind=GeometryKind.cad, source_format="3dm", converted=True,
                                   regions=("Hull", "Deck"), notes=("2 objects were read from their triangles",),
                                   stats={"solids": 28, "faces": 20641})
    return convert


def test_the_same_upload_is_converted_once(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(C, "RHINO_CACHE_DIR", tmp_path / "kept")
    monkeypatch.setattr(C, "_3dm_convert", _fake(calls))
    src = tmp_path / "yacht.3dm"
    src.write_text("the yacht's bytes")
    first = C._3dm_to_step(src, tmp_path / "a.step")
    again = C._3dm_to_step(src, tmp_path / "b.step")
    assert calls == ["yacht.3dm"]
    assert again.path == tmp_path / "b.step" and again.path.read_text() == first.path.read_text()
    assert (again.kind, again.regions, again.notes, again.stats) == (first.kind, first.regions, first.notes,
                                                                     first.stats)
    # other bytes under the same name are another file
    src.write_text("another model")
    C._3dm_to_step(src, tmp_path / "c.step")
    assert calls == ["yacht.3dm", "yacht.3dm"]


def test_a_kept_conversion_past_its_time_or_unreadable_is_made_again(tmp_path, monkeypatch):
    import os
    import time

    calls: list = []
    monkeypatch.setattr(C, "RHINO_CACHE_DIR", tmp_path / "kept")
    monkeypatch.setattr(C, "_3dm_convert", _fake(calls))
    src = tmp_path / "m.3dm"
    src.write_text("bytes")
    C._3dm_to_step(src, tmp_path / "a.step")
    meta = next((tmp_path / "kept").glob("*.json"))
    old = time.time() - C.RHINO_CACHE_KEEP_S - 60
    os.utime(meta, (old, old))
    C._3dm_to_step(src, tmp_path / "b.step")
    assert len(calls) == 2
    next((tmp_path / "kept").glob("*.json")).write_text("not json")
    C._3dm_to_step(src, tmp_path / "c.step")
    assert len(calls) == 3


def test_only_a_few_conversions_are_kept(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(C, "RHINO_CACHE_DIR", tmp_path / "kept")
    monkeypatch.setattr(C, "_3dm_convert", _fake(calls))
    for k in range(C.RHINO_CACHE_MAX + 3):
        src = tmp_path / f"m{k}.3dm"
        src.write_text(f"model {k}")
        C._3dm_to_step(src, tmp_path / f"m{k}.step")
    assert len(list((tmp_path / "kept").glob("*.json"))) == C.RHINO_CACHE_MAX
    assert len(list((tmp_path / "kept").glob("*.step"))) == C.RHINO_CACHE_MAX
