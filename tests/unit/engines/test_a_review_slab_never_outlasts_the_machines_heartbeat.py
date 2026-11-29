# Responsibility: the review slab refuses an interior it cannot clip inside one heartbeat.
# Boundaries: `engines/cfmesh_conjugate/native` only; no rendering and no engine run.
# Collaborates with: a tripwire stand-in for the mesh, because the POINT is that the clip is never
# reached - a real pyvista clip here would prove nothing, since the defect is that it ran at all.
"""Three finished meshes were deleted by our own worker while they were still being handed back.

WHAT HAPPENED, which no unit test could have caught, because the mesh was perfect every time:
`468ccbeb` made `_reduce_to_review_slabs` clip at EVERY declared plane instead of only the refused
ones, so on a delivered plate the clip always ran. `clip_box(crinkle=True)` is one VTK call and a
VTK call holds the interpreter for its whole length, so the beacon thread in
`runtime/mesh_runner._beacon` cannot pulse while it runs. The worker gives a silent remote 1,200 s
(`cloud_run_client.WAIT_STALL_S`) and then deletes the VM.

Measured on the Corintis plate, 2026-11-29: an 87,199,253-cell fluid interior took about 2,280 s to
read and clip at three planes - nearly twice the worker's whole patience - and
`mesh-big-1f6586eb29bd057e489a`, `mesh-big-dadd1e39b9036b91c18d` and the attempt before them were
each deleted with a finished, checkMesh'd 279,286,964-cell mesh sitting on the disk. The last good
delivery staged four hours BEFORE 468ccbeb landed.

So this is not about whether a slab is good evidence; it is. It is about the aid's own stated
contract, that it "may never cost a built mesh", which above a certain size it was breaking every
single run.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.cfmesh_conjugate import native as N

CELL = 1e-4
DIM = 41
SPAN = (DIM - 1) * CELL


def _cut(name: str, *, axis: int = 0) -> dict:
    """One declared cut with a whole frame and a zoom that ANSWERED.

    Answered on purpose: an answered zoom is the case 468ccbeb added, where `_refused_planes` comes
    back empty and the old code therefore clipped NOTHING. It is the case that turned a clip that
    almost never ran into one that ran on every delivery.
    """
    mid = SPAN / 2.0
    normal = [0.0, 0.0, 0.0]
    normal[axis] = 1.0
    ah, av = (k for k in range(3) if k != axis)
    return {
        "name": name,
        "normal": normal,
        "origin": [mid, mid, mid],
        "plane_axes": [ah, av],
        "frames": [
            {"scope": "whole", "window_m": [SPAN, SPAN], "centre_m": [mid, mid]},
            {"scope": "zoom", "window_m": [CELL * 8, CELL * 8], "centre_m": [mid, mid],
             "feature_m": CELL, "feature_pixels": 4,
             "content": {"shows_structure": True, "bare_run_min_px": 30.0}},
        ],
    }


class _Tripwire:
    """A mesh that RECORDS a clip instead of performing one.

    It records rather than raising, and that is deliberate: `_reduce_to_review_slabs` catches
    `Exception` on purpose so a review aid can never cost a mesh, so an `AssertionError` thrown in
    here would be swallowed and the test would pass for entirely the wrong reason.
    """

    def __init__(self, n_cells: int) -> None:
        self.n_cells = n_cells
        self.clips = 0

    def clip_box(self, *_a, **_k):           # pragma: no cover - reaching this IS the failure
        self.clips += 1
        raise RuntimeError("unreachable in these tests")


@pytest.fixture
def src(tmp_path):
    p = tmp_path / "internal.vtu"
    p.write_bytes(b"not read: the ceiling is checked before the file is touched")
    return p


# ------------------------------------------------------- the defect that cost three finished meshes

def test_an_interior_over_the_ceiling_is_never_clipped(src, monkeypatch):
    """THE REGRESSION. Before the ceiling, this clipped, held the interpreter, and lost the mesh."""
    monkeypatch.setattr(N, "SLAB_CLIP_CEILING_CELLS", 10_000)
    mesh = _Tripwire(87_199_253)
    out: dict = {}

    assert N._reduce_to_review_slabs(src, out, cap=2**30, mesh=mesh,
                                     cuts=[_cut("across_the_flow")]) is False
    assert mesh.clips == 0, (
        "clip_box was reached on an interior over the ceiling. That call holds the interpreter, so "
        "the beacon cannot pulse, so the worker deletes the machine and the finished mesh with it")


def test_the_refusal_says_what_it_refused_and_why(src, monkeypatch):
    """A silent refusal would read downstream as "there was no interior to give"."""
    monkeypatch.setattr(N, "SLAB_CLIP_CEILING_CELLS", 10_000)
    out: dict = {}

    N._reduce_to_review_slabs(src, out, cap=2**30, mesh=_Tripwire(87_199_253),
                              cuts=[_cut("across_the_flow")])

    said = out.get("volume_slab_refused") or ""
    assert said, "a refusal has to be recorded; the reviewer reasons about what it was handed"
    assert "87,199,253" in said, "say the size that was refused"
    assert "10,000" in said, "say the ceiling it was refused against"


def test_one_plane_is_enough_to_refuse(src, monkeypatch):
    """The ceiling is on the SINGLE clip, not on their sum: one plane already overruns the pulse."""
    monkeypatch.setattr(N, "SLAB_CLIP_CEILING_CELLS", 10_000)
    mesh = _Tripwire(10_001)
    out: dict = {}

    assert N._reduce_to_review_slabs(src, out, cap=2**30, mesh=mesh,
                                     cuts=[_cut("across_the_flow")]) is False
    assert mesh.clips == 0


# --------------------------------------------------------------- and the aid still works below it

def test_an_interior_under_the_ceiling_is_still_clipped(src, monkeypatch):
    """THE OTHER HALF. A ceiling that refused everything would quietly remove the evidence fix."""
    monkeypatch.setattr(N, "SLAB_CLIP_CEILING_CELLS", 10_000_000)
    mesh = _Tripwire(64_000)
    out: dict = {}

    # It returns False here only because the tripwire refuses to produce a piece; what is under
    # test is that the ceiling did NOT stand in the way, i.e. the clip was attempted.
    N._reduce_to_review_slabs(src, out, cap=2**30, mesh=mesh, cuts=[_cut("across_the_flow")])

    assert mesh.clips == 1, "an interior under the ceiling must still be clipped for the reviewer"
    assert "volume_slab_refused" not in out, "nothing was refused on size here"


def test_the_shipped_ceiling_refuses_a_real_plate_and_allows_a_small_mesh():
    """The number itself, against the two cases it was measured from."""
    assert 87_199_253 > N.SLAB_CLIP_CEILING_CELLS, (
        "the Corintis fluid interior is the mesh this aid kept deleting; it must be refused")
    assert 64_000 < N.SLAB_CLIP_CEILING_CELLS, "an ordinary small interior must still get a slab"
