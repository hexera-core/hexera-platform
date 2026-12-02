# Responsibility: Verify CFDREQ-49: snappyHexMesh's thin bands are priced at the highest band cost measured on its own meshes, and the full-rule attempt (CFDREQ-46) is budgeted on what the attempt before really built without its bands, so it lands under the one-job limit by construction.
# Boundaries: engines/thin_body over records and owner files on disk; no mesher runs.
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import thin_body as TB

# (planned band cells, built cells less the same body without bands): the lab's snappyHexMesh meshes and the
# aircraft's two attempts of 30 Nov (attempt 2 less attempt 1)
SNAPPY_BANDS_MEASURED = {"00111789": (717_946, 517_693), "00046824": (1_988_144, 1_649_461),
                         "00054680": (1_220_895, 1_217_411), "00116175": (1_919_454, 2_180_472),
                         "00049962": (5_996_349 - 1_228_838, 8_491_418 - 2_786_596),
                         "aircraft": (6_260_000 - 1_580_000, 8_726_958 - 4_883_554)}


def test_snappy_bands_are_priced_at_the_highest_measured_cost():
    ratios = [built / planned for planned, built in SNAPPY_BANDS_MEASURED.values()]
    assert max(ratios) <= TB.SNAPPY_BAND_SCALE < max(ratios) + 0.05
    assert TB.SNAPPY_BAND_SCALE < TB.CFMESH_BAND_SCALE


def _attempt(root, n, *, built, bands, base=1_260_000, limit=8_000_000, full=6_260_000, held=True):
    ws = root / f"attempt_{n}"
    (ws / "constant" / "polyMesh").mkdir(parents=True)
    (ws / TB.FILE).write_text(json.dumps({"engine": "snappy", "held": held, "cells": bands, "full_cells": full,
                                          "base_cells": base, "limit": limit, "thinnest_mm": 1.4}))
    (ws / "constant" / "polyMesh" / "owner").write_text(
        f'FoamFile {{ class labelList; note "nPoints:10  nCells:{built}  nFaces:30  nInternalFaces:20"; '
        'object owner; }\n')
    man = {"quality": {"cad_fidelity": {"verdicts": {"follows_body": "concern"}}}}
    (ws / "mesh_manifest.json").write_text(json.dumps(man))
    return ws, man


def test_the_full_rule_attempt_is_budgeted_on_the_base_really_built(tmp_path):
    # the aircraft of 30 Nov: planned base 1.26 M, attempt 1 built 4.88 M with 1.58 M of bands -> 3.30 M built base
    _attempt(tmp_path, 1, built=4_883_554, bands=1_580_000)
    nxt = tmp_path / "attempt_2"
    nxt.mkdir()
    base = TB.retry_base(nxt, 1_260_000)
    assert base == pytest.approx(4_883_554 - 1_580_000)
    budget = TB.full_budget(base, 8e6)
    # bands held to that budget, built at no more than their price: under the limit
    assert base + budget <= 8e6 and budget < 6_260_000
    # the first attempt, or no mesh to read, keeps the plan's own base
    assert TB.retry_base(tmp_path / "attempt_1", 1_260_000) == 1_260_000
    assert TB.retry_base(tmp_path / "attempt_9", 1_260_000) == 1_260_000


def test_the_retry_caveat_judges_the_room_on_the_built_base(tmp_path):
    ws, man = _attempt(tmp_path, 1, built=4_883_554, bands=1_580_000)
    c = TB.retry_caveat(ws, man, engine="snappy")
    # built base 3.30 M: the full rule (6.26 M) no longer fits 8 M, but the room (4.70 M) is over twice what was given
    assert c is not None and c["full_fits"] is False and c["total_cells"] == 8_000_000
    assert "all the room one job leaves them" in c["words"]
    # a mesh whose built base leaves under twice the given: no retry
    ws2, man2 = _attempt(tmp_path / "b", 1, built=6_500_000, bands=1_580_000)
    assert TB.retry_caveat(ws2, man2, engine="snappy") is None


def _boundary(ws, wall_faces):
    (ws / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile { class polyBoundaryMesh; object boundary; }\n2\n(\n"
        f"body {{ type wall; inGroups 1(wall); nFaces {wall_faces}; startFace 100; }}\n"
        "farfield { type patch; nFaces 5000; startFace 9000000; }\n)\n")


def test_the_layers_the_attempt_before_missed_are_counted_in_the_base(tmp_path):
    # the aircraft of 30 Nov: attempt 1 built 4.88 M with its stack on 24.5% of the wall; the full-rule attempt came to
    # 8.73 M with almost no layers (run seven) and 12.1 M once the stack stood on 90% of the wall (run eight, CFDREQ-48)
    # - the 3 layers on about 1.25 M wall faces (12.1 - 8.73 = 3.37 M at 90%). Attempt 1's wall faces: 1.0 M here.
    ws, man = _attempt(tmp_path, 1, built=4_883_554, bands=1_580_000)
    rec = json.loads((ws / TB.FILE).read_text())
    (ws / TB.FILE).write_text(json.dumps({**rec, "n_layers": 3}))
    _boundary(ws, 1_000_000)
    (ws / "mesh_manifest.json").write_text(json.dumps({**man, "quality": {**man["quality"],
                                                                          "layer_coverage_pct": 24.5}}))
    missing = TB.missing_layer_cells(ws)
    assert missing == pytest.approx(3 * 1_000_000 * 0.755)
    base = TB.built_base(ws)
    assert base == pytest.approx(4_883_554 - 1_580_000 + missing)
    # base and the full rule now read as the mesh run eight built (11.8 M against 12.1 M), not 8.73 M
    assert base + 6_260_000 == pytest.approx(12.1e6, rel=0.05)
    # so no full-rule attempt: the room the limit leaves (2.4 M) is under twice what the bands were given
    assert TB.retry_caveat(ws, man, engine="snappy") is None
    # and any attempt budgeted on that base stays under the limit by construction
    assert base + TB.full_budget(base, 8e6) <= 8e6


def test_no_coverage_or_no_count_adds_no_layer_cells(tmp_path):
    ws, _man = _attempt(tmp_path, 1, built=4_883_554, bands=1_580_000)
    _boundary(ws, 1_000_000)
    assert TB.missing_layer_cells(ws) == 0.0          # the record has no layer count, the manifest no coverage
