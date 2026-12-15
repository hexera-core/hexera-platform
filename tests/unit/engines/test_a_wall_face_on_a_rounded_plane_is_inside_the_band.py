"""A face on a plane the BAND rounded away is still on that plane.

THE DEFECT, MEASURED ON THE DELIVERED CORINTIS PLATE (job's own `ex/bodyfit_plan.json` and the
fluid region's own `points`/`faces`, 69,313,632 cells, 7,928,859 wall faces):

    plan.depth_planes[-1]   0.033446177840232849   full double, and what blockMesh built
    plan.fine.hi[1]         0.033446177840         rounded to 12 decimals by cad.scales
    gap                     2.328485e-13 m

`runner.py` builds the wall-measurement band from `plan.fine`, so the band's top is the rounded
number while the mesh's channel ceiling is a cell face at the unrounded one. A bare
`centre <= band[1]` therefore drops the WHOLE CEILING:

    wall faces on the patch                     7,928,859
    kept by the bare comparison                 5,156,085   <- equals the delivered report exactly
    dropped                                     2,772,774
    of those, on the ceiling plane              2,762,009   (1.999997e-13 m above the bound in the
                                                             mesh's own ASCII, every one within a
                                                             degree of y)
    area they carry                             14.691477% of the area that was measured
    their distance from the CAD                 2e-13 m

So the headline wall error, 3.44706481e-05 m, was REPORTED 14.6915% HIGHER than the mesh's own:
drop 14.691477% of the area at zero error and the area-weighted mean rises by exactly that factor.
Silently - nothing in the report said a face had been excluded.

THE CONTROL MATTERS AS MUCH AS THE FAILURE. The tolerance is 1 pm, twice the 5e-13 m bound on a
12-decimal rounding, and on that same patch the nearest face centre above the bound that is NOT on
the ceiling plane is 4.227143e-04 m away - 4.23e8 times the tolerance. Both ends are asserted here.
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

#: `plan.depth_planes[-1]` of the delivered plate: the channel ceiling blockMesh actually built.
CEILING = 0.033446177840232849
#: What `plan.fine.hi[1]` carries after `cad.scales` rounds it, and what `runner.py` hands over.
HI = round(CEILING, 12)

#: A floor plane whose 12-decimal rounding goes the OTHER way, so the band's bottom moves UP into
#: the mesh. 5e-13 m is the worst a 12-decimal rounding can do, which is the case to stress.
FLOOR = 0.0216101780535
LO = round(FLOOR, 12)

#: The nearest face centre above the delivered patch's band bound that is NOT on the ceiling plane.
NEXT_FEATURE_M = 4.227143e-04


def test_the_premise_the_rounding_really_does_move_the_bound_into_the_mesh():
    assert HI < CEILING, "the ceiling must sit ABOVE the rounded bound or there is nothing to fix"
    assert CEILING - HI == 2.3284851750e-13 or abs(CEILING - HI - 2.328485e-13) < 1e-18, (
        f"the delivered plate's gap is 2.328485e-13 m, this is {CEILING - HI:.6e}")
    assert LO > FLOOR, "the floor must sit BELOW the rounded bound"
    assert 0 < LO - FLOOR <= M.BAND_ROUND_M * 1.0000001, (
        f"{LO - FLOOR:.6e} is not within the bound a 12-decimal rounding can carry")


def patch():
    """Seven faces: three inside, the two rounded-away planes, and two genuinely outside."""
    mid = 0.5 * (LO + HI)
    centre = np.array([
        [0.01, mid, 0.01],                      # 0 interior, x-normal
        [0.02, mid, 0.02],                      # 1 interior, x-normal
        [0.03, mid, 0.03],                      # 2 interior, x-normal
        [0.01, CEILING, 0.01],                  # 3 THE CEILING, a hair above the rounded hi
        [0.02, FLOOR, 0.02],                    # 4 THE FLOOR, a hair below the rounded lo
        [0.01, CEILING + NEXT_FEATURE_M, 0.01],  # 5 genuinely above the band
        [0.02, FLOOR - NEXT_FEATURE_M, 0.02],   # 6 genuinely below the band
    ])
    normal = np.array([[1.0, 0.0, 0.0]] * 3 + [[0.0, 1.0, 0.0]] * 4)
    area = np.full(len(centre), 1.0e-8)
    return M.Patch("fluid_to_solid", centre, normal, area)


#: The two faces that must come back in, and the two that must stay out.
IN_BAND = (0, 1, 2, 3, 4)
OUT_OF_BAND = (5, 6)


def tri():
    """The CAD: one quad on the ceiling plane and one on the floor, as the part has both."""
    out = []
    for y in (CEILING, FLOOR):
        out.append([[-0.1, y, -0.1], [0.1, y, -0.1], [0.1, y, 0.1]])
        out.append([[-0.1, y, -0.1], [0.1, y, 0.1], [-0.1, y, 0.1]])
    return np.array(out)


# #
# the failure: the shipped code dropped every one of these
# #
def test_in_band_keeps_a_face_on_a_plane_the_bound_rounded_away():
    keep = M.in_band(patch().centre, (LO, HI), 1)
    assert list(np.nonzero(keep)[0]) == list(IN_BAND), (
        f"kept {list(np.nonzero(keep)[0])}, wanted {list(IN_BAND)}: face 3 is the channel ceiling "
        f"{CEILING - HI:.3e} m above a bound that claims to BE that plane, and face 4 is the floor "
        f"{LO - FLOOR:.3e} m below one")


def test_the_wall_position_measurement_keeps_the_ceiling():
    out = M.wall_position_error(patch(), tri(), band=(LO, HI), depth_axis=1)
    assert out["faces"] == len(IN_BAND), (
        f"the wall position was measured over {out['faces']} faces of 7; on the delivered plate "
        f"this is 2,762,009 ceiling faces of 7,928,859 excluded with no word in the report")
    # The ceiling is y-normal and sits ON the CAD, so it is exactly what the y row is for.
    assert out["per_axis"]["y"]["faces"] == 2, out["per_axis"]
    assert out["per_axis"]["y"]["max_m"] < 1.0e-9, out["per_axis"]["y"]


def test_the_angle_measurement_keeps_the_ceiling():
    out = M.offaxis_pair(patch(), tri(), band=(LO, HI), depth_axis=1)
    assert out["faces"] == len(IN_BAND), out


def test_the_wall_clusters_keep_the_ceiling_and_the_floor():
    clus = M.wall_clusters(patch(), 1, band=(LO, HI), depth_axis=1)
    at = sorted(round(c[0], 12) for c in clus)
    assert at == [round(FLOOR, 12), round(CEILING, 12)], (
        f"the y walls in the band read as {at}; unfixed, both the floor and the ceiling vanish and "
        f"`cells_across` is handed an empty cluster list with an empty `why`")


# #
# the control: a face that is genuinely somewhere else stays out
# #
def test_a_face_genuinely_above_the_band_is_still_excluded():
    p = patch()
    keep = M.in_band(p.centre, (LO, HI), 1)
    for i in OUT_OF_BAND:
        assert not keep[i], (
            f"face {i} is {NEXT_FEATURE_M:.6e} m outside the band - the measured distance to the "
            f"nearest real feature past the delivered patch's bound - and must not be swept in")
    assert M.wall_position_error(p, tri(), band=(LO, HI), depth_axis=1)["faces"] == len(IN_BAND)
    assert M.offaxis_pair(p, tri(), band=(LO, HI), depth_axis=1)["faces"] == len(IN_BAND)


def test_the_tolerance_is_bounded_at_both_ends_by_numbers_and_not_by_taste():
    # From BELOW: it has to clear the worst a 12-decimal rounding can do, or the bug comes back.
    assert M.BAND_ROUND_M == 5.0e-13, M.BAND_ROUND_M
    assert M.BAND_TOL_M >= CEILING - HI
    assert M.BAND_TOL_M >= LO - FLOOR
    assert M.BAND_TOL_M >= M.BAND_ROUND_M
    # From ABOVE: it has to stay far below the nearest thing that is genuinely elsewhere. On the
    # delivered patch that is 4.227143e-04 m, and the thinnest depth row this engine has built is
    # 93.750 um, so half a row is 4.6875e-05 m.
    assert M.BAND_TOL_M < 0.5 * 93.750e-6 / 1000.0
    assert M.BAND_TOL_M < NEXT_FEATURE_M / 1.0e6


def test_a_face_exactly_one_tolerance_outside_is_in_and_two_is_out():
    """The edge itself, because `<=` against a tolerance is still a `<=`."""
    centre = np.array([[0.0, HI + M.BAND_TOL_M, 0.0],
                       [0.0, HI + 2.0 * M.BAND_TOL_M, 0.0],
                       [0.0, LO - M.BAND_TOL_M, 0.0],
                       [0.0, LO - 2.0 * M.BAND_TOL_M, 0.0]])
    keep = M.in_band(centre, (LO, HI), 1)
    assert list(keep) == [True, False, True, False], list(keep)


def test_a_band_of_none_still_measures_every_face():
    p = patch()
    assert M.wall_position_error(p, tri(), band=None, depth_axis=1)["faces"] == len(p)
    assert M.offaxis_pair(p, tri(), band=None, depth_axis=1)["faces"] == len(p)
