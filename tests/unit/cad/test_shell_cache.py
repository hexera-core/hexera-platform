# Responsibility: Verify THE SHELL CACHE (cad/shell_cache): the same geometry with the same settings and code is
# extracted once - a check, a preview, the run (in its bounded child, or seeded from the owner's kept copy) and a
# rerun reuse it,
# to the byte - while other settings, other geometry or a result a clock changed are never reused.
# Boundaries: parts built in the test (tests/shell_fixtures.py), written as STEP; a cache folder of the test's own.
from __future__ import annotations

import json

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests import shell_fixtures as sf  # noqa: E402

from meshpipeline.cad import midsurface as ms  # noqa: E402
from meshpipeline.cad import shell_cache as SC  # noqa: E402
from meshpipeline.cad.scout import read_cad  # noqa: E402


@pytest.fixture()
def cache(monkeypatch, tmp_path):
    d = tmp_path / "cache"
    monkeypatch.setenv(SC.CACHE_ENV, str(d))
    return d


def _without_reuse(record: dict) -> dict:
    return {k: v for k, v in record.items() if k not in (SC.REUSED_KEY, "seconds")}


def test_the_key_is_the_geometry_and_the_settings_not_the_file(tmp_path, cache):
    a = sf.write_step(sf.plate_with_hole(), tmp_path / "a.step")
    b = sf.write_step(sf.plate_with_hole(), tmp_path / "b_other_name.step")
    k = SC.cache_key(read_cad(a), mm_per_unit=1.0)
    assert k == SC.cache_key(read_cad(b), mm_per_unit=1.0)             # the same geometry, another file
    assert k != SC.cache_key(read_cad(a), mm_per_unit=25.4)
    assert k != SC.cache_key(read_cad(a), mm_per_unit=1.0, plates=False)
    assert k != SC.cache_key(read_cad(a), mm_per_unit=1.0, slivers=False)
    assert k != SC.cache_key(read_cad(sf.write_step(sf.plate_with_hole(t=4.0), tmp_path / "c.step")),
                             mm_per_unit=1.0)


def test_a_rerun_reuses_the_extraction_to_the_byte(tmp_path, cache, monkeypatch):
    step = sf.write_step(sf.l_angle(), tmp_path / "l.step")
    first = ms.extract_file(step, tmp_path / "one", mm_per_unit=1.0, deadline_s=0)
    assert not first.get(SC.REUSED_KEY) and len(list(cache.iterdir())) == 2      # (its key and its second)

    def never(*_a, **_k):
        raise AssertionError("extracted again")

    monkeypatch.setattr(ms, "extract", never)
    again = ms.extract_file(step, tmp_path / "two", mm_per_unit=1.0, deadline_s=0)
    assert again.get(SC.REUSED_KEY)
    assert _without_reuse(again) == _without_reuse(first)
    assert (tmp_path / "one" / ms.SURFACE_FILE).read_bytes() == (tmp_path / "two" / ms.SURFACE_FILE).read_bytes()
    assert (tmp_path / "two" / SC.KEY_FILE).read_text() == (tmp_path / "one" / SC.KEY_FILE).read_text()


def test_the_bounded_child_reuses_it_too(tmp_path, cache):
    step = sf.write_step(sf.flat_plate(), tmp_path / "p.step")
    first = ms.extract_file(step, tmp_path / "one", mm_per_unit=1.0, deadline_s=300)
    again = ms.extract_file(step, tmp_path / "two", mm_per_unit=1.0, deadline_s=300)
    assert not first.get(SC.REUSED_KEY) and again.get(SC.REUSED_KEY)
    assert (tmp_path / "one" / ms.SURFACE_FILE).read_bytes() == (tmp_path / "two" / ms.SURFACE_FILE).read_bytes()


class _Store:
    """an object store in memory (contracts/object_storage), as much of it as the kept extraction uses"""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.objects[object_key] = open(local_path, "rb").read()

    def download_file(self, *, object_key, destination):
        open(destination, "wb").write(self.objects[object_key])

    def get_bytes(self, *, object_key):
        return self.objects[object_key]

    def exists(self, *, object_key):
        return object_key in self.objects


def test_the_owners_next_run_reuses_the_kept_extraction(tmp_path, cache, monkeypatch):
    from meshpipeline.contracts import object_storage
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import shell_run

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    step = sf.write_step(sf.t_joint(), tmp_path / "t.step")
    state = {"user_id": "owner-1"}
    # the first run: nothing kept yet; it extracts, then keeps its extraction for the owner
    one = tmp_path / "one"
    kept = FD.fetch_kept_shell(one, state, step)
    assert kept and not (one / SC.SEED_FOLDER).exists()
    first = ms.extract_file(step, one / shell_run.FOLDER, mm_per_unit=1.0)
    assert FD.keep_shell(one, kept)
    # the next run, on another machine (its own empty cache): seeded from what was kept, never extracted again
    monkeypatch.setenv(SC.CACHE_ENV, str(tmp_path / "other_machine"))
    two = tmp_path / "two"
    assert FD.fetch_kept_shell(two, state, step) == kept
    assert SC.seed(two / SC.SEED_FOLDER)
    monkeypatch.setattr(ms, "extract", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("extracted again")))
    got = ms.extract_file(step, two / shell_run.FOLDER, mm_per_unit=1.0, deadline_s=0)
    assert got.get(SC.REUSED_KEY) and _without_reuse(got) == _without_reuse(first)
    # a reuse is not kept again; another owner finds nothing
    assert not FD.keep_shell(two, kept)
    assert FD.kept_shell_prefix({"user_id": "owner-2"}, step) != kept
    assert FD.fetch_kept_shell(tmp_path / "three", {}, step) == ""


