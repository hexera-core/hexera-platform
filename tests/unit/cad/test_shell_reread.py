# Responsibility: Verify RE-READ (cad/midsurface): shell_run's re-reads of the same part - without its short plates,
# then with its slivers kept - made in the warm extraction process reuse every stage the changed setting does not
# reach, and come out the same as made from nothing, to the byte.
# Boundaries: parts built in the test (tests/shell_fixtures.py); no cache (each reading is made, or re-read).
from __future__ import annotations

import json

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests import shell_fixtures as sf  # noqa: E402

from meshpipeline.cad import midsurface as ms  # noqa: E402

READS = [{}, {"plates": False}, {"slivers": False}]


def _same(a, b) -> None:
    ra = {k: v for k, v in json.loads((a / ms.RECORD_FILE).read_text()).items() if k != "seconds"}
    rb = {k: v for k, v in json.loads((b / ms.RECORD_FILE).read_text()).items() if k != "seconds"}
    assert ra == rb
    assert (a / ms.SURFACE_FILE).read_bytes() == (b / ms.SURFACE_FILE).read_bytes()


def test_the_re_reads_in_the_warm_process_are_the_fresh_readings(tmp_path):
    step = sf.write_step(sf.box_section(), tmp_path / "box.step")
    for k, kw in enumerate(READS):
        ms.extract_file(step, tmp_path / f"fresh{k}", mm_per_unit=1.0, deadline_s=300, **kw)
    with ms.warm_extractions():
        for k, kw in enumerate(READS):
            ms.extract_file(step, tmp_path / f"warm{k}", mm_per_unit=1.0, deadline_s=300, **kw)
        assert ms._WARM.get("n") == len(READS)          # (one process for all three)
    assert not ms._WARM
    for k in range(len(READS)):
        _same(tmp_path / f"fresh{k}", tmp_path / f"warm{k}")


def test_a_re_read_reads_the_walls_once(tmp_path, monkeypatch):
    monkeypatch.setenv(ms.REREAD_ENV, "1")
    step = sf.write_step(sf.t_joint(), tmp_path / "t.step")
    seen: list[str] = []
    real = ms.fork_map

    def counted(fn, items, **kw):
        seen.append(kw.get("what", ""))
        return real(fn, items, **kw)

    monkeypatch.setattr(ms, "fork_map", counted)
    ms.extract_file(step, tmp_path / "a", mm_per_unit=1.0, deadline_s=0)
    first = list(seen)
    seen.clear()
    ms.extract_file(step, tmp_path / "b", mm_per_unit=1.0, deadline_s=0, slivers=False)
    assert "wall pairs" in first and "wall pairs" not in seen and "mid-faces" not in seen
    monkeypatch.delenv(ms.REREAD_ENV)
    ms.extract_file(step, tmp_path / "c", mm_per_unit=1.0, deadline_s=0, slivers=False)
    _same(tmp_path / "b", tmp_path / "c")
