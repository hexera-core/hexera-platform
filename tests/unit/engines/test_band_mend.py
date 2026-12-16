"""LAD-cfd-tmp95: the worst band faces squared where they are (engines/bodyfit/band_mend.py), on small polyMeshes
written here (no OpenFOAM needed)."""
from __future__ import annotations

import re
import struct
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines import cfd_cell_measures as CM
from meshpipeline.engines.bodyfit import band_mend as B

# #
# a cube cut into 12 tetrahedra round one inner point (the band's free point), written as a polyMesh
# #

_CORNERS = np.array([[x, y, z] for z in (0.0, 1.0) for y in (0.0, 1.0) for x in (0.0, 1.0)]) * 0.01
_SQUARES = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
_HEAD = ("/*--------------------------------*- C++ -*----------------------------------*\\\n"
         "| test banner                                                                 |\n"
         "\\*---------------------------------------------------------------------------*/\n"
         "FoamFile\n{{\n    version     2.0;\n    format      {fmt};\n"
         "    arch        \"LSB;label=32;scalar=64\";\n    class       {cls};\n    location    \"constant/polyMesh\";\n"
         "    object      {obj};\n}}\n// * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * //\n\n")
_TAIL = "\n\n// ************************************************************************* //\n"


def _tets(centre) -> tuple[np.ndarray, list[list[tuple]]]:
    """The cube's corners and the inner point (8), and the 12 tetrahedra (each a list of faces)."""
    P = np.vstack([_CORNERS, np.asarray(centre, float)])
    cells = []
    for a, b, c, d in _SQUARES:
        for tri in ((a, b, c), (a, c, d)):
            cells.append([tri, (8, tri[0], tri[1]), (8, tri[1], tri[2]), (8, tri[2], tri[0])])
    return P, cells


def _merge(cells: list, i: int, j: int) -> list:
    """Cells i and j made one polyhedron (their shared face dropped)."""
    keys_i = {frozenset(f) for f in cells[i]}
    shared = keys_i & {frozenset(f) for f in cells[j]}
    poly = [f for f in cells[i] + cells[j] if frozenset(f) not in shared]
    return [c for k, c in enumerate(cells) if k not in (i, j)] + [poly]


def _polymesh(P: np.ndarray, cells: list) -> dict:
    """faces (oriented out of their owner), owner, neighbour, the boundary faces last (one patch)."""
    seen: dict = {}
    for ci, faces in enumerate(cells):
        cen = P[sorted({v for f in faces for v in f})].mean(0)
        for f in faces:
            fc = P[list(f)].mean(0)
            nrm = np.cross(P[f[1]] - P[f[0]], P[f[2]] - P[f[0]])
            ff = tuple(f) if np.dot(nrm, fc - cen) > 0 else tuple(reversed(f))
            seen.setdefault(frozenset(f), []).append((ci, ff))
    inner = sorted(((min(a[0], b[0]), max(a[0], b[0]), a[1] if a[0] < b[0] else b[1])
                    for a, b in (v for v in seen.values() if len(v) == 2)))
    bnd = sorted((v[0][0], v[0][1]) for v in seen.values() if len(v) == 1)
    return {"points": P, "faces": [f for _o, _n, f in inner] + [f for _o, f in bnd],
            "owner": [o for o, _n, _f in inner] + [o for o, _f in bnd], "neighbour": [n for _o, n, _f in inner],
            "n_inner": len(inner), "n_bnd": len(bnd)}


