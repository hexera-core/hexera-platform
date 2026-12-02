# Responsibility: Verify the BREP round-trip identity check tolerates re-read float noise in a face's box (relative to
#                 the face and the part) and still refuses a different, moved or resized entity at the same index.
from __future__ import annotations

import pytest

from meshpipeline.cad.repair.identity import (
    ROUND_TRIP_PART_SHARE,
    ROUND_TRIP_REL_TOL,
    fingerprint_of,
    quantum_for,
    round_trip_tolerance,
    same_after_round_trip,
)
from meshpipeline.cad.repair_v4 import (
    kernel_calls,  # noqa: F401 - imports ws_kernel in its working order
    ws_kernel,
)

PART = 900.0  # mm: 3e7c2a1197c3's scale (real-gap cap 0.892 mm = 1e-3 of its diagonal)


def _box(xmin, ymin, zmin, xmax, ymax, zmax) -> dict:
    return {"unit": "mm", "bbox_min": [xmin, ymin, zmin], "bbox_max": [xmax, ymax, zmax]}


FACE = _box(100.0, 200.0, -50.0, 300.0, 260.0, 10.0)  # ~ 217 mm diagonal


def _shifted(box: dict, dx: float, grow: float = 0.0) -> dict:
    lo, hi = box["bbox_min"], box["bbox_max"]
    return _box(lo[0] + dx, lo[1], lo[2], hi[0] + dx + grow, hi[1], hi[2])


# THE TOLERANCE


def test_round_trip_noise_is_tolerated_although_it_renames_the_face():
    # The 3e7c2a1197c3 case: the re-read box is a hair off, enough to flip the ~1 um grid name.
    noisy = _shifted(FACE, 4e-3)
    q = quantum_for(PART)
    assert fingerprint_of("face", FACE, quantum=q) != fingerprint_of("face", noisy, quantum=q)
    assert same_after_round_trip(FACE, noisy, part_diag_mm=PART)


def test_the_tolerance_scales_with_the_face():
    small, big = _box(0, 0, 0, 1, 1, 0), _box(0, 0, 0, 1000, 1000, 0)
    assert round_trip_tolerance(big, part_diag_mm=PART) > round_trip_tolerance(small, part_diag_mm=PART)
    assert round_trip_tolerance(big, part_diag_mm=PART) == pytest.approx(ROUND_TRIP_REL_TOL * 1000 * 2 ** 0.5)


def test_a_tiny_face_on_a_big_part_gets_the_part_scale_floor():
    tiny = _box(0, 0, 0, 1e-3, 1e-3, 0)
    assert round_trip_tolerance(tiny, part_diag_mm=PART) == pytest.approx(ROUND_TRIP_PART_SHARE * PART)


def test_a_face_moved_beyond_the_noise_is_refused():
    # 1 mm on a 217 mm face is a real move (the tolerance is ~0.02 mm), not a re-read.
    assert not same_after_round_trip(FACE, _shifted(FACE, 1.0), part_diag_mm=PART)


def test_a_face_resized_beyond_the_noise_is_refused():
    assert not same_after_round_trip(FACE, _shifted(FACE, 0.0, grow=0.5), part_diag_mm=PART)


def test_a_box_with_nothing_to_measure_never_matches():
    assert not same_after_round_trip(FACE, {}, part_diag_mm=PART)
    assert not same_after_round_trip({}, {}, part_diag_mm=PART)


# THE ROUND-TRIP RECONCILIATION (`ws_kernel.reconcile_round_trip`)


def _entities(*fps: str) -> list[dict]:
    return [{"type": "face", "index": i + 1, "fp": fp} for i, fp in enumerate(fps)]


def _reconcile(memory, disk, boxes):
    return ws_kernel.reconcile_round_trip(memory, disk, lambda kind, i: boxes[(kind, i)], part_diag_mm=PART,
                                          path="x.brep")


def test_a_noisy_face_keeps_its_index_and_takes_the_files_name():
    memory, disk = _entities("face:a", "face:b"), _entities("face:a", "face:b2")
    got = _reconcile(memory, disk, {("face", 2): (FACE, _shifted(FACE, 4e-3))})
    assert got == disk  # the next op reads the file, so the workspace must hold the file's names


def test_a_moved_face_at_the_same_index_is_still_an_index_instability():
    memory, disk = _entities("face:a", "face:b"), _entities("face:a", "face:other")
    with pytest.raises(ws_kernel.IndexInstabilityError, match="face 2 moved"):
        _reconcile(memory, disk, {("face", 2): (FACE, _shifted(FACE, 1.0))})


def test_a_different_entity_count_or_order_is_refused_without_looking_at_boxes():
    with pytest.raises(ws_kernel.IndexInstabilityError, match="counts differ"):
        _reconcile(_entities("face:a", "face:b"), _entities("face:a"), {})
    memory = _entities("face:a")
    disk = [{"type": "edge", "index": 1, "fp": "edge:a"}]
    with pytest.raises(ws_kernel.IndexInstabilityError, match="face 1 is edge 1"):
        _reconcile(memory, disk, {})
