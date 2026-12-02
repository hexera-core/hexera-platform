"""CFDREQ-58: a narrow passage counts only where its gap is the fluid the mesh fills.

Through the real seam (engines/passage.passage_field_of_stls, as snappy's internal gap plan reads it, and
engines/snappy/drivers._staged_passage_field): a hollow part's wall is read only where the fluid connected to the
staging's seed touches it - a bolt hole the staging sealed into the wall, the outer skin, are no passages - and a
reading whose chord crossed the metal (a thin wall's thickness) is no passage either. A vane standing in the flow,
wetted on both sides, is still read. Without a seed the reading is as before. On the wrap rung the passages are read
on the part's own faces as drawn, never on the wrap's skin."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.stl_io import write_stl_binary
from meshpipeline.engines import passage as P

pytest.importorskip("pyvista")


def _quad(a, b, c, d, n: int = 8) -> list:
    """Triangles of the quad a-b-c-d (corners in order), split n x n."""
    a, b, c, d = (np.asarray(v, dtype=float) for v in (a, b, c, d))
    out = []
    for i in range(n):
        for j in range(n):
            u0, u1, v0, v1 = i / n, (i + 1) / n, j / n, (j + 1) / n

            def at(u, v):
                return (1 - u) * (1 - v) * a + u * (1 - v) * b + u * v * c + (1 - u) * v * d
            p00, p10, p11, p01 = at(u0, v0), at(u1, v0), at(u1, v1), at(u0, v1)
            out += [[p00, p10, p11], [p00, p11, p01]]
    return out


def _box(lo, hi, n: int = 6, inward: bool = False) -> list:
    """The six faces of a box, wound outward (or inward: a pocket's faces seen from the metal round it)."""
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    faces = [
        ((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)),   # -z
        ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)),   # +z
        ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)),   # -y
        ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)),   # +y
        ((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)),   # -x
        ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)),   # +x
    ]
    tris = []
    for q in faces:
        tris += _quad(*(q[::-1] if inward else q), n=n)
    return tris


#: the part: a 40 x 40 mm block 60 mm long with a 20 x 20 mm channel through it along x (the fluid), a 4 mm pocket
#: sealed in the metal beside the channel (a bolt hole the staging closed), and a 2 mm vane standing in the channel
L, A, B = 0.06, 0.010, 0.020
POCKET = ((0.020, 0.012, -0.002), (0.040, 0.016, 0.002))
VANE = ((0.020, -0.001, -0.006), (0.040, 0.001, 0.006))


def _part(tmp_path: Path, *, vane: bool = True) -> tuple[Path, list[Path]]:
    t = []
    # the channel's four walls (seen from the fluid) and the outer skin
    for s in (-1, 1):
        t += _quad((0, s * A, -A), (L, s * A, -A), (L, s * A, A), (0, s * A, A), n=12)
        t += _quad((0, -A, s * A), (L, -A, s * A), (L, A, s * A), (0, A, s * A), n=12)
        t += _quad((0, s * B, -B), (L, s * B, -B), (L, s * B, B), (0, s * B, B), n=8)
        t += _quad((0, -B, s * B), (L, -B, s * B), (L, B, s * B), (0, B, s * B), n=8)
    # the two end frames (block face round the channel mouth)
    for x in (0.0, L):
        t += _quad((x, -B, -B), (x, B, -B), (x, B, -A), (x, -B, -A), n=4)
        t += _quad((x, -B, A), (x, B, A), (x, B, B), (x, -B, B), n=4)
        t += _quad((x, -B, -A), (x, -A, -A), (x, -A, A), (x, -B, A), n=4)
        t += _quad((x, A, -A), (x, B, -A), (x, B, A), (x, A, A), n=4)
    t += _box(*POCKET, inward=True)
    if vane:
        t += _box(*VANE)
    wall = tmp_path / "wall.stl"
    write_stl_binary(wall, np.asarray(t, dtype=float))
    caps = []
    for k, x in enumerate((0.0, L)):
        c = tmp_path / f"port{k}.stl"
        write_stl_binary(c, np.asarray(_quad((x, -A, -A), (x, A, -A), (x, A, A), (x, -A, A), n=4), dtype=float))
        caps.append(c)
    return wall, caps


SEED = (0.03, 0.0, 0.008)


