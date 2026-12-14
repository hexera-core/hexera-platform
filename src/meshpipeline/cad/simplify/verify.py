# Responsibility: Judge a CAD simplification by simulation before anything is kept: one driver solve of the simplified part, then per removed feature a local piece cut from the ORIGINAL, solved with and without the feature under the driver's displacements, giving each feature's estimated compliance change and the package's verdict against the error budget.
# Boundaries: measures and judges; it writes no STEP, promotes nothing and decides no run's outcome. gmsh and the solvers run only in a freshly exec'd child interpreter (never a fork, never this process: gmsh installs signal handlers and the worker calls from a thread); CalculiX at ONE thread, the iterative solver (cad/simplify/fe_solve.py) for the larger meshes. The parent does the OpenCASCADE geometry.
# Collaborates with: cad/simplify/simplify.py (calls verify_package), cad/simplify/recognise.py (face descriptions), cad/repair/mesh_probe.py (the child-interpreter pattern this copies), devtools/simplify/harness.py and local.py (the measured method this ports; the bench, not imported).
"""THE ONE-DRIVER T2 CHECK, AS MEASURED ON THE BENCH.

THE LOAD CASE is canonical because uploads carry none: the part is trimmed 3% off each end of its
longest axis (a copy used only for solving), the low cut face is clamped and the high one displaced
along the second-longest axis by 1e-3 of the length. Displacement control on exact planar faces is
the same continuum problem for every mesh of every variant (DEVLOG: a node-band clamp put a 1.07%
noise floor under compliance; trimmed faces 0.04%).

THE DRIVER is ONE global solve of the fully simplified part. Each removed feature then gets a local
region - its box padded by max(3 x radius, its own zone + 4 local cells) - cut from the trimmed
ORIGINAL; the feature is found again inside that piece and defeatured THERE (a region cut from the
defeatured part was a shape OCCT called invalid, and gmsh then meshed a twelfth of it). Both pieces
have every cut face, and any trimmed end face inside the region, driven by the driver's field, and
are solved with CalculiX. The estimate is

    est = -(W_s - W_o) / W_global

(displacement control: a local stiffening that raises the local energy raises the stiffness by
dW / W to first order, and the compliance moves the other way). The CUT CHECK compares the resultant
force on each cut plane with and without the feature: if removing it changed what the cut carries,
the region was too small to judge it, and the feature is rejected.

THE VERDICT: a feature is accepted when |est| <= margin x budget (0.5 x 0.1% as shipped: with one
shared driver that margin made no false accept on nist_ftc_09, where slice 2 approved 0.8 - which of
the two stands is the owner's to decide, CAD_SIMPLIFY_SCREEN_MARGIN); the package keeps
accepted features, least error first, while the sum of their |est| stays inside the budget. For FEA
the sum of member errors bounded the package's true error on every part measured.

THE BOUND, TRIED FIRST (_bound_package). Both load cases are displacement control - faces clamped or moved,
no applied force - so the strain energy W = min over admissible fields of the energy can only grow when
material is added: the best field of the larger part, restricted to the smaller, is admissible there and
stores less. Removing a hole or a convex round ADDS material (A); removing a concave fillet takes it away
(R). Any subset of the removals gives a part that holds orig - R and lies inside orig + A, so its W lies
between W(orig - R) and W(orig + A). When both are within the budget of W(orig), every subset - the whole
package included - is, and no feature needs a piece: two to four global solves instead of two pieces per
feature (impeller_6radial: each piece meshed larger than the whole driver, 62 s a feature). Containment
is checked by Booleans before it is relied on; otherwise, or when the bound is over the budget, the
per-feature pieces decide as above.

A PACKAGE READ AGAINST ITS SIGN. By the same monotonicity a package whose removals all add material can only
lower the compliance. A reading the other way (beyond PACKAGE_SIGN_TOL of the budget) is the two whole-part
meshes disagreeing: the clusters decide (below) or, when they cannot be measured, the package is measured again at
two other mesh sizes (_remeasure), decided only when both readings are possible and agree. Nearby sizes can
disagree the same way (nist_ctc_05's fifteen features: +0.069% and +0.088% at 1.00 and 1.02 x the size, -0.020%
with its end trim moved 0.1 mm), and then the package stays not measured.

THE PACKAGE, LOCALLY. The whole-part package solve is at the driver's size, and on some parts its two meshes differ by
as much as the budget (nist_ctc_05: -0.18% to +0.09% for one package as its meshes moved by a hair). So the accepted
features are also measured in pieces: those whose regions overlap removed together in one piece per cluster, the
rest by their own estimates, summed. Features apart act on each other only through the whole part's field, which the
driver already carries. A package is kept only when both readings are inside the budget, at the larger; when the
whole part read against its sign, on the clusters' alone; when the clusters cannot be measured, as before.
"""
from __future__ import annotations

import json
import logging
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: steel; the problem is linear and displacement-controlled, so material and magnitude cancel from
#: every relative figure - these only make the deck a physical one
E_MPA, NU = 210_000.0, 0.3
#: THE DRIVER MUST STRAIN THE PART: its strain energy is at least this fraction of E * delta^2 * L
#: (delta the prescribed move, L the load's length). A square bar 300 times longer than it is thick,
#: bent at its end, stores about 1.5e-11 of it; a held end and a moved end on two solids that do not
#: touch through material store nothing but roundoff (abc_00013845_009: -1e-11 mJ, about 1e-15 of
#: the scale), and every relative reading built on that energy is noise.
DRIVER_ENERGY_FLOOR = 1e-12
#: the driver's refusal when no solid joins the held end to the moved one (joined_through_material)
NOT_JOINED = "the held and moved faces are not joined through material"
#: A FEATURE THE TEST LOAD DOES NOT REACH IS NOT JUDGED: on a solid joined to neither end, or to one, the driver's field
#: is a rigid shift and every reading of a removal there is zero - a removal accepted untested (abc_00016029_003: four
#: holes accepted on four solids the load never strained). The verdict is not verified, and the feature is kept.
UNREACHED = "the test load does not reach it: its solid is not joined to both the held and the moved end"
#: how a job refuses a mesh larger than the check solves (run_job): a whole-part package so refused is UNREAD, not
#: over the budget (_unread_whole)
TOO_MANY_TETS = "tets is more than this check solves"
#: the load case trims this fraction off each end of the longest axis (harness.prepare)
TRIM_FRACTION = 0.03
#: the driver's background size is the diagonal over this, capped at half the thinnest wall
#: (PLAN-fea-3: at least two elements through every wall)
SIZE_DIVISOR = 30.0
#: a local piece is meshed this much finer than the driver
REFINE = 2.0
#: a mesh surface is a face the customer named when their bounding boxes agree to this fraction of the diagonal
USER_FACE_TOL = 1e-3
#: loaded faces whose mean normal is shorter than this (a whole bore, a full cylinder) give no push direction
MIN_LOAD_DIRECTION = 0.3
#: a local region pads the feature by at least this many radii
REGION_K = 3.0
#: the cut check: the largest change of any cut plane's resultant, relative to the largest
#: resultant, before a region counts as too small. NOT CALIBRATED: the bench records the mismatch
#: but never thresholded it (the two T2 misses it investigated read 0.008, so it is a weak guard);
#: on the synthetic plate of tests/native a hole read 0.043 with its estimate 3% off the global
#: answer, so the limit sits above that.
CUT_MISMATCH_LIMIT = 0.10
#: a mesh whose tets do not add up to the CAD volume within this is refused (harness.mesh_brep:
#: gmsh once meshed a twelfth of a region without raising, and the piece read 29% stiff)
MESH_VOLUME_TOLERANCE = 0.005
#: the volume of a regular tetrahedron of edge h is this times h cubed: the element estimate a
#: size is checked against before anything is meshed
_TET_VOLUME = 1.0 / (6.0 * math.sqrt(2.0))
#: local pieces solved at once, each its own child on PIECE_THREADS. A piece is small (15-40k tets), so threads
#: inside one solve mostly wait on each other: on nist_ctc_05 (2 Dec, 4 cores) four one-thread pieces at once took
#: the 20 features' pieces from 108 s (two at once, four threads each) to 50 s, every estimate identical
PIECE_JOBS = 4
#: the iterative solver's threads (cad/simplify/fe_solve.THREADS) in a piece's child and in a whole-part solve's (the
#: driver, the bound's, the package's): a whole part is large enough to gain from them (1.7x at 300k tets)
PIECE_THREADS = 1
WHOLE_THREADS = 4
#: every solve child's BLAS and OpenMP pools at one thread: the solver threads its own work (fe_solve), and a BLAS
#: sized to the host's cores oversubscribes them - the vector products of CG took 5 ms where they need 0.1. Measured:
#: the whole check 166 s -> 125 s on nist_ctc_05 from this alone, every estimate identical
CHILD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


class TetBudget:
    """THE PIECES' MEMORY: the pieces solving at once hold at most `cap` estimated tets together - the size one
    whole-part solve is proven to fit (max_tets) - so four small pieces run side by side and a large one alone. A
    piece larger than the cap runs only when nothing else does."""

    def __init__(self, cap: int):
        self.cap, self.used, self._cv = max(int(cap), 1), 0, threading.Condition()

    @contextmanager
    def hold(self, tets: int) -> Iterator[None]:
        n = min(max(int(tets), 0), self.cap)
        with self._cv:
            self._cv.wait_for(lambda: self.used == 0 or self.used + n <= self.cap)
            self.used += n
        try:
            yield
        finally:
            with self._cv:
                self.used -= n
                self._cv.notify_all()
#: Measure the accepted features removed TOGETHER before anything is kept (_check_package): the sum of
#: the members is not a bound, so the package's own measurement decides. Off only in tests that study
#: the per-feature ledger alone.
PACKAGE_CHECK = True
#: seconds of the deadline kept back from each child, so a child killed on time still answers
CHILD_MARGIN_S = 2.0
#: the per-feature pieces leave this many driver solves' worth of the deadline for the package check (two global
#: solves of about the driver's size): pieces that ate the whole clock would leave every accepted feature unmeasured
#: together, and an unmeasured package keeps nothing
PACKAGE_RESERVE_DRIVERS = 2.5
#: once the bound has solved the original, the package check is ONE solve of a part between the simplified one and the
#: original in size, so it is reserved this many of the larger of the two solves: sized on the driver alone, a package
#: of one accepted hole (nearly the original, 40 s) ran out of a reserve made for the driver (25 s) under the check's
#: 120 s clock (nist_ctc_05, 1 Dec), and the features it had verified were all lost
PACKAGE_RESERVE_LARGER = 1.5
#: once the bound has meshed the original past what the check solves (TOO_MANY_TETS), the package has no whole-part
#: reading to make (it would mesh the same original again) and its clusters decide alone (_unread_whole): it is reserved
#: at most this many driver solves for the clusters' pieces when two features' regions overlap, and nothing when none do
#: (each feature is then its own cluster, read from its piece). nist_ftc_06_e2 live (11 Dec): its 13 features' pieces
#: never started under the 2.5 driver solves kept for two whole-part solves, the original then meshing 567k tets
PACKAGE_RESERVE_UNREAD = 1.0
#: ...and within that, the time of the clusters of the features that have passed the screen SO FAR, this many times
#: over: their cuts at the pieces' cut seconds each, and their pieces, the largest such cluster's estimated tets at the
#: seconds per estimated tet the pieces solved so far took (the driver's before any has), in as many rounds as the solver
#: jobs need for them. Nothing passed, nothing kept back: the pieces start, and the reserve grows as they pass. Kept for
#: the worst-case cluster of every feature whose region meets another's, one driver solve (101 s to 142 s live, 12 Dec)
#: still left no piece of nist_ftc_06_rd, abc_00015612_004 or abc_00012380_006 started
CLUSTER_RESERVE_SLACK = 1.5
#: how much slower each of the driver and the original solves when the two run side by side (verify_package, two
#: solver threads each) than alone on four - measured at the worker's two cores on 2 Dec: nist_ctc_05 1.21 and 1.18.
#: The reserve is for ONE package solve, made alone, so it is sized on their times divided by this
SIDE_BY_SIDE_SLOWDOWN = 1.2
#: a package whose removals all add material (or all take it away) can only move W one way; a reading the other way by
#: more than this fraction of the budget is the two whole-part meshes disagreeing, not the features. nist_ctc_05 (2 Dec):
#: two holes of +0.0027% and -0.0032% measured +0.1076% together at the driver's size, -0.0041% and -0.0070% at 2%
#: smaller and larger sizes. Such a package is NOT MEASURED - never accepted - and says why
PACKAGE_SIGN_TOL = 0.1
#: such a package is MEASURED AGAIN, the original and the package, at these multiples of the driver's mesh size (coarser
#: first: the cheaper, and the first to fail ends it), and decided only when every reading is possible for its sign and
#: they agree to PACKAGE_AGREE_TOL of the budget - on the largest of them. Two meshes of the same part a little apart
#: in size share their surface meshes away from what changed, or do not: nist_ctc_05's pair read -0.0070% at 1.02 and
#: -0.0041% at 0.98, where at 1.00 one surface meshed apart and read +0.1076% (2 Dec). Readings that disagree are that
#: second kind again, and the package stays not measured
PACKAGE_REMEASURE: tuple[float, ...] = (1.02, 0.98)
PACKAGE_AGREE_TOL = 0.25
#: THE PACKAGE, LOCALLY (_clusters, verify_package): the accepted features whose regions overlap are removed together in
#: one piece per cluster, at the pieces' size, and the package is the clusters' and the lone features' estimates
#: summed. The whole-part package solve, at the driver's size, read nist_ctc_05's fifteen features anywhere from
#: -0.18% to +0.09% as its meshes moved by a hair, where the part solved at half the size read -0.071% and the
#: clusters -0.082%; on the parts it reads precisely the clusters agree with it to 0.01% of the part's stiffness
#: (tees, heat sink, holeplate_r2, 3 Dec). Both must be inside the budget (_with_clusters); the clusters alone decide
#: only when the whole part read against its sign, and the whole part alone when the clusters cannot be measured.
PACKAGE_BY_CLUSTERS = True
#: the local estimates read low against the whole part (bench median 0.94 x; holeplate_r2 0.92 x), so the clusters'
#: package counts as their sum divided by this
CLUSTER_READS = 0.9
#: a re-measurement's mesh holds up to (1 / 0.98)^3 = 1.06 times the driver-size one's tets: its solves are expected to
#: take this much longer than those already timed
REMEASURE_SLOWER = 1.1
#: the mesher settings tried in turn when a mesh fails, as (high-order optimiser, gmsh Algorithm3D). The
#: optimiser ABORTS the process on some curved parts (KFL08) -> straight-sided; gmsh's Delaunay rejects some
#: surface meshes as self-intersecting ("PLC Error": nist_stc_06's trimmed original, at every size and 2D
#: algorithm tried) where the frontal algorithm meshes the same surfaces. Every solve whose answers are compared
#: uses ONE mode: a pair meshed two ways would measure the mesher, not the feature.
MESH_MODES: tuple[tuple[int, int], ...] = ((1, 1), (0, 1), (1, 4))
#: try the monotone bound (_bound_package) before the per-feature pieces. Off only in tests that study the pieces.
BOUND_FIRST = True
#: a group's part may leave this fraction of the group's own volume change on the wrong side of the original (the
#: containment the bound rests on); more, and the group is not one-signed and the bound is not used
CONTAIN_TOL = 0.01

#: THE CLOCK'S WORDS, every one a job or a check may answer with when time ran out (a child killed on its deadline,
#: a solver past its own, a step not started): out_of_time() reads any of them, so a clock-out is never taken for a
#: failure of the part
OUT_OF_TIME = ("out of time", "timed out", "ran past its time")


def out_of_time(answer) -> bool:
    """Whether a job's answer, or a reason, says the clock ran out (OUT_OF_TIME)."""
    if isinstance(answer, Mapping):
        if answer.get("timed_out"):
            return True
        answer = answer.get("why", "")
    return any(w in str(answer or "") for w in OUT_OF_TIME)


DRIVER = "driver"
PIECE = "piece"
#: one BRepAlgoAPI_Defeaturing call of the removal, in a child (defeature_in_child): a kernel call cannot be stopped in
#: the worker's own process, and on 41 of the 487 complex_cad parts one ran past the removal's 60 s clock - 7 for over
#: 10 minutes, 9 for over 20 (7 Dec) - the attempt's whole clock spent, and a worker core held, for nothing kept
DEFEATURE = "defeature"
#: one feature's region cut from the trimmed part and the feature removed there (cut_job), in a pooled child: in this
#: process a cut is an uninterruptible kernel call on the whole part - nist_ctc_04's took 138 s in all, and at 1.5x the
#: mesh size abc_00017797_003's ran its check to 1066 s against a 240 s clock (8 Dec) - where a child is killed when
#: the check's clock runs out
CUT = "cut"
#: the volumes of two shapes and of their common part (contain_job), in a pooled child: the bound's one-signed test
#: (_contained) is a Boolean on the whole part, and at 2x the mesh size abc_00012734_000's ran 5.5 minutes in this
#: process, its check to 447 s against a 120 s clock (8 Dec)
CONTAIN = "contain"
#: the load case's end trim of a whole part (trim_job), in a pooled child: a Boolean of the part against a box, and
#: abc_00016055_000's ran 15 minutes in the worker's process before the part was refused as too large (8 Dec)
TRIM = "trim"
#: how long an end trim may run before the part is given up: a hang-catcher, not a budget (the attempt's own deadline
#: bounds it as well)
TRIM_TIMEOUT_S = 60.0
#: why a part is given up when its end trim did not finish (TRIM_TIMEOUT_S)
TRIM_LATE_WHY = "the part could not be trimmed for the test load in time"


class VerifyUnavailable(RuntimeError):
    """The check cannot run here (no CalculiX, no gmsh). Our limitation, never a verdict."""


# ------------------------------------------------------------------------------------------------
# the load case


@dataclass(frozen=True, slots=True)
class LoadCase:
    axis: int          # the longest bounding-box axis
    lo: float
    hi: float
    band: float        # trimmed this far in from each end; the cut faces carry the conditions
    bend_dir: int      # the axis the displaced end moves along (the second-longest)

    @property
    def lo_cut(self) -> float:
        return self.lo + self.band

    @property
    def hi_cut(self) -> float:
        return self.hi - self.band

    def to_dict(self) -> dict:
        return {"axis": self.axis, "lo": self.lo, "hi": self.hi, "band": self.band,
                "bend_dir": self.bend_dir}

    @classmethod
    def from_dict(cls, d: Mapping) -> LoadCase:
        return cls(int(d["axis"]), float(d["lo"]), float(d["hi"]), float(d["band"]),
                   int(d["bend_dir"]))


@dataclass(frozen=True, slots=True)
class UserLoadCase:
    """Supports and loads the customer named on faces of the part: the held faces clamped, the loaded faces moved
    together along `direction` by 1e-3 of `length`. Nothing is trimmed: the named faces carry the conditions."""
    fixed: tuple[tuple[float, ...], ...]     # bounding boxes of the held faces, in the part's units
    loaded: tuple[tuple[float, ...], ...]    # ... and of the loaded faces
    direction: tuple[float, float, float]    # unit vector the loaded faces move along (into the part by default)
    length: float                            # the part's diagonal

    @property
    def tol(self) -> float:
        return USER_FACE_TOL * self.length

    def to_dict(self) -> dict:
        return {"kind": "user", "fixed": [list(b) for b in self.fixed], "loaded": [list(b) for b in self.loaded],
                "direction": list(self.direction), "length": self.length}

    @classmethod
    def from_dict(cls, d: Mapping) -> UserLoadCase:
        return cls(tuple(tuple(float(v) for v in b) for b in d["fixed"]),
                   tuple(tuple(float(v) for v in b) for b in d["loaded"]),
                   tuple(float(v) for v in d["direction"]),  # type: ignore[arg-type]
                   float(d["length"]))


AnyLoadCase = LoadCase | UserLoadCase


def load_case_from_dict(d: Mapping) -> AnyLoadCase:
    return UserLoadCase.from_dict(d) if d.get("kind") == "user" else LoadCase.from_dict(d)


def _same_box(a: Sequence[float], b: Sequence[float], tol: float) -> bool:
    return all(abs(float(a[i]) - float(b[i])) <= tol for i in range(6))


def _boxes_touch(a: Sequence[float], b: Sequence[float], pad: float) -> bool:
    return all(a[i] - pad <= b[i + 3] and b[i] - pad <= a[i + 3] for i in range(3))


def _inside(a: Sequence[float], b: Sequence[float], tol: float) -> bool:
    return all(a[i] >= b[i] - tol and a[i + 3] <= b[i + 3] + tol for i in range(3))