def _write(case: Path, pm_: dict, binary: bool = False) -> Path:
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    fmt = "binary" if binary else "ascii"
    nP, nC = len(pm_["points"]), max(pm_["owner"]) + 1
    note = (f"    note        \"nPoints:{nP}  nCells:{nC}  nFaces:{len(pm_['faces'])}  "
            f"nInternalFaces:{pm_['n_inner']}\";\n")

    def head(cls, obj, extra=""):
        h = _HEAD.format(fmt=fmt, cls=cls, obj=obj)
        return h.replace("    object", extra + "    object") if extra else h

    def put(name, cls, items, kind, extra=""):
        with open(pm / name, "wb") as fh:
            fh.write(head(cls, name, extra).encode())
            if binary:
                arr = np.asarray(items, dtype="<f8" if kind == "f" else "<i4")
                fh.write(f"{len(items)}\n(".encode() + arr.tobytes() + b")")
            elif kind == "f":
                fh.write((f"{len(items)}\n(\n" + "\n".join(f"({x:.12g} {y:.12g} {z:.12g})" for x, y, z in items)
                          + "\n)").encode())
            else:
                fh.write((f"{len(items)}\n(\n" + "\n".join(str(v) for v in items) + "\n)").encode())
            fh.write(_TAIL.encode())

    put("points", "vectorField", pm_["points"].tolist(), "f")
    put("owner", "labelList", pm_["owner"], "i", note)
    put("neighbour", "labelList", pm_["neighbour"], "i", note)
    if binary:
        offs = np.concatenate([[0], np.cumsum([len(f) for f in pm_["faces"]])]).astype("<i4")
        labs = np.array([v for f in pm_["faces"] for v in f], "<i4")
        with open(pm / "faces", "wb") as fh:
            fh.write(head("faceCompactList", "faces").encode())
            fh.write(f"{len(offs)}\n(".encode() + offs.tobytes() + b")\n\n")
            fh.write(f"{len(labs)}\n(".encode() + labs.tobytes() + b")")
            fh.write(_TAIL.encode())
    else:
        with open(pm / "faces", "w") as fh:
            fh.write(head("faceList", "faces"))
            fh.write(f"{len(pm_['faces'])}\n(\n" + "\n".join(f"{len(f)}({' '.join(map(str, f))})"
                                                              for f in pm_["faces"]) + "\n)" + _TAIL)
    with open(pm / "boundary", "w") as fh:
        fh.write(_HEAD.format(fmt="ascii", cls="polyBoundaryMesh", obj="boundary"))
        fh.write(f"1\n(\n    walls\n    {{\n        type wall;\n        nFaces {pm_['n_bnd']};\n"
                 f"        startFace {pm_['n_inner']};\n    }}\n)" + _TAIL)
    return pm


#: the inner point pulled towards one edge of the cube: the tetrahedra there go flat (worst face 64.1 degrees; 35.3
#: with the point at the centre)
_OFF_CENTRE = [0.0085, 0.0050, 0.0012]
LIMIT = 50.0


def _worst(case: Path) -> float:
    m = CM.read(case)
    _v, cc = CM.volumes_and_centres(m)
    return float(B.face_non_ortho(m, m["points"], cc).max())


@pytest.fixture
def bad_case(tmp_path: Path) -> Path:
    _write(tmp_path / "bad", _polymesh(*_tets(_OFF_CENTRE)))
    return tmp_path / "bad"


def test_synthetic_mesh_reads_and_is_bad_off_centre(tmp_path: Path, bad_case: Path):
    _write(tmp_path / "good", _polymesh(*_tets([0.005, 0.005, 0.005])))
    m = CM.read(bad_case)
    assert m is not None and m["n_cells"] == 12 and len(m["neighbour"]) == 18
    assert np.all(CM.kind_of_cells(m) == 2)
    assert _worst(tmp_path / "good") < LIMIT < _worst(bad_case)


def test_a_bad_tet_pair_is_squared_and_only_the_free_point_moves(bad_case: Path):
    pm = bad_case / "constant" / "polyMesh"
    raw0 = (pm / "points").read_bytes()
    before = _worst(bad_case)
    limit = LIMIT
    rec = B.mend_non_ortho(bad_case, limit)
    assert rec["changed"] and not rec.get("why"), rec
    assert rec["faces_over_before"] > 0 and rec["faces_over_after"] == 0 and rec["left"] == []
    assert rec["max_before"] == pytest.approx(before, abs=1e-3)
    assert rec["max_after"] <= limit
    assert rec["points_moved"] == 1 and rec["format"] == "ascii"
    assert rec["volume_share_min"] >= B.MIN_VOLUME_SHARE
    assert rec["skew_max_changed_after"] <= max(rec["skew_max_changed_before"], B.SKEW_CEIL)
    # measured again from the file written: the same worst figure, the corners exactly where they were
    assert _worst(bad_case) == pytest.approx(rec["max_after"], abs=1e-3)
    raw1 = (pm / "points").read_bytes()
    lines0, lines1 = raw0.split(b"\n"), raw1.split(b"\n")
    assert len(lines0) == len(lines1)
    changed = [i for i, (a, b) in enumerate(zip(lines0, lines1)) if a != b]
    assert len(changed) == 1                           # only the inner point's line; header and trailer as they were
    assert raw1.startswith(raw0[: raw0.index(b"\n9\n(")])
    assert raw1.endswith(_TAIL.encode())
    assert not list(pm.glob(".points*"))