def _read(wall, caps, seed):
    return P.passage_field_of_stls([wall], cap_paths=caps, port_centroids=[(0.0, 0.0, 0.0), (L, 0.0, 0.0)],
                                   hollow_wall=True, fluid_seed=seed)


def _inside(pts, box, pad=1e-4):
    lo, hi = np.asarray(box[0]) - pad, np.asarray(box[1]) + pad
    return np.all((pts > lo) & (pts < hi), axis=1)


def test_a_sealed_pocket_in_the_metal_is_no_passage(tmp_path):
    wall, caps = _part(tmp_path)
    before = _read(wall, caps, None)
    assert before is not None
    pts0, _f0, r0 = before
    # today's reading (no seed: as before) reads the sealed pocket as a 4 mm passage
    assert _inside(pts0, POCKET).any()
    assert float(r0[_inside(pts0, POCKET)].min()) < 0.003
    pts, _f, r = _read(wall, caps, SEED)
    assert not _inside(pts, POCKET).any()                     # its faces are not read
    assert not (np.abs(pts[:, 1:]).max(axis=1) >= B - 1e-6).any()   # nor the outer skin's


def test_a_vane_in_the_flow_wetted_on_both_sides_is_still_read(tmp_path):
    wall, caps = _part(tmp_path)
    pts, _f, r = _read(wall, caps, SEED)
    on_vane = _inside(pts, VANE)
    assert on_vane.any()
    # read across the fluid beside it (4 mm to the channel wall over its edge, 9 mm beside it), never through its own
    # 2 mm of metal (a radius of 1 mm)
    assert float(np.median(r[on_vane])) > 0.0015


def test_every_chord_runs_into_the_fluid_never_through_the_metal(tmp_path):
    # the channel is 20 mm across, its walls 10 mm thick: read from the seed, the mid-wall points read the channel
    # (radius about 10 mm), never the wall's thickness (5 mm) - whatever way the staging wound the faces
    wall, caps = _part(tmp_path, vane=False)
    pts, _f, r = _read(wall, caps, SEED)
    mid = (np.abs(pts[:, 0] - 0.5 * L) < 0.01) & (np.abs(np.abs(pts[:, 1]) - A) < 1e-6) & (np.abs(pts[:, 2]) < 0.004)
    assert mid.sum() >= 4
    assert float(np.median(r[mid])) > 0.0075


def test_a_map_that_cannot_place_the_seed_drops_nothing(tmp_path):
    wall, caps = _part(tmp_path)
    from meshpipeline.cad.stl_io import read_stl_triangles
    W = np.asarray(read_stl_triangles(wall), dtype=float).reshape(-1, 3, 3)
    # no caps: the channel's space runs out of both ends to the open air round the part - a leak, the map says nothing
    assert not P.FluidMap(W, None, SEED, hollow=True).ok


def test_the_wrap_rung_reads_the_passages_on_the_part_as_drawn(tmp_path, monkeypatch):
    from meshpipeline.engines.snappy import drivers as D
    seen = {}

    def fake(t, srcs, wall_key, decl, **kw):
        seen.update(t=t, srcs=srcs, kw=kw)
        return None

    monkeypatch.setattr(P, "staged_passage_field", fake)
    drawn = {"wall": tmp_path / "drawn_wall.stl", "inlet": tmp_path / "drawn_inlet.stl"}
    for p in drawn.values():
        p.write_bytes(b"x")
    t = {"wall_bounds_fluid": True, "drawn_wall_bounds_fluid": False, "interior_point": [0.0, 0.0, 0.0],
         "drawn_stls": {k: str(v) for k, v in drawn.items()}}
    wrapped = {"wall": tmp_path / "wall.stl", "inlet": tmp_path / "inlet.stl"}
    assert D._staged_passage_field(t, wrapped, "wall", []) is None
    assert seen["srcs"] == drawn                               # the part's own faces, not the skin
    assert seen["t"]["wall_bounds_fluid"] is False             # read as the hollow part it was drawn as
    assert seen["kw"]["fluid_seed"] == [0.0, 0.0, 0.0]
    # without a wrap the staged surfaces are read, from the seed
    seen.clear()
    D._staged_passage_field({"interior_point": [1.0, 0.0, 0.0]}, wrapped, "wall", [])
    assert seen["srcs"] == wrapped and seen["kw"]["fluid_seed"] == [1.0, 0.0, 0.0]