def _outward_normal(face) -> tuple[np.ndarray, float]:
    """The face's area-weighted mean outward normal (not unit: its length says how flat the face is) and its area,
    from a tessellation."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh
    bb = bbox_of(face)
    incremental_mesh(face, max(1e-6, 0.01 * math.dist(bb[:3], bb[3:])), 0.3, parallel=False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return np.zeros(3), 0.0
    trsf = loc.Transformation()
    nodes = [tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1)]
    pts = np.array([(q.X(), q.Y(), q.Z()) for q in nodes])
    total, area = np.zeros(3), 0.0
    for i in range(1, tri.NbTriangles() + 1):
        a, b, c = tri.Triangle(i).Get()
        n = np.cross(pts[b - 1] - pts[a - 1], pts[c - 1] - pts[a - 1]) / 2.0
        total += n
        area += float(np.linalg.norm(n))
    if face.Orientation() == TopAbs_REVERSED:
        total = -total
    return (total / area if area > 0 else total), area


def user_load_case(shape, held: Sequence[int], loaded: Sequence[int]) -> UserLoadCase:
    """The load case from the faces the customer named (1-based, in the part's TopExp face order): held faces
    clamped, loaded faces pushed along their mean inward normal - or across the part's second-longest axis when the
    loaded faces have no clear direction (a whole bore). Raises ValueError for a pick that is not a face of `shape`."""
    from meshpipeline.cad.simplify.recognise import _faces
    faces, _ = _faces(shape)
    held, loaded = [int(i) for i in held], [int(i) for i in loaded]
    if not held or not loaded:
        raise ValueError("a user load case needs at least one held and one loaded face")
    if any(not 1 <= i <= len(faces) for i in held + loaded) or set(held) & set(loaded):
        raise ValueError("the named faces are not faces of this part, or a face is both held and loaded")
    # the tight box, as the standard load's: the quick one reaches B-spline control points and can pick another axis
    bb = tight_bbox_of(shape)
    total, weight = np.zeros(3), 0.0
    for i in loaded:
        n, area = _outward_normal(faces[i - 1])
        total += n * area
        weight += area
    mean = total / weight if weight > 0 else total
    if float(np.linalg.norm(mean)) >= MIN_LOAD_DIRECTION:
        direction = -mean / float(np.linalg.norm(mean))
    else:
        direction = np.zeros(3)
        direction[load_case(bb).bend_dir] = 1.0
    return UserLoadCase(tuple(bbox_of(faces[i - 1]) for i in held), tuple(bbox_of(faces[i - 1]) for i in loaded),
                        (float(direction[0]), float(direction[1]), float(direction[2])), math.dist(bb[:3], bb[3:]))


def load_case(bbox: Sequence[float]) -> LoadCase:
    x0, y0, z0, x1, y1, z1 = (float(v) for v in bbox)
    ext = np.array([x1 - x0, y1 - y0, z1 - z0])
    order = np.argsort(-ext, kind="stable")
    k = int(order[0])
    return LoadCase(k, (x0, y0, z0)[k], (x1, y1, z1)[k], TRIM_FRACTION * float(ext[k]), int(order[1]))


def zone_pad(radius: float, diag: float) -> float:
    """A feature's own zone: the padding inside which its effect is its own (harness: 2r + 2% diag)."""
    return 2.0 * float(radius) + 0.02 * float(diag)


def near_ends(bbox: Sequence[float], lc: AnyLoadCase, pad: float) -> bool:
    """Within the trimmed end bands plus `pad` (or within `pad` of a face the customer named): such a feature's
    faces carry or crowd the boundary condition, so removing it changes the problem rather than the
    discretisation."""
    if isinstance(lc, UserLoadCase):
        return any(_boxes_touch(bbox, b, pad + lc.tol) for b in lc.fixed + lc.loaded)
    return bbox[lc.axis] < lc.lo_cut + pad or bbox[lc.axis + 3] > lc.hi_cut - pad


def mesh_size(diag: float, wall: float | None) -> float:
    h = float(diag) / SIZE_DIVISOR
    return min(h, wall / 2.0) if wall else h


def estimated_tets(volume: float, h: float) -> int:
    return int(abs(volume) / (_TET_VOLUME * h ** 3)) if h > 0 else 0


#: the mesher's elements per full turn of a curved face (mesh_brep: Mesh.MeshSizeFromCurvature)
CURVATURE_ELEMENTS = 12
#: mesh_tets = this x estimated_tets + TETS_PER_REFINED_TRIANGLE x the surface triangles curvature adds. Fitted on 23
#: corpus parts' meshed originals (2 Dec, DEVLOG): log error 0.38 rms (x1.47) against 1.00 (x2.7) for the volume alone,
#: whose worst were 0.12x (impeller_12swept), 0.13x (nist_ctc_01) and 0.15x (DN15_Stamped_Flange)
TETS_PER_VOLUME_TET = 0.75
TETS_PER_REFINED_TRIANGLE = 19.0
#: a part whose mesh_tets is over this many times the solve limit is not meshed: the fit's largest over-estimate in
#: sample was 2.2x (KFL08), so this refuses at worst a part a little over two thirds of the limit; nist_ctc_04, 84k by
#: the volume and 848k by mesh_tets, meshed to 1.33M tets before it was refused
MESH_TETS_LIMIT_FACTOR = 1.5


def refined_triangles(shape, h: float) -> float:
    """The surface triangles the mesher adds for curvature: on each curved face, size 2 pi r / CURVATURE_ELEMENTS at
    its median curvature radius over a 3 x 3 sample, where that is under h; the triangles at that size less those at
    h."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    if h <= 0:
        return 0.0
    extra = 0.0
    tri = math.sqrt(3.0) / 4.0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        ex.Next()
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Plane:
            continue
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        ks = []
        for a in (0.2, 0.5, 0.8):
            for b in (0.2, 0.5, 0.8):
                pr = BRepLProp_SLProps(surf, u0 + a * (u1 - u0), v0 + b * (v1 - v0), 2, 1e-9)
                if pr.IsCurvatureDefined():
                    ks.append(max(abs(pr.MaxCurvature()), abs(pr.MinCurvature())))
        k = float(np.median(ks)) if ks else 0.0
        if k <= 0:
            continue
        size = min(h, max(h / 200.0, 2.0 * math.pi / k / CURVATURE_ELEMENTS))
        if size < h:
            g = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, g)
            extra += g.Mass() / tri * (1.0 / size ** 2 - 1.0 / h ** 2)
    return extra


def mesh_tets(shape, h: float) -> int:
    """The tets the check's mesher makes of `shape` at `h`, curvature refinement included (TETS_PER_VOLUME_TET)."""
    return int(TETS_PER_VOLUME_TET * estimated_tets(volume(shape), h)
               + TETS_PER_REFINED_TRIANGLE * refined_triangles(shape, h))


# ------------------------------------------------------------------------------------------------
# geometry (parent process, OpenCASCADE)


def bbox_of(shape) -> tuple[float, float, float, float, float, float]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    x0, y0, z0, x1, y1, z1 = (float(v) for v in b.Get())
    return (x0, y0, z0, x1, y1, z1)


def tight_bbox_of(shape) -> tuple[float, float, float, float, float, float]:
    """The part's bounding box at its geometry, not at its curves' control points: bbox_of (OpenCASCADE's quick box)
    put DN15_Stamped_Flange's round edge at +-51.4 where the part ends at +-47.5, so the 3% end trim (+-48.3) cut
    nothing and no driver could be loaded. bbox_of when the exact box cannot be had."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, b, False, False)
    except Exception:  # noqa: BLE001 - the quick box is the fallback, as it was before
        return bbox_of(shape)
    if b.IsVoid():
        return bbox_of(shape)
    x0, y0, z0, x1, y1, z1 = (float(v) for v in b.Get())
    return (x0, y0, z0, x1, y1, z1)


def volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return float(g.Mass())


def is_valid(shape) -> bool:
    from OCP.BRepCheck import BRepCheck_Analyzer
    return bool(BRepCheck_Analyzer(shape).IsValid())


def _box(lo: Sequence[float], hi: Sequence[float]):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()


def common(shape, tool):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    c = BRepAlgoAPI_Common(shape, tool)
    c.Build()
    return c.Shape() if c.IsDone() else None


def trim(shape, lc: AnyLoadCase, diag: float):
    """The solving copy: the part cut by two planes across its longest axis (harness.prepare); the part itself
    when the customer named its supports and loads."""
    if isinstance(lc, UserLoadCase):
        return shape
    bb = bbox_of(shape)
    lo = [v - 0.01 * diag for v in bb[:3]]
    hi = [v + 0.01 * diag for v in bb[3:]]
    lo[lc.axis], hi[lc.axis] = lc.lo_cut, lc.hi_cut
    out = common(shape, _box(lo, hi))
    if out is None:
        raise RuntimeError("the load case's end trim failed")
    return out


def _has_end_faces(t_orig, lc: LoadCase) -> bool:
    """Whether the trimmed part has a flat face on each end cut, as the driver's mesh needs (_driver_pick)."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    tol = 1e-5 * (lc.hi - lc.lo)
    ends = set()
    ex = TopExp_Explorer(t_orig, TopAbs_FACE)
    while ex.More():
        b = bbox_of(ex.Current())
        if b[lc.axis + 3] - b[lc.axis] <= tol:
            for name, cut in (("lo", lc.lo_cut), ("hi", lc.hi_cut)):
                if abs(b[lc.axis] - cut) <= tol:
                    ends.add(name)
        ex.Next()
    return ends == {"lo", "hi"}


def write_brep(shape, path: Path) -> None:
    from OCP.BRepTools import BRepTools
    BRepTools.Write_s(shape, str(path))


def read_brep(path: Path):
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(path), BRep_Builder()) or shape.IsNull():
        raise OSError(f"no shape could be read from {Path(path).name}")
    return shape


@dataclass(frozen=True, slots=True)
class FaceSig:
    """A face named by what it IS, so it can be found again in another shape that contains it
    unchanged (a region cut from the part, or the part after another feature was removed)."""
    kind: str
    area: float
    centroid: tuple[float, float, float]

    def to_dict(self) -> dict:
        return {"kind": self.kind, "area": self.area, "centroid": list(self.centroid)}


def face_sigs(shape) -> list[tuple[FaceSig, Any]]:
    from meshpipeline.cad.simplify.recognise import _describe, _faces
    faces, _ = _faces(shape)
    out = []
    for f in faces:
        d = _describe(f)
        cx, cy, cz = (float(v) for v in d.centroid)
        out.append((FaceSig(d.kind, float(d.area), (cx, cy, cz)), f))
    return out


def sig_index(shape, sigs: Sequence[FaceSig], tol: float) -> list[tuple[FaceSig, Any]]:
    """An index for finding `sigs` (find_faces `index`) - in an assembly, only the faces of the solids whose box holds
    one of their centroids: a face's centroid lies in its own solid's box, so its face is always among them. Signing
    every face of cr10_printer (32,407) took 8.7 s against 0.035 s for one solid, and the removal signed the whole
    assembly at its start, after its joint call and again for each feature tried alone (13 Dec). A part of one solid,
    or a centroid in no solid's box, is signed whole, as before."""
    try:
        solids = solids_of(shape)
        boxes = [bbox_of(x) for x in solids] if len(solids) >= 2 else []
    except Exception:  # noqa: BLE001 - a shape it cannot take apart is signed whole, as before
        boxes = []
    if not boxes:
        return face_sigs(shape)
    picked: set[int] = set()
    for sg in sigs:
        c = sg.centroid
        hit = [k for k, b in enumerate(boxes) if all(b[i] - tol <= c[i] <= b[i + 3] + tol for i in range(3))]
        if not hit:
            return face_sigs(shape)
        picked.update(hit)
    out: list[tuple[FaceSig, Any]] = []
    for k in sorted(picked):
        out.extend(face_sigs(solids[k]))
    return out


def find_faces(shape, sigs: Sequence[FaceSig], tol: float, *, index=None) -> list | None:
    """The faces of `shape` matching every signature, or None when any one is missing."""
    index = face_sigs(shape) if index is None else index
    found = []
    for s in sigs:
        hit = None
        for t, f in index:
            if (t.kind == s.kind and abs(t.area - s.area) <= 1e-5 * max(abs(s.area), 1e-12)
                    and math.dist(t.centroid, s.centroid) <= tol):
                hit = f
                break
        if hit is None:
            return None
        found.append(hit)
    return found


def _face_count(shape) -> int:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return m.Extent()


def defeature(shape, faces) -> tuple[Any | None, str]:
    """One BRepAlgoAPI_Defeaturing call over `faces`; the result, or None and why.

    IsDone() is TRUE when OCCT could not remove the faces and handed the input back (it records a
    warning instead) - measured on nist_ftc_09, twelve "removed" blends with dV ~ 1e-15. So an
    unchanged face count and volume is a no-op, refused here, not a free simplification."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
    d = BRepAlgoAPI_Defeaturing()
    d.SetShape(shape)
    for f in faces:
        d.AddFaceToRemove(f)
    d.SetRunParallel(False)
    d.SetToFillHistory(False)
    d.Build()
    if not d.IsDone():
        return None, "defeaturing failed"
    out = d.Shape()
    if not is_valid(out):
        return None, "the defeatured shape is not valid"
    v0 = volume(shape)
    if _face_count(out) == _face_count(shape) and abs(volume(out) - v0) <= 1e-9 * abs(v0):
        return None, "defeaturing left the shape unchanged"
    return out, ""


def defeature_job(spec: Mapping) -> dict:
    """The child's side of defeature_in_child: read the part, find the faces by what they are, make the one call, write
    what it made. {"ok": True} with the result at spec["out"], or {"ok": False, "why"} - defeature's own reasons."""
    shape = read_brep(Path(spec["brep"]))
    faces = find_faces(shape, _sigs_of(spec["sigs"]), float(spec["tol"]))
    if faces is None:
        return {"ok": False, "why": "its faces were not found in the part"}
    out, why = defeature(shape, faces)
    if out is None:
        return {"ok": False, "why": why}
    write_brep(out, Path(spec["out"]))
    return {"ok": True}


def _sigs_of(rows: Sequence[Mapping]) -> list[FaceSig]:
    """FaceSigs back from their to_dict() rows (a child's spec)."""
    out = []
    for s in rows:
        cx, cy, cz = (float(v) for v in s["centroid"])
        out.append(FaceSig(str(s["kind"]), float(s["area"]), (cx, cy, cz)))
    return out


def cut_region(t_orig, region: Sequence[float], sigs: Sequence[FaceSig], tol: float, h_loc: float, max_tets: int,
               wd: Path) -> tuple[int | None, str]:
    """One feature's piece: `region` cut from `t_orig`, the feature (its faces, `sigs`) found again inside it and
    removed THERE, both written to `wd` (orig.brep, simp.brep). (the piece's tets at `h_loc`, "") or (None, why not)."""
    piece = common(t_orig, _box(tuple(region[:3]), tuple(region[3:])))
    if piece is None:
        return None, "the region cut failed"
    faces = find_faces(piece, sigs, tol)
    if faces is None:
        return None, "the feature is not whole inside its region"
    piece_s, why = defeature(piece, faces)
    if piece_s is None:
        return None, f"in its region: {why}"
    est_p = estimated_tets(volume(piece), h_loc)
    if est_p > max_tets:
        return None, f"its region needs about {est_p} tets"
    wd.mkdir(parents=True, exist_ok=True)
    write_brep(piece, wd / "orig.brep")
    write_brep(piece_s, wd / "simp.brep")
    # the pieces' memory (TetBudget) by mesh_tets: nist_ctc_05's fifteen pieces meshed to 0.78-1.05x of it and to
    # 0.9-1.8x of the volume alone (3 Dec); the volume still decides which regions are too large to cut
    return max(est_p, mesh_tets(piece, h_loc)), ""


#: the trimmed part a pooled child cuts from, read once per check: {path and mtime: shape}, one entry
_CUT_SOURCE: dict[str, Any] = {}


def cut_job(spec: Mapping) -> dict:
    """The child's side of a CUT: cut_region on the part at spec["brep"] (kept between the jobs of one check).
    {"ok": True, "tets"} with the piece written to spec["work"], or {"ok": False, "why"}."""
    src = str(spec["brep"])
    key = f"{src}:{os.stat(src).st_mtime_ns}"
    if key not in _CUT_SOURCE:
        _CUT_SOURCE.clear()
        _CUT_SOURCE[key] = read_brep(Path(src))
    tets, why = cut_region(_CUT_SOURCE[key], [float(v) for v in spec["region"]], _sigs_of(spec["sigs"]),
                           float(spec["tol"]), float(spec["h"]), int(spec["max_tets"]), Path(spec["work"]))
    return {"ok": True, "tets": tets} if tets is not None else {"ok": False, "why": why}


def trim_job(spec: Mapping) -> dict:
    """The child's side of trim_in_child: the part at spec["brep"] trimmed for spec["lc"], written to spec["out"]."""
    out = trim(read_brep(Path(spec["brep"])), load_case_from_dict(spec["lc"]), float(spec["diag"]))
    write_brep(out, Path(spec["out"]))
    return {"ok": True}


def trim_in_child(shape, lc: AnyLoadCase, diag: float, *, runner: Callable, budget_s: float,
                  work: Path) -> tuple[Any | None, str, bool]:
    """trim(shape, lc, diag) made in a child `runner` kills at `budget_s`: (the trimmed part or None, why not, whether
    the clock stopped it). A customer's own load trims nothing, so needs no child."""
    if isinstance(lc, UserLoadCase):
        return shape, "", False
    work.mkdir(parents=True, exist_ok=True)
    src, out = work / "part.brep", work / "trimmed.brep"
    try:
        write_brep(shape, src)
        answer = runner({"kind": TRIM, "brep": str(src), "out": str(out), "lc": lc.to_dict(), "diag": float(diag),
                         "work": str(work)}, max(float(budget_s), 0.0))
        if not answer.get("ok"):
            late = out_of_time(answer)
            return None, TRIM_LATE_WHY if late else str(answer.get("why") or "the end trim failed"), late
        try:
            return read_brep(out), "", False
        except OSError as exc:
            return None, f"the trimmed part could not be read back: {exc}", False
    finally:
        for q in (src, out):
            q.unlink(missing_ok=True)


def contain_job(spec: Mapping) -> dict:
    """The child's side of _contained: the volumes of spec["a"], spec["b"] and their common part.
    {"ok": True, "v_a", "v_b", "v_common"} or {"ok": False, "why"}."""
    a, b = read_brep(Path(spec["a"])), read_brep(Path(spec["b"]))
    both = common(a, b)
    if both is None:
        return {"ok": False, "why": "the Boolean against the original failed"}
    return {"ok": True, "v_a": volume(a), "v_b": volume(b), "v_common": volume(both)}


def defeature_in_child(shape, sigs: Sequence[FaceSig], tol: float, *, budget_s: float, runner: Callable,
                       work: Path) -> tuple[Any | None, str, bool]:
    """defeature(shape, the faces of `sigs`), made in a child `runner(spec, budget_s)` runs and kills at `budget_s`
    (ChildPool.run): (result or None, why not, whether the clock stopped it). The part goes to the child and back as
    BREP, as every job of this module's does; a child that crashes in the kernel fails this call, never the worker."""
    work.mkdir(parents=True, exist_ok=True)
    src, out = work / "part.brep", work / "out.brep"
    try:
        write_brep(shape, src)
        spec = {"kind": DEFEATURE, "brep": str(src), "out": str(out), "tol": float(tol), "work": str(work),
                "sigs": [s.to_dict() for s in sigs]}
        answer = runner(spec, max(float(budget_s), 0.0))
        if not answer.get("ok"):
            return None, str(answer.get("why") or "defeaturing failed"), out_of_time(answer)
        try:
            return read_brep(out), "", False
        except OSError as exc:
            return None, f"the defeatured shape could not be read back: {exc}", False
    finally:
        for p in (src, out):
            p.unlink(missing_ok=True)


def wall_thickness(shape, diag: float, *, percentile: float = 10.0, max_rays: int = 3000) -> float | None:
    """The thin-wall thickness: rays cast INWARD from surface points to where they leave the solid,
    the given percentile of those distances (harness.wall_thickness). None when no ray hit. Hits
    under 0.1% of the diagonal are a ray clipping the neighbouring face beside an edge and are
    dropped, so a wall thinner than that is not seen."""
    from OCP.BRep import BRep_Tool
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh
    from meshpipeline.cad.simplify.recognise import _faces
    incremental_mesh(shape, 2e-3 * diag, 0.3)
    pts, nrm, area = [], [], []
    for f in _faces(shape)[0]:
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None:
            continue
        tr = loc.Transformation()
        p = np.array([[q.X(), q.Y(), q.Z()] for q in
                      (tri.Node(i).Transformed(tr) for i in range(1, tri.NbNodes() + 1))])
        flip = f.Orientation() == TopAbs_REVERSED
        for k in range(1, tri.NbTriangles() + 1):
            a, b, c = (v - 1 for v in tri.Triangle(k).Get())
            n = np.cross(p[b] - p[a], p[c] - p[a])
            ar = 0.5 * float(np.linalg.norm(n))
            if ar <= 0:
                continue
            n = n / (2 * ar)
            pts.append((p[a] + p[b] + p[c]) / 3)
            nrm.append(n if flip else -n)      # inward: OCCT triangles wind outward on a FORWARD face
            area.append(ar)
    if not pts:
        return None
    rng = np.random.default_rng(0)
    w = np.asarray(area) / sum(area)
    pick = rng.choice(len(pts), size=min(max_rays, len(pts)), replace=len(pts) < max_rays, p=w)
    ints = IntCurvesFace_ShapeIntersector()
    ints.Load(shape, 1e-6 * diag)
    eps = 1e-5 * diag
    hits = []
    for i in pick:
        if not np.all(np.isfinite(nrm[i])) or not np.all(np.isfinite(pts[i])):
            continue
        o = pts[i] + eps * nrm[i]
        try:
            ints.Perform(gp_Lin(gp_Pnt(*o), gp_Dir(*nrm[i])), 0.0, diag)
        except Exception:  # noqa: BLE001, S112 - one ray the kernel cannot cast (a degenerate face: so101_arm, 13 Dec)
            continue
        ws = [ints.WParameter(j) for j in range(1, ints.NbPnt() + 1)]
        ws = [x for x in ws if x > 1e-3 * diag]
        if ws:
            hits.append(min(ws) + eps)
    return float(np.percentile(hits, percentile)) if hits else None