def test_a_pinned_pair_is_reported_not_fixed_and_the_mesh_is_untouched(tmp_path: Path):
    P, cells = _tets(_OFF_CENTRE)
    # two tetrahedra round the inner point made one polyhedron: the inner point is now on the join (pinned)
    pmesh = _polymesh(P, _merge(cells, 4, 5))
    pm = _write(tmp_path / "pinned", pmesh)
    raw0 = (pm / "points").read_bytes()
    rec = B.mend_non_ortho(tmp_path / "pinned", LIMIT)
    assert rec["faces_over_before"] > 0
    assert rec["faces_over_after"] == rec["faces_over_before"] and not rec["changed"] and rec["points_moved"] == 0
    assert "no free band point" in rec["why"]
    assert rec["left"], rec
    tet_pairs = [e for e in rec["left"] if e["kinds"] == ["tetrahedron", "tetrahedron"]]
    assert tet_pairs
    for e in rec["left"]:
        assert e["why"].startswith("no free point") and e["corners_free"] == 0
        assert "on the join" in e["why"] and len(e["centre_mm"]) == 3
    assert (pm / "points").read_bytes() == raw0


def test_the_mesh_is_untouched_when_the_write_fails(bad_case: Path, monkeypatch):
    pm = bad_case / "constant" / "polyMesh"
    raw0 = (pm / "points").read_bytes()

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(B.os, "replace", boom)
    rec = B.mend_non_ortho(bad_case, LIMIT)
    assert not rec["changed"] and rec["points_moved"] == 0
    assert "OSError" in rec["why"] and "disk full" in rec["why"]
    assert rec["faces_over_after"] == rec["faces_over_before"] > 0
    assert (pm / "points").read_bytes() == raw0
    assert not list(pm.glob(".points*"))


def test_the_mesh_is_untouched_when_the_read_back_differs(bad_case: Path, monkeypatch):
    pm = bad_case / "constant" / "polyMesh"
    raw0 = (pm / "points").read_bytes()
    monkeypatch.setattr(B, "read_points_bytes", lambda raw: np.zeros((9, 3)))
    rec = B.mend_non_ortho(bad_case, LIMIT)
    assert not rec["changed"] and "read back" in rec["why"]
    assert (pm / "points").read_bytes() == raw0


def test_the_mesh_is_untouched_when_the_measure_fails(bad_case: Path, monkeypatch):
    pm = bad_case / "constant" / "polyMesh"
    raw0 = (pm / "points").read_bytes()

    def boom(*_a, **_k):
        raise MemoryError("no room")

    monkeypatch.setattr(B, "pin_bits", boom)
    rec = B.mend_non_ortho(bad_case, LIMIT)
    assert not rec["changed"] and "MemoryError" in rec["why"]
    assert (pm / "points").read_bytes() == raw0


def test_a_binary_mesh_stays_binary(tmp_path: Path):
    pm = _write(tmp_path / "bin", _polymesh(*_tets(_OFF_CENTRE)), binary=True)
    raw0 = (pm / "points").read_bytes()
    head0 = raw0[: raw0.index(b"9\n(")]
    rec = B.mend_non_ortho(tmp_path / "bin", LIMIT)
    assert rec["changed"] and rec["format"] == "binary" and rec["faces_over_after"] == 0, rec
    raw1 = (pm / "points").read_bytes()
    assert raw1.startswith(head0) and re.search(rb"format\s+binary;", raw1[:2000])
    assert len(raw1) == len(raw0)
    # the cube's corners byte for byte as they were; only the inner point (the last 24 bytes of the list) changed
    s = raw0.index(b"9\n(") + 3
    assert raw1[s:s + 8 * 24] == raw0[s:s + 8 * 24] and raw1[s + 8 * 24:s + 9 * 24] != raw0[s + 8 * 24:s + 9 * 24]
    assert struct.unpack("<3d", raw1[s + 8 * 24:s + 9 * 24]) != tuple(_OFF_CENTRE)
    assert _worst(tmp_path / "bin") <= LIMIT


def test_nothing_past_the_limit_writes_nothing(bad_case: Path):
    pm = bad_case / "constant" / "polyMesh"
    raw0 = (pm / "points").read_bytes()
    rec = B.mend_non_ortho(bad_case, 89.0)
    assert rec["faces_over_before"] == 0 and not rec["changed"] and "why" not in rec
    assert (pm / "points").read_bytes() == raw0


def test_a_case_with_no_mesh_says_why(tmp_path: Path):
    rec = B.mend_non_ortho(tmp_path, 65.0)
    assert not rec["changed"] and "no constant/polyMesh/points" in rec["why"]
