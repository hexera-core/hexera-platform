# Responsibility: Verify a returned mesh workspace may be as large as a mesh the cell budget allows, and no other extraction bound moves.
# A 7 M-cell snappy passage (557 MB) and VMTK's Fluent aorta (560 MB, lab 2026-10-04) were built and paid for, then
# refused on the way back by the generic 512 MiB extraction ceiling.
from __future__ import annotations

import dataclasses

import meshpipeline.adapters.mesh_execution.cloud_run_client as crc
import meshpipeline.settings.policy as polcfg
from meshpipeline.sandbox.safe_extract import default_limits


def test_the_result_ceiling_is_the_cell_budget_s_worth(monkeypatch):
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 8_000_000)
    lim = crc.result_extraction_limits()
    assert lim.max_archive_bytes == 8_000_000 * crc.RESULT_BYTES_PER_CELL > 560_000_000
    base = default_limits()
    for f in dataclasses.fields(base):
        if f.name != "max_archive_bytes":
            assert getattr(lim, f.name) == getattr(base, f.name), f.name


def test_the_ceiling_never_drops_below_the_generic_one(monkeypatch):
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 1_000)
    assert crc.result_extraction_limits().max_archive_bytes == default_limits().max_archive_bytes


def test_the_mesh_the_result_document_reports_sizes_the_limits(monkeypatch):
    # a 6.7 M-cell cfMesh mesh: its faces file alone is 699 MB raw, its polyMesh 1,236 MB
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 8_000_000)
    lim = crc.result_extraction_limits({"rc": 0, "quality": {"cells": 6_707_503}})
    assert lim.max_archive_bytes == max(8_000_000 * crc.RESULT_BYTES_PER_CELL,
                                        6_707_503 * crc.RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL)
    assert lim.max_file_bytes >= 2 * 699_000_000
    assert lim.max_total_uncompressed_bytes >= 4 * 1_236_000_000
    base = default_limits()
    assert (lim.max_entries, lim.max_ratio, lim.max_depth) == (
        base.max_entries, base.max_ratio, base.max_depth)


def test_no_result_document_can_lift_the_limits_without_end(monkeypatch):
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 8_000_000)
    huge = crc.result_extraction_limits({"quality": {"cells": 10 ** 12}})
    assert huge.max_archive_bytes == 2 * 8_000_000 * crc.RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL
    for junk in ({"quality": {"cells": "many"}}, {"quality": None}, {"quality": {"cells": -5}}):
        assert crc.result_extraction_limits(junk) == crc.result_extraction_limits()


def test_an_archive_refused_for_its_size_names_its_largest_files(tmp_path):
    import io
    import os
    import tarfile

    import pytest

    from meshpipeline.sandbox.safe_extract import WorkspaceExtractionError, safe_extract_tar
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, n in (("VTK/case_0/internal.vtu", 400_000), ("constant/polyMesh/faces", 200_000),
                        ("mesh_quality.json", 10)):
            data = os.urandom(n)
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    buf.seek(0)
    lim = dataclasses.replace(default_limits(), max_archive_bytes=1000)
    with pytest.raises(WorkspaceExtractionError) as err:
        safe_extract_tar(fileobj=buf, dest=tmp_path / "out", limits=lim)
    msg = str(err.value)
    assert "over the 1000 cap" in msg and "largest files" in msg
    assert msg.index("VTK/case_0/internal.vtu") < msg.index("constant/polyMesh/faces")
    assert buf.tell() == 0, "the archive is left where it was"


def test_naming_the_files_stops_on_time_inside_a_huge_member(tmp_path):
    # one highly compressed member: skipping it means inflating it, and the budget holds there too
    import io
    import tarfile
    import time

    from meshpipeline.sandbox.safe_extract import largest_members
    path = tmp_path / "bomb.tar.gz"
    with tarfile.open(path, mode="w:gz") as tf:
        ti = tarfile.TarInfo("zeros.bin")
        ti.size = 300_000_000
        tf.addfile(ti, io.BytesIO(b"\0" * ti.size))
        ti2 = tarfile.TarInfo("after.bin")
        ti2.size = 3
        tf.addfile(ti2, io.BytesIO(b"abc"))
    t = time.monotonic()
    out = largest_members(path=path, budget_s=0.05)
    assert time.monotonic() - t < 2.0
    assert "after.bin" not in out
    assert largest_members(path=path, budget_s=60.0).count("MB") >= 2


# #
# a result that reports its mesh region by region
# #
#: The coupon as the conjugate runner reports it: no `quality` block at all, because a two-region
#: mesh has no single set of quality numbers. These are its measured counts.
CONJUGATE = {"ok": True, "problems": [], "notes": [],
             "regions": {"fluid": {"cells": 2_520_586, "mesh_ok": True},
                         "solid": {"cells": 4_061_885, "mesh_ok": True}}}


def _mib(limits) -> int:
    return round(limits.max_archive_bytes / (1024 * 1024))