# ------------------------------------------------------------------------------------------------
# one job: mesh and solve, in the child (gmsh and CalculiX)


@dataclass
class Meshed:
    tags: np.ndarray        # node tags
    xyz: np.ndarray         # (n, 3)
    etags: np.ndarray
    conn: np.ndarray        # (m, 10), CalculiX C3D10 order
    sets: dict              # name -> sorted node tags on the surfaces picked for it
    seconds: float = 0.0


def _row_index(tags: np.ndarray) -> np.ndarray:
    idx = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    return idx


#: a 5-point rule on the reference tet (barycentric points, weights summing to its volume 1/6), exact to degree 3: the
#: Jacobian determinant of a 10-node tet is cubic, so it integrates a curved element's volume exactly
_TET_POINTS = np.array([[0.25, 0.25, 0.25, 0.25], [0.5, 1 / 6, 1 / 6, 1 / 6], [1 / 6, 0.5, 1 / 6, 1 / 6],
                        [1 / 6, 1 / 6, 0.5, 1 / 6], [1 / 6, 1 / 6, 1 / 6, 0.5]])
_TET_WEIGHTS = np.array([-4 / 5, 9 / 20, 9 / 20, 9 / 20, 9 / 20]) / 6.0


def _tet10_gradients(lam: np.ndarray) -> np.ndarray:
    """d N / d (L1, L2, L3) of the ten C3D10 shape functions (corners 1-4, then mid-nodes 12 23 31 14 24 34), L4 the
    rest: (10, 3)."""
    l1, l2, l3, l4 = lam
    return np.array([[4 * l1 - 1, 0, 0], [0, 4 * l2 - 1, 0], [0, 0, 4 * l3 - 1], [1 - 4 * l4] * 3,
                     [4 * l2, 4 * l1, 0], [0, 4 * l3, 4 * l2], [4 * l3, 0, 4 * l1],
                     [4 * (l4 - l1), -4 * l1, -4 * l1], [-4 * l2, 4 * (l4 - l2), -4 * l2],
                     [-4 * l3, -4 * l3, 4 * (l4 - l3)]])


def mesh_volume(m: Meshed) -> float:
    """The volume of the 10-node tets AS THE SOLVER HAS THEM: curved mid-nodes counted. From the corner nodes alone a
    curved boss read short by its facets - nist_ftc_06's hole pieces 1.1% at their size (13 Dec), refused as a
    mesh not filling its part though the curved mesh held the CAD volume to 0.001%. A straight-sided mesh's mid-nodes
    sit on its edges, so it reads as its corners do."""
    p = m.xyz[_row_index(m.tags)[m.conn]]
    each = np.zeros(len(p))
    for lam, w in zip(_TET_POINTS, _TET_WEIGHTS, strict=True):
        each += w * np.linalg.det(np.einsum("eni,nj->eij", p, _tet10_gradients(lam)))
    return float(np.abs(each).sum())


def _brep_volume(path: str) -> float | None:
    try:
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape
        shape = TopoDS_Shape()
        BRepTools.Read_s(shape, path, BRep_Builder())
        return volume(shape)
    except Exception:  # noqa: BLE001 - no CAD volume means no check, not a failed mesh
        return None


def mesh_brep(brep: str, h: float, pick: Callable[[Sequence[float]], str | None],
              ho: int = 1, alg3d: int = 1) -> Meshed | str:
    """Mesh a BREP with 10-node tets; `pick(bbox)` names each surface's node set. The reason as a
    string when there is no mesh, or one that does not fill the part (harness.mesh_brep)."""
    import gmsh

    from meshpipeline.engines.gmsh.abaqus_deck import GMSH_TET10_TO_SOLVER
    t0 = time.monotonic()
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.model.occ.importShapes(brep)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.MeshSizeMin", h / 200)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", CURVATURE_ELEMENTS)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", ho)
        # without the optimiser curved 10-node tets fold (CalculiX "nonpositive jacobian");
        # straight-sided quadratic elements cannot, at the price of a faceted boundary
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 0 if ho else 1)
        gmsh.option.setNumber("Mesh.Algorithm3D", alg3d)
        picked: dict[str, list[int]] = {}
        for _, t in gmsh.model.getEntities(2):
            name = pick(gmsh.model.getBoundingBox(2, t))
            if name:
                picked.setdefault(name, []).append(t)
        gmsh.model.mesh.generate(3)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        et, en = gmsh.model.mesh.getElementsByType(11)
        sets = {}
        for name, ts in picked.items():
            nodes: set[int] = set()
            for t in ts:
                nt, _, _ = gmsh.model.mesh.getNodes(2, t, includeBoundary=True)
                nodes.update(int(n) for n in nt)
            sets[name] = sorted(nodes)
    finally:
        gmsh.finalize()
    if len(et) == 0:
        return "no tetrahedra"
    conn = np.asarray(en, dtype=np.int64).reshape(-1, 10)[:, list(GMSH_TET10_TO_SOLVER)]
    m = Meshed(np.asarray(tags, dtype=np.int64), np.asarray(xyz, dtype=float).reshape(-1, 3),
               np.asarray(et, dtype=np.int64), conn, sets, time.monotonic() - t0)
    if not np.isfinite(m.xyz).all():
        # a nist_stc_06 piece failed in the field lookup with "'x' must be finite": the mesh's own coordinates are
        # the only input there that can be NaN (gmsh's high-order optimiser, most likely), and the volume test
        # below passed them, as any comparison with NaN is false
        return "the mesher left nodes at no finite position"
    v_cad, v_mesh = _brep_volume(brep), mesh_volume(m)
    if v_cad and not abs(v_mesh - v_cad) <= MESH_VOLUME_TOLERANCE * abs(v_cad):
        return (f"mesh volume {v_mesh:.6g} differs from the CAD volume {v_cad:.6g} by "
                f"{(v_mesh - v_cad) / v_cad:+.2%}")
    return m


#: (node tags, dof, values): a prescribed displacement on one degree of freedom of those nodes
Boundary = tuple[np.ndarray, int, np.ndarray]


def read_dat(path: Path) -> tuple[dict[tuple[str, str], dict[int, np.ndarray]], float | None]:
    """CalculiX's .dat: every per-node block ("forces (fx,fy,fz) for set X", "displacements
    (vx,vy,vz) for set X") as {(kind, SET): {node: vector}}, and the total internal energy."""
    blocks: dict[tuple[str, str], dict[int, np.ndarray]] = {}
    energy = None
    lines = path.read_text().splitlines() if path.exists() else []
    cur: dict[int, np.ndarray] | None = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        low = ln.strip().lower()
        if "total internal energy" in low:
            cur = None
            for nxt in lines[i + 1:i + 4]:
                if nxt.strip():
                    energy = float(nxt.split()[-1])
                    break
        elif low.startswith(("forces (fx,fy,fz)", "displacements (vx,vy,vz)")):
            kind = "forces" if low.startswith("forces") else "displacements"
            words = low.split()
            name = words[words.index("set") + 1].upper() if "set" in words else ""
            cur = blocks.setdefault((kind, name), {})
        elif cur is not None:
            parts = ln.split()
            if len(parts) == 4:
                try:
                    cur[int(parts[0])] = np.array([float(v) for v in parts[1:]])
                except ValueError:
                    cur = None
            elif parts:
                cur = None
        i += 1
    return blocks, energy


#: the least time a CalculiX solve is started with: below it the solve is answered as run past its time, never started
#: on a floor that outlasts the check's own deadline
SOLVE_MIN_S = 0.5


def solve_ccx(m: Meshed, work: Path, bcs: Sequence[Boundary], *, reaction_sets: Sequence[str],
              want_field: bool, budget_s: float) -> dict:
    """Write the deck, run CalculiX on ONE thread, read energy, per-set reactions and (optionally)
    the displacement field. ONE THREAD: ccx 2.21 at 16 threads gave a wrong answer in 2 of 11 runs
    of the same deck (DEVLOG, fast_solve)."""
    if budget_s < SOLVE_MIN_S:
        # NO TIME LEFT: not started - a 1 s floor ran each such solve past the check's deadline, into the proof's reserve
        return {"ok": False, "why": "the solve ran past its time", "timed_out": True}
    ccx = shutil.which("ccx")
    if ccx is None:
        return {"ok": False, "why": "ccx (CalculiX) is not on PATH"}
    work.mkdir(parents=True, exist_ok=True)
    with (work / "job.inp").open("w") as fh:
        fh.write("*NODE, NSET=NALL\n")
        for t, (x, y, z) in zip(m.tags, m.xyz, strict=True):
            fh.write(f"{int(t)},{x:.9g},{y:.9g},{z:.9g}\n")
        fh.write("*ELEMENT, TYPE=C3D10, ELSET=EALL\n")
        for e, c in zip(m.etags, m.conn, strict=True):
            fh.write(f"{int(e)}," + ",".join(str(int(v)) for v in c) + "\n")
        for name in reaction_sets:
            fh.write(f"*NSET, NSET={name}\n" + "\n".join(map(str, m.sets[name])) + "\n")
        fh.write(f"*MATERIAL, NAME=STEEL\n*ELASTIC\n{E_MPA},{NU}\n"
                 "*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL\n*STEP\n*STATIC\n*BOUNDARY\n")
        for nodes, dof, vals in bcs:
            for n, v in zip(nodes, np.broadcast_to(vals, np.shape(nodes)), strict=True):
                fh.write(f"{int(n)},{dof},{dof},{float(v):.9g}\n")
        for name in reaction_sets:
            fh.write(f"*NODE PRINT, NSET={name}\nRF\n")
        if want_field:
            fh.write("*NODE PRINT, NSET=NALL\nU\n")
        fh.write("*EL PRINT, ELSET=EALL, TOTALS=ONLY\nELSE\n*END STEP\n")
    # the thread pins go on the command line through env(1): the child inherits everything else,
    # and this module reads no environment of its own
    pins = ["OMP_NUM_THREADS=1", "CCX_NPROC_EQUATION_SOLVER=1", "CCX_NPROC_STIFFNESS=1",
            "CCX_NPROC_RESULTS=1"]
    t1 = time.monotonic()
    try:
        p = subprocess.run(["env", *pins, ccx, "-i", "job"], cwd=work, capture_output=True, text=True,
                           timeout=budget_s, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": "the solve ran past its time", "timed_out": True}
    solve_s = time.monotonic() - t1
    blocks, energy = read_dat(work / "job.dat")
    if p.returncode != 0 or energy is None:
        tail = (p.stdout or "").strip().splitlines()[-1:] or [f"exit {p.returncode}"]
        return {"ok": False, "why": f"ccx failed: {tail[0][:200]}", "solve_s": solve_s}
    reactions = {}
    for name in reaction_sets:
        rf = blocks.get(("forces", name.upper()), {})
        reactions[name] = (np.sum(list(rf.values()), axis=0).tolist() if rf else [0.0, 0.0, 0.0])
    out: dict = {"ok": True, "energy": energy, "reactions": reactions, "solve_s": solve_s}
    if want_field:
        disp = blocks.get(("displacements", "NALL"), {})
        u = np.zeros((len(m.tags), 3))
        idx = _row_index(m.tags)
        for n, v in disp.items():
            if 0 <= n < len(idx) and idx[n] >= 0:
                u[idx[n]] = v
        out["u"] = u
    return out


#: CalculiX (SPOOLES, one thread) is asked to solve no mesh larger than this: its memory, not its time, is the wall
#: (29.6 GB at 460k tets on the bench); above it only the iterative solver runs
CCX_MAX_TETS = 200_000
#: from this many tets the iterative solver (cad/simplify/fe_solve.py) runs first; below it CalculiX's start-up is
#: cheaper than importing scipy and pyamg and building the multigrid
ITERATIVE_MIN_TETS = 10_000


def mesh_pieces(m: Meshed) -> np.ndarray:
    """The connected piece of each node row (elements joined through shared nodes); a node no element uses is a piece
    of its own. Separate solids meshed together are separate pieces: nothing in the mesh joins them."""
    import scipy.sparse as sp
    from scipy.sparse.csgraph import connected_components
    n = len(m.tags)
    conn = _row_index(m.tags)[m.conn]
    # each element's nodes joined to its first: the same components as joining every pair, at a tenth of the edges
    rows, cols = np.repeat(conn[:, 0], conn.shape[1] - 1), conn[:, 1:].ravel()
    graph = sp.csr_matrix((np.ones(rows.size, dtype=np.int8), (rows, cols)), shape=(n, n))
    return connected_components(graph, directed=False)[1]


def joined_through_material(m: Meshed, a: str, b: str) -> bool:
    """Whether one piece of the mesh holds nodes of both sets `a` and `b`."""
    labels = mesh_pieces(m)
    idx = _row_index(m.tags)
    pa = set(labels[idx[np.asarray(m.sets.get(a) or [], dtype=np.int64)]].tolist())
    return bool(pa & set(labels[idx[np.asarray(m.sets.get(b) or [], dtype=np.int64)]].tolist()))


#: prescribed values this close together (relative to the largest) are one value: the rigid shift meets them
RIGID_TOL = 1e-12


def rigid_pieces(m: Meshed, bcs: Sequence[Boundary]) -> np.ndarray:
    """THE PIECES A RIGID SHIFT SOLVES EXACTLY: per node row, True on a piece whose prescribed values are, direction by
    direction, all one value (or none at all). A shift by those values meets every one of them and strains nothing, so
    the piece has no energy and no reaction, and it adds only rigid motions - a singular stiffness - to the system.
    That is a solid joined to neither end, or to one: a held solid alone, or a moved end on a solid nothing holds
    (abc_00016029_003: six solids, one joined to both ends; conjugate gradients stalled at 1e-1 to 1e-4 in 2000
    iterations on eleven such parts and CalculiX took 170-870 s each in their place)."""
    labels = mesh_pieces(m)
    k = int(labels.max()) + 1
    idx = _row_index(m.tags)
    lo, hi = np.full((k, 3), np.inf), np.full((k, 3), -np.inf)
    scale = 0.0
    for nodes, dof, vals in bcs:
        rows = idx[np.asarray(nodes, dtype=np.int64)]
        v = np.broadcast_to(np.asarray(vals, dtype=float), rows.shape)
        np.minimum.at(lo[:, dof - 1], labels[rows], v)
        np.maximum.at(hi[:, dof - 1], labels[rows], v)
        if v.size:
            scale = max(scale, float(np.abs(v).max()))
    spread = np.where(np.isfinite(lo), hi - lo, 0.0)
    return (spread <= RIGID_TOL * max(scale, 1e-300)).all(axis=1)[labels]


def solve(m: Meshed, work: Path, bcs: Sequence[Boundary], *, reaction_sets: Sequence[str], want_field: bool,
          budget_s: float) -> dict:
    """_solve_connected on the pieces that strain: a piece a rigid shift solves (rigid_pieces) is left out - exactly,
    it holds no energy and no reaction - and its nodes read no displacement (NaN) and are listed in "unsolved" (tags),
    so a reading of the field knows the load does not reach them."""
    rigid = rigid_pieces(m, bcs)
    if not rigid.any():
        return _solve_connected(m, work, bcs, reaction_sets=reaction_sets, want_field=want_field, budget_s=budget_s)
    idx = _row_index(m.tags)
    used = np.zeros(len(m.tags), dtype=bool)
    used[idx[m.conn].ravel()] = True
    unsolved = m.tags[rigid & used]
    keep_el = ~rigid[idx[m.conn[:, 0]]]
    if not keep_el.any():
        n = len(m.tags)
        out: dict = {"ok": True, "energy": 0.0, "reactions": {s: [0.0, 0.0, 0.0] for s in reaction_sets},
                     "solve_s": 0.0, "solver": "rigid", "unsolved": unsolved}
        if want_field:
            out["u"] = np.full((n, 3), np.nan)
        return out
    keep = np.zeros(len(m.tags), dtype=bool)
    keep[idx[m.conn[keep_el]].ravel()] = True
    kept_tags = m.tags[keep]
    sets = {name: np.intersect1d(np.asarray(nodes, dtype=np.int64), kept_tags) for name, nodes in m.sets.items()}
    sub = Meshed(kept_tags, m.xyz[keep], m.etags[keep_el], m.conn[keep_el],
                 {name: nodes.tolist() for name, nodes in sets.items() if len(nodes)}, m.seconds)
    sub_bcs = []
    for nodes, dof, vals in bcs:
        nodes = np.asarray(nodes, dtype=np.int64)
        on = keep[idx[nodes]]
        sub_bcs.append((nodes[on], dof, np.broadcast_to(np.asarray(vals, dtype=float), nodes.shape)[on]))
    asked = [s for s in reaction_sets if s in sub.sets]
    r = _solve_connected(sub, work, sub_bcs, reaction_sets=asked, want_field=want_field, budget_s=budget_s)
    if not r.get("ok"):
        return r
    r["reactions"] = {s: r["reactions"].get(s, [0.0, 0.0, 0.0]) for s in reaction_sets}
    if want_field:
        u = np.full((len(m.tags), 3), np.nan)
        u[keep] = r["u"]
        r["u"] = u
    r["unsolved"] = unsolved
    return r


def _solve_connected(m: Meshed, work: Path, bcs: Sequence[Boundary], *, reaction_sets: Sequence[str],
                     want_field: bool, budget_s: float) -> dict:
    """solve_ccx's contract, by whichever solver suits the mesh: the iterative one (the same discrete problem,
    agreeing with CalculiX to about 1e-7) from ITERATIVE_MIN_TETS, CalculiX below it, and CalculiX again when the
    iterative solve did not converge on a mesh CalculiX can hold."""
    import importlib.util
    t0 = time.monotonic()
    tets = len(m.conn)
    iterative = tets >= ITERATIVE_MIN_TETS and importlib.util.find_spec("pyamg") is not None
    if not iterative and tets > CCX_MAX_TETS:
        return {"ok": False, "why": f"{tets} tets is more than CalculiX solves here and the iterative solver is "
                "not installed"}
    if iterative:
        from meshpipeline.cad.simplify import fe_solve
        r = fe_solve.solve_meshed(m, bcs, reaction_sets=reaction_sets, want_field=want_field, budget_s=budget_s)
        if r.get("ok") or tets > CCX_MAX_TETS or "past its time" in str(r.get("why", "")):
            return r
        logger.info("simplify verify: iterative solve failed (%s); CalculiX instead", r.get("why"))
        rc = solve_ccx(m, work, bcs, reaction_sets=reaction_sets, want_field=want_field,
                       budget_s=budget_s - (time.monotonic() - t0))
        return {**rc, "solver": "ccx", "iterative_failed": r.get("why")}
    return {**solve_ccx(m, work, bcs, reaction_sets=reaction_sets, want_field=want_field, budget_s=budget_s),
            "solver": "ccx"}


def _driver_pick(lc: AnyLoadCase):
    if isinstance(lc, UserLoadCase):
        def pick_user(b):
            if any(_same_box(b, f, lc.tol) for f in lc.fixed):
                return "NFIX"
            if any(_same_box(b, f, lc.tol) for f in lc.loaded):
                return "NLOAD"
            return None
        return pick_user
    tol = 1e-5 * (lc.hi - lc.lo)

    def pick(b):
        if b[lc.axis + 3] - b[lc.axis] > tol:
            return None
        if abs(b[lc.axis] - lc.lo_cut) <= tol:
            return "NFIX"
        if abs(b[lc.axis] - lc.hi_cut) <= tol:
            return "NLOAD"
        return None
    return pick


def plane_of(b: Sequence[float], region: Sequence[float], tol: float, lc: AnyLoadCase | None) -> str | None:
    """Which cut plane a piece's surface lies on ('CX0'...'CZ1'), 'TRIM' for one of the load case's
    trimmed end faces, or None for a surface of the part itself (local._plane_of). A trimmed face
    inside a region is DRIVEN like a cut face: left free, holes 23 mm from the clamp read 6x low."""
    if isinstance(lc, UserLoadCase):
        for k, ax in enumerate("XYZ"):
            if b[k + 3] - b[k] <= tol:
                for side, val in (("0", region[k]), ("1", region[k + 3])):
                    if abs(b[k] - val) <= tol:
                        return f"C{ax}{side}"
        return "TRIM" if any(_inside(b, f, lc.tol) for f in lc.fixed + lc.loaded) else None
    if lc is not None and b[lc.axis + 3] - b[lc.axis] <= tol:
        for val in (lc.lo_cut, lc.hi_cut):
            if abs(b[lc.axis] - val) <= tol:
                return "TRIM"
    for k, ax in enumerate("XYZ"):
        if b[k + 3] - b[k] <= tol:
            for side, val in (("0", region[k]), ("1", region[k + 3])):
                if abs(b[k] - val) <= tol:
                    return f"C{ax}{side}"
    return None


def _interpolator(npz: str):
    from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
    with np.load(npz) as g:
        pts, u = g["xyz"], g["u"]
    lin, near = LinearNDInterpolator(pts, u), NearestNDInterpolator(pts, u)

    def at(q):
        v = lin(q)
        bad = np.isnan(v).any(axis=1)
        if bad.any():
            v[bad] = near(q[bad])
        return v
    return at


def run_job(spec: Mapping, *, mesher=mesh_brep, solver=solve, deadline: float | None = None) -> dict:
    """Mesh and solve one job in THIS process. The child's body; callable in-process with a fake
    `mesher` and `solver` so the boundary conditions and the reading can be tested without either.

    spec: kind (driver|piece), brep, h, ho, alg3d, lc, max_tets, work; a piece adds region, tol and
    drive (an npz of the driver's xyz and u near the region); a driver adds field (where to save
    its own xyz and u)."""
    budget = (deadline - time.monotonic()) if deadline is not None else float(spec.get("budget_s", 3600))
    lc = load_case_from_dict(spec["lc"])
    kind = spec["kind"]
    if kind == DRIVER:
        pick = _driver_pick(lc)
    else:
        region, tol = spec["region"], float(spec["tol"])

        def pick(b):
            return plane_of(b, region, tol, lc)
    m = mesher(str(spec["brep"]), float(spec["h"]), pick, int(spec.get("ho", 1)), int(spec.get("alg3d", 1)))
    if isinstance(m, str):
        return {"ok": False, "why": m}
    out: dict = {"nodes": len(m.tags), "elements": len(m.conn), "mesh_s": m.seconds}
    if len(m.conn) > int(spec.get("max_tets", 10 ** 9)):
        return {**out, "ok": False, "why": f"{len(m.conn)} {TOO_MANY_TETS}"}
    remaining = budget - m.seconds if deadline is None else deadline - time.monotonic()
    work = Path(spec["work"])
    work.mkdir(parents=True, exist_ok=True)
    if kind == DRIVER:
        if not m.sets.get("NFIX") or not m.sets.get("NLOAD"):
            return {**out, "ok": False, "why": "no trimmed end faces to load" if isinstance(lc, LoadCase)
                    else "the named faces were not found in the mesh"}
        if isinstance(lc, UserLoadCase):
            return _user_driver(m, lc, work, spec, out, solver, remaining)
        if not joined_through_material(m, "NFIX", "NLOAD"):
            # KNOWN FROM THE MESH, BEFORE ANY SOLVE: no solid runs from the held end to the moved one, so the load
            # strains nothing (_unstrained says the same after a solve - which took 170-870 s on such parts)
            return {**out, "ok": False, "why": NOT_JOINED}
        delta = 1e-3 * (lc.hi - lc.lo)
        fix = np.asarray(m.sets["NFIX"])
        bcs = [(fix, 1, np.zeros(len(fix))), (fix, 2, np.zeros(len(fix))), (fix, 3, np.zeros(len(fix))),
               (np.asarray(m.sets["NLOAD"]), lc.bend_dir + 1, np.full(len(m.sets["NLOAD"]), delta))]
        r = solver(m, work, bcs, reaction_sets=["NLOAD"], want_field=True, budget_s=remaining)
        if not r.get("ok"):
            return {**out, **r, "ok": False}
        if not r["reactions"]["NLOAD"][lc.bend_dir]:
            return {**out, "ok": False, "why": "no reaction at the displaced end"}
        if slack := _unstrained(r["energy"], delta, lc.hi - lc.lo):
            return {**out, "ok": False, "why": slack}
        _save_field(spec["field"], m.xyz, r["u"], _unsolved_xyz(m, r))
        return {**out, "ok": True, "energy": r["energy"], "solve_s": r.get("solve_s", 0.0),
                "reaction": r["reactions"]["NLOAD"], "field": str(spec["field"]), "solver": r.get("solver")}
    cut_sets = sorted(k for k in m.sets if k.startswith("C"))
    if not cut_sets and not m.sets.get("TRIM"):
        return {**out, "ok": False, "why": "no cut faces"}
    # driven: every cut face and any trimmed end face inside the region; the cut check reads only
    # the cut planes. A REGION THAT HOLDS THE WHOLE TRIMMED PART has no cut face, only its two trimmed ends: driven
    # there it is the driver's own problem, solved with and without the feature - a small solid of an assembly
    # (verify_by_solid: abc_00018111_001's 24 features, every region larger than its solid, each refused "no cut faces")
    driven = np.asarray(sorted({n for k in cut_sets + (["TRIM"] if "TRIM" in m.sets else [])
                                for n in m.sets[k]}), dtype=np.int64)
    u = _interpolator(str(spec["drive"]))(m.xyz[_row_index(m.tags)[driven]])
    bcs = [(driven, k + 1, u[:, k]) for k in range(3)]
    r = solver(m, work, bcs, reaction_sets=cut_sets, want_field=False, budget_s=remaining)
    if not r.get("ok"):
        return {**out, **r, "ok": False}
    return {**out, "ok": True, "energy": r["energy"], "solve_s": r.get("solve_s", 0.0),
            "planes": r["reactions"], "solver": r.get("solver")}


def _unreached(features: Sequence[FeatureToVerify], unsolved: np.ndarray, pad: float) -> set[str]:
    """The features with a node the driver did not solve (`unsolved`, rigid_pieces) inside their box widened by `pad`:
    UNREACHED. A feature that touches such a solid at all is counted, as one between two solids is."""
    if not len(unsolved):
        return set()
    out = set()
    for f in features:
        b = np.asarray(f.bbox, dtype=float)
        if np.all((unsolved >= b[:3] - pad) & (unsolved <= b[3:] + pad), axis=1).any():
            out.add(f.id)
    return out


def _unstrained(energy, delta: float, length: float) -> str:
    """Why the driver's solution cannot be read, or "" when it strains the part (DRIVER_ENERGY_FLOOR)."""
    scale = E_MPA * delta * delta * abs(length)
    if float(energy) > DRIVER_ENERGY_FLOOR * scale:
        return ""
    return (f"the load does not strain the part (strain energy {float(energy):.3g}, about {float(energy) / scale:.1g} "
            f"of its scale): the held and moved faces are not joined through material")


def _save_field(path, xyz: np.ndarray, u: np.ndarray, unsolved: np.ndarray | None = None) -> None:
    """The driver's displacement field for the pieces, without the nodes no element uses (no displacement, NaN), and
    where the load does not reach (`unsolved`: the coordinates of the nodes on pieces a rigid shift solved)."""
    u = np.asarray(u, dtype=float)
    ok = np.isfinite(u).all(axis=1)
    np.savez(path, xyz=xyz[ok], u=u[ok], unsolved=np.zeros((0, 3)) if unsolved is None else unsolved)


def _unsolved_xyz(m: Meshed, r: Mapping) -> np.ndarray:
    tags = np.asarray(r.get("unsolved", ()), dtype=np.int64)
    return m.xyz[_row_index(m.tags)[tags]] if len(tags) else np.zeros((0, 3))


def _user_driver(m, lc: UserLoadCase, work: Path, spec: Mapping, out: dict, solver, remaining: float) -> dict:
    """The driver under the customer's conditions: held faces clamped, loaded faces moved by 1e-3 of the diagonal
    along the load direction (all three components prescribed, so the loaded faces move as one). A node on both
    keeps the clamp."""
    fix = np.asarray(m.sets["NFIX"], dtype=np.int64)
    load = np.asarray(sorted(set(m.sets["NLOAD"]) - set(m.sets["NFIX"])), dtype=np.int64)
    if not len(load):
        return {**out, "ok": False, "why": "the loaded faces are all held"}
    d, delta = np.asarray(lc.direction, dtype=float), 1e-3 * lc.length
    bcs = [(fix, k + 1, np.zeros(len(fix))) for k in range(3)]
    bcs += [(load, k + 1, np.full(len(load), delta * d[k])) for k in range(3)]
    m.sets["NLOAD"] = [int(n) for n in load]
    r = solver(m, work, bcs, reaction_sets=["NLOAD"], want_field=True, budget_s=remaining)
    if not r.get("ok"):
        return {**out, **r, "ok": False}
    if not float(np.dot(np.asarray(r["reactions"]["NLOAD"], dtype=float), d)):
        return {**out, "ok": False, "why": "no reaction at the loaded faces"}
    if slack := _unstrained(r["energy"], delta, lc.length):
        return {**out, "ok": False, "why": slack}
    _save_field(spec["field"], m.xyz, r["u"], _unsolved_xyz(m, r))
    return {**out, "ok": True, "energy": r["energy"], "solve_s": r.get("solve_s", 0.0),
            "reaction": r["reactions"]["NLOAD"], "field": str(spec["field"]), "solver": r.get("solver")}


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()


def _child_cmd(*args: str) -> list[str]:
    # through `env`, as solve_ccx pins CalculiX: the child inherits the environment with these set on top
    return ["env", *(f"{k}={v}" for k, v in CHILD_ENV.items()),
            sys.executable, "-W", "ignore", "-m", "meshpipeline.cad.simplify.verify", *args]


def _write_spec(spec: Mapping, budget_s: float) -> tuple[Path, Path]:
    work = Path(spec["work"])
    work.mkdir(parents=True, exist_ok=True)
    spec_path, answer = work / "spec.json", work / "answer.json"
    # A WORK DIRECTORY CAN BE SOLVED IN TWICE (the bound's package, then the accepted subset, both in package{m}): an
    # answer or field left by the first must never be read as the second's when its child dies before writing one
    answer.unlink(missing_ok=True)
    if spec.get("field"):
        Path(spec["field"]).unlink(missing_ok=True)
    threads = int(spec.get("threads") or (PIECE_THREADS if spec.get("kind") == PIECE else WHOLE_THREADS))
    spec_path.write_text(json.dumps({**spec, "budget_s": budget_s, "answer": str(answer), "threads": threads}))
    return spec_path, answer


def _read_answer(answer: Path, err: str, code: int | None) -> dict:
    try:
        return dict(json.loads(answer.read_text()))
    except (OSError, ValueError):
        tail = (err or "").strip().splitlines()[-1:] or [f"exit {code}"]
        return {"ok": False, "why": f"the solver process died: {tail[0][:200]}"}


#: who is told a fresh child's process once it runs, per thread (ChildPool.run sets it around its call, so the pool can
#: kill a whole-part solve no longer wanted - kill_whole - and run_job_in_child keeps its (spec, budget_s) contract)
_STARTED = threading.local()


def run_job_in_child(spec: Mapping, budget_s: float) -> dict:
    """Run one job in a fresh interpreter, bounded by `budget_s` (cad/repair/mesh_probe._run_child). NEVER raises: a
    timeout, a crash or an unreadable answer is a failed job."""
    spec_path, answer = _write_spec(spec, budget_s)
    try:
        proc = subprocess.Popen(_child_cmd(str(spec_path)), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, start_new_session=True, text=True)
    except OSError as exc:
        return {"ok": False, "why": f"the solver process did not start: {type(exc).__name__}"}
    started = getattr(_STARTED, "hook", None)
    if started is not None:
        started(proc)
    try:
        _, err = proc.communicate(timeout=max(budget_s, 0.0))
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "why": "timed out", "timed_out": True}
    finally:
        if proc.poll() is None:
            _kill_group(proc)
    return _read_answer(answer, err, proc.returncode)