def test_a_result_a_clock_changed_or_a_bad_seed_is_never_kept(tmp_path, cache):
    assert not SC.keepable({"clock_limited": True})
    assert not SC.keepable({"bodies": [{"verdict": "solid", "out_of_time": True}]})
    assert not SC.keepable({SC.REUSED_KEY: True})
    assert SC.keepable({"bodies": [{"verdict": "shell"}]})
    bad = tmp_path / "seed"
    bad.mkdir()
    (bad / SC.KEY_FILE).write_text("../../etc")
    assert not SC.seed(bad)
    assert not SC.seed(tmp_path / "nothing_here")


def test_off_keeps_and_reuses_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv(SC.CACHE_ENV, SC.OFF)
    step = sf.write_step(sf.flat_plate(), tmp_path / "p.step")
    ms.extract_file(step, tmp_path / "one", mm_per_unit=1.0, deadline_s=0)
    assert not ms.extract_file(step, tmp_path / "two", mm_per_unit=1.0, deadline_s=0).get(SC.REUSED_KEY)
    assert not (tmp_path / "one" / SC.KEY_FILE).exists()


def test_the_run_reuses_the_checks_extraction_of_the_staged_copy(tmp_path, cache, monkeypatch):
    # the stage's check reads the upload (mm); the run reads the staged copy - put into metres and back - whose bytes
    # are not the upload's: the second key (the faces, to a thousandth of a mm) finds the check's extraction
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad import shell_preview
    from meshpipeline.cad.fea_assembly import _scaled

    step = sf.write_step(sf.t_joint(), tmp_path / "t.step")
    shell_preview.run(step, tmp_path / "check", mm_per_unit=1.0)
    staged = tmp_path / "staged_mm.brep"
    BRepTools.Write_s(_scaled(_scaled(read_cad(step), 1e-3), 1e3), str(staged))
    assert SC.geometry_digest(read_cad(staged)) != SC.geometry_digest(read_cad(step))
    assert SC.fingerprint(read_cad(staged), 1.0) == SC.fingerprint(read_cad(step), 1.0)
    monkeypatch.setattr(ms, "extract", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("extracted again")))
    got = ms.extract_file(staged, tmp_path / "run", mm_per_unit=1.0, deadline_s=0)
    assert got.get(SC.REUSED_KEY)
    assert _without_reuse(got) == _without_reuse(json.loads((tmp_path / "check" / ms.RECORD_FILE).read_text()))
    # another part (a thicker plate) is not that one
    other = sf.write_step(sf.t_joint(tp=6.0), tmp_path / "t6.step")
    assert SC.fingerprint(read_cad(other), 1.0) != SC.fingerprint(read_cad(step), 1.0)


def test_the_checks_copy_is_the_owners_and_the_run_fetches_it(tmp_path, cache, monkeypatch):
    from meshpipeline.application import shell_check
    from meshpipeline.cad import shell_preview
    from meshpipeline.contracts import object_storage
    from meshpipeline.engines import fea_driver as FD

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    step = sf.write_step(sf.t_joint(), tmp_path / "t.step")
    out = tmp_path / "check"
    shell_preview.run(step, out, mm_per_unit=1.0)
    shell_check._keep_for_run(store, "owner-1", out)
    # the run's machine: its own empty cache; the part staged (metres), the owner's copy found by its faces and
    # reused by the shell run's extraction of its millimetre copy (engines/shell_run.in_millimetres)
    from meshpipeline.engines import fea_plan_options as PO
    from meshpipeline.engines import shell_run

    monkeypatch.setenv(SC.CACHE_ENV, str(tmp_path / "run_machine"))
    ws = tmp_path / "ws"
    ws.mkdir()
    PO.stage_file(step, ws, to_metres=1e-3)
    staged = FD.staged_solid(ws)
    assert FD.fetch_kept_shell(ws, {"user_id": "owner-1"}, staged)
    assert SC.seed(ws / SC.SEED_FOLDER)
    mm_copy = shell_run.in_millimetres(ws, staged, FD.staged_mm_per_unit(staged))
    monkeypatch.setattr(ms, "extract", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("extracted again")))
    got = ms.extract_file(mm_copy, ws / shell_run.FOLDER, mm_per_unit=1.0, deadline_s=0)
    assert got.get(SC.REUSED_KEY)
    assert _without_reuse(got) == _without_reuse(json.loads((out / ms.RECORD_FILE).read_text()))