def test_the_thin_note_never_says_a_dropped_spot_was_refined():
    # CFDREQ-24 x CFDREQ-29 (cad/thin_features): a 0.05 mm reading no reachable level captures is dropped, a 2.2 mm
    # plate beside it is refined - the note says the 0.05 mm spot was NOT refined, never "refined to ... one across"
    from tests.unit.engines.test_thin_plate_refinement import _plate

    from meshpipeline.cad.thin_features import thin_refinement_boxes
    from meshpipeline.engines import cfd_requirements as CR
    far = _plate(0.0022) + np.array([0.12, 0.0, 0.0])
    held = thin_refinement_boxes(np.concatenate([_plate(0.00005), far]), cell_m=0.002628,
                                 keep_cell_m=0.001569 / CR.FIRST_CAP_REL)
    assert held                                                # the 2.2 mm plate keeps its box
    assert "were not refined" in held.layer_note
    assert "refined to" not in held.layer_note and "one across" not in held.layer_note


def _field(r_mm: float):
    pts = np.array([[0, 0, 0], [0.001, 0, 0], [0, 0.001, 0], [0.001, 0.001, 0]], dtype=float)
    faces = np.array([[0, 1, 2], [1, 3, 2]])
    return pts, faces, np.full(4, r_mm / 1000.0)


def _vouch_as(monkeypatch, *, plain: bool, fluid: bool):
    from meshpipeline.engines.snappy import drivers as D
    monkeypatch.setattr(D, "_port_hydraulic_diameters", lambda *a, **k: {})
    monkeypatch.setattr(D, "_reading_vouched", lambda t, raw, ports, what: fluid if "CFDREQ-58" in what else plain)

    def fake(t, srcs, wall_key, decl, *, corrected=True, field=None, read_sharp_edges=False, fluid_seed=None):
        if field is not None:
            return field
        return _field(0.12 if fluid_seed is not None else 0.4)
    monkeypatch.setattr(P, "staged_passage_field", fake)
    return D


def test_only_removes_a_reading_the_ports_refused_stays_refused_and_is_named(monkeypatch):
    # 00305605: the reading as always was refused by the ports; the fluid's reading would pass - it is NOT planned,
    # only handed on to be named
    D = _vouch_as(monkeypatch, plain=False, fluid=True)
    named: list = []
    assert D._staged_passage_field({"interior_point": [0, 0, 0]}, {}, "wall", [], named) is None
    assert len(named) == 1 and float(named[0][1][0]) == pytest.approx(0.00012)


def test_a_reading_the_ports_accept_is_planned_on_the_fluid_reading(monkeypatch):
    D = _vouch_as(monkeypatch, plain=True, fluid=True)
    named: list = []
    got = D._staged_passage_field({"interior_point": [0, 0, 0]}, {}, "wall", [], named)
    assert got is not None and float(got[1][0]) == pytest.approx(0.00012) and not named
    # ...and a fluid reading the ports refuse removes the plan the plain one would have made
    D = _vouch_as(monkeypatch, plain=True, fluid=False)
    assert D._staged_passage_field({"interior_point": [0, 0, 0]}, {}, "wall", [], named) is None and not named


def test_the_named_gap_reaches_the_delivery_in_one_plain_line(tmp_path):
    from types import SimpleNamespace

    from meshpipeline.application.final_result import FLUID_GAP_NAMED, RunOutcome, fluid_gap_named_caveat
    from meshpipeline.engines import gap_sizing as GS
    plan = SimpleNamespace(spots=126, narrowest_m=0.00024, where_m=(0.0137, 0.0036, -0.0049), needed=13.0e6, rule=13.0,
                           regions=[{"radius_m": 0.00012}, {"radius_m": 0.0005}])
    words = GS.write_named(tmp_path, plan)
    assert "about 0.24 mm to 1 mm wide" in words and "15 million cells" in words and "ask for it" in words
    assert "13 cells across" in words
    c = fluid_gap_named_caveat(RunOutcome(executor_success=True, quality=GS.named_quality(tmp_path)))
    assert c is not None and c["kind"] == FLUID_GAP_NAMED and c["words"] == words
    assert fluid_gap_named_caveat(RunOutcome(executor_success=False, quality=GS.named_quality(tmp_path))) is None
    # a pass with nothing to name leaves no record behind
    assert GS.write_named(tmp_path, None) == "" and GS.named_quality(tmp_path) == {}