class ChildPool:
    """THE PIECES' SOLVERS, KEPT: a piece's child spent a second of its three or four starting - the interpreter,
    OpenCASCADE, scipy, gmsh - before meshing (nist_ctc_05, 2 Dec: 1.0-1.5 s of 2-4 s a piece). A pooled child
    (`python -m ... --serve`) runs one job after another, each exactly as a fresh child would (run_job, its answer
    written beside its spec), so the pieces pay the start once per child. Whole-part solves keep a fresh child:
    one holds gigabytes, and a pooled process would keep them.

    THE SAME BOUNDS: a job not answered within its budget kills its child's process group, as run_job_in_child's
    timeout does; a child that dies, or answers anything but its own job, is dropped and the job fails. Nothing is
    reused after a failure: a child is put back only after a clean answer. `close()` kills every child left."""

    def __init__(self) -> None:
        self._idle: list[subprocess.Popen] = []
        self._all: set[subprocess.Popen] = set()
        self._whole: set[subprocess.Popen] = set()     # the fresh children of whole-part solves running now
        self._lock = threading.Lock()
        self._closed = False
        self._stopping = False                          # kill_whole was called: no whole-part solve is wanted now

    def run(self, spec: Mapping, budget_s: float) -> dict:
        """The runner: a piece or a removal's kernel call in a pooled child, anything else in a fresh one. NEVER
        raises."""
        if spec.get("kind") not in (PIECE, DEFEATURE, CUT, CONTAIN, TRIM):
            with self._lock:
                if self._stopping or self._closed:
                    return {"ok": False, "why": "the whole-part solve was no longer wanted"}
            procs: list[subprocess.Popen] = []

            def track(proc: subprocess.Popen) -> None:
                procs.append(proc)
                with self._lock:
                    self._whole.add(proc)
                    late = self._stopping
                if late:
                    # started between kill_whole's look and now: killed on arrival, never left to run out its budget
                    _kill_group(proc)
            _STARTED.hook = track
            try:
                return run_job_in_child(spec, budget_s)
            finally:
                _STARTED.hook = None
                with self._lock:
                    self._whole.difference_update(procs)
        spec_path, answer = _write_spec(spec, budget_s)
        proc = self._take()
        if proc is None:
            with self._lock:
                closed = self._closed
            if closed:
                # A CLOSED POOL STARTS NOTHING: a fresh child here would be outside close()'s and kill_whole()'s reach,
                # left to run out its budget beside the run's own meshing
                return {"ok": False, "why": "the check was stopped"}
            return run_job_in_child(spec, budget_s)                    # a pooled child could not be started
        ok = False
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(f"{spec_path}\n".encode())
            proc.stdin.flush()
            ready, _, _ = select.select([proc.stdout], [], [], max(budget_s, 0.0))
            if not ready:
                return {"ok": False, "why": "timed out", "timed_out": True}
            line = proc.stdout.readline().decode(errors="replace").strip()
            if line != str(spec_path):
                return _read_answer(answer, "", proc.poll())
            ok = True
            return _read_answer(answer, "", None)
        except (OSError, ValueError) as exc:
            return {"ok": False, "why": f"the solver process died: {type(exc).__name__}"}
        finally:
            self._give_back(proc, ok)

    def _take(self) -> subprocess.Popen | None:
        dead: list[subprocess.Popen] = []
        with self._lock:
            if self._closed:
                return None
            # AN IDLE CHILD MAY HAVE DIED since it answered (the OOM killer, a crash on its way out): one that has is
            # reaped, never handed a piece to fail as "the solver process died"
            while self._idle:
                proc = self._idle.pop()
                if proc.poll() is None:
                    return proc
                self._all.discard(proc)
                dead.append(proc)
        for proc in dead:
            _kill_group(proc)
            proc.wait()
        try:
            proc = subprocess.Popen(_child_cmd("--serve"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return None
        with self._lock:
            self._all.add(proc)
        return proc

    def _give_back(self, proc: subprocess.Popen, ok: bool) -> None:
        with self._lock:
            if ok and not self._closed and proc.poll() is None:
                self._idle.append(proc)
                return
            self._all.discard(proc)
        _kill_group(proc)
        proc.wait()

    def kill_whole(self) -> None:
        """Kill every whole-part solve running now: its answer is no longer wanted (verify_package, a driver that
        failed beside the original's solve). Each job so ended answers as a dead child - a failed job; one starting as
        this runs is killed as it registers, and none starts after."""
        with self._lock:
            self._stopping = True
            procs = list(self._whole)
        for proc in procs:
            _kill_group(proc)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            procs, self._all, self._idle = list(self._all), set(), []
            procs += list(self._whole)
        for proc in procs:
            _kill_group(proc)
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass


def _stop_whole(runner) -> None:
    """Kill the whole-part solves `runner` is running, when it is a ChildPool's (any other runner - a test's - has no
    children to kill, and its jobs end on their own)."""
    pool = getattr(runner, "__self__", None)
    if isinstance(pool, ChildPool):
        pool.kill_whole()


def _child_main(argv: Sequence[str]) -> int:
    """`python -m meshpipeline.cad.simplify.verify SPEC`: one job, its answer written beside it. With `--serve`:
    a job per line of stdin (a spec's path), each answered by writing that path back once its answer is written
    (ChildPool)."""
    _die_with_parent()
    if argv and argv[0] == "--serve":
        return _serve()
    _run_spec(Path(argv[0]))
    return 0


#: how often a solver child looks for its parent (_die_with_parent)
PARENT_POLL_S = 1.0


def _die_with_parent() -> None:
    """A SOLVER CHILD NEVER OUTLIVES ITS WORKER. It runs in its own session (so a timeout can kill its whole group, ccx
    included), which also means nothing signals it when the worker dies - an OOM kill, a task's hard timeout - and it
    would go on meshing a part nobody reads, holding gigabytes beside the next job. A daemon thread watches the parent:
    once it is gone (the child re-parented), the child's own process group is killed - itself and any ccx under it."""
    parent = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(PARENT_POLL_S)
            if os.getppid() != parent:
                try:
                    os.killpg(os.getpgid(0), signal.SIGKILL)
                finally:
                    os._exit(1)

    threading.Thread(target=watch, name="die-with-parent", daemon=True).start()


def _run_spec(spec_path: Path) -> None:
    spec = json.loads(spec_path.read_text())
    deadline = time.monotonic() + float(spec.get("budget_s", 3600)) - 1.0
    if spec.get("threads"):
        from meshpipeline.cad.simplify import fe_solve
        fe_solve.THREADS = int(spec["threads"])   # the row slabs and element batches of this child's solve
    try:
        kind = spec.get("kind")
        res = (defeature_job(spec) if kind == DEFEATURE else cut_job(spec) if kind == CUT
               else contain_job(spec) if kind == CONTAIN else trim_job(spec) if kind == TRIM
               else run_job(spec, deadline=deadline))
    except Exception as exc:  # noqa: BLE001 - one bad job is a failed row, not a dead parent
        res = {"ok": False, "why": f"{type(exc).__name__}: {exc}"[:300]}
    Path(spec["answer"]).write_text(json.dumps(res, default=float))


def _serve() -> int:
    """ChildPool's child. Its stdout is the parent's channel alone: anything a library prints goes to /dev/null."""
    import ctypes
    import gc
    channel = os.fdopen(os.dup(1), "w")
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    try:
        trim = ctypes.CDLL("libc.so.6").malloc_trim
    except (OSError, AttributeError):
        trim = None
    for line in sys.stdin:
        spec_path = line.strip()
        if not spec_path:
            continue
        _run_spec(Path(spec_path))
        gc.collect()
        if trim is not None:
            trim(0)           # the freed mesh and matrices go back to the system before the next job
        channel.write(spec_path + "\n")
        channel.flush()
    return 0


# ------------------------------------------------------------------------------------------------
# the package


@dataclass(frozen=True, slots=True)
class FeatureToVerify:
    id: str
    kind: str
    radius: float
    bbox: tuple[float, float, float, float, float, float]
    faces: tuple[FaceSig, ...]
    #: removing it adds material (a hole, a convex round) - True - or takes it away (a concave fillet) - False;
    #: None when not known, and then no bound is tried
    adds: bool | None = None


@dataclass(frozen=True, slots=True)
class FeatureEstimate:
    id: str
    ok: bool
    estimate: float | None = None      # -(W_s - W_o) / W_global: the compliance change it costs
    cut_mismatch: float | None = None
    w_original: float | None = None
    w_simplified: float | None = None
    elements: tuple[int, int] = (0, 0)
    why: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "ok": self.ok, "estimate": self.estimate,
                "cut_mismatch": self.cut_mismatch, "w_original": self.w_original,
                "w_simplified": self.w_simplified, "elements": list(self.elements), "why": self.why}


@dataclass(frozen=True, slots=True)
class FeatureVerdict:
    id: str
    accepted: bool
    reason: str               # accepted | over_screen | over_budget | cut_mismatch | not_verified |
    #                           package_over_budget | package_not_verified
    estimate: float | None
    detail: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "accepted": self.accepted, "reason": self.reason,
                "estimate": self.estimate, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class PackageVerdict:
    verdicts: tuple[FeatureVerdict, ...]
    estimates: tuple[FeatureEstimate, ...]
    budget: float
    margin: float
    #: the sum of the accepted members' |estimate|: the error the package spends from the budget
    spent: float = 0.0
    #: the signed sum, for the reader who wants the direction
    estimated_change: float = 0.0
    driver: dict = field(default_factory=dict)
    #: why no feature could be judged at all, or "" when the check ran
    abstained: str = ""
    #: the accepted features removed together and measured (_check_package), {} when none was kept
    package: dict = field(default_factory=dict)

    @property
    def accepted(self) -> tuple[str, ...]:
        return tuple(v.id for v in self.verdicts if v.accepted)

    def to_dict(self) -> dict:
        return {"accepted": list(self.accepted), "budget": self.budget, "margin": self.margin,
                "spent": self.spent, "estimated_change": self.estimated_change,
                "abstained": self.abstained, "driver": dict(self.driver), "package": dict(self.package),
                "verdicts": [v.to_dict() for v in self.verdicts],
                "estimates": [e.to_dict() for e in self.estimates]}


#: THE LEDGER'S HEADROOM: accepted features fill this share of the budget, never all of it. The package is measured
#: whole and decides (verify_package), and a package can measure above its members' sum - KP08 1.28x inside its noise
#: floor, nist_ctc_05 1.11x of its clusters' sum (the devlog) - so a ledger filled to the edge refuses EVERY feature
#: of a part whose package comes in a little high: ctc_05 kept 13 features or none on whether one more piece finished
#: inside the clock (rs17 0.067%, rs18 0.102%). Filled to 0.8 a package up to 1.25x its sum still fits.
LEDGER_FILL = 0.8


def judge(estimates: Sequence[FeatureEstimate], *, budget: float, margin: float,
          cut_limit: float = CUT_MISMATCH_LIMIT, spent: float = 0.0,
          change: float = 0.0) -> tuple[tuple[FeatureVerdict, ...], float, float]:
    """Each feature's verdict, then the ledger: accepted features enter least error first while the
    summed |estimate| stays within LEDGER_FILL of the budget. `spent` and `change` are what is already kept (a group
    the bound measured). Returns (verdicts, spent, signed change)."""
    verdicts: dict[str, FeatureVerdict] = {}
    screened: list[FeatureEstimate] = []
    for e in estimates:
        if not e.ok or e.estimate is None:
            verdicts[e.id] = FeatureVerdict(e.id, False, "not_verified", None, e.why)
        elif e.cut_mismatch is not None and e.cut_mismatch > cut_limit:
            verdicts[e.id] = FeatureVerdict(e.id, False, "cut_mismatch", e.estimate,
                                            f"cut resultant moved {e.cut_mismatch:.3g}; the region "
                                            "was too small to judge it")
        elif abs(e.estimate) > margin * budget:
            verdicts[e.id] = FeatureVerdict(e.id, False, "over_screen", e.estimate)
        else:
            screened.append(e)
    for e in sorted(screened, key=lambda x: (abs(x.estimate or 0.0), x.id)):
        cost = abs(e.estimate or 0.0)
        if spent + cost <= LEDGER_FILL * budget:
            spent += cost
            change += float(e.estimate or 0.0)
            verdicts[e.id] = FeatureVerdict(e.id, True, "accepted", e.estimate)
        else:
            verdicts[e.id] = FeatureVerdict(e.id, False, "over_budget", e.estimate)
    return tuple(verdicts[e.id] for e in estimates), spent, change


def tools_available() -> str:
    """'' when this host can run the check, else what is missing."""
    import importlib.util
    if shutil.which("ccx") is None:
        return "CalculiX (ccx) is not installed"
    if importlib.util.find_spec("gmsh") is None:
        return "gmsh is not installed"
    if importlib.util.find_spec("scipy") is None:
        return "scipy is not installed"
    return ""  # pyamg is optional: without it only meshes CalculiX can hold are solved (solve)


def _abstain(features, why: str, *, budget: float, margin: float, driver=None) -> PackageVerdict:
    est = tuple(FeatureEstimate(f.id, False, why=why) for f in features)
    return PackageVerdict(judge(est, budget=budget, margin=margin)[0], est, budget, margin,
                          driver=dict(driver or {}), abstained=why)


def _copy(shape):
    """A deep copy of `shape` (its geometry too), so an OpenCASCADE operation on it never touches the caller's."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    return BRepBuilderAPI_Copy(shape, True, False).Shape()


@dataclass
class Prepared:
    """The original as the check solves it, measured ONCE before any removal (prepare): the copy trimmed for the load
    case, its wall and the mesh size that follows. verify_package takes it in place of trimming the original and casting
    its wall rays again on the check's own clock - the same shape and the same numbers (the 487 corpus parts: the wall
    a second time 1.0 s median, over 5 s on 24, 19 s at worst; the trim up to 10 s)."""
    trimmed: Any
    diag: float
    wall: float | None
    h: float
    _mesh_tets: int | None = field(default=None, repr=False)

    def original_mesh_tets(self) -> int:
        """mesh_tets of the trimmed original at h, made once."""
        if self._mesh_tets is None:
            self._mesh_tets = mesh_tets(self.trimmed, self.h)
        return self._mesh_tets


def prepare(original, lc: AnyLoadCase, *, trimmed=None) -> Prepared:
    """The original trimmed for `lc` (`trimmed`: already made, trim_in_child - a copy) and measured (Prepared).

    On a COPY: an OpenCASCADE Boolean may widen its argument's tolerances, and the part everything after this meshes
    must be the one uploaded (trimming the original itself here moved KFL08's meshes by a few dozen tets and its bound
    reading from -0.039% to -0.115%, 3 Dec)."""
    original = _copy(original)
    bb = bbox_of(original)
    diag = math.dist(bb[:3], bb[3:])
    t = trimmed if trimmed is not None else trim(original, lc, diag)
    wall = wall_thickness(t, diag)
    return Prepared(t, diag, wall, mesh_size(diag, wall))


def too_large_to_check(original, lc: AnyLoadCase, max_tets: int, *, trimmed=None,
                       prepared: Prepared | None = None) -> str:
    """Why the check would abstain on the ORIGINAL's size alone, or '' - known before any feature is removed, so a
    part it can never solve is not first put through the removal (nist_ftc_07: 60 s of removal clock, then the check
    refused a 1.6M-tet original). The same estimates and words as verify_package's own gates. `prepared`: the
    original already measured (prepare); else measured here, from `trimmed` when given."""
    p = prepared if prepared is not None else prepare(original, lc, trimmed=trimmed)
    h = p.h
    est = estimated_tets(volume(p.trimmed), h)
    if est > max_tets:
        return (f"the part needs about {est} tets at {h:.3g} (half its thinnest wall), more than this check solves "
                f"({max_tets})")
    est_mesh = p.original_mesh_tets()
    if est_mesh > MESH_TETS_LIMIT_FACTOR * max_tets:
        return (f"the part needs about {est_mesh} tets at {h:.3g} (half its thinnest wall, finer on its curved "
                f"faces), more than this check solves ({max_tets})")
    return ""


#: an untrimmed solid is called too large without its trim only when even its smallest possible trimmed volume needs
#: this many times what the check solves: the trim may move the measured wall a little, never by this much
UNTRIMMED_MARGIN = 2.0


def too_large_untrimmed(original, lc: AnyLoadCase, max_tets: int) -> str:
    """Why `original` is too large to check, known WITHOUT its end trim (a Boolean that may take most of a minute),
    or '' when only the trim can tell. The trim keeps all but two end bands, so the volume left is at least the
    whole less the bands' boxes; at the untrimmed wall's mesh size, that lower bound past UNTRIMMED_MARGIN x max_tets
    is too large whatever the trim gives (framework13_laptop, 13 Dec: two such solids' trims spent the time its two
    small solids needed)."""
    if not isinstance(lc, LoadCase):
        return ""
    # ON A COPY: casting the wall's rays leaves a triangulation on the faces, and the trim and every measure after it
    # would read that one instead of making their own (fclib_pneumatic_cylinder, 13 Dec: its solid's mesh 26,958 tets
    # against 26,410, the package reading +0.097% against -0.166%)
    original = _copy(original)
    bb = bbox_of(original)
    diag = math.dist(bb[:3], bb[3:])
    across = [bb[i + 3] - bb[i] for i in range(3) if i != lc.axis]
    least = volume(original) - 2.0 * lc.band * across[0] * across[1]
    if least <= 0:
        return ""
    h = mesh_size(diag, wall_thickness(original, diag))
    est = estimated_tets(least, h)
    if est <= UNTRIMMED_MARGIN * max_tets:
        return ""
    return (f"the part needs at least {est} tets at {h:.3g} (half its thinnest wall), more than this check solves "
            f"({max_tets})")


def verify_package(original, simplified, features: Sequence[FeatureToVerify], *, budget: float,
                   margin: float, deadline: float, max_tets: int, runner=None,
                   jobs: int = PIECE_JOBS, load: AnyLoadCase | None = None,
                   prepared: Prepared | None = None) -> PackageVerdict:
    """Every removed feature's estimate from ONE driver solve of `simplified`, and the verdicts.

    `original` and `simplified` are whole, untrimmed shapes; the trim is made here. `runner(spec,
    budget_s) -> dict` runs one job (default: ChildPool - a fresh child interpreter for a whole-part solve, a
    pooled one for a piece). Raises VerifyUnavailable
    only when the default runner cannot run on this host; everything else that goes wrong is a
    feature, or the whole package, NOT VERIFIED - never accepted. `prepared`: the original already trimmed for `load`
    and measured (prepare, made with this `load`), so neither is made again on the check's clock."""
    if runner is None:
        missing = tools_available()
        if missing:
            raise VerifyUnavailable(missing)
        pool = ChildPool()
        try:
            return verify_package(original, simplified, features, budget=budget, margin=margin, deadline=deadline,
                                  max_tets=max_tets, runner=pool.run, jobs=jobs, load=load,
                                  prepared=prepared)
        finally:
            pool.close()
    features = list(features)
    bb = bbox_of(original)
    diag = math.dist(bb[:3], bb[3:])
    lc: AnyLoadCase = load if load is not None else load_case(tight_bbox_of(original))
    # ON COPIES, as too_large_to_check: a Boolean may widen its arguments' tolerances, and the caller writes
    # `simplified` as the delivered STEP and rebuilds, corner-checks and T0-checks on `original` after this - with a
    # marked load the trim is the part itself, and the clusters' removals below run on it
    if isinstance(lc, UserLoadCase):
        t_orig = prepared.trimmed if prepared is not None else _copy(original)
        t_simp = _copy(simplified)
    else:
        # EACH TRIM IS A BOOLEAN OF THE WHOLE PART, made in a child the check's clock stops (trim_in_child); the
        # original's only when it was not prepared before the removal
        with tempfile.TemporaryDirectory(prefix="simplify-trim-") as td:
            trimmed = [] if prepared is None else [prepared.trimmed]
            todo = (("original", original), ("simplified", simplified))
            for name, shape in todo[len(trimmed):]:
                t, why, _ = trim_in_child(shape, lc, diag, runner=runner, work=Path(td) / name,
                                          budget_s=min(TRIM_TIMEOUT_S, deadline - time.monotonic() - CHILD_MARGIN_S))
                if t is None:
                    return _abstain(features, f"the {name} part: {why}", budget=budget, margin=margin,
                                    driver={"diag": diag, "load_case": lc.to_dict()})
                trimmed.append(t)
        t_orig, t_simp = trimmed
    wall = prepared.wall if prepared is not None else wall_thickness(t_orig, diag)
    h = mesh_size(diag, wall)
    driver_info: dict = {"h": h, "wall": wall, "diag": diag, "load_case": lc.to_dict(), "prepared": prepared is not None}
    est = estimated_tets(volume(t_simp), h)
    driver_info["estimated_tets"] = est
    if est > max_tets:
        return _abstain(features, f"the part needs about {est} tets at {h:.3g} (half its thinnest "
                        f"wall), more than this check solves ({max_tets})", budget=budget,
                        margin=margin, driver=driver_info)
    est_mesh = mesh_tets(t_simp, h)
    orig_mesh = prepared.original_mesh_tets() if prepared is not None else mesh_tets(t_orig, h)
    driver_info.update(mesh_tets=est_mesh, original_mesh_tets=orig_mesh)
    # the original as well as the simplified part: every way a removal is kept solves it (the bound, the package
    # check). nist_ctc_04's simplified part is under the limit, its original 844k, and its solves ran out the clock
    if max(est_mesh, orig_mesh) > MESH_TETS_LIMIT_FACTOR * max_tets:
        return _abstain(features, f"the part needs about {max(est_mesh, orig_mesh)} tets at {h:.3g} (half its "
                        f"thinnest wall, finer on its curved faces), more than this check solves ({max_tets})",
                        budget=budget, margin=margin, driver=driver_info)
    if isinstance(lc, LoadCase) and not _has_end_faces(t_orig, lc):
        # known before any mesh: the driver could only fail, in every mesher mode (DN15_Stamped_Flange, 82 s)
        return _abstain(features, "the standard test load could not be placed: the part has no faces at its trimmed "
                        "ends", budget=budget, margin=margin, driver=driver_info)

    def left() -> float:
        return deadline - time.monotonic() - CHILD_MARGIN_S

    tol = 1e-4 * diag
    # the bound is tried when every feature says which way it moves material (module docstring)
    bounding = BOUND_FIRST and PACKAGE_CHECK and bool(features) and all(f.adds is not None for f in features)
    # leaving the block waits for both whole-part solves before their directory goes: a job is never abandoned
    with tempfile.TemporaryDirectory(prefix="simplify-verify-") as td, ThreadPoolExecutor(max_workers=2) as whole:
        root = Path(td)
        write_brep(t_simp, root / "driver.brep")
        # THE ORIGINAL SOLVES BESIDE THE DRIVER: the bound needs it whatever the driver says, and the two are
        # independent. On the worker's two cores the pair takes 21 s where one after the other took 28 (nist_ctc_05,
        # 2 Dec). Only when both fit the one-solve memory (max_tets), and only in the driver's usual mesher mode: a
        # driver meshed another way solves the original again in its own (_bound_package).
        early_original = None
        half: int | None = None
        # the pair's memory by mesh_tets: the volume alone put DN15_Stamped_Flange's 409k + 440k tets side by side as
        # 68k each, and kept the tee's 199k + 203k apart as 263k each
        if bounding and est_mesh + orig_mesh <= max_tets:
            # each on half the solver threads: two four-thread solves on the worker's four vCPUs each ran 2.06x
            # slower than alone (live nist_ctc_05, 2 Dec: the driver's solve 30.5 s against 14.8; its single-thread
            # meshing 10.0 against 10.2), where two threads lose nothing on two physical cores (10.8 s against 10.4)
            half = max(1, WHOLE_THREADS // 2)
            write_brep(t_orig, root / "package_original.brep")
            early_original = whole.submit(_solve_whole, runner, root, "package_original", 0, h=h, lc=lc,
                                          max_tets=max_tets, left=left, threads=half)
        driving = whole.submit(_drive, runner, root, h=h, lc=lc, max_tets=max_tets, left=left, threads=half)
        # THE PIECES' GEOMETRY IS CUT WHILE THOSE SOLVE, in this thread: OpenCASCADE Booleans on one shared shape are
        # not something to run from several threads, and the solves are children the pool's threads only wait on
        def go_on() -> bool:
            # each cut is an uninterruptible kernel call on the whole part (nist_ctc_04: 138 s for all of them,
            # its driver failing meanwhile), so the clock and the driver are read before each
            if left() <= 0:
                return False
            return not (driving.done() and not driving.result()[0].get("ok"))
        cut_t0 = time.monotonic()
        cuts, results = _cut_pieces(t_orig, features, bb=bb, diag=diag, h=h, max_tets=max_tets, tol=tol, root=root,
                                    go_on=go_on, runner=runner, left=left)
        # per feature actually cut: the rest were never started once the clock or the driver stopped them
        cut_s = (time.monotonic() - cut_t0) / max(1, len(cuts) + sum(1 for e in results.values()
                                                                    if not out_of_time(e.why)))
        drv, mode = driving.result()
        ho, alg3d = MESH_MODES[mode]
        driver_info.update({k: drv.get(k) for k in ("elements", "nodes", "mesh_s", "solve_s", "energy", "solver")},
                           ho=ho, alg3d=alg3d)
        w_global = drv.get("energy")
        if not drv.get("ok") or not w_global:
            if early_original is not None and not early_original.done():
                # ITS ANSWER IS NO LONGER WANTED: leaving this block waits for it, which would hold the abstain - and
                # the run's meshing - for the rest of the check's clock beside a solve nobody reads
                _stop_whole(runner)
            return _abstain(features, f"the driver solve failed: {drv.get('why', 'no energy')}",
                            budget=budget, margin=margin, driver=driver_info)
        # read and closed at once: an NpzFile holds its file open until collected, in a worker that runs many checks
        with np.load(drv["field"]) as field_npz:
            gxyz, gu = field_npz["xyz"], field_npz["u"]
            unsolved = field_npz["unsolved"] if "unsolved" in field_npz.files else np.zeros((0, 3))
        unreached = _unreached(features, unsolved, 2 * h)
        if unreached:
            driver_info["unreached"] = sorted(unreached)
            if len(unreached) == len(features):
                if early_original is not None and not early_original.done():
                    _stop_whole(runner)
                return _abstain(features, UNREACHED, budget=budget, margin=margin, driver=driver_info)
        known_original: tuple[float, int] | None = None
        # the features' regions and estimated piece tets, when the reserve is the clusters' alone (an unread original)
        cluster_watch: tuple[dict, dict] | None = None
        # why the original cannot be solved whole (TOO_MANY_TETS), once the bound has meshed it so: '' while it can
        original_unread = ""
        original_s = 0.0
        side_by_side = False
        # a group the bound measured inside the budget on its own: kept without pieces, and the ledger starts
        # from what it spends (only when the other group is over: both inside is the whole bound)
        grouped: dict[str, FeatureVerdict] = {}
        group_change = 0.0
        group_package: dict = {}
        if bounding:
            solved = early_original.result() if early_original is not None else None
            # the original's solve, made beside the driver - named apart from `original`, the part's own shape
            original_solve = ((solved, 0) if solved and mode == 0 and solved.get("ok") and solved.get("energy")
                              else None)
            side_by_side = original_solve is not None
            if original_solve is None and solved is not None and mode == 0 and TOO_MANY_TETS in str(solved.get("why")):
                # an original meshed past what the check solves meshes so again: the bound does not mesh it once more
                original_solve = (solved, 0)
            if solved is not None:
                driver_info["original"] = {"elements": solved.get("elements"), "mesh_s": solved.get("mesh_s"),
                                           "solve_s": solved.get("solve_s"), "side_by_side": True, "threads": half}
            bound = _bound_package(t_orig, t_simp, features, w_all=float(w_global), runner=runner, root=root, h=h,
                                   mode=mode, lc=lc, max_tets=max_tets, tol=tol, left=left, original=original_solve)
            if not side_by_side and bound.get("original_s") is not None:
                driver_info["original"] = {"seconds": bound.get("original_s"), "side_by_side": False}
            # A SIDE READ THE IMPOSSIBLE WAY is the whole-part meshes disagreeing (_against_its_sign), never a bound:
            # neither the whole package nor that group is kept on it
            wrong_way = {k for k in ("adds", "removes")
                         if bound.get(k) is not None and _wrong_way(float(bound[k]), k == "adds", budget)}
            if wrong_way:
                bound = {**bound, "noise": sorted(wrong_way)}
            if bound.get("ok") and bound["bound"] <= budget and not wrong_way:
                detail = (f"inside the bound of every subset of the removed features: "
                          f"{bound['bound']:.4%} against {budget:.2%}")
                # the bound holds for every subset, so the features the load reaches are kept on it; an unreached one
                # read nothing in it (its solid is out of both solves) and is not judged
                return PackageVerdict(
                    tuple(FeatureVerdict(f.id, False, "not_verified", None, UNREACHED) if f.id in unreached
                          else FeatureVerdict(f.id, True, "accepted", None, detail) for f in features),
                    tuple(FeatureEstimate(f.id, False, why=UNREACHED) if f.id in unreached
                          else FeatureEstimate(f.id, True, why="bounded with its group, not solved alone")
                          for f in features),
                    budget, margin, spent=float(bound["bound"]), estimated_change=float(bound["change"]),
                    driver=driver_info, package=bound)
            driver_info["bound"] = {k: v for k, v in bound.items() if k not in ("w_original_mode", "original_s")}
            if bound.get("w_original"):
                known_original = (float(bound["w_original"]), int(bound["w_original_mode"]))
                original_s = float(bound.get("original_s") or 0.0)
            elif TOO_MANY_TETS in str(bound.get("why")):
                original_unread = str(bound["why"])
            mixed = any(f.adds for f in features) and not all(f.adds for f in features)
            if mixed:
                for adds, key in ((True, "adds"), (False, "removes")):
                    if bound.get(key) is not None and abs(float(bound[key])) <= budget and key not in wrong_way:
                        group_change = float(bound[key])
                        detail = (f"inside the bound of its group ({'holes, rounds and chamfers' if adds else 'inside fillets and chamfers'}"
                                  f" removed together: {group_change:+.4%})")
                        grouped = {f.id: FeatureVerdict(f.id, True, "accepted", None, detail)
                                   for f in features if f.adds == adds and f.id not in unreached}
                        w_o = float(bound["w_original"])
                        group_package = {"ok": True, "method": "bound_group", "change": group_change,
                                         "w_original": w_o, "w_package": w_o * (1.0 - group_change),
                                         "reused_driver": False, "ho": bound["ho"], "alg3d": bound["alg3d"],
                                         "brep": f"bound_{key}"}
        h_loc = h / REFINE
        driver_s = float(drv.get("mesh_s") or 0.0) + float(drv.get("solve_s") or 0.0)
        # the original's solve already made by the bound is not reserved again: the package's one solve is
        if not PACKAGE_CHECK:
            reserve = 0.0
        elif known_original:
            alone = SIDE_BY_SIDE_SLOWDOWN if side_by_side else 1.0
            reserve = PACKAGE_RESERVE_LARGER * max(driver_s, original_s) / alone
        elif original_unread:
            regions = {f.id: region for f, region, _, _ in cuts}
            groups = [g for g in _clusters([f for f in features if f.id in regions], regions) if len(g) > 1]
            if groups:
                cluster_watch = (regions, {f.id: int(est or 0) for f, _, _, est in cuts})
            reserve = PACKAGE_RESERVE_UNREAD * driver_s if groups else 0.0
        else:
            reserve = PACKAGE_RESERVE_DRIVERS * driver_s
        driver_info["reserve_s"] = round(reserve, 1)

        memory = TetBudget(max_tets)
        # each feature's descriptors before its pieces are solved (feature_descriptors), kept on the driver's record
        descriptors: dict[str, dict] = driver_info.setdefault("descriptors", {})
        # (seconds, estimated tets) of each piece solved
        piece_rates: list[tuple[float, int]] = []
        # each piece's answer by its work directory, and each feature's two directories, as the pieces finish
        answered: dict[str, dict] = {}
        pairs: dict[str, tuple[str, str]] = {}
        answers_lock = threading.Lock()
        watched = {f.id: f for f in features}

        def kept_back() -> float:
            """The reserve, read as a piece may start. Where the clusters decide alone, it is THEIR time - and only
            for the clusters of the features that have passed the screen so far: a worst-case cluster of every
            feature (abc_00012380_006's 22) reserved the whole cap and started no piece, which then needs none."""
            if cluster_watch is None:
                return reserve
            regions, est_of = cluster_watch
            with answers_lock:
                done = {fid: (answered[o], answered[s]) for fid, (o, s) in pairs.items()
                        if o in answered and s in answered and fid in watched}
            passing = []
            for fid, (po, ps) in done.items():
                e = _estimate(fid, po, ps, float(w_global))
                if (e.ok and e.estimate is not None and abs(e.estimate) <= margin * budget
                        and (e.cut_mismatch or 0.0) <= CUT_MISMATCH_LIMIT):
                    passing.append(watched[fid])
            groups = [g for g in _clusters(passing, regions) if len(g) > 1]
            if not groups:
                return 0.0
            tets = max(sum(est_of.get(f.id, 0) for f in g) for g in groups)
            rounds = math.ceil(2 * len(groups) / max(1, jobs))
            with answers_lock:
                rates = list(piece_rates)
            per_tet = (max(t / max(n, 1) for t, n in rates) if rates else driver_s / max(int(est_mesh or 0), 1))
            return min(reserve, CLUSTER_RESERVE_SLACK * (len(groups) * cut_s + rounds * tets * per_tet))

        def solve_pieces(items, keep_back: float | Callable[[], float]) -> dict[str, FeatureEstimate]:
            """Each (feature, region, directory, estimated tets) solved as a pair of pieces under the driver's field,
            `keep_back` seconds of the clock left for what follows: {id: estimate}."""
            out: dict[str, FeatureEstimate] = {}
            pending: list[tuple[FeatureToVerify, dict, dict]] = []
            for f, region, wd, est_p in items:
                lo, hi = np.array(region[:3]) - 2 * h, np.array(region[3:]) + 2 * h
                near = np.all((gxyz >= lo) & (gxyz <= hi), axis=1)
                if int(near.sum()) < 4:
                    out[f.id] = FeatureEstimate(f.id, False, why="the driver has no nodes in its region")
                    continue
                np.savez(wd / "drive.npz", xyz=gxyz[near], u=gu[near])
                try:
                    descriptors[f.id] = feature_descriptors(f, region, gxyz[near], gu[near], lc=lc, diag=diag,
                                                            w_global=float(w_global), est_tets=int(est_p or 0))
                except Exception as exc:  # noqa: BLE001 - a diagnostic never costs the check anything
                    descriptors[f.id] = {"why": type(exc).__name__}
                base = {"kind": PIECE, "h": h_loc, "ho": ho, "alg3d": alg3d, "lc": lc.to_dict(),
                        "max_tets": max_tets, "region": list(region), "tol": tol, "drive": str(wd / "drive.npz"),
                        "est_tets": est_p}
                pending.append((f, {**base, "brep": str(wd / "orig.brep"), "work": str(wd / "o")},
                                {**base, "brep": str(wd / "simp.brep"), "work": str(wd / "s")}))
                with answers_lock:
                    pairs[f.id] = (str(wd / "o"), str(wd / "s"))

            def _run(spec: dict) -> dict:
                with memory.hold(int(spec.get("est_tets") or 0)):
                    # read once the piece may start: the wait spends the clock
                    budget_s = left() - (keep_back() if callable(keep_back) else keep_back)
                    if budget_s <= 0:
                        return {"ok": False, "why": "out of time"}
                    try:
                        t0 = time.monotonic()
                        answer = runner(spec, budget_s)
                        with answers_lock:
                            if answer.get("ok") and spec.get("est_tets"):
                                piece_rates.append((time.monotonic() - t0, int(spec["est_tets"])))
                            answered[str(spec["work"])] = answer
                        return answer
                    except Exception as exc:  # noqa: BLE001 - a runner that breaks fails its job only
                        return {"ok": False, "why": f"{type(exc).__name__}"}

            def _run_all(specs: list[dict]) -> list[dict]:
                if jobs <= 1:
                    return [_run(x) for x in specs]
                with ThreadPoolExecutor(max_workers=jobs) as ex:
                    return list(ex.map(_run, specs))

            answers = _run_all([x for _, so, ss in pending for x in (so, ss)])
            got = {f.id: (answers[2 * n], answers[2 * n + 1]) for n, (f, _, _) in enumerate(pending)}
            # A PAIR THE MESHER FAILED is meshed again, BOTH pieces, in another mode: the two are compared with each
            # other only, so one mode per pair keeps the mesher out of the reading (nist_ftc_06 live, 13 Dec: three
            # rounds' pieces "PLC Error" in Delaunay, each meshed by the frontal algorithm and accepted). The mode
            # most likely to mesh it first (_remesh_order), each round all the failed pairs at once
            tried = {f.id: [(ho, alg3d)] for f, _, _ in pending}
            for rnd in range(1, len(MESH_MODES)):
                again = []
                for f, so, ss in pending:
                    if (not any(_remeshable(a) for a in got[f.id]) or any(out_of_time(a) for a in got[f.id])):
                        continue
                    left_modes = [m for m in _remesh_order(got[f.id], tried[f.id][-1]) if m not in tried[f.id]]
                    if left_modes:
                        again.append((f, so, ss, left_modes[0]))
                if not again or left() <= 0:
                    break
                specs = []
                for f, so, ss, (ho_k, alg_k) in again:
                    tried[f.id].append((ho_k, alg_k))
                    so_k = {**so, "ho": ho_k, "alg3d": alg_k, "work": f"{so['work']}{rnd}"}
                    ss_k = {**ss, "ho": ho_k, "alg3d": alg_k, "work": f"{ss['work']}{rnd}"}
                    with answers_lock:
                        pairs[f.id] = (so_k["work"], ss_k["work"])
                    specs += [so_k, ss_k]
                answers = _run_all(specs)
                for n, (f, _, _, (ho_k, alg_k)) in enumerate(again):
                    got[f.id] = (answers[2 * n], answers[2 * n + 1])
                    if all(a.get("ok") for a in got[f.id]):
                        driver_info.setdefault("piece_modes", {})[f.id] = [ho_k, alg_k]
            for f, _, _ in pending:
                out[f.id] = _estimate(f.id, *got[f.id], float(w_global))
            return out

        results.update(solve_pieces([c for c in cuts if c[0].id not in grouped and c[0].id not in unreached],
                                    kept_back))
        if cluster_watch is not None:
            driver_info["reserve_s"] = round(kept_back(), 1)
        results.update({fid: FeatureEstimate(fid, False, why=UNREACHED) for fid in unreached})
        feature_of = {f.id: f for f in features}
        for fid, e in list(results.items()):
            results[fid] = _piece_against_its_sign(e, feature_of[fid].adds if fid in feature_of else None, budget)

        for fid in grouped:
            results[fid] = FeatureEstimate(fid, True, why="bounded with its group, not solved alone")
        estimates = tuple(results.get(f.id, FeatureEstimate(f.id, False, why="not reached")) for f in features)
        rest = tuple(e for e in estimates if e.id not in grouped)
        judged, spent, change = judge(rest, budget=budget, margin=margin, spent=abs(group_change),
                                      change=group_change)
        by_id = {**grouped, **{v.id: v for v in judged}}
        verdicts = tuple(by_id[f.id] for f in features)
        accepted = {v.id for v in verdicts if v.accepted}
        if not accepted or not PACKAGE_CHECK:
            return PackageVerdict(verdicts, estimates, budget, margin, spent=spent,
                                  estimated_change=change, driver=driver_info)
        kept = [f for f in features if f.id in accepted]

        def cut_clusters() -> tuple | None:
            """The clusters of accepted features whose regions overlap, cut (OpenCASCADE: this thread only):
            (groups, cluster features, their cuts, why any could not be cut), or None when a kept feature has no
            region of its own (PACKAGE_BY_CLUSTERS)."""
            regions = {f.id: region for f, region, _, _ in cuts}
            alone = [f for f in kept if f.id not in grouped]
            if any(f.id not in regions or results[f.id].estimate is None for f in alone):
                return None
            groups = _clusters(alone, regions)
            together = [_cluster_feature(n, g) for n, g in enumerate(g for g in groups if len(g) > 1)]
            (root / "clusters").mkdir(exist_ok=True)
            ccuts, cfailed = _cut_pieces(t_orig, together, bb=bb, diag=diag, h=h, max_tets=max_tets, tol=tol,
                                         root=root / "clusters", go_on=lambda: left() > 0, runner=runner, left=left)
            return groups, together, ccuts, cfailed

        def by_clusters(cut: tuple) -> dict | None:
            """The package from the clusters' pieces plus the lone features' and a bounded group's own changes. None
            when that cannot be measured here - a cluster's region the whole part or too large, or a cut that moved
            (the whole part decides alone); not measured when the clock ran out."""
            groups, together, ccuts, cfailed = cut
            measured = solve_pieces(ccuts, 0.0)
            # A CLUSTER THAT CANNOT BE MEASURED holds only its own members back: the clusters act on each other only
            # through the driver's field (_clusters), so the rest read the same without them. That partial reading
            # stands only where the clusters decide alone (`dropped`); beside a whole-part reading of every member
            # the clusters are as before - out of time, or not measured here (`fallback`)
            fallback: dict | None = None
            for e in [*cfailed.values(), *measured.values()]:
                if not e.ok and out_of_time(e.why):
                    fallback = {"ok": False, "method": "clusters", "why": f"{e.id}: {e.why}"}
                    break
                if not e.ok or e.estimate is None or (e.cut_mismatch or 0.0) > CUT_MISMATCH_LIMIT:
                    break
            dropped: dict[str, str] = {}
            readings: list[tuple[FeatureToVerify, list[FeatureToVerify], FeatureEstimate]] = []
            for c, g in zip(together, (g for g in groups if len(g) > 1), strict=True):
                e = cfailed.get(c.id) or measured.get(c.id)
                if e is not None and e.ok and e.estimate is not None and (e.cut_mismatch or 0.0) <= CUT_MISMATCH_LIMIT:
                    readings.append((c, g, e))
                    continue
                why = (e.why or "its pieces' cuts disagree") if e is not None else "its pieces were not solved"
                dropped.update({f.id: why for f in g})
            lone_groups = [g for g in groups if len(g) == 1]
            # ...and of a cluster held back, the members whose regions meet no other kept feature's are kept after
            # all, smallest change first: alone, a feature's own piece is its reading (nist_ftc_06_e2 live, 12 Dec:
            # 4 holes passed, all in clusters whose pieces could not be measured, and none was kept)
            regions_of = {f.id: region for f, region, _, _ in cuts}
            taken = [regions_of[f.id] for g in lone_groups for f in g] + [regions_of[f.id] for _, g, _ in readings
                                                                         for f in g]
            for fid in sorted(dropped, key=lambda i: (abs(float(results[i].estimate or 0.0)), i)):
                if not any(_regions_meet(regions_of[fid], r) for r in taken):
                    taken.append(regions_of[fid])
                    lone_groups.append([watched[fid]])
                    del dropped[fid]
            if dropped and not readings and not lone_groups and not grouped:
                return fallback
            lone = sum(float(results[g[0].id].estimate or 0.0) for g in lone_groups)
            local = group_change + lone + sum(float(e.estimate or 0.0) for _, _, e in readings)
            # only the local estimates read low (CLUSTER_READS): a bounded group's change is a whole-part reading
            change = group_change + (local - group_change) / CLUSTER_READS
            out = {"ok": True, "method": "clusters", "change": change, "local_sum": local,
                   "clusters": [{"members": [f.id for f in g], "estimate": e.estimate,
                                 "members_sum": sum(float(results[f.id].estimate or 0.0) for f in g),
                                 "elements": e.elements} for _, g, e in readings],
                   "alone": len(lone_groups), "group_change": group_change}
            return {**out, "dropped": dropped, "fallback": fallback} if dropped else out

        def wanted(whole_part: dict) -> bool:
            # the clusters are wanted unless the whole part has refused the package: read the possible way, over
            return bool(whole_part.get("noise") or whole_part.get("unread")
                        or (whole_part.get("ok") and abs(float(whole_part.get("change") or 0.0)) <= budget))

        local: dict | None = None
        every = accepted == {f.id for f in features}
        if accepted == set(grouped):
            package = group_package           # that group alone, already measured
        elif every and known_original is not None and known_original[1] == mode:
            # the whole part's reading costs nothing (the driver against the original already solved): taken first,
            # the clusters are cut and solved only when it has not refused the package (SHF08: -0.405%, 24 s saved)
            package = _unread_whole(_against_its_sign(
                _check_package(t_orig, kept, every=True, w_all=float(w_global), runner=runner, root=root, h=h,
                               mode=mode, lc=lc, max_tets=max_tets, tol=tol, left=left,
                               known_original=known_original), kept, budget))
            cut = cut_clusters() if PACKAGE_BY_CLUSTERS and wanted(package) else None
            local = by_clusters(cut) if cut is not None else None
        elif original_unread:
            # NO WHOLE-PART READING TO MAKE: the bound meshed the original past what the check solves, and the package
            # would mesh it again - the clusters decide alone (_unread_whole)
            package = {"ok": False, "why": original_unread, "unread": True}
            cut = cut_clusters() if PACKAGE_BY_CLUSTERS else None
            local = by_clusters(cut) if cut is not None else None
        elif left() <= 0:
            # writing the package is a whole-part defeature, and meshing it more: never started past the clock
            package = {"ok": False, "why": "out of time"}
        else:
            why_not = _write_package(t_orig, kept, every=every, root=root, tol=tol, runner=runner, left=left)
            if why_not:
                # refused before any solve: the clusters (uninterruptible kernel cuts) are not cut for nothing
                package = {"ok": False, "why": why_not}
            else:
                cut = cut_clusters() if PACKAGE_BY_CLUSTERS else None
                # THE CLUSTERS BESIDE THE WHOLE PART: every cut is made, so the whole-part solve (half the threads,
                # its tets held against the pieces' memory) and the clusters' pieces run at once
                beside = bool(cut and cut[2])
                pkg_tets = mesh_tets(t_orig, h) if beside else 0

                def whole_part() -> dict:
                    with memory.hold(pkg_tets):
                        return _check_package(t_orig, kept, every=every, w_all=float(w_global), runner=runner,
                                              root=root, h=h, mode=mode, lc=lc, max_tets=max_tets, tol=tol,
                                              left=left, known_original=known_original, written=True,
                                              threads=max(1, WHOLE_THREADS // 2) if beside else None)
                pending_whole = whole.submit(whole_part)
                local = by_clusters(cut) if cut is not None else None
                package = pending_whole.result()
        package = _unread_whole(_against_its_sign(package, kept, budget))
        # THE CLUSTERS AS WELL (PACKAGE_BY_CLUSTERS): a whole-part reading inside the budget is kept only when the
        # clusters' is too, and one read against its sign is replaced by theirs; one over the budget refuses. A
        # package that is one bounded group was measured whole by the bound
        # a partial clusters' reading (`dropped`) stands at once only beside an unread whole part; beside any other
        # whole-part reading the clusters are as before (`fallback`), and beside one read against its sign it is
        # taken only once the re-measure below has left the package without a reading
        partial: dict | None = None
        if local is not None and local.get("dropped"):
            partial = {k: v for k, v in local.items() if k != "fallback"}
            if not package.get("unread"):
                local = local["fallback"]
        noise_whole = package if package.get("noise") else None
        if local is not None and wanted(package):
            package = _with_clusters(package, {k: v for k, v in local.items() if k != "fallback"})
        if package.get("noise") and PACKAGE_REMEASURE:
            # the pair is timed as the solves already made were, alone; side by side when both fit the memory
            alone = max(driver_s, original_s) / (SIDE_BY_SIDE_SLOWDOWN if side_by_side else 1.0)
            est_o = mesh_tets(t_orig, h * min(PACKAGE_REMEASURE))
            beside = 2 * est_o <= max_tets
            pair_s = REMEASURE_SLOWER * alone * (SIDE_BY_SIDE_SLOWDOWN if beside else 2.0)
            package = _remeasure(package, kept, t_orig=t_orig, budget=budget, runner=runner, root=root, h=h, lc=lc,
                                 max_tets=max_tets, left=left, beside=beside, pair_s=pair_s)
        if partial is not None and noise_whole is not None and (not package.get("ok") or package.get("noise")):
            package = {**partial, "whole": noise_whole}
    if not package.get("ok") or abs(float(package.get("change") or 0.0)) > budget:
        # THE PACKAGE DECIDES. The sum of the members is not a bound (KP08 measured 1.16x it, the
        # devlog), so a package that measures over the budget - or that could not be measured - keeps
        # nothing, and the part is meshed as it arrived.
        why = ("package_over_budget" if package.get("ok") else "package_not_verified")
        detail = (f"the accepted features together measured {float(package['change']):+.4%}, over the "
                  f"{budget:.2%} budget" if package.get("ok")
                  else f"the package could not be measured: {package.get('why', 'unknown')}")
        verdicts = tuple(FeatureVerdict(v.id, False, why, v.estimate, detail) if v.accepted else v
                         for v in verdicts)
        return PackageVerdict(verdicts, estimates, budget, margin, spent=0.0, estimated_change=0.0,
                              driver=driver_info, package=package)
    held_back = package.get("dropped") or {}
    if held_back:
        # members of a cluster that could not be measured, held back while the rest are kept on their own reading
        verdicts = tuple(FeatureVerdict(v.id, False, "package_not_verified", v.estimate,
                                        f"removed with the features beside it, it could not be measured: "
                                        f"{held_back[v.id]}") if v.id in held_back else v for v in verdicts)
        spent = max(0.0, spent - sum(abs(float(v.estimate or 0.0)) for v in verdicts if v.id in held_back))
    # within budget: the package's own measurement is the change it is reported as costing
    return PackageVerdict(verdicts, estimates, budget, margin, spent=spent,
                          estimated_change=float(package["change"]), driver=driver_info, package=package)


def _drive(runner, root: Path, *, h: float, lc: AnyLoadCase, max_tets: int,
           left: Callable[[], float], threads: int | None = None) -> tuple[dict, int]:
    """The driver solve of root/driver.brep in the mesher's modes in turn (MESH_MODES): (answer, mode). Every piece
    then uses the driver's mode."""
    drv: dict = {}
    mode = 0
    for mode, (ho, alg3d) in enumerate(MESH_MODES):
        if left() <= 0:
            drv = {"ok": False, "why": "out of time before the driver solve"}
            break
        spec = {"kind": DRIVER, "brep": str(root / "driver.brep"), "h": h, "ho": ho, "alg3d": alg3d,
                "lc": lc.to_dict(), "max_tets": max_tets, "work": str(root / f"driver{mode}"),
                "field": str(root / f"driver{mode}" / "field.npz")}
        drv = runner({**spec, "threads": threads} if threads else spec, left())
        if not _retry_mesh(drv):
            break
    return drv, mode


def _cut_pieces(t_orig, features: Sequence[FeatureToVerify], *, bb: Sequence[float], diag: float, h: float,
                max_tets: int, tol: float, root: Path, go_on: Callable[[], bool] = lambda: True,
                runner: Callable | None = None, left: Callable[[], float] | None = None,
                ) -> tuple[list[tuple[FeatureToVerify, tuple, Path, int]], dict[str, FeatureEstimate]]:
    """Each feature's local region cut from the trimmed original, the feature found again inside it and removed
    THERE, both written as BREPs: [(feature, region, its directory, estimated tets)], and the features that could not
    be cut, with why. Geometry only - nothing here needs the driver - so it runs while the whole-part solves do.
    `go_on()` is read before each feature; once it is false the rest are out of time, never cut.

    With a `runner` each cut is a CUT job in its child, given what `left()` says is left of the check's clock and
    killed at its end (the part goes to the child once, as BREP); without one, in this process (a test's)."""
    h_loc = h / REFINE
    cuts: list[tuple[FeatureToVerify, tuple, Path, int]] = []
    failed: dict[str, FeatureEstimate] = {}
    src: Path | None = None
    for f in features:
        if not go_on():
            failed[f.id] = FeatureEstimate(f.id, False, why="out of time before its region was cut")
            continue
        zpad = zone_pad(f.radius, diag)
        pad = max(REGION_K * f.radius, zpad + 4 * h_loc)
        region = (f.bbox[0] - pad, f.bbox[1] - pad, f.bbox[2] - pad,
                  f.bbox[3] + pad, f.bbox[4] + pad, f.bbox[5] + pad)
        if all(region[i] <= bb[i] and region[i + 3] >= bb[i + 3] for i in range(3)):
            failed[f.id] = FeatureEstimate(f.id, False, why="its region covers the whole part")
            continue
        wd = root / f.id
        if runner is None:
            tets, why = cut_region(t_orig, region, f.faces, tol, h_loc, max_tets, wd)
        else:
            if src is None:
                root.mkdir(parents=True, exist_ok=True)
                src = root / "cut_source.brep"
                write_brep(t_orig, src)
            answer = runner({"kind": CUT, "brep": str(src), "region": list(region),
                             "sigs": [g.to_dict() for g in f.faces], "tol": float(tol), "h": h_loc,
                             "max_tets": int(max_tets), "work": str(wd)},
                            max(left() if left is not None else 3600.0, 0.0))
            tets = answer.get("tets") if answer.get("ok") else None
            why = ("out of time while its region was cut" if out_of_time(answer)
                   else str(answer.get("why") or "the region cut failed"))
            if tets is not None and not ((wd / "orig.brep").is_file() and (wd / "simp.brep").is_file()):
                tets, why = None, "the region cut wrote no piece"
        if tets is None:
            failed[f.id] = FeatureEstimate(f.id, False, why=why)
            continue
        cuts.append((f, region, wd, int(tets)))
    if src is not None:
        src.unlink(missing_ok=True)
    return cuts, failed


def _wrong_way(change: float, adds: bool, budget: float) -> bool:
    """Whether a one-signed change - removals that all add material (`adds`), or all take it away - read the impossible
    way by more than PACKAGE_SIGN_TOL of the budget (adding material lowers the compliance: change <= 0)."""
    return (change if adds else -change) > PACKAGE_SIGN_TOL * budget


def _against_its_sign(package: dict, accepted: Sequence[FeatureToVerify], budget: float) -> dict:
    """The package, or - when its removals are one-signed and it measured the impossible way by more than
    PACKAGE_SIGN_TOL of the budget - the same package marked not measured, `noise` set (module docstring: W only grows
    when material is added). Adding material lowers the compliance: `change` <= 0; taking it away raises it."""
    adds = {f.adds for f in accepted}
    if not package.get("ok") or len(adds) != 1 or None in adds:
        return package
    c = float(package.get("change") or 0.0)
    if not _wrong_way(c, True in adds, budget):
        return package
    return {**package, "ok": False, "noise": True,
            "why": (f"together they measured {c:+.4%}, a change removing them cannot make: the whole-part meshes of "
                    f"this part differ by more than the reading")}


def _piece_against_its_sign(e: FeatureEstimate, adds: bool | None, budget: float) -> FeatureEstimate:
    """A feature's own estimate, or - when removing it can only move W one way (`adds`) and its piece read the other
    way by more than PACKAGE_SIGN_TOL of the budget - the same estimate NOT VERIFIED: the two pieces' meshes differ by
    more than the reading, so its size says nothing either (KFL08's fillet: its piece +0.099%, the part at h/2 and
    h/2.5 +0.033% and -0.013%)."""
    if not e.ok or e.estimate is None or adds is None:
        return e
    if (e.estimate if adds else -e.estimate) <= PACKAGE_SIGN_TOL * budget:
        return e
    return replace(e, ok=False, why=(f"its piece measured {e.estimate:+.4%}, a change removing it cannot "
                                                 f"make: the two pieces' meshes differ by more than the reading"))


def _unread_whole(package: dict) -> dict:
    """The whole-part package, marked `unread` when a mesh of it was larger than the check solves (TOO_MANY_TETS): no
    reading, so not one over the budget either - the clusters decide alone, as they do for a reading against its sign
    (_with_clusters), and nothing is kept when they cannot. The original meshes larger than its estimate on such parts,
    the estimate passing the gate (MESH_TETS_LIMIT_FACTOR): nist_ftc_06's 231k read 567k, abc_00015612_004's 410k
    627k, and 8 of the 55 clock parts (11 Dec) measured every feature and then refused the package on this alone."""
    if package.get("ok") or TOO_MANY_TETS not in str(package.get("why") or ""):
        return package
    return {**package, "unread": True}


def _with_clusters(whole: dict, local: dict) -> dict:
    """The package once the clusters are measured (PACKAGE_BY_CLUSTERS): not measured when they were not; theirs
    alone when the whole part read against its sign (`noise`) or could not be solved at all (`unread`); else both, at
    the larger reading - the whole part
    guards against a piece that reads low (KFL08's one fillet: its piece +0.099% where the part solved at a half and
    a fifth of the size read +0.033% and -0.013%), the clusters against the whole part's own mesh noise."""
    if not local.get("ok"):
        return {**local, "whole": whole}
    if whole.get("noise") or whole.get("unread"):
        return {**local, "whole": whole}
    worst = max((float(whole["change"]), float(local["change"])), key=abs)
    return {**local, "method": "clusters+whole", "change": worst, "whole": whole}


def feature_descriptors(f: FeatureToVerify, region: Sequence[float], xyz: np.ndarray, u: np.ndarray, *,
                        lc: AnyLoadCase, diag: float, w_global: float, est_tets: int) -> dict:
    """What the driver solve and the geometry say about one feature BEFORE its pieces are solved - recorded beside
    its measurement (driver `descriptors`), the data a learned ordering of the pieces is fitted on. Diagnostics only:
    nothing here decides anything.

    The driver is the SIMPLIFIED part solved whole, so near a removed feature its field is smooth: the least-squares
    displacement gradient over the driver's nodes in the feature's region is the local strain the feature sits in,
    the quantity analysis-aware defeaturing estimators read from the simplified solution."""
    lo, hi = np.asarray(region[:3], float), np.asarray(region[3:], float)
    ext = np.maximum(hi - lo, 1e-12)
    out: dict = {"kind": f.kind, "radius_rel": float(f.radius) / max(diag, 1e-12),
                 "region_rel": float(ext.max()) / max(diag, 1e-12), "est_tets": int(est_tets),
                 "n_nodes": int(len(xyz)), "adds": f.adds}
    if len(xyz) >= 4:
        a = np.hstack([xyz - xyz.mean(axis=0), np.ones((len(xyz), 1))])
        coef, *_ = np.linalg.lstsq(a, u, rcond=None)
        grad = coef[:3].T                                   # d u_i / d x_j
        eps = 0.5 * (grad + grad.T)
        strain2 = float(np.sum(eps * eps))
        out.update(strain2=strain2, grad_norm=float(np.linalg.norm(grad)),
                   energy_share=strain2 * float(np.prod(ext)) / max(abs(float(w_global)), 1e-30))
    if isinstance(lc, LoadCase):
        c = 0.5 * (lo[lc.axis] + hi[lc.axis])
        span = max(lc.hi_cut - lc.lo_cut, 1e-12)
        out["end_dist"] = float(min(c - lc.lo_cut, lc.hi_cut - c) / span)
    return out


def _regions_meet(a: Sequence[float], b: Sequence[float]) -> bool:
    """Whether two regions (boxes: lo xyz, hi xyz) overlap."""
    return all(a[i] < b[i + 3] and b[i] < a[i + 3] for i in range(3))


def _clusters(features: Sequence[FeatureToVerify], regions: Mapping[str, Sequence[float]]) -> list[list[FeatureToVerify]]:
    """The features grouped by overlapping regions (transitively), in their order: features whose regions do not
    overlap act on each other only through the whole part's field, which the driver already holds."""
    overlap = _regions_meet
    parent = {f.id: f.id for f in features}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    for i, a in enumerate(features):
        for b in features[i + 1:]:
            if overlap(regions[a.id], regions[b.id]):
                parent[find(a.id)] = find(b.id)
    groups: dict[str, list[FeatureToVerify]] = {}
    for f in features:
        groups.setdefault(find(f.id), []).append(f)
    return list(groups.values())


def _cluster_feature(n: int, members: Sequence[FeatureToVerify]) -> FeatureToVerify:
    """A cluster as one feature: every member's faces, their joint box, the largest radius (so its region holds each
    member's own)."""
    lo = [min(f.bbox[i] for f in members) for i in range(3)]
    hi = [max(f.bbox[i + 3] for f in members) for i in range(3)]
    box = (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2])
    adds = {f.adds for f in members}
    return FeatureToVerify(f"cluster{n}", "cluster", max(f.radius for f in members), box,
                           tuple(sig for f in members for sig in f.faces), adds=adds.pop() if len(adds) == 1 else None)


def _remeasure(package: dict, accepted: Sequence[FeatureToVerify], *, t_orig, budget: float, runner, root: Path,
               h: float, lc: AnyLoadCase, max_tets: int, left: Callable[[], float], beside: bool,
               pair_s: float) -> dict:
    """A package _against_its_sign marked noise, measured again at each size of PACKAGE_REMEASURE (the original and
    root/<package["brep"]>.brep, in its mode; side by side on half the threads when `beside`). Returns the package
    decided on the largest reading - ok, `remeasured` listing every reading, `first_change` the one set aside - when
    every reading is possible for its sign and they agree to PACKAGE_AGREE_TOL of the budget; else the noise package
    with the readings and why. Not started when the clock cannot hold every pair (`pair_s` each): one reading alone
    cannot show the meshes agree."""
    readings: list[dict] = []

    def unmeasured(why: str) -> dict:
        return {**package, "remeasured": readings, "why": f"{package['why']}; measured again: {why}"}

    brep = package.get("brep")
    if not brep or (package.get("ho"), package.get("alg3d")) not in MESH_MODES:
        return unmeasured("its part is not known")
    if left() < len(PACKAGE_REMEASURE) * pair_s:
        return unmeasured(f"out of time ({len(PACKAGE_REMEASURE)} x {pair_s:.0f} s needed, {max(left(), 0.0):.0f} s "
                          f"left)")
    m = MESH_MODES.index((package["ho"], package["alg3d"]))
    if not (root / "package_original.brep").exists():
        write_brep(t_orig, root / "package_original.brep")
    threads = max(1, WHOLE_THREADS // 2) if beside else None
    for n, scale in enumerate(PACKAGE_REMEASURE):
        kw: dict[str, Any] = {"h": h * scale, "lc": lc, "max_tets": max_tets, "left": left, "threads": threads,
                              "tag": f"_r{n}"}
        t0 = time.monotonic()
        if beside:
            with ThreadPoolExecutor(max_workers=2) as two:
                fo = two.submit(_solve_whole, runner, root, "package_original", m, **kw)
                fp = two.submit(_solve_whole, runner, root, str(brep), m, **kw)
                o, p = fo.result(), fp.result()
        else:
            o = _solve_whole(runner, root, "package_original", m, **kw)
            p = _solve_whole(runner, root, str(brep), m, **kw) if o.get("ok") else {}
        reading: dict[str, Any] = {"scale": scale, "seconds": round(time.monotonic() - t0, 1)}
        readings.append(reading)
        w_o, w_p = o.get("energy"), p.get("energy")
        if not (o.get("ok") and p.get("ok") and w_o and w_p):
            reading["ok"] = False
            return unmeasured(f"at {scale:g} x the size it did not solve: {o.get('why') or p.get('why') or 'no energy'}")
        c = -(float(w_p) - float(w_o)) / float(w_o)
        reading.update(ok=True, change=c, w_original=float(w_o), w_package=float(w_p))
        if _against_its_sign({"ok": True, "change": c}, accepted, budget).get("noise"):
            return unmeasured(f"at {scale:g} x the size it read {c:+.4%}, against its sign again")
    changes = [float(r["change"]) for r in readings]
    if max(changes) - min(changes) > PACKAGE_AGREE_TOL * budget:
        return unmeasured("the readings " + ", ".join(f"{c:+.4%}" for c in changes) + " disagree")
    worst = max(readings, key=lambda r: abs(float(r["change"])))
    out = {k: v for k, v in package.items() if k not in ("noise", "why")}
    return {**out, "ok": True, "change": float(worst["change"]), "first_change": package.get("change"),
            "w_original": worst["w_original"], "w_package": worst["w_package"], "reused_driver": False,
            "remeasured": readings}


def _retry_mesh(r: Mapping) -> bool:
    """A failed job that another mesher mode might answer: not one that ran out of time, and not a mesh too large
    to solve (it is as large meshed any other way)."""
    why = str(r.get("why", ""))
    return not (r.get("ok") or out_of_time(r) or "tets is more" in why
                or "no trimmed end faces" in why or why == NOT_JOINED)


def _solve_whole(runner, root: Path, name: str, m: int, *, h: float, lc: AnyLoadCase, max_tets: int,
                 left: Callable[[], float], threads: int | None = None, tag: str = "") -> dict:
    """One global solve of root/<name>.brep, loaded as the driver is, in mesher mode `m`, on `threads` solver threads
    (None: WHOLE_THREADS). `tag` keeps the work of another solve of the same part (another size) apart."""
    budget_s = left()
    if budget_s <= 0:
        return {"ok": False, "why": "out of time"}
    ho, alg3d = MESH_MODES[m]
    try:
        work = root / f"{name}{m}{tag}"
        spec = {"kind": DRIVER, "brep": str(root / f"{name}.brep"), "h": h, "ho": ho, "alg3d": alg3d,
                "lc": lc.to_dict(), "max_tets": max_tets, "work": str(work), "field": str(work / "field.npz")}
        return runner({**spec, "threads": threads} if threads else spec, budget_s)
    except Exception as exc:  # noqa: BLE001 - a runner that breaks fails the check only
        return {"ok": False, "why": type(exc).__name__}


def _solve_original(t_orig, runner, root: Path, mode: int, **kw) -> tuple[dict, int]:
    """The trimmed original, in the driver's mode or, when it does not mesh so, the next ones. (answer, mode)"""
    if not (root / "package_original.brep").exists():
        write_brep(t_orig, root / "package_original.brep")
    orig: dict = {}
    m = mode
    for m in range(mode, len(MESH_MODES)):
        orig = _solve_whole(runner, root, "package_original", m, **kw)
        if not _retry_mesh(orig):
            break
    return orig, m


def _contained(t_orig, shape, adds: bool, *, runner: Callable | None = None, left: Callable[[], float] | None = None,
               work: Path | None = None) -> str:
    """'' when `shape` holds the trimmed original (adds) or lies inside it (not adds), to CONTAIN_TOL of the
    volume between them; else why not. With a `runner` the Boolean is a CONTAIN job in its child under `work`, given
    what `left()` says is left of the check's clock and killed at its end; without one, in this process (a test's)."""
    if runner is None or work is None:
        both = common(shape, t_orig)
        if both is None:
            return "the Boolean against the original failed"
        v_o, v_g, v_c = volume(t_orig), volume(shape), volume(both)
    else:
        work.mkdir(parents=True, exist_ok=True)
        a, b = work / "shape.brep", work / "original.brep"
        try:
            write_brep(shape, a)
            write_brep(t_orig, b)
            answer = runner({"kind": CONTAIN, "a": str(a), "b": str(b), "work": str(work)},
                            max(left() if left is not None else 3600.0, 0.0))
        finally:
            for q in (a, b):
                q.unlink(missing_ok=True)
        if not answer.get("ok"):
            return ("out of time while it was compared with the original" if out_of_time(answer)
                    else str(answer.get("why") or "the Boolean against the original failed"))
        v_g, v_o, v_c = (float(answer[k]) for k in ("v_a", "v_b", "v_common"))
    outside = (v_o - v_c) if adds else (v_g - v_c)
    if outside > CONTAIN_TOL * abs(v_g - v_o) + 1e-9 * abs(v_o):
        return (f"{'removing them takes away' if adds else 'removing them adds'} {outside:.4g} of material as well"
                f" (net {v_g - v_o:+.4g})")
    return ""


def _bound_package(t_orig, t_simp, features: Sequence[FeatureToVerify], *, w_all: float, runner, root: Path, h: float,
                   mode: int, lc: AnyLoadCase, max_tets: int, tol: float, left: Callable[[], float],
                   original: tuple[dict, int] | None = None) -> dict:
    """The monotone bound (module docstring): W of the trimmed original, of the whole package (the driver's), and,
    when the removals both add and take away material, of the original with only the adding ones removed and with
    only the removing ones. Returns {ok, change, bound, w_original, w_package, adds, removes, reused_driver, ho,
    alg3d, method: "bound"} or {ok: False, why}; either carries w_original and w_original_mode once the original
    has solved, for the package check to reuse. `original` is (answer, mode) of the trimmed original already solved
    beside the driver (verify_package)."""
    kw: dict[str, Any] = {"h": h, "lc": lc, "max_tets": max_tets, "left": left}
    orig, m = original if original is not None else _solve_original(t_orig, runner, root, mode, **kw)
    w_o = orig.get("energy")
    if not orig.get("ok") or not w_o:
        return {"ok": False, "why": f"the original did not solve: {orig.get('why', 'no energy')}"}
    w_o = float(w_o)
    out: dict = {"w_original": w_o, "w_original_mode": m,
                 "original_s": float(orig.get("mesh_s") or 0.0) + float(orig.get("solve_s") or 0.0)}

    def change_of(name: str) -> float | None:
        r = _solve_whole(runner, root, name, m, **kw)
        return -(float(r["energy"]) - w_o) / w_o if r.get("ok") and r.get("energy") else None

    if m == mode:
        change: float | None = -(w_all - w_o) / w_o
    else:                                   # the driver was meshed another way: the package again, in this mode
        (root / "package.brep").write_bytes((root / "driver.brep").read_bytes())
        change = change_of("package")
    if change is None:
        return {**out, "ok": False, "why": "the package did not solve"}
    groups = {True: [f for f in features if f.adds], False: [f for f in features if not f.adds]}
    sides: dict[bool, float] = {}
    if not groups[True] or not groups[False]:
        # one-signed: the package is the bound - once the Booleans agree that it is one-signed (the labels come
        # from the recogniser's convexity, and a wrong one would make the bound no bound)
        not_one_signed = _contained(t_orig, t_simp, bool(groups[True]), runner=runner, left=left,
                                    work=root / "contain_package")
        if not_one_signed:
            return {**out, "ok": False, "why": f"the package: {not_one_signed}"}
        sides[bool(groups[True])] = change
    else:
        # a group measured is kept in `out` even when the other then fails: on its own it is a package
        # measured, and one-signed, so the check can still keep it (verify_package)
        for adds, group in groups.items():
            key = "adds" if adds else "removes"
            if left() <= 0:
                # the group's Booleans are uninterruptible kernel calls on the whole part: never started late
                return {**out, "ok": False, "why": "out of time"}
            # in a child, as the removal's own calls: the clock stops it (defeature_in_child)
            shape, why, late = defeature_in_child(t_orig, [s for f in group for s in f.faces], tol,
                                                  budget_s=left(), runner=runner, work=root / f"bound_{key}_cut")
            if shape is None:
                return {**out, "ok": False, "why": "out of time" if late else
                        f"the {key} group could not be removed together: {why}"}
            not_one_signed = _contained(t_orig, shape, adds, runner=runner, left=left,
                                        work=root / f"contain_{key}")
            if not_one_signed:
                return {**out, "ok": False, "why": f"the {key} group: {not_one_signed}"}
            name = f"bound_{key}"
            write_brep(shape, root / f"{name}.brep")
            c = change_of(name)
            if c is None:
                return {**out, "ok": False, "why": f"{name} did not solve"}
            sides[adds] = c
            out[key] = c
            out["ho"], out["alg3d"] = MESH_MODES[m]
    ho, alg3d = MESH_MODES[m]
    return {**out, "ok": True, "method": "bound", "change": change, "bound": max(abs(c) for c in sides.values()),
            "w_package": w_o * (1.0 - change), "adds": sides.get(True), "removes": sides.get(False),
            "reused_driver": m == mode, "ho": ho, "alg3d": alg3d}


def _write_package(t_orig, accepted: Sequence[FeatureToVerify], *, every: bool, root: Path, tol: float,
                   runner: Callable | None = None, left: Callable[[], float] | None = None) -> str:
    """The geometry _check_package solves, written: root/package.brep (the trimmed original with only the accepted
    features removed; not when they are every feature - the driver's part) and root/package_original.brep. '' or
    why not. With a `runner` the removal is made in a child the check's clock (`left()`) stops."""
    if not (root / "package_original.brep").exists():
        write_brep(t_orig, root / "package_original.brep")
    if every:
        return ""
    sigs = [s for f in accepted for s in f.faces]
    if runner is not None:
        package_shape, why, late = defeature_in_child(t_orig, sigs, tol, runner=runner, work=root / "package_cut",
                                                      budget_s=max(left() if left is not None else 3600.0, 0.0))
        if package_shape is None:
            return "out of time" if late else f"the accepted features could not be removed together: {why}"
    else:
        faces = find_faces(t_orig, sigs, tol)
        if faces is None:
            return "the accepted features were not found again"
        package_shape, why = defeature(t_orig, faces)
        if package_shape is None:
            return f"the accepted features could not be removed together: {why}"
    write_brep(package_shape, root / "package.brep")
    return ""


def _check_package(t_orig, accepted: Sequence[FeatureToVerify], *, every: bool, w_all: float, runner,
                   root: Path, h: float, mode: int, lc: AnyLoadCase, max_tets: int, tol: float,
                   left: Callable[[], float], known_original: tuple[float, int] | None = None,
                   written: bool = False, threads: int | None = None) -> dict:
    """The accepted features removed TOGETHER, measured: one solve of the trimmed original and, unless
    the accepted set is every feature (the driver already solved that part), one of the trimmed
    original with only the accepted ones removed - both loaded as the driver is, at the driver's size.
    When the original does not mesh in the driver's mode, both are solved again in the next modes - the
    driver's own answer is then not reused, as it was meshed the other way. `known_original` is (W, mode) of
    the original already solved (by _bound_package).
    Returns {ok, change, w_original, w_package, reused_driver, alg3d, ho, brep} (brep: the name of the package's
    part in `root`) or {ok: False, why}. `written`: root/package.brep and root/package_original.brep are already
    written (_write_package), so this touches no geometry and may run beside the thread that does; `threads` the
    solver threads of each solve (None: WHOLE_THREADS)."""
    if not written:
        why = _write_package(t_orig, accepted, every=every, root=root, tol=tol, runner=runner, left=left)
        if why:
            return {"ok": False, "why": why}
    kw: dict[str, Any] = {"h": h, "lc": lc, "max_tets": max_tets, "left": left, "threads": threads}

    def solve(name: str, m: int) -> dict:
        return _solve_whole(runner, root, name, m, **kw)

    if known_original is not None:
        w_o: Any = known_original[0]
        m = known_original[1]
    else:
        orig, m = _solve_original(t_orig, runner, root, mode, **kw)
        w_o = orig.get("energy")
        if not orig.get("ok") or not w_o:
            return {"ok": False, "why": f"the original did not solve: {orig.get('why', 'no energy')}"}
    reused = every and m == mode
    w_p: float | None
    if reused:
        w_p = w_all
    else:
        if every:                          # every feature, but the driver was meshed another way
            src = root / "driver.brep"
            (root / "package.brep").write_bytes(src.read_bytes())
        pkg = solve("package", m)
        w_p = pkg.get("energy")
        if not pkg.get("ok") or not w_p:
            return {"ok": False, "why": f"the package did not solve: {pkg.get('why', 'no energy')}"}
    ho, alg3d = MESH_MODES[m]
    return {"ok": True, "change": -(float(w_p) - float(w_o)) / float(w_o), "w_original": float(w_o),
            "w_package": float(w_p), "reused_driver": reused, "ho": ho, "alg3d": alg3d,
            "brep": "driver" if reused else "package"}


# ------------------------------------------------------------------------------------------------
# an assembly: each solid its own part
#
# THE STANDARD TEST LOAD STRAINS ONLY MATERIAL JOINED TO BOTH ITS ENDS (rigid_pieces), and the solids of an assembly
# are not joined through material: one load across the whole part tests one solid at most, and a part whose held and
# moved ends fall on different solids tests none (18 of the 114 bench parts, 11 Dec). So an assembly under the
# standard load is checked solid by solid: each solid a feature was removed from is trimmed at its own ends, held at
# one and moved at the other along its own longest axis (load_case of its own box), and judged by verify_package as
# a part of its own - its OWN budget: the 0.1% is of that solid's stiffness answer, never diluted by a stiffer
# neighbour's energy. The solids act on each other through no material, so each one's answer is its own.

#: why no feature of an assembly could be judged when its solids cannot be told apart after the removal
SOLIDS_CHANGED = "the removal changed the part's solids, so each could not be checked on its own"


@dataclass
class SolidPart:
    """One solid of an assembly as the check takes it: its place in the part's solid order, the solid, its own
    standard load case and diagonal, and (once a feature on it is to be checked) the solid prepared for that load."""
    index: int
    solid: Any
    lc: LoadCase
    diag: float
    prepared: Prepared | None = None


def solids_of(shape) -> list:
    """The solids of `shape`, in TopExp order (each once)."""
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    smap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, smap)
    return [smap.FindKey(i) for i in range(1, smap.Extent() + 1)]


def solid_parts(shape) -> list[SolidPart] | None:
    """The part's solids, each with its own standard load case (SolidPart), or None for a part of one solid (or none):
    it is checked whole, as it always was."""
    solids = solids_of(shape)
    if len(solids) < 2:
        return None
    out = []
    for i, s in enumerate(solids):
        bb = tight_bbox_of(s)
        out.append(SolidPart(i, s, load_case(bb), math.dist(bb[:3], bb[3:])))
    return out


def face_solids(shape, solids: Sequence) -> list[int]:
    """The solid each face of `shape` lies on, in recognise's face order (FeatureCandidate.faces number it from 1):
    its index in `solids`, or -1 for a face on none of them or on more than one."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.simplify.recognise import _faces
    maps = []
    for s in solids:
        fm = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(s, TopAbs_FACE, fm)
        maps.append(fm)
    out = []
    for f in _faces(shape)[0]:
        on = [i for i, fm in enumerate(maps) if fm.Contains(f)]
        out.append(on[0] if len(on) == 1 else -1)
    return out


def _sig_hits(sigs: Sequence[FaceSig], index: Sequence[tuple[FaceSig, Any]], tol: float) -> int:
    """How many of `sigs` a face of `index` matches (find_faces' test)."""
    n = 0
    for s in sigs:
        for t, _ in index:
            if (t.kind == s.kind and abs(t.area - s.area) <= 1e-5 * max(abs(s.area), 1e-12)
                    and math.dist(t.centroid, s.centroid) <= tol):
                n += 1
                break
    return n


#: how far, as a share of the original solid's diagonal, a changed solid's box may sit from its original's to be paired
#: by place
IN_PLACE_BOX_SHARE = 0.05


def _paired_in_place(parts: Sequence[SolidPart], simp: Sequence[Any]) -> dict[int, Any] | None:
    """Each part's solid by its PLACE, when the removal put solids back where they were (simplify._defeature): every
    untouched solid the same occurrence at its own place, every changed one at its original's place and no original
    occurrence at all. None when that does not hold - then the faces decide (match_solids). Exact where it holds, and
    it signs no face: among a real assembly's identical screws the faces matched two parts to one solid, and 6 of 43
    assemblies were refused as "the removal changed the part's solids" (13 Dec)."""
    from OCP.TopTools import TopTools_IndexedMapOfShape
    try:
        originals = TopTools_IndexedMapOfShape()
        for p in parts:
            originals.Add(p.solid)
        out: dict[int, Any] = {}
        for p in parts:
            if not 0 <= p.index < len(simp):
                return None
            s = simp[p.index]
            if not s.IsSame(p.solid):
                if originals.Contains(s):
                    return None
                # A CHANGED SOLID STAYS WHERE IT WAS: a removal moves a solid's box by its feature at most, where a
                # reordering (a whole-shape call that rebuilt every solid) puts another solid's box there
                b0, b1 = np.asarray(bbox_of(p.solid), dtype=float), np.asarray(bbox_of(s), dtype=float)
                if float(np.abs(b1 - b0).max()) > IN_PLACE_BOX_SHARE * max(float(np.linalg.norm(b0[3:] - b0[:3])),
                                                                         1e-12):
                    return None
            out[p.index] = s
    except Exception:  # noqa: BLE001 - a shape it cannot pair by place is paired by its faces
        return None
    return out


def match_solids(parts: Sequence[SolidPart], simplified, untouched: Mapping[int, Sequence[FaceSig]],
                 tol: float) -> dict[int, Any] | None:
    """Each of `parts`' solids as the removal left it: the simplified part's solid holding the most of its faces no
    removal touched (`untouched`, by part index), the nearest box breaking a tie. None when the simplified part has
    another number of solids, or two parts would take one solid: the removal merged, split or lost one, and no solid
    is checked against a stand-in."""
    simp = solids_of(simplified)
    if len(simp) != len(parts):
        return None
    in_place = _paired_in_place(parts, simp)
    if in_place is not None:
        return in_place
    index = [face_sigs(s) for s in simp]
    boxes = [np.asarray(bbox_of(s), dtype=float) for s in simp]
    out: dict[int, Any] = {}
    taken: set[int] = set()
    for p in parts:
        own = np.asarray(bbox_of(p.solid), dtype=float)
        sigs = untouched.get(p.index, ())
        best = max(range(len(simp)),
                   key=lambda j: (_sig_hits(sigs, index[j], tol), -float(np.abs(boxes[j] - own).max())))
        if best in taken:
            return None
        taken.add(best)
        out[p.index] = simp[best]
    return out


def _moved_copy(p: SolidPart, q: SolidPart, fp: Sequence[FeatureToVerify], fq: Sequence[FeatureToVerify],
                after: Mapping[int, Any], index: dict[int, list], tol: float) -> dict[str, str] | None:
    """When solid `q` is solid `p` moved without turning - the same load case shifted, every face of the original and
    of the simplified solid matched by kind, area and its centroid moved alike, and each of its removed features
    (`fq`) one of `p`'s (`fp`) of its kind and size, moved alike - which of `p`'s features each of `q`'s is; else None.
    Without turning only: a turned copy meets the standard load along other axes of its own, so it is checked itself.
    `index` caches face_sigs by key (2k the original, 2k + 1 the simplified solid of part k)."""
    a, b = p.lc, q.lc
    if (a.axis, a.bend_dir) != (b.axis, b.bend_dir) or abs((a.hi - a.lo) - (b.hi - b.lo)) > tol or len(fp) != len(fq):
        return None
    bp, bq = np.asarray(tight_bbox_of(p.solid), dtype=float), np.asarray(tight_bbox_of(q.solid), dtype=float)
    d = bq[:3] - bp[:3]
    if np.abs((bq[3:] - bq[:3]) - (bp[3:] - bp[:3])).max() > tol:
        return None

    def sigs(k: int, shape) -> list:
        if k not in index:
            index[k] = face_sigs(shape)
        return index[k]
    for kp, kq, sp, sq in ((2 * p.index, 2 * q.index, p.solid, q.solid),
                           (2 * p.index + 1, 2 * q.index + 1, after[p.index], after[q.index])):
        a_sigs, b_sigs = sigs(kp, sp), sigs(kq, sq)
        moved = [FaceSig(t.kind, t.area, tuple(float(v) for v in np.asarray(t.centroid) + d))  # type: ignore[arg-type]
                 for t, _ in a_sigs]
        if len(a_sigs) != len(b_sigs) or _sig_hits(moved, b_sigs, tol) != len(moved):
            return None
    out: dict[str, str] = {}
    free = list(fp)
    for f in fq:
        box = np.asarray(f.bbox, dtype=float) - np.concatenate([d, d])
        hit = next((g for g in free if g.kind == f.kind and abs(g.radius - f.radius) <= tol
                    and np.abs(np.asarray(g.bbox, dtype=float) - box).max() <= tol), None)
        if hit is None:
            return None
        free.remove(hit)
        out[f.id] = hit.id
    return out


def verify_by_solid(parts: Sequence[SolidPart], simplified, features: Sequence[FeatureToVerify], *,
                    solid_of: Mapping[str, int], untouched: Mapping[int, Sequence[FaceSig]], budget: float,
                    margin: float, deadline: float, max_tets: int,
                    verifier: Callable | None = None) -> PackageVerdict:
    """An assembly's removals judged solid by solid (the section above): each solid with a removed feature
    (`solid_of`: the feature's part index) checked by verify_package (`verifier`) as a part of its own, under its own
    load case, against its own budget, on a share of the clock by its original mesh (rolled on: a solid that finishes
    early leaves the rest more). A solid that is another moved without turning, its features removed alike, is not
    checked again: it takes that solid's verdicts (_moved_copy). One verdict for the whole part: each feature's own,
    and the budget figures of the solid that spent most of its own. `parts` carry their prepared solids (Prepared,
    made before the removal)."""
    features = list(features)
    verify = verifier or verify_package
    tol = 1e-5 * max((p.diag for p in parts), default=1.0)
    after = match_solids(parts, simplified, untouched, tol)
    if after is None:
        return _abstain(features, SOLIDS_CHANGED, budget=budget, margin=margin, driver={"by_solid": True})
    todo = [p for p in parts if any(solid_of.get(f.id) == p.index for f in features)]
    mine = {p.index: [f for f in features if solid_of.get(f.id) == p.index] for p in todo}
    # A COPY IS CHECKED ONCE: a solid that is another moved without turning, with the same features removed the same
    # way, meets the same test load and gets the same answer (_moved_copy) - abc_00018111_001's 24 identical solids
    # each had a 24th of the clock, and 18 of their features ran it out
    reps: list[SolidPart] = []
    copies: dict[int, list[tuple[SolidPart, dict[str, str]]]] = {}
    index: dict[int, list] = {}
    for q in todo:
        for p in reps:
            fmap = _moved_copy(p, q, mine[p.index], mine[q.index], after, index, tol)
            if fmap is not None:
                copies[p.index].append((q, fmap))
                break
        else:
            reps.append(q)
            copies[q.index] = []
    weight = {p.index: max(1, p.prepared.original_mesh_tets() if p.prepared is not None else 1) for p in reps}
    judged: dict[str, tuple[FeatureVerdict, FeatureEstimate]] = {}
    each: list[tuple[SolidPart, PackageVerdict]] = []
    # THE CLOCK GOES WHERE THE MESH IS OR WHERE THE FEATURES ARE, whichever asks more: a solid of a small mesh carrying
    # many features needs its pieces solved after its driver (humblebee_3in_drone at a live worker's pace, 14 Dec: a
    # solid of 6 features had 13.5 s, left all six unsolved, while later solids used a third of their shares). What a
    # solid leaves unused rolls on to the rest
    count = {p.index: len(mine[p.index]) + sum(len(mine[q.index]) for q, _ in copies[p.index]) for p in reps}
    for k, p in enumerate(reps):
        rest = sum(weight[q.index] for q in reps[k:])
        rest_n = sum(count[q.index] for q in reps[k:])
        part = max(weight[p.index] / rest, count[p.index] / rest_n if rest_n else 0.0)
        share = max(0.0, deadline - time.monotonic()) * part
        v = verify(p.solid, after[p.index], mine[p.index], budget=budget, margin=margin,
                   deadline=time.monotonic() + share, max_tets=max_tets, load=p.lc, prepared=p.prepared)
        each.append((p, v))
        for q, fmap in copies[p.index]:
            back = {pf: qf for qf, pf in fmap.items()}
            each.append((q, replace(v, verdicts=tuple(replace(x, id=back[x.id]) for x in v.verdicts),
                                    estimates=tuple(replace(e, id=back[e.id]) for e in v.estimates),
                                    driver={"copy_of": p.index})))
    for _, v in each:
        est = {e.id: e for e in v.estimates}
        for fv in v.verdicts:
            judged[fv.id] = (fv, est.get(fv.id) or FeatureEstimate(fv.id, False, why=fv.detail))
    # a feature on no single solid is never checked against one (simplify.eligible keeps such features out)
    for f in features:
        if f.id not in judged:
            why = "the feature is not on one solid of the assembly"
            judged[f.id] = (FeatureVerdict(f.id, False, "not_verified", None, why), FeatureEstimate(f.id, False, why=why))
    ran = [(p, v) for p, v in each if not v.abstained]
    whys = [v.abstained for _, v in each if v.abstained]
    # the merged verdict abstains only when every solid did, with the reason most of them gave
    abstained = "" if ran or not whys else max(set(whys), key=lambda w: (whys.count(w), -whys.index(w)))
    worst = max(ran or each, key=lambda pv: (pv[1].spent / budget if budget else 0.0, abs(pv[1].estimated_change)),
                default=None)
    solids = [{"solid": p.index, "features": [f.id for f in mine[p.index]],
               "load_case": p.lc.to_dict(), "accepted": list(v.accepted), "spent": v.spent,
               "estimated_change": v.estimated_change, "abstained": v.abstained, "driver": dict(v.driver),
               "package": dict(v.package)} for p, v in each]
    drivers = [v.driver for _, v in each]
    driver = {"by_solid": True, "solids": solids,
              # where the check's time went, summed over the solids' drivers (pipeline/simplify_result._seconds)
              "elements": sum(int(d.get("elements") or 0) for d in drivers),
              "mesh_s": sum(float(d.get("mesh_s") or 0.0) for d in drivers),
              "solve_s": (sum(float(d.get("solve_s") or 0.0) for d in drivers)
                          if any(d.get("solve_s") is not None for d in drivers) else None)}
    # the package that decided the most: one that refused its solid's features first, else the worst solid's
    refused = [v for _, v in each if any(x.reason.startswith("package_") for x in v.verdicts) and not v.accepted]
    decided = refused[0] if refused else worst[1] if worst is not None else None
    package = dict(decided.package) if decided is not None else {}
    return PackageVerdict(tuple(judged[f.id][0] for f in features), tuple(judged[f.id][1] for f in features),
                          budget, margin, spent=worst[1].spent if worst else 0.0,
                          estimated_change=worst[1].estimated_change if worst else 0.0, driver=driver,
                          abstained=abstained, package=package)


#: a piece's failure that meshing it another way cannot change: the clock (out_of_time), its size, a region with no cut
_NOT_THE_MESHER = (TOO_MANY_TETS, "no cut faces")


def _remeshable(answer: Mapping) -> bool:
    """A failed piece another mesher mode may mesh: the mesher's own failure ("PLC Error", nodes at no finite
    position, a mesh short of the part's volume) or a solver refusing its elements (a nonpositive jacobian)."""
    why = str(answer.get("why") or "")
    return not answer.get("ok") and not out_of_time(answer) and not any(w in why for w in _NOT_THE_MESHER)


#: what a 3D algorithm's failure says (gmsh): the surface mesh it was handed is not one it can fill - another
#: algorithm may; the high-order optimiser's failures (folded or lost nodes) want straight-sided elements first
_ALGORITHM_FAILED = ("PLC Error", "overlapping facets", "no tetrahedra")


def _remesh_order(answers: Sequence[Mapping], meshed_in: tuple[int, int]) -> list[tuple[int, int]]:
    """MESH_MODES in the order to try for a pair whose pieces, meshed in mode `meshed_in`, answered `answers`: a 3D
    algorithm's failure tries the modes with another algorithm first (nist_ftc_06: a Delaunay "PLC Error" again in
    straight-sided Delaunay, a round of the check's clock for nothing), any other failure the modes in their order."""
    if any(w in str(a.get("why") or "") for a in answers for w in _ALGORITHM_FAILED):
        return sorted(MESH_MODES, key=lambda m: m[1] == meshed_in[1])
    return list(MESH_MODES)


def _estimate(fid: str, po: Mapping, ps: Mapping, w_global: float) -> FeatureEstimate:
    if not po.get("ok") or not ps.get("ok"):
        return FeatureEstimate(fid, False, why=str(po.get("why") or ps.get("why") or "a piece failed"))
    wo, ws = po.get("energy"), ps.get("energy")
    if wo is None or ws is None:
        return FeatureEstimate(fid, False, why="a piece reported no energy")
    planes = sorted(set(po.get("planes") or {}) & set(ps.get("planes") or {}))
    mismatch = None
    if planes:
        fo = np.array([po["planes"][p] for p in planes], dtype=float)
        fs = np.array([ps["planes"][p] for p in planes], dtype=float)
        scale = max(float(np.linalg.norm(fo, axis=1).max()), 1e-30)
        mismatch = float(np.linalg.norm(fo - fs, axis=1).max() / scale)
    return FeatureEstimate(fid, True, estimate=-(float(ws) - float(wo)) / w_global,
                           cut_mismatch=mismatch, w_original=float(wo), w_simplified=float(ws),
                           elements=(int(po.get("elements", 0)), int(ps.get("elements", 0))))


if __name__ == "__main__":
    raise SystemExit(_child_main(sys.argv[1:]))