def test_a_two_region_result_raises_the_ceiling_too():
    """THE BUG. A conjugate result has no `quality`, so the ceiling fell back to its floor on
    exactly the engine that produces the biggest workspaces, and a live run said so:

        return scope: The mesh was too large to send back whole within the transfer limit
        (763 MiB), so the volume export the reviewer slices was left out (330 MB)

    763 MiB is the floor. The two regions hold 6,582,471 cells between them.
    """
    assert _mib(crc.result_extraction_limits(None)) == 763, "the floor, for reference"
    assert _mib(crc.result_extraction_limits(CONJUGATE)) == 1256


def test_the_regions_are_added_up_not_taken_one_at_a_time():
    """The archive carries both regions, so the ceiling is sized by both."""
    one = {"regions": {"fluid": {"cells": 2_520_586}}}
    assert _mib(crc.result_extraction_limits(CONJUGATE)) > _mib(crc.result_extraction_limits(one))


def test_the_volume_export_the_reviewer_needs_now_fits():
    """What the figure is for. That workspace was over 763 MiB only with its 330 MB volume export,
    and the export is what a conclusive review is built from: without it the reviewer loaded the
    boundary alone and the job delivered "inconclusive" on a mesh that passed every gate."""
    ceiling = crc.result_extraction_limits(CONJUGATE).max_archive_bytes
    assert ceiling > 763 * 1024 * 1024 + 330_000_000


def test_a_quality_block_still_wins_when_there_is_one():
    """Single-region engines are untouched: `quality.cells` is read first and the regions are only
    the fallback."""
    both = dict(CONJUGATE, quality={"cells": 6_707_503})
    assert _mib(crc.result_extraction_limits(both)) == _mib(
        crc.result_extraction_limits({"quality": {"cells": 6_707_503}}))


def test_nonsense_regions_leave_the_floor_where_it_is():
    """The count is the remote's word; anything unreadable is simply not a count."""
    for junk in ({"regions": None}, {"regions": []}, {"regions": {"fluid": None}},
                 {"regions": {"fluid": {"cells": "lots"}}}, {"regions": {"fluid": {}}},
                 {"regions": {"fluid": {"cells": -9}}}):
        assert _mib(crc.result_extraction_limits(junk)) == 763, junk


def test_no_document_can_lift_the_ceiling_without_end():
    """Same bound as the `quality` path: twice CELL_HARD_LIMIT, however many regions say otherwise.
    A hundred regions of a trillion cells each must not buy a hundred trillion bytes."""
    import meshpipeline.settings.policy as polcfg

    absurd = {"regions": {f"r{i}": {"cells": 10 ** 12} for i in range(100)}}
    cap = 2 * int(polcfg.CELL_HARD_LIMIT) * crc.RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL
    assert crc.result_extraction_limits(absurd).max_archive_bytes == cap


# #
# where the cell count actually is by the time return_scope asks
# #
#: The result a live conjugate run on Cloud Run reported, trimmed to what the ceiling reads:
#:
#:     mesh complete: {"rc": 0, ..., "cells": 6582471, "reproducibility": {...},
#:                     "return_scope": {"ceiling_bytes": 800000000,
#:                                      "archive_bytes_est": 689484779,
#:                                      "left_out": [{"file": ".../internal.vtu",
#:                                                    "bytes": 330346080}]}}
#:
#: 6,582,471 is the two regions added up, 2,520,586 and 4,061,885, and the runner had already put
#: it at the top. 800,000,000 is the floor, so the count was never read.
LIVE = {"rc": 0, "timed_out": False, "outcome": "ok", "cells": 6_582_471,
        "reproducibility": {"engine": "cfmesh_conjugate"}}
#: What that workspace needed to come home whole: the archive it sent plus the archive estimate of
#: the volume export it dropped to fit.
LIVE_WHOLE = 689_484_779 + 101_859_643


def test_the_count_the_runner_puts_at_the_top_is_read():
    """I LOOKED IN TWO PLACES THE RESULT DOES NOT HAVE. `quality.cells` is a single-region
    engine's shape and `regions[*].cells` is the conjugate RUNNER's shape, but by the time
    dispatch hands the result to return_scope it has been flattened to a top-level `cells` - and
    the live run above is what says so, after a commit that claimed to have fixed this."""
    assert _mib(crc.result_extraction_limits(LIVE)) == 1256
    assert _mib(crc.result_extraction_limits(None)) == 763, "the floor, for reference"


def test_the_live_workspace_now_comes_home_whole():
    """The point of the figure, and it is closer than it looks.

    689,484,779 bytes of archive plus the 101,859,643 the volume export would have added is
    791,344,422, against a floor of 800,000,000 - so by the raw ceiling it FITTED, and the first
    version of this test said so and failed. `return_scope.HEADROOM` is why it did not: the
    archive is kept to 0.9 of the ceiling, which made the real bar 720,000,000 and the export the
    thing that had to go.

    With the count read the ceiling is 1,316,494,200 and the bar 1,184,844,780, so the whole
    workspace rides home with 393 MB to spare - and the export is the file the reviewer slices.
    """
    from meshpipeline.engines.return_scope import HEADROOM
    from meshpipeline.sandbox.safe_extract import default_limits

    floor = max(default_limits().max_archive_bytes,
                int(polcfg.CELL_HARD_LIMIT) * crc.RESULT_BYTES_PER_CELL)
    assert LIVE_WHOLE < floor, "the raw floor was never the bar - the headroom was"
    assert LIVE_WHOLE > floor * HEADROOM, "if it fitted the bar there was nothing to fix"

    ceiling = crc.result_extraction_limits(LIVE).max_archive_bytes
    assert LIVE_WHOLE <= ceiling * HEADROOM


