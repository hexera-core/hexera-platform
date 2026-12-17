"""A volume that is not there says why it is not there, and does not blame the transfer budget.

WHY THIS EXISTS. `engines/manifest._published_volume` correctly refuses to publish a path with no
file behind it, and then told every reader the same single cause:

    "it was most likely left behind to get the archive home; see return_scope.json"

MEASURED, job 79e1a3e4, 2026-12-16. The coolant interior was 2,312,113,568 bytes at
`VTK/fluid/decomposed_0/internal.vtu`. It was cut, six pictures were drawn, the slab reduction was
refused (87,199,253 cells against a 10,000,000 clip limit), and `native._drop_cut_volume` then
deleted it deliberately, recording the whole decision under `review.cuts_render.volume_dropped`:

    "the fluid interior (2.15 GiB) was cut, drawn, and then dropped: the 6 pictures of it are the
     evidence that travels, and reading the file at home would take about 20 GiB of RSS in a
     worker capped at 16"

That workspace holds NO return_scope.json. So the diagnostic named a cause that did not happen and
pointed at a file that was never written. A reader following it looks in the wrong place for a
decision that is recorded, in full, somewhere else.

THE RULE: the prune's own record either names this file or it does not, and both answers are
informative. Only the first of them licenses blaming the archive budget.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from meshpipeline.engines.manifest import write_manifest
from meshpipeline.engines.return_scope import RETURN_SCOPE_FILE

_MSH = b"$MeshFormat\n4.1 0 8\n$EndMeshFormat\n"

#: job 79e1a3e4's real export path and size
GONE = "VTK/fluid/decomposed_0/internal.vtu"

#: job 0ff6f9e5's real export path and size - the run the old sentence WAS true of
PRUNED = "VTK/fluid/cr_ws_vgcm8hv7_0/internal.vtu"
PRUNED_BYTES = 10_366_611_525


def _write(ws: Path, volume_path: str):
    (ws / "mesh.msh").write_bytes(_MSH)
    return write_manifest(
        ws, patch_types={"wall_outer": "wall"}, patch_entities={},
        bbox=(0, 0, 0, 1, 1, 1),
        quality={"cells": 279_286_964, "max_non_ortho": 70.84, "fatal": [],
                 "skew_fraction": 0.0},
        mesh_units="m", mesh_mode="cfmesh_conjugate", volume_path=volume_path)


def _warn(ws: Path, rel: str, caplog) -> str:
    """Write a manifest whose volume path has no file, and return the one warning it logged."""
    p = ws / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="meshpipeline.engines.manifest"):
        m = _write(ws, str(p))
    assert m["mesh_paths"]["volume"] is None, "the absent volume was published anyway"
    lines = [r.getMessage() for r in caplog.records if "none published" in r.getMessage()]
    assert len(lines) == 1, lines
    return lines[0]


def test_an_engine_that_dropped_its_own_volume_is_not_blamed_on_the_archive_budget(
        tmp_path, caplog):
    """Job 79e1a3e4 exactly: no prune record on disk, so the transfer budget is not the cause."""
    said = _warn(tmp_path, GONE, caplog)

    assert RETURN_SCOPE_FILE not in said or "no return_scope.json is on disk" in said, (
        f"the reader is sent to a file that was never written: {said}")
    assert "left behind to get the archive home" not in said, (
        f"a deliberate drop is reported as a transfer-budget prune: {said}")
    assert "engine's own report" in said, (
        f"the reader is not told where the reason actually is: {said}")


def test_a_volume_the_prune_really_took_still_says_so_with_its_size(tmp_path, caplog):
    """Job 0ff6f9e5 exactly. The old sentence was TRUE of this run and must survive, or the fix
    has traded one wrong cause for another."""
    (tmp_path / RETURN_SCOPE_FILE).write_text(json.dumps({
        "ceiling_bytes": 11_000_000_000, "archive_bytes_est": 14_761_120_873,
        "fits": False, "scratch_removed": [],
        "left_out": [{"file": PRUNED, "bytes": PRUNED_BYTES,
                      "archive_bytes_est": 3_355_032_264}],
    }), encoding="utf-8")

    said = _warn(tmp_path, PRUNED, caplog)

    assert "left behind to get the archive home" in said, said
    assert f"{PRUNED_BYTES:,}" in said, (
        f"the record holds the size it gave up and the warning does not quote it: {said}")
    assert RETURN_SCOPE_FILE in said, said


def test_a_prune_that_ran_and_kept_this_file_is_not_blamed_for_it(tmp_path, caplog):
    """The third state, and the one no previous sentence could express: the prune ran, recorded
    itself, and did NOT take this file. Then the budget is positively ruled out, not merely
    unmentioned."""
    (tmp_path / RETURN_SCOPE_FILE).write_text(json.dumps({
        "ceiling_bytes": 11_000_000_000, "archive_bytes_est": 9_000_000_000, "fits": True,
        "scratch_removed": ["VTK/solid/decomposed_0/internal.vtu"],
        "left_out": [{"file": "VTK/solid/other.vtu", "bytes": 12_345}],
    }), encoding="utf-8")

    said = _warn(tmp_path, GONE, caplog)

    assert "does not name it" in said, said
    assert "the archive budget is not why" in said, said
    assert "left behind to get the archive home" not in said, said


def test_an_unreadable_prune_record_says_so_rather_than_guessing(tmp_path, caplog):
    """Truncated or half-written JSON is a real state on a machine that was killed mid-return."""
    (tmp_path / RETURN_SCOPE_FILE).write_text('{"left_out": [{"file":', encoding="utf-8")

    said = _warn(tmp_path, GONE, caplog)

    assert "unreadable" in said, said
    assert "left behind to get the archive home" not in said, said
