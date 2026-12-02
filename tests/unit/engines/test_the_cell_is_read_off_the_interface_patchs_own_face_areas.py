"""Read the mesh's own cell off the interface patch's face areas, because nothing else can.

"12 to 15 cells across the channel" is the customer's hard acceptance requirement, and the delivered
plate's cell has never been measured. The instrument we had counts internal face planes and divides
the span by the count:

  on the ROOT mesh it cannot run        about 99 GB, more than the 95.1 GB the mesher itself peaked
                                        at while building the thing
  on the FLUID region it is refused     the planes stop at every wall, so span/(planes+1) answered
                                        14.843635 um where the truth is 7.738989 - 6.78 cells
                                        across a channel whose true count is 13

For an axis-aligned box cell an x-normal face is dy*dz, a y-normal face is dx*dz and a z-normal face
is dx*dy, so dx = sqrt(A_y*A_z/A_x). checkMesh records the fluid region at 100% hexahedra, max
non-orthogonality exactly 0 and max skewness 1.80e-12, which is a lattice. `patch_geometry` already
returns per-face area and normal and already completes at plate scale, so this costs no extra pass.

The arithmetic is only valid on a lattice, so the share of faces at each axis's modal area is
measured and returned whether it passes or not. That share is also the evidence that bears on
whether these walls are body-fitted or grid-quantised, which is the other half of the requirement.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402
from meshpipeline.engines.bodyfit.measure import Patch, cell_from_patch_areas  # noqa: E402

# the plate's own delivered cell, from its plan's grid fit
DX, DY, DZ = 7.738989e-6, 107.135682e-6, 100.603622e-6
CHANNEL = 100.6069e-6


def lattice(nx=840, ny=390, nz=910, dx=DX, dy=DY, dz=DZ, jitter=0.0, rng=None):
    """A patch whose faces are the three axis-normal quads of a box cell, in the given counts."""
    rows = []
    for axis, n, a in ((0, nx, dy * dz), (1, ny, dx * dz), (2, nz, dx * dy)):
        nvec = np.zeros((n, 3))
        nvec[:, axis] = 1.0
        ar = np.full(n, a)
        if jitter and rng is not None:
            ar = ar * (1.0 + rng.normal(0.0, jitter, n))
        rows.append((nvec, ar))
    normal = np.concatenate([r[0] for r in rows])
    area = np.concatenate([r[1] for r in rows])
    centre = np.zeros((len(area), 3))
    return Patch("fluid_to_solid", centre, normal, area)


# #
# the measurement
# #
def test_the_cell_comes_back_exactly_on_a_lattice():
    r = cell_from_patch_areas(lattice())
    assert r["why"] == "", r["why"]
    dx, dy, dz = r["cell_m"]
    assert dx == pytest.approx(DX, rel=1e-12)
    assert dy == pytest.approx(DY, rel=1e-12)
    assert dz == pytest.approx(DZ, rel=1e-12)


def test_it_answers_thirteen_cells_across_the_plates_own_channel():
    # The number the whole acceptance rests on, computed from areas alone with no plan figure.
    dx = cell_from_patch_areas(lattice())["cell_m"][0]
    across = CHANNEL / dx
    assert across == pytest.approx(13.0, abs=0.01), across
    assert 12.0 <= across <= 15.0, "outside the customer's bar"


def test_no_planned_or_requested_number_is_used():
    # The whole defect this replaces was a plan figure wearing the word measured. Feed a cell that
    # is nothing like the plan's and the answer must follow the areas, not the plan.
    odd = (3.1e-6, 55.5e-6, 71.7e-6)
    r = cell_from_patch_areas(lattice(dx=odd[0], dy=odd[1], dz=odd[2]))
    assert r["why"] == ""
    for got, want in zip(r["cell_m"], odd):
        assert got == pytest.approx(want, rel=1e-12)


@pytest.mark.parametrize("scale", [1e-3, 1.0, 1e3])
def test_it_is_scale_free(scale):
    r = cell_from_patch_areas(lattice(dx=DX * scale, dy=DY * scale, dz=DZ * scale))
    assert r["why"] == ""
    assert r["cell_m"][0] == pytest.approx(DX * scale, rel=1e-10)


def test_the_face_counts_per_axis_do_not_have_to_match():
    # A real interface has far more of one orientation than another; the areas are what matter.
    r = cell_from_patch_areas(lattice(nx=5, ny=4000, nz=12))
    assert r["why"] == ""
    assert r["cell_m"][0] == pytest.approx(DX, rel=1e-12)
    assert [a["faces"] for a in r["axes"]] == [5, 4000, 12]


def test_a_snapped_mesh_with_a_hair_of_area_noise_still_measures():
    rng = np.random.default_rng(11)
    r = cell_from_patch_areas(lattice(jitter=1e-5, rng=rng))
    assert r["why"] == "", r["why"]
    assert r["cell_m"][0] == pytest.approx(DX, rel=1e-3)


# #
# the precondition, which is the point: it must refuse rather than average
# #
def test_two_cell_sizes_on_one_axis_are_refused_not_averaged():
    # A region with two populations is not a lattice and the arithmetic belongs to neither.
    base = lattice(nx=400, ny=390, nz=910)
    area = np.asarray(base.area).copy()
    area[:200] *= 4.0                      # half the x-normal faces are a different cell
    p = Patch(base.name, base.centre, base.normal, area)
    r = cell_from_patch_areas(p)
    assert r["cell_m"] is None
    assert "not one area per axis" in r["why"]
    # Two equal populations four times apart put the median between them, so NOTHING sits at the
    # modal area and the share is 0. Asserted on the reported number rather than on a substring of
    # the sentence, because a sentence is prose and this is the measurement.
    x = next(a for a in r["axes"] if a["axis"] == 0)
    assert x["share"] < 0.95, x["share"]
    # 200 faces at 4a and 200 at a put the median at 2.5a, so the spread relative to it is
    # (4a - a) / 2.5a = 1.2, and nothing at all sits at the modal area: share 0.
    assert x["share"] == pytest.approx(0.0), x["share"]
    assert x["spread_rel"] == pytest.approx(1.2, rel=1e-9), x["spread_rel"]
    assert str(round(x["share"], 4)) in r["why"], r["why"]


def test_the_refusal_reports_the_share_so_it_is_itself_a_measurement():
    base = lattice(nx=1000, ny=390, nz=910)
    area = np.asarray(base.area).copy()
    area[:300] *= 2.0
    p = Patch(base.name, base.centre, base.normal, area)
    r = cell_from_patch_areas(p)
    assert r["cell_m"] is None
    x = next(a for a in r["axes"] if a["axis"] == 0)
    assert x["share"] == pytest.approx(0.70, abs=0.01), x["share"]
    assert x["spread_rel"] is not None and x["spread_rel"] > 0


def test_a_missing_axis_is_refused_and_says_which():
    base = lattice(nx=840, ny=390, nz=910)
    keep = np.abs(np.asarray(base.normal)[:, 2]) < 0.5      # drop every z-normal face
    p = Patch(base.name, np.asarray(base.centre)[keep],
              np.asarray(base.normal)[keep], np.asarray(base.area)[keep])
    r = cell_from_patch_areas(p)
    assert r["cell_m"] is None
    assert "no faces normal to axis" in r["why"]
    assert "[2]" in r["why"], r["why"]


def test_an_empty_patch_is_refused():
    p = Patch("fluid_to_solid", np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0))
    r = cell_from_patch_areas(p)
    assert r["cell_m"] is None
    assert "no faces" in r["why"]


def test_faces_that_are_not_axis_aligned_are_reported():
    # If the walls were truly body-fitted rather than on lattice lines, this share would drop, and
    # that is worth seeing rather than silently ignoring.
    base = lattice(nx=300, ny=300, nz=300)
    nvec = np.asarray(base.normal).copy()
    nvec[:150] = np.array([0.6, 0.8, 0.0])                  # tilted, on no axis
    p = Patch(base.name, base.centre, nvec, base.area)
    r = cell_from_patch_areas(p)
    assert r["axis_aligned_share"] == pytest.approx(1.0 - 150 / 900, abs=1e-6)


def test_the_floor_and_tolerance_are_adjustable_but_default_to_the_measured_ones():
    assert M.AREA_SAME_REL == pytest.approx(1e-3)
    assert M.AREA_POP_FLOOR == pytest.approx(0.95)
    assert M.AREA_AXIS_DEG == pytest.approx(1.0)
    base = lattice(nx=1000, ny=390, nz=910)
    area = np.asarray(base.area).copy()
    area[:300] *= 2.0
    p = Patch(base.name, base.centre, base.normal, area)
    assert cell_from_patch_areas(p)["cell_m"] is None
    # told explicitly that 0.7 is enough, it answers, and the answer is the modal population's
    assert cell_from_patch_areas(p, pop_floor=0.6)["cell_m"][0] == pytest.approx(DX, rel=1e-9)


# #
# and it has to agree with the instrument it replaces, where that one is valid
# #
def test_it_agrees_with_the_plane_count_on_a_mesh_where_both_are_valid(monkeypatch):
    # cell_pitch is correct on a mesh whose planes tile the span. Both must give the same cell,
    # or one of them is wrong and we would not know which.
    n, lo, hi = 96, 0.0, 97 * DX
    planes = [lo + (i + 1) * DX for i in range(n)]
    cent = np.zeros((n, 3)); cent[:, 0] = planes
    unit = np.zeros((n, 3)); unit[:, 0] = 1.0
    pts = np.zeros((2, 3)); pts[1, 0] = hi
    monkeypatch.setattr(M, "internal_faces", lambda _p: (cent, unit, None))
    monkeypatch.setattr(M, "read_points", lambda _p: pts)
    from_planes = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert from_planes["why"] == "", from_planes["why"]
    from_areas = cell_from_patch_areas(lattice())["cell_m"][0]
    assert from_planes["pitch_m"] == pytest.approx(from_areas, rel=1e-9), (
        f"the two instruments disagree: planes {from_planes['pitch_m']!r} vs areas {from_areas!r}")


def test_the_measurement_records_why_it_exists():
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "measure.py").read_text(
        encoding="utf-8")
    i = src.index("def cell_from_patch_areas")
    doc = src[i:i + 2600]
    assert "99 GB" in doc, "the reason the root mesh cannot be read is not recorded"
    assert "6.78" in doc, "the wrong answer this replaces is not recorded"
    assert "lattice" in doc