def test_a_quality_block_still_wins_over_the_top_level():
    """An engine that reports both is reporting the same mesh twice; `quality` is the one the
    single-region path has always used and nothing about it changed."""
    both = dict(LIVE, quality={"cells": 10})
    assert _mib(crc.result_extraction_limits(both)) == _mib(
        crc.result_extraction_limits({"quality": {"cells": 10}}))


def test_an_unreadable_top_level_count_leaves_the_floor_where_it_is():
    for junk in ({"cells": "lots"}, {"cells": None}, {"cells": -3}, {"cells": [1]}):
        assert _mib(crc.result_extraction_limits(junk)) == 763, junk


def test_the_top_level_count_is_bounded_like_every_other():
    """The count is the remote's word wherever it is written."""
    cap = 2 * int(polcfg.CELL_HARD_LIMIT) * crc.RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL
    assert crc.result_extraction_limits({"cells": 10 ** 12}).max_archive_bytes == cap


# ---------------------------------------------------------------------------------------------
# Job e98d484a, 2026-12-10: the numbers below are that run's own, from the result document it
# uploaded and the error that refused it. A 69,313,632-cell body-fitted plate, rc=0, conformal,
# "Mesh OK." on both regions, 4.8 h of n2-highmem-32 - discarded because the per-file cap stood
# at its generic 1 GiB floor while the mesh's own count sat unread in `report.snap.snapped_cells`.
PLATE_E98D484A = {
    "rc": 0,
    "outcome": "ok",
    "returned_bytes": {"raw": 44_280_598_536, "largest": 8_161_647_277, "fea": False},
    "report": {
        "snap": {"finished": True, "illegal": 4_371_696, "snapped_cells": 69_313_632,
                 "layer_cells": None, "why": ""},
        "regions": {"fluid": {"checkmesh_ok": True,
                              "checkmesh_why": "Mesh OK: cells:            35253389"},
                    "solid": {"checkmesh_ok": True,
                              "checkmesh_why": "Mesh OK: cells:            34060243"}},
        "conformal": {"faces": [7_928_859, 7_928_859], "conformal": True},
    },
}
PLATE_ARCHIVE_BYTES = 9_212_005_645      # output.tar.gz as uploaded
PLATE_REFUSED_MEMBER = 2_564_845_486     # VTK/fluid/cr_ws_zo2qkj7p_0/internal.vtu


def test_a_body_fitted_mesh_is_not_refused_on_the_way_home(monkeypatch):
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 400_000_000)
    lim = crc.result_extraction_limits(PLATE_E98D484A)
    # the member that actually refused this mesh, and the two other bounds that would have
    assert lim.max_file_bytes >= PLATE_REFUSED_MEMBER
    assert lim.max_file_bytes >= PLATE_E98D484A["returned_bytes"]["largest"]
    assert lim.max_total_uncompressed_bytes >= PLATE_E98D484A["returned_bytes"]["raw"]
    assert lim.max_archive_bytes >= PLATE_ARCHIVE_BYTES
    # and it is the mesh's OWN count doing it, not a bumped floor
    assert lim.max_file_bytes == 69_313_632 * crc.RESULT_FILE_BYTES_PER_MEASURED_CELL
    assert lim.max_file_bytes > default_limits().max_file_bytes


def test_a_body_fitted_count_is_bounded_like_every_other_remote_claim(monkeypatch):
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 8_000_000)
    huge = crc.result_extraction_limits({"report": {"snap": {"snapped_cells": 10 ** 12}}})
    assert huge.max_file_bytes == 2 * 8_000_000 * crc.RESULT_FILE_BYTES_PER_MEASURED_CELL
    base = default_limits()
    for junk in ({"report": None}, {"report": {}}, {"report": {"snap": None}},
                 {"report": {"snap": {"snapped_cells": None}}},
                 {"report": {"snap": {"snapped_cells": "lots"}}},
                 {"report": {"snap": {"snapped_cells": -7}}}, {"report": []}, {}):
        assert crc.result_extraction_limits(junk).max_file_bytes == base.max_file_bytes, junk


def test_the_other_shapes_still_win_when_they_are_present(monkeypatch):
    # a result that reports BOTH must not be read off the weaker one
    monkeypatch.setattr(polcfg, "CELL_HARD_LIMIT", 400_000_000)
    both = dict(PLATE_E98D484A, quality={"cells": 12_345})
    assert crc.result_extraction_limits(both).max_file_bytes == (
        12_345 * crc.RESULT_FILE_BYTES_PER_MEASURED_CELL
        if 12_345 * crc.RESULT_FILE_BYTES_PER_MEASURED_CELL > default_limits().max_file_bytes
        else default_limits().max_file_bytes)
