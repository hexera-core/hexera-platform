# Responsibility: Defeature a CAD B-rep - fill its holes, remove its blends - keep only what a local simulation check accepts within the error budget, and write the result as a NEW STEP file - or refuse.
# Owns: which candidates an attempt may remove, the removal itself, the T0 checks (a valid closed solid, a bounded volume change), the hand-off to the T2 check, and the refusal.
# Boundaries: it writes a NEW file and never touches the input. It does not decide whether a job should be simplified, promotes nothing, uploads nothing, and does not record an attempt. The twin of cad/repair/conservative.py.
# Collaborates with: settings/cad_simplify.py (the switch and the budget), cad/simplify/recognise.py (the features), cad/simplify/verify.py (the simulation check), cad/repair/conservative.py (the unit-declaring STEP writer, reused).
"""REMOVE, MEASURE, VERIFY, KEEP WHAT PASSED.

The chosen candidates are removed in ONE BRepAlgoAPI_Defeaturing call; when that call fails as a
whole, one feature at a time on the running shape, keeping each that comes out valid. A feature is
never chosen when it is a slot end (OCCT hands a 180-degree concave round back unchanged), when it
is an inside fillet, or when it sits within the load case's trimmed end bands plus its own zone: there
its faces carry the boundary condition, and removing it changes the problem rather than the
discretisation.

AN INSIDE FILLET STAYS. Squaring one off leaves a sharp inside corner: a stress singularity in the
customer's stress analysis, which the FEA plan must refine (PLAN-fea-5, capped corners) and its AI
step treats as a stress raiser. Live on dev-raymond (30 Nov), tee_dn50_8b with 8 holes and one 4 mm
inside fillet removed planned 709k elements and built 620k cells against 371k and 323k unsimplified:
the AI step refined every remaining fillet and hole because of the new corner. The stiffness check
cannot see this - the corner barely moves stiffness.

The T0 checks run on the defeatured part before anything is solved; the T2 check
(verify.verify_package) then judges each removed feature from one driver solve. When it accepts
fewer features than were removed, the part is defeatured again from the ORIGINAL with only the
accepted ones, and that is what is written.
"""
from __future__ import annotations

import contextvars
import functools
import logging
import math
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.cad.simplify.contracts import FeatureCandidate, FeatureKind, SimplifyReport

logger = logging.getLogger(__name__)

#: Seconds of CAD_SIMPLIFY_TIMEOUT_S kept back from the verification for the rebuild, the T0
#: checks and the STEP write - the margin CAD repair keeps (conservative.DEADLINE_MARGIN_S).
DEADLINE_MARGIN_S = 5.0
#: what the attempt's clock keeps back for the staging proof that follows (pipeline/simplify_promote): the proof divides
#: what is left among its staging rungs (0.9 x left over the rungs, no floor), so a simplification that ran to the last
#: second would leave each rung too little to stage - an accepted simplification thrown away as `not_proved`
STAGING_RESERVE_S = 90.0


class SimplifyRefused(RuntimeError):
    """The simplification ran but its result may not be used.

    SEPARATE FROM A FAILURE. A refusal means something was produced and we are declining it: the
    kernel removed nothing, the result is not a valid closed solid, it moved too much material, or
    the simulation check accepted no feature. The customer's file is unharmed.
    """

    def __init__(self, message: str, *, measurements: dict | None = None) -> None:
        super().__init__(message)
        self.measurements = dict(measurements or {})


class SimplifyUnavailable(RuntimeError):
    """Simplification cannot run here at all - the switch is off, or the kernel or the solver is
    absent. OUR limitation, never a statement about the file."""


def _occ() -> None:
    try:
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised in the native tier
        raise SimplifyUnavailable(
            "the CAD kernel (OCP/OpenCASCADE) is not installed in this process") from exc


def eligible(candidates: Sequence[FeatureCandidate], lc, diag: float, *,
             max_features: int, protect: Sequence[Sequence[float]] = (),
             load_of: Callable[[FeatureCandidate], tuple[Any, float] | None] | None = None,
             priority: Mapping[str, int] | None = None,
             occupied: Mapping[str, int] | None = None,
             keep: Collection[str] | None = None,
             seats: Mapping[str, str] | None = None,
             ) -> tuple[list[FeatureCandidate], list[dict]]:
    """The candidates an attempt may remove, the costliest first, and why each other one is not. `protect` are the
    boxes of faces the customer marked: no feature within its own zone of one is removed, whatever load the check
    solves under (a marked face is a promise, kept when the marks could not make a load case). `load_of`: the load
    case and diagonal a candidate is checked under - its own solid's, in an assembly (verify.verify_by_solid) - or
    None for one on no single solid, which is not removed; `lc` and `diag` for every candidate when not given."""
    from meshpipeline.cad.simplify.verify import _boxes_touch, near_ends, zone_pad

    chosen: list[FeatureCandidate] = []
    skipped: list[dict] = []
    for c in candidates:
        own = load_of(c) if load_of is not None else (lc, diag)
        if c.kind is FeatureKind.slot_end or not c.removable:
            skipped.append({"feature": c.id, "reason": "not_removable"})
        elif occupied and c.id in occupied:
            # ANOTHER SOLID PASSES THROUGH IT (cad/simplify/occupancy): a screw's, pin's or rod's seat, not a feature
            skipped.append({"feature": c.id, "reason": "occupied"})
        elif seats and c.id in seats:
            # A FASTENER'S SEAT (cad/simplify/fasteners; owner, 13 Dec): where a real analysis holds or loads the part
            skipped.append({"feature": c.id, "reason": "fastener_seat"})
        elif keep and c.id in keep:
            # THE REVIEWER KEEPS IT (agents/simplify_review, live): functional, a seat, a passage, or not this feature
            skipped.append({"feature": c.id, "reason": "reviewer_kept"})
        elif c.kind in (FeatureKind.blend, FeatureKind.chamfer) and c.concave:
            # an inside fillet or an inside chamfer: removing either leaves a sharp inside corner
            skipped.append({"feature": c.id, "reason": "inside_corner"})
        elif own is None:
            skipped.append({"feature": c.id, "reason": "across_solids"})
        elif near_ends(c.bbox, own[0], zone_pad(c.radius, own[1])):
            skipped.append({"feature": c.id, "reason": "near_boundary_condition"})
        elif any(_boxes_touch(c.bbox, b, zone_pad(c.radius, diag)) for b in protect):
            skipped.append({"feature": c.id, "reason": "on_marked_face"})
        else:
            chosen.append(c)
    # THE ORDER THE REMOVAL AND THE CHECK REACH THEM IN, which the clock makes the order that is judged: the costliest
    # first, unless a planner placed some (agents/simplify_plan `ranks`) - those first in its order, the unnamed after
    # them in the rule order. It orders only what the rules above let through; it never adds or protects a feature
    after = len(priority or {})
    chosen.sort(key=lambda c: ((priority or {}).get(c.id, after), -c.est_surface_cells, c.id))
    for c in chosen[max(0, int(max_features)):]:
        skipped.append({"feature": c.id, "reason": "over_feature_cap"})
    return chosen[:max(0, int(max_features))], skipped


#: why a feature the removal's clock did not reach stays in the part
REMOVE_LATE_WHY = "not tried: the removal reached its time limit"
#: how far past the removal's clock a kernel call that started inside it may run before its child is killed: of the
#: 487 complex_cad parts (7 Dec) the one simplified part whose removal overran the 60 s clock took 64.8 s; the 41
#: whose calls ran on past it (65 s to over 20 minutes) never simplified
REMOVE_GRACE_S = 15.0


class _KernelChildren:
    """The removal's kernel calls in children (verify.defeature_in_child), for one simplify_step_file: the pool and its
    work directory are made at the first call - a refusal before any removal starts no child - and closed after."""

    def __init__(self) -> None:
        self._pool: Any = None          # verify.ChildPool, made at the first call
        self._root: Path | None = None
        self._n = 0

    def call(self, shape, sigs, tol: float, budget_s: float):
        import tempfile

        from meshpipeline.cad.simplify import verify as V
        if self._pool is None:
            self._pool = V.ChildPool()
            self._root = Path(tempfile.mkdtemp(prefix="simplify-remove-"))
        self._n += 1
        assert self._root is not None
        return V.defeature_in_child(shape, sigs, tol, budget_s=budget_s, runner=self._pool.run,
                                    work=self._root / f"call{self._n}")

    def trim(self, shape, lc, diag: float, budget_s: float):
        """The load case's end trim of `shape` in a child (verify.trim_in_child): (trimmed or None, why, late)."""
        import tempfile

        from meshpipeline.cad.simplify import verify as V
        if self._pool is None:
            self._pool = V.ChildPool()
            self._root = Path(tempfile.mkdtemp(prefix="simplify-remove-"))
        assert self._root is not None
        return V.trim_in_child(shape, lc, diag, runner=self._pool.run, budget_s=budget_s, work=self._root / "trim")

    def close(self) -> None:
        import shutil
        if self._pool is not None:
            self._pool.close()
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)


#: the children of the simplify_step_file running in this thread (asyncio.to_thread runs it in a copy of the context);
#: None - a direct call of remove_features, as the tests make - makes each kernel call in this process
_KERNEL: contextvars.ContextVar[_KernelChildren | None] = contextvars.ContextVar("simplify_kernel", default=None)
#: the most seconds one removal kernel call may take before its child is stopped and the feature counted as one the kernel
#: could not remove - not late (None: the removal's clock alone bounds it, as in the FEA attempt). The CFD package sets
#: it (cad/simplify/cfd_package): a good removal takes milliseconds, and pedal_driven_pump's slow ones took 52-64 s to
#: fail, spending the clock its other features needed
CALL_CAP: contextvars.ContextVar[float | None] = contextvars.ContextVar("simplify_call_cap", default=None)
#: ...plus this many seconds per face the call removes: a joint call does more work than one round alone (NIST ftc_06's
#: 23 features in one call needed more than 3 s; killed, the one-at-a-time fallback kept 15 where it kept 22)
CALL_CAP_PER_FACE_S = 0.25


def _fastener_context(shape, candidates: Sequence[FeatureCandidate], diag: float) -> tuple[dict[str, int],
                                                                                           dict[str, str]]:
    """({hole id: the solid that passes through it}, {candidate id: why it is a fastener's seat}): what a fastener
    holds (cad/simplify/occupancy, an assembly's only) and what is a fastener's seat by its own geometry
    (cad/simplify/fasteners - stepped holes and their mouth rounds on any part, bolt paths through an assembly's
    solids). Both kept (owner, 13 Dec). Total: what it cannot read is not reported."""
    from meshpipeline.cad.simplify import fasteners as F
    from meshpipeline.cad.simplify import occupancy as O
    from meshpipeline.cad.simplify import verify as V
    from meshpipeline.cad.simplify.recognise import _faces
    tol = 1e-5 * diag
    occupied: dict[str, int] = {}
    joints: dict[str, str] = {}
    try:
        faces, _ = _faces(shape)
    except Exception as exc:  # noqa: BLE001 - total
        logger.info("simplify: fasteners not read (%s)", type(exc).__name__)
        return {}, {}
    try:
        solids = V.solids_of(shape)
        if len(solids) >= 2 and any(c.kind is FeatureKind.hole for c in candidates):
            on = V.face_solids(shape, solids)
            holes = []
            for c in candidates:
                if c.kind is not FeatureKind.hole:
                    continue
                own = {on[i - 1] if 1 <= i <= len(on) else -1 for i in c.faces}
                if len(own) == 1 and -1 not in own:
                    holes.append((c.id, own.pop(), [faces[i - 1] for i in c.faces]))
            occupied = O.occupied(solids, holes, tol=tol)
            joints = O.joints(holes)
    except Exception as exc:  # noqa: BLE001 - total: an assembly it cannot read is not reported occupied
        logger.info("simplify: occupancy not read (%s)", type(exc).__name__)
    try:
        seats = F.seats(candidates, faces, joints=joints, occupied=occupied, tol=max(tol, 1e-9))
    except Exception as exc:  # noqa: BLE001 - total
        logger.info("simplify: fastener seats not read (%s)", type(exc).__name__)
        seats = {}
    return occupied, {k: v for k, v in seats.items() if k not in occupied}


def _solid_groups(shape, faces) -> list[tuple[Any, list, list]] | None:
    """The faces to remove grouped by the ONE solid each lies on, with each group's signatures as that solid gives
    them: [(solid, faces, sigs)]. None - so the whole shape is called as before - for a shape of one solid, or when a
    face lies on no solid or on several (a shared face), or cannot be signed on its own solid."""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    from meshpipeline.cad.simplify import verify as V
    solids = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    if solids.Extent() < 2:
        return None
    owners = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_FACE, TopAbs_SOLID, owners)
    groups: dict[int, list] = {}
    for f in faces:
        if not owners.Contains(f):
            return None
        anc = list(owners.FindFromKey(f))
        own = {solids.FindIndex(x) for x in anc}
        if len(own) != 1 or 0 in own:
            return None
        groups.setdefault(own.pop(), []).append(f)
    out = []
    for k, group in sorted(groups.items()):
        solid = solids.FindKey(k)
        signed = V.face_sigs(solid)
        sigs = []
        for f in group:
            sig = next((sg for sg, face in signed if face.IsSame(f)), None)
            if sig is None:
                return None
            sigs.append(sig)
        out.append((solid, group, sigs))
    return out


def _defeature(shape, faces, sigs, tol: float, deadline: float | None):
    """One removal (verify.defeature) - BY SOLID in an assembly: each solid that loses a feature is defeatured
    alone and put back where it was (BRepTools_ReShape, only that placed occurrence: a copy sharing its geometry
    elsewhere keeps its features), so a removal costs its own solid's kernel time, never the whole assembly's. Of the
    43 real assemblies of unsimplified_cad (13 Dec) 17 ran out of the 60 s removal clock on whole-shape calls.
    Every call BOUNDED when simplify_step_file runs (_defeature_one). (result or None, why)."""
    try:
        groups = _solid_groups(shape, faces) if len(faces) else None
    except Exception:  # noqa: BLE001 - a shape it cannot group is called whole, as before
        groups = None
    if groups is None:
        return _defeature_one(shape, faces, sigs, tol, deadline)
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    reshape = BRepTools_ReShape()
    reshape.ModeConsiderLocation = False     # replaces only the occurrence named (measured: copies, nesting)
    for solid, group, group_sigs in groups:
        out, why = _defeature_one(solid, group, group_sigs, tol, deadline)
        if out is None:
            return None, why
        found, ex = [], TopExp_Explorer(out, TopAbs_SOLID)
        while ex.More():
            found.append(ex.Current())
            ex.Next()
        if len(found) != 1:
            return None, f"removing it left {len(found)} solids where its solid was one"
        reshape.Replace(solid, found[0])
    return reshape.Apply(shape), ""


def _defeature_one(shape, faces, sigs, tol: float, deadline: float | None):
    """One removal kernel call (verify.defeature), BOUNDED when simplify_step_file runs: in a child killed
    REMOVE_GRACE_S past `deadline` (a call never runs on past the removal's clock), its feature then late
    (REMOVE_LATE_WHY). (result or None, why)."""
    from meshpipeline.cad.simplify.verify import defeature
    kids = _KERNEL.get()
    if kids is None:
        return defeature(shape, faces)
    left = (deadline - time.monotonic()) if deadline is not None else float(scfg.CAD_SIMPLIFY_REMOVE_S)
    budget = max(left, 0.0) + REMOVE_GRACE_S
    base = CALL_CAP.get()
    cap = None if base is None else base + CALL_CAP_PER_FACE_S * len(faces)
    capped = cap is not None and cap < budget
    out, why, stopped = kids.call(shape, sigs, tol, min(budget, cap) if capped and cap is not None else budget)
    if stopped and capped:
        return None, f"the kernel did not finish removing it within {cap:.0f} s"
    if stopped:
        logger.info("simplify: a defeaturing call ran past the removal's clock and was stopped")
        return None, REMOVE_LATE_WHY
    return out, why


def _kernel_in_children(fn):
    """simplify_step_file's removal kernel calls each in a child (_KERNEL), closed when it returns or raises."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        kids = _KernelChildren()
        token = _KERNEL.set(kids)
        try:
            return fn(*args, **kwargs)
        finally:
            _KERNEL.reset(token)
            kids.close()
    return wrapper


def _features_by_solid(shape, features: Sequence[tuple[str, Sequence]], tol: float,
                       ) -> list[tuple[int, Any, list]] | None:
    """An assembly's features by the ONE solid each lies on, in the order of each solid's first feature:
    [(the solid's index in the shape, solid, [(id, signatures)])]. None - the shape removed as one - for a shape of one solid, or when a feature is not
    found or lies on no solid or on several."""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    from meshpipeline.cad.simplify.verify import find_faces, sig_index
    solids = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    if solids.Extent() < 2:
        return None
    owners = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_FACE, TopAbs_SOLID, owners)
    index = sig_index(shape, [g for _, sigs in features for g in sigs], tol)
    groups: dict[int, list] = {}
    for fid, sigs in features:
        faces = find_faces(shape, sigs, tol, index=index)
        if faces is None:
            return None
        own: set[int] = set()
        for f in faces:
            if not owners.Contains(f):
                return None
            own |= {solids.FindIndex(x) for x in owners.FindFromKey(f)}
        if len(own) != 1 or 0 in own:
            return None
        groups.setdefault(own.pop(), []).append((fid, sigs))
    return [(k, solids.FindKey(k), feats) for k, feats in groups.items()]


def _copy_key(solid, feats: Sequence[tuple[str, Sequence]], tol: float) -> tuple | None:
    """What a solid and the features asked of it ARE, wherever it sits: its face count, volume and extents, and its
    features' faces by kind, area and place in its own box - the same for a copy moved without turning
    (verify._moved_copy's notion), so a removal that failed on one is not tried again on its copies. None when the solid
    cannot be measured."""
    from meshpipeline.cad.simplify import verify as V
    try:
        b = V.bbox_of(solid)
        q = max(float(tol), 1e-9) * 10.0

        def r(x: float) -> int:
            return int(round(float(x) / q))
        faces = sorted(tuple(sorted((g.kind, r(g.area / max(q, 1e-12)), *(r(c - b[i]) for i, c in enumerate(g.centroid)))
                                    for g in sigs)) for _, sigs in feats)
        return (V._face_count(solid), r(V.volume(solid) / max(q * q, 1e-12)),
                *(r(b[i + 3] - b[i]) for i in range(3)), tuple(faces))
    except Exception:  # noqa: BLE001 - a solid it cannot measure is tried on its own
        return None


def remove_features(shape, features: Sequence[tuple[str, Sequence]], tol: float,
                    deadline: float | None = None,
                    bounds: Mapping[str, tuple[bool | None, float | None]] | None = None,
                    memo: dict | None = None,
                    ) -> tuple[object, list[str], dict[str, str]]:
    """Remove each (id, face signatures) from `shape`. Returns (shape, removed ids, {id: why not}).

    AN ASSEMBLY'S REMOVAL IS ITS SOLIDS' REMOVALS: each solid that holds a feature is removed from on its own
    (_remove_together, its own joint call and its own one-at-a-time) on its share of the clock - its features' share
    of those still waiting, what an earlier solid left unused passed on - and put back where it was. One slow or
    failing solid costs its own features, never the others': with the cap filled by what can be checked, 9 of the
    real assemblies (13 Dec) ran a single joint call past the 60 s clock and kept nothing.

    `memo` keeps each solid's removal between calls on the same `shape`, by the solid and the features asked of it:
    the rounds of _without_new_corners put back a few features and remove the rest again, and a solid none of whose
    features was put back is the same removal - taken again with no kernel call, even past the clock."""
    try:
        split = _features_by_solid(shape, features, tol) if len(features) > 1 else None
    except Exception:  # noqa: BLE001 - a shape it cannot split is removed from as one, as before
        split = None
    if not split or len(split) < 2:
        return _remove_together(shape, features, tol, deadline=deadline, bounds=bounds)
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    reshape = BRepTools_ReShape()
    reshape.ModeConsiderLocation = False     # replaces only the occurrence named (measured: copies, nesting)
    removed: list[str] = []
    failed: dict[str, str] = {}
    waiting = sum(len(feats) for _, _, feats in split)
    copies = memo.setdefault("copies", {}) if memo is not None else {}
    for k, solid, feats in split:
        key = (k, frozenset(fid for fid, _ in feats))
        now = time.monotonic()
        twin = _copy_key(solid, feats, tol)
        if memo is not None and key in memo:
            out, done, why = memo[key]
            waiting -= len(feats)
        elif twin is not None and twin in copies:
            # A COPY OF A SOLID WHOSE REMOVAL FAILED OR RAN OUT OF TIME: the same kernel call on the same geometry -
            # pedal_driven_pump's dozen copies of one solid each spent 52-64 s failing on the same 0.19 mm round
            failed.update(dict.fromkeys((fid for fid, _ in feats), copies[twin]))
            waiting -= len(feats)
            continue
        elif deadline is not None and now >= deadline:
            failed.update(dict.fromkeys((fid for fid, _ in feats), REMOVE_LATE_WHY))
            waiting -= len(feats)
            continue
        else:
            share = None if deadline is None else now + (deadline - now) * len(feats) / waiting
            waiting -= len(feats)
            out, done, why = _remove_together(solid, feats, tol, deadline=share, bounds=bounds)
            if memo is not None and REMOVE_LATE_WHY not in why.values():
                memo[key] = (out, done, why)
            if not done and twin is not None:
                copies[twin] = (REMOVE_LATE_WHY if REMOVE_LATE_WHY in why.values()
                                else "the kernel could not remove it from a copy of this solid")
        failed.update(why)
        if not done:
            continue
        found, ex = [], TopExp_Explorer(out, TopAbs_SOLID)
        while ex.More():
            found.append(ex.Current())
            ex.Next()
        if len(found) != 1:
            failed.update(dict.fromkeys(done, f"removing it left {len(found)} solids where its solid was one"))
            continue
        reshape.Replace(solid, found[0])
        removed += done
    return (reshape.Apply(shape) if removed else shape), removed, failed


def _remove_together(shape, features: Sequence[tuple[str, Sequence]], tol: float,
                     deadline: float | None = None,
                     bounds: Mapping[str, tuple[bool | None, float | None]] | None = None,
                     ) -> tuple[object, list[str], dict[str, str]]:
    """remove_features on one shape as one: (shape, removed ids, {id: why not}).

    One call first. The kernel can report success for a set in which some features did not move,
    so afterwards each feature counts as removed only when none of its faces is still there. When that call fails,
    one at a time - each a kernel call on the whole part (10 s each on nist_ftc_07) - and none started after
    `deadline` (time.monotonic()): a feature not tried stays in the part.

    `bounds` ({id: material_bound}) are the ways each removal may move material: a result outside them is the kernel
    having done something other than remove the feature (_moved_wrong), and is not taken - together, it is tried
    one at a time; alone, the feature stays."""
    from meshpipeline.cad.simplify.verify import find_faces, sig_index

    # SIGNED WHERE THE FEATURES ARE (verify.sig_index): in an assembly, only the solids that hold them
    every_sig = [s for _, sigs in features for s in sigs]
    index = sig_index(shape, every_sig, tol)
    located = []
    failed: dict[str, str] = {}
    for fid, sigs in features:
        faces = find_faces(shape, sigs, tol, index=index)
        if faces is None:
            failed[fid] = "its faces were not found in the part"
        else:
            located.append((fid, sigs, faces))
    if not located:
        return shape, [], failed
    if deadline is not None and time.monotonic() >= deadline:
        # NO KERNEL CALL STARTS PAST THE CLOCK (TIME-6) - this joint one included, and so the redo of a partial joint
        # removal and every round that puts back corner-making features, which all come through here
        failed.update(dict.fromkeys((fid for fid, _, _ in located), REMOVE_LATE_WHY))
        return shape, [], failed

    out, why = _defeature(shape, [f for _, _, faces in located for f in faces],
                          [s for _, sigs, _ in located for s in sigs], tol, deadline)
    if out is not None:
        after = sig_index(out, every_sig, tol)
        removed = []
        for fid, sigs, _ in located:
            if any(find_faces(out, [s], tol, index=after) is not None for s in sigs):
                failed[fid] = "the kernel left it in place"
            else:
                removed.append(fid)
        if removed and len(removed) < len(located):
            # LEFT IN PLACE IS NOT UNTOUCHED: the kernel may have reshaped some of a feature it did not remove, and
            # that change would ride in `out` unmeasured. So what came off cleanly is removed again, on its own, from
            # the original - a smaller set each time, so this ends
            keep = set(removed)
            again, done, more = _remove_together(shape, [(fid, sigs) for fid, sigs, _ in located if fid in keep],
                                                 tol, deadline=deadline, bounds=bounds)
            failed.update(more)
            return again, done, failed
        wrong = _moved_wrong(shape, out, removed, bounds) if removed else ""
        if wrong and len(located) == 1:
            failed[located[0][0]] = wrong
            return shape, [], failed
        if wrong:
            # TOGETHER THEY MOVED MATERIAL NO REMOVAL OF THEM CAN: which one did it is not known, so one at a time
            for fid, _, _ in located:
                failed.pop(fid, None)
            why = wrong
        elif removed or len(located) == 1:
            return out if removed else shape, removed, failed
        else:
            # NOTHING CAME OFF TOGETHER: the kernel's output is never taken (it may have reshaped what it left), and a
            # set can fail together where its features come off one at a time - so one at a time, as for a failed call
            for fid, _, _ in located:
                failed.pop(fid, None)
            why = "it removed none of them"
    elif len(located) == 1:
        # one feature: one at a time is this same call again (about 10 s on a large part), with the same answer
        failed[located[0][0]] = why
        return shape, [], failed

    logger.info("simplify: one defeaturing call over %d features failed (%s); one at a time",
                len(located), why)
    cur, removed = shape, []
    for fid, sigs, _ in located:
        if deadline is not None and time.monotonic() >= deadline:
            failed[fid] = REMOVE_LATE_WHY
            continue
        faces = find_faces(cur, sigs, tol, index=sig_index(cur, sigs, tol))
        if faces is None:
            failed[fid] = "its faces were not found after an earlier removal"
            continue
        nxt, why_one = _defeature(cur, faces, sigs, tol, deadline)
        nxt_index = sig_index(nxt, sigs, tol) if nxt is not None else []
        if nxt is None:
            failed[fid] = why_one
        elif any(find_faces(nxt, [s], tol, index=nxt_index) is not None for s in sigs):
            # the same test as the one call's: success with the feature still there is not a removal, and its output
            # (possibly reshaped around it) is not taken
            failed[fid] = "the kernel left it in place"
        elif wrong_one := _moved_wrong(cur, nxt, [fid], bounds):
            failed[fid] = wrong_one
        else:
            cur = nxt
            removed.append(fid)
    return cur, removed, failed


#: a removal's volume change may read the wrong way by this fraction of the part's volume - the kernel's own noise
#: (a 7 mm chamfer on abc_00000056_005: -2.5e-8) - before it counts as the kernel having done something else
VOLUME_SIGN_TOL = 1e-6
#: an outside chamfer of width w gives back at most the triangular prism under it, w x area / 4 (a 45-degree bevel; any
#: other angle less): its removal may add this many times w x area. On the 487-part corpus (8 Dec) 25 chamfer removals
#: the kernel called done took material AWAY - abc_00015106_002's three-face conical chamfer 448 mm3, 2.2% of the part,
#: a free-form neighbour extended the wrong way; abc_00012095_002's 0.35 mm chamfer 2.05 mm3 against at most 0.13
CHAMFER_FILL = 0.5


def material_bound(c) -> tuple[bool | None, float | None]:
    """How removing the candidate may move material: (adds - adds_material - and the most volume it may move, or
    None when only its sign is known)."""
    most = CHAMFER_FILL * c.radius * c.area if c.kind == FeatureKind.chamfer and not c.concave else None
    return adds_material(c), most


def _changed_solids(before, after) -> tuple[list, list] | None:
    """(the solids of `before` not in `after`, the solids of `after` not in `before`) - what a removal put back solid
    by solid (_defeature) changed; everything else is the same occurrence in both. None for a shape of one solid, or
    when the solids do not pair up (a count that moved, or nothing changed)."""
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    try:
        mb, ma = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(before, TopAbs_SOLID, mb)
        TopExp.MapShapes_s(after, TopAbs_SOLID, ma)
        if mb.Extent() < 2 or mb.Extent() != ma.Extent():
            return None
        gone = [mb.FindKey(i) for i in range(1, mb.Extent() + 1) if not ma.Contains(mb.FindKey(i))]
        new = [ma.FindKey(i) for i in range(1, ma.Extent() + 1) if not mb.Contains(ma.FindKey(i))]
    except Exception:  # noqa: BLE001 - a shape it cannot pair up is judged whole
        return None
    return (gone, new) if gone and len(gone) == len(new) else None


def _changed_volume(before, after) -> tuple[float, float]:
    """(volume, change) of what a removal changed: in an assembly put back solid by solid (_defeature), only the solids
    that are not the same occurrence in both - the rest are untouched by construction - so a removal does not measure
    every solid of the assembly twice (142 volume calls, 13.6 s, on a 63-solid drone; 13 Dec). The whole shape's
    otherwise (one solid, or solids that do not pair up)."""
    from meshpipeline.cad.simplify.verify import volume
    pairs = _changed_solids(before, after)
    if pairs is not None:
        try:
            v0 = sum(volume(x) for x in pairs[0])
            return v0, sum(volume(x) for x in pairs[1]) - v0
        except Exception:  # noqa: BLE001 - measured whole, as before
            pass
    v0 = volume(before)
    return v0, volume(after) - v0


def _moved_wrong(before, after, fids: Sequence[str], bounds) -> str:
    """'' when removing `fids` from `before` to give `after` moved material as their bounds allow (or a bound is not
    known), else why not, in the words of the feature rows."""
    if not bounds or not fids or any(bounds.get(f) is None for f in fids):
        return ""
    v0, dv = _changed_volume(before, after)
    tol = VOLUME_SIGN_TOL * abs(v0)
    signs = {bounds[f][0] for f in fids}
    it = "removing it" if len(fids) == 1 else "removing them"
    if signs == {True} and dv < -tol:
        return f"{it} took material away ({dv:+.4g}), where it can only add"
    if signs == {False} and dv > tol:
        return f"{it} added material ({dv:+.4g}), where it can only take away"
    most = [bounds[f][1] for f in fids]
    if signs == {True} and all(m is not None for m in most) and dv > sum(most) + tol:
        return f"{it} moved {dv:.4g} of material, more than it holds ({sum(most):.4g})"
    return ""


def _solids_closed(shape) -> tuple[int, bool]:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    solids = 0
    e = TopExp_Explorer(shape, TopAbs_SOLID)
    while e.More():
        solids += 1
        e.Next()
    closed = True
    e = TopExp_Explorer(shape, TopAbs_SHELL)
    while e.More():
        closed = closed and bool(BRep_Tool.IsClosed_s(TopoDS.Shell_s(e.Current())))
        e.Next()
    return solids, closed


def t0_checks(before, after) -> dict:
    """T0 on a defeatured part: measured, then refused if it is not a valid closed solid with the
    same number of solids, or if it moved more material than CAD_SIMPLIFY_MAX_VOLUME_CHANGE."""
    from meshpipeline.cad.simplify.verify import is_valid, volume

    solids0, _ = _solids_closed(before)
    solids1, closed1 = _solids_closed(after)
    valid = None
    pairs = _changed_solids(before, after)
    v0 = volume(before)
    # an assembly's volume after is the one before and what the changed solids moved: the rest are the same
    # occurrences (voron_v1_printer's whole volume took 21 s, 13 Dec)
    v1 = (v0 + sum(volume(x) for x in pairs[1]) - sum(volume(x) for x in pairs[0]) if pairs is not None
          else volume(after))
    if pairs is not None:
        # AN ASSEMBLY IS JUDGED BY WHAT THE REMOVAL CHANGED: the solids it put back must be no less valid and no less
        # closed than the ones they replace - the rest are the same occurrences, and a real assembly often carries an
        # open or invalid solid it arrived with (13 Dec: 8 of 43 refused for solids the removal never touched)
        gone, new = pairs
        valid = sum(not is_valid(x) for x in new) <= sum(not is_valid(x) for x in gone)
        closed1 = sum(not _solids_closed(x)[1] for x in new) <= sum(not _solids_closed(x)[1] for x in gone)
    m: dict[str, Any] = {"volume_before": v0, "volume_after": v1,
                         "volume_change": (v1 - v0) / v0 if v0 else 0.0,
                         "solids_before": solids0, "solids_after": solids1, "closed": closed1,
                         "valid": is_valid(after) if valid is None else valid,
                         "judged": "changed solids" if pairs else "whole"}
    if not m["valid"]:
        raise SimplifyRefused("the simplified shape is not valid", measurements=m)
    if not v0 or v0 <= 0:
        # no volume to measure the change against: the cap cannot be applied, so it is not passed (`unmeasured`: the
        # part's own volume, never the simplified shape's validity - _t0_kind)
        m["unmeasured"] = True
        raise SimplifyRefused("the part's volume could not be measured, so the material moved cannot be bounded",
                              measurements=m)
    if solids1 != solids0 or solids1 == 0 or not closed1:
        raise SimplifyRefused(f"the simplified shape is not a closed solid ({solids1} solids where "
                              f"the part had {solids0}, closed={closed1})", measurements=m)
    if abs(m["volume_change"]) > scfg.CAD_SIMPLIFY_MAX_VOLUME_CHANGE:
        raise SimplifyRefused(f"the simplification changed the volume by {m['volume_change']:+.2%}, "
                              f"past the {scfg.CAD_SIMPLIFY_MAX_VOLUME_CHANGE:.0%} cap", measurements=m)
    return m


#: a stage pick is this face of the part when their areas agree to this fraction (the face map's are tessellated)
PICK_AREA_TOL = 0.02
#: ... and their centroids to this fraction of the part's diagonal
PICK_CENTROID_TOL = 0.01


#: metres per unit of the lengths a STEP reader can hand back (um, mm, cm, inch, foot, m)
_UNIT_SCALES = (1e-6, 1e-3, 1e-2, 2.54e-2, 0.3048, 1.0)
#: how far the two diagonals' ratio may sit from a unit and still be that unit: a repair may move the extent 20%
_UNIT_SNAP = 0.25


def _pick_scale(shape, picks: Mapping) -> tuple[float, float]:
    """(metres per unit of `shape`, the face map's diagonal in metres), or (0, 0) without a size to go by.

    The picks were measured on the uploaded part and `shape` may be its repair, whose extent can move (a removed fin,
    a dropped body): the ratio of the two diagonals is only a guide to the unit, which is what really separates them,
    so a ratio near a unit is that unit and a pick lands where it was made. A ratio near none keeps the ratio."""
    from meshpipeline.cad.simplify import verify as V
    # the part's real extent, as the face map measured it from its tessellation: the quick box reaches B-spline
    # control points (DN15_Stamped_Flange: 8% wide), and a scale a few percent off fails every 2% area match
    bb = V.tight_bbox_of(shape)
    diag, diag_m = math.dist(bb[:3], bb[3:]), float(picks.get("diag_m") or 0.0)
    if diag <= 0 or diag_m <= 0:
        return 0.0, 0.0
    ratio = diag_m / diag
    unit = min(_UNIT_SCALES, key=lambda u: abs(math.log(ratio / u)))
    return (unit if abs(math.log(ratio / unit)) <= math.log(1 + _UNIT_SNAP) else ratio), diag_m


def resolve_picks(shape, picks: Mapping) -> tuple[list[int], list[int], str]:
    """The stage's picks ({"held": [{id, sig}], "loaded": [...], "diag_m"}) as 1-based faces of `shape`, and why
    any could not be found. The scale between them is the unit the two diagonals agree on (_pick_scale), so it holds
    whatever unit either side reads in and a repair that moved the extent; a pick is its numbered face when that face's area and centroid agree, else the one face of the
    part that does (a repaired part numbers its faces afresh), else dropped - never guessed."""
    import re

    from meshpipeline.cad.simplify import verify as V

    sigs = [s for s, _ in V.face_sigs(shape)]
    s, diag_m = _pick_scale(shape, picks)
    if s <= 0:
        return [], [], "the marked faces came without the part's size, so they could not be matched"

    def fits(k: int, area: float, c: tuple) -> bool:
        t = sigs[k]
        return (abs(area - s * s * t.area) <= PICK_AREA_TOL * area
                and math.dist(c, tuple(s * v for v in t.centroid)) <= PICK_CENTROID_TOL * diag_m)

    names: dict[str, int] | None = None

    def named() -> dict[str, int]:
        # Part_k_Face_j -> its 1-based face, read once and only when a pick is named so ({} when it cannot be read)
        nonlocal names
        if names is None:
            try:
                from meshpipeline.cad.fea_assembly import global_face_names
                got = global_face_names(shape)
                names = {n: k for k, n in enumerate(got, start=1)} if len(got) == len(sigs) else {}
            except Exception:  # noqa: BLE001 - the whole-part search still finds a face that is the only fit
                names = {}
        return names

    def one(p) -> int | None:
        try:
            sig = p["sig"]
            area, c = float(sig["area_m2"]), tuple(float(v) for v in sig["centroid_m"])
        except (KeyError, TypeError, ValueError):
            return None
        pid = str(p.get("id") or "")
        m = re.fullmatch(r"Face_(\d+)", pid)
        # its own face first: Face_N, or a part of several solids' Part_k_Face_j (the face map's name for it, in the
        # one face order both sides number by - TopExp.MapShapes)
        own = int(m.group(1)) if m else named().get(pid, 0)
        if 1 <= own <= len(sigs) and fits(own - 1, area, c):
            return own
        hits = [k + 1 for k in range(len(sigs)) if fits(k, area, c)]
        return hits[0] if len(hits) == 1 else None

    out: dict[str, list[int]] = {}
    lost = 0
    for role in ("held", "loaded"):
        out[role] = []
        for p in list(picks.get(role) or [])[:20]:
            k = one(p) if isinstance(p, Mapping) else None
            if k is None:
                lost += 1
            elif k not in out[role]:
                out[role].append(k)
    # after renumbering a held pick and a loaded pick can land on one face: it cannot be both, so it is neither
    both = set(out["held"]) & set(out["loaded"])
    if both:
        out = {role: [k for k in out[role] if k not in both] for role in out}
    said = [f"{lost} of the marked faces could not be found on the part that was simplified" if lost else "",
            f"{len(both)} face{'s' if len(both) != 1 else ''} matched both a held and a loaded mark and "
            f"{'were' if len(both) != 1 else 'was'} used as neither" if both else ""]
    note = "; ".join(x for x in said if x)
    return out["held"], out["loaded"], note


#: why the customer's marked faces did not become the load case (the result section words each)
NOTE_PICKS_LOST, NOTE_ONE_ROLE, NOTE_NO_LOAD = "picks_lost", "one_role", "load_case_invalid"


def _lost_marks_are_the_cause(picks: Mapping, load_source: str, note_kind: str) -> bool:
    """Whether marks that could not be found are why the customer's load was not used (or, under it, the only note):
    not when they marked one role only (NOTE_ONE_ROLE is their own choice) or the faces found made no load case."""
    if load_source == "user" or not note_kind:
        return True
    if note_kind == NOTE_ONE_ROLE:
        return bool(picks.get("held")) and bool(picks.get("loaded"))  # both marked: the lost ones left one role
    return False


def pick_boxes(shape, picks: Mapping) -> tuple[list[tuple[float, ...]], int]:
    """Every pick's box on `shape` - the supports and loads marked (scaled by `diag_m`) and every face picked with a
    note (`noted`, a size asked there, scaled by the `noted_diag_m` it was read with: application/pipeline_run
    ._with_noted_faces) - from what was stored of it: the face's own box where it carries one (face_map.signature),
    else - a mark stored before - a square of its area round its centroid. Kept whether or not resolve_picks found its
    face, so a mark that could not be matched still protects the features where it was made. With how many picks no
    box could be drawn for (no size to scale by, or nothing stored of the face): the caller refuses over any."""
    out, missed = _boxes(shape, picks, ("held", "loaded"), picks.get("diag_m"), cap=MAX_MARKS)
    if picks.get("noted"):
        # no cap: every face a note asked a size for (the notes bound how many there are)
        more, more_missed = _boxes(shape, picks, ("noted",), picks.get("noted_diag_m"), cap=None)
        out, missed = out + more, missed + more_missed
    return out, missed


#: the marks a role is read to (the stage sends at most this many: application/face_pick.MAX_PICKS)
MAX_MARKS = 20


def _boxes(shape, picks: Mapping, roles: Sequence[str], diag_m, *,
           cap: int | None) -> tuple[list[tuple[float, ...]], int]:
    s, _ = _pick_scale(shape, {"diag_m": diag_m})
    if s <= 0:
        return [], sum(len(list(picks.get(role) or [])[:cap]) for role in roles)
    out: list[tuple[float, ...]] = []
    missed = 0
    for role in roles:
        for p in list(picks.get(role) or [])[:cap]:
            try:
                sig = p["sig"]
                box = sig.get("box_m")
                if isinstance(box, (list, tuple)) and len(box) == 6:
                    lo_hi = [float(v) / s for v in box]
                    if all(math.isfinite(v) for v in lo_hi) and all(lo_hi[i] <= lo_hi[i + 3] for i in range(3)):
                        out.append(tuple(lo_hi))
                        continue
                c = [float(v) / s for v in sig["centroid_m"]]
                half = math.sqrt(max(float(sig["area_m2"]), 0.0)) / s / 2.0
                if len(c) != 3 or not all(math.isfinite(v) for v in (*c, half)):
                    raise ValueError("not a place")
            except (AttributeError, KeyError, TypeError, ValueError):
                missed += 1
                continue
            out.append(tuple(c[i] - half for i in range(3)) + tuple(c[i] + half for i in range(3)))
    return out, missed


def _load_case(shape, held: Sequence[int], loaded: Sequence[int]):
    """(load case, "user" | "standard", why the customer's faces were not used or "", that reason's code or "")."""
    from meshpipeline.cad.simplify import verify as V
    if held and loaded:
        try:
            return V.user_load_case(shape, held, loaded), "user", "", ""
        except ValueError as exc:
            return V.load_case(V.tight_bbox_of(shape)), "standard", str(exc), NOTE_NO_LOAD
    if held or loaded:
        return (V.load_case(V.tight_bbox_of(shape)), "standard",
                f"only where it is {'held' if held else 'loaded'} was marked", NOTE_ONE_ROLE)
    return V.load_case(V.tight_bbox_of(shape)), "standard", "", ""


#: why a feature left out to keep the removed material under CAD_SIMPLIFY_MAX_VOLUME_CHANGE is not removed
VOLUME_CAP_WHY = "removing it with the others moves more material than the volume cap allows"


def _only_volume(exc: SimplifyRefused) -> bool:
    """Whether T0 refused a valid, closed, same-solids shape for its volume alone - the one refusal a smaller set of
    features can answer."""
    m = exc.measurements
    return (bool(m.get("valid")) and bool(m.get("closed")) and m.get("solids_after") == m.get("solids_before")
            and abs(float(m.get("volume_change") or 0.0)) > scfg.CAD_SIMPLIFY_MAX_VOLUME_CHANGE)


def _t0_kind(exc: SimplifyRefused) -> str:
    """The refusal T0 gave, as the card words it: `volume` (a smaller set can answer it), `unmeasured` (the part's own
    volume read as nothing - the cap cannot be applied) or `shape` (the simplified shape is not a valid closed solid)."""
    if exc.measurements.get("unmeasured"):
        return "unmeasured"
    return "volume" if _only_volume(exc) else "shape"


def _within_volume_cap(shape, removed: Sequence[str], sigs: dict, tol: float, t0: dict,
                       deadline: float | None = None, why_none: dict | None = None, bounds: Mapping | None = None):
    """The removed set cut down to fit the volume cap: each feature's own volume change measured on the original, the
    smallest kept while their sum stays inside the cap (one large functional bore must not sink every small fillet),
    then removed together again. (shape, kept ids, {id: why not}) or None when nothing fits - and (None, [], {id: why
    not}) when the set that fits could not be removed: the kernel's failure, never said as the volume. `why_none`, when
    given, is filled with why each feature was not kept when nothing fits: the removal's clock (REMOVE_LATE_WHY) only
    for one it left unmeasured - a feature measured over the cap is the volume, however long its measuring took."""
    from meshpipeline.cad.simplify.verify import volume

    v0 = float(t0.get("volume_before") or volume(shape))
    if v0 <= 0:
        return None
    own: dict[str, float] = {}
    why_not: dict[str, str] = {}                 # the ones not measured, and why: never "the volume cap"
    for fid in removed:
        if deadline is not None and time.monotonic() >= deadline:
            why_not[fid] = REMOVE_LATE_WHY         # not measured, so not kept: the removal's clock
            continue
        one, done, alone = remove_features(shape, [(fid, sigs[fid])], tol, deadline=deadline, bounds=bounds)
        if done:
            own[fid] = (volume(one) - v0) / v0
        else:
            why_not[fid] = alone.get(fid) or "it could not be removed on its own"
    cap = scfg.CAD_SIMPLIFY_MAX_VOLUME_CHANGE
    keep: list[str] = []
    total = 0.0
    for fid in sorted(own, key=lambda f: (abs(own[f]), f)):
        if abs(total + own[fid]) <= cap:
            keep.append(fid)
            total += own[fid]
    too_much = {fid: why_not.get(fid, VOLUME_CAP_WHY) for fid in removed if fid not in keep}
    if not keep:
        if why_none is not None:
            why_none.update(too_much)
        return None
    out, done, failed = remove_features(shape, [(fid, sigs[fid]) for fid in keep], tol, deadline=deadline,
                                        bounds=bounds)
    too_much.update(failed)
    if not done:
        return None, [], too_much
    logger.info("simplify: %d of %d removed features kept inside the %.0f%% volume cap", len(done), len(removed),
                cap * 100)
    return out, list(done), too_much


#: an edge whose faces meet within this angle of tangent is not a corner (BRepOffset_Analyse's tangency angle)
CORNER_TANGENT_DEG = 5.0
#: a removed feature's surroundings, for counting the inside corners around it: its box padded by this many radii
CORNER_PAD_RADII = 2.0


def concave_edge_points(shape) -> list[tuple[float, float, float]]:
    """The midpoint of every edge where the part's faces meet in a sharp INSIDE corner - what the FEA plan refines
    as a capped corner (PLAN-fea-5). OpenCASCADE's own classification (BRepOffset_Analyse), tangent within
    CORNER_TANGENT_DEG."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepOffset import BRepOffset_Analyse
    from OCP.ChFiDS import ChFiDS_Concave
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    analyse = BRepOffset_Analyse(shape, math.radians(CORNER_TANGENT_DEG))
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, edges)
    out = []
    for i in range(1, edges.Extent() + 1):
        e = TopoDS.Edge_s(edges.FindKey(i))
        if any(t.Type() == ChFiDS_Concave for t in analyse.Type(e)):
            c = BRepAdaptor_Curve(e)
            q = c.Value(0.5 * (c.FirstParameter() + c.LastParameter()))
            out.append((q.X(), q.Y(), q.Z()))
    return out


#: an inside-corner point after a removal farther than this many of the feature's radii from every inside-corner point
#: before it is a NEW corner (corner_making); nearer, it is an old corner the kernel split, joined or reshaped.
#: Measured (6 Dec): squaring an outside round replaces the curved inside edge where the round ended with straight
#: pieces up to 1.80 r from it (nist_ctc_05 blend53, blend55); the corners Nema-17's squared rounds make lie
#: 3.61-4.24 r from any old one
CORNER_NEW_RADII = 2.5
#: and one connected piece of inside corner longer than this many of the feature's radii, off every old one (farther
#: than a sample step), is new however near it runs to an old one - a long new corner beside an old corner. Per piece,
#: so neighbours' short reshaped ends never add up. Measured: the reshaped ends above are pieces of 1.48-1.98 r;
#: Nema-17's new corners have pieces of 3.43-3.50 r
CORNER_NEW_PIECE_RADII = 2.75
#: the most points an inside-corner edge is sampled at (concave_edge_samples): points are half the feature's radius
#: apart, so an old corner resampled lands within a quarter radius of its old points. An edge too long for that is
#: sampled more sparsely and every point of it counts as NEW (corner_making): the cap can only refuse, never pass
CORNER_MAX_SAMPLES = 20_000


def concave_edges(shape, near: Sequence[Sequence[float] | np.ndarray] | None = None) -> list[tuple[object, np.ndarray | None]]:
    """Every edge where the part's faces meet in a sharp INSIDE corner (concave_edge_points' edges), with its bounding
    box (lo..., hi...; None when OpenCASCADE gives it none) - classified once, sampled per feature after.

    `near` (boxes, lo..., hi...): in an assembly only the solids whose box meets one are classified - corner_making
    samples nothing outside them, and the classification of every edge of voron_v1_printer took 130 s (13 Dec)."""
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.cad.simplify import verify as V
    if near is not None:
        solids, ex = [], TopExp_Explorer(shape, TopAbs_SOLID)
        while ex.More():
            solids.append(ex.Current())
            ex.Next()
        if len(solids) > 1:
            boxes = [tuple(float(v) for v in b) for b in near]
            out: list[tuple[object, np.ndarray | None]] = []
            for solid in solids:
                sb = V.bbox_of(solid)
                if any(V._boxes_touch(sb, b, 0.0) for b in boxes):
                    out += _concave_edges_of(solid)
            return out
    return _concave_edges_of(shape)


def _concave_edges_of(shape) -> list[tuple[object, np.ndarray | None]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepOffset import BRepOffset_Analyse
    from OCP.ChFiDS import ChFiDS_Concave
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    analyse = BRepOffset_Analyse(shape, math.radians(CORNER_TANGENT_DEG))
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, edges)
    out: list[tuple[object, np.ndarray | None]] = []
    for i in range(1, edges.Extent() + 1):
        e = TopoDS.Edge_s(edges.FindKey(i))
        if not any(t.Type() == ChFiDS_Concave for t in analyse.Type(e)):
            continue
        box = None
        try:
            bb = Bnd_Box()
            BRepBndLib.Add_s(e, bb, False)
            box = None if bb.IsVoid() else np.asarray(bb.Get(), dtype=float)
        except Exception:  # noqa: BLE001 - an edge with no box is sampled wherever it is asked about
            box = None
        out.append((e, box))
    return out


def concave_edge_samples(edges, step: float,
                         box: Sequence[float] | np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Points about `step` apart along each of `edges` (concave_edges) whose box meets `box` (lo..., hi...; every edge
    with None), and the spacing each was sampled at: ((n, 3), (n,)). An edge the kernel cannot sample gives the middle
    of its box at an infinite spacing - new wherever it lies (corner_making) - so a failure can only refuse."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_AbscissaPoint, GCPnts_QuasiUniformAbscissa

    want = None if box is None else np.asarray(box, dtype=float)
    out: list[tuple[float, float, float]] = []
    gaps: list[float] = []
    for e, ebox in edges:
        if want is not None and ebox is not None and not (np.all(want[:3] <= ebox[3:]) and np.all(ebox[:3] <= want[3:])):
            continue
        try:
            c = BRepAdaptor_Curve(e)
            length = GCPnts_AbscissaPoint.Length_s(c)
            n = int(min(CORNER_MAX_SAMPLES, max(2, math.ceil(length / step) + 1)))
            q = GCPnts_QuasiUniformAbscissa(c, n)
            if not q.IsDone() or q.NbPoints() < 2:
                raise ValueError("not sampled")
            gap = length / (q.NbPoints() - 1)
            pts = [c.Value(q.Parameter(k)) for k in range(1, q.NbPoints() + 1)]
            out.extend((p.X(), p.Y(), p.Z()) for p in pts)
            gaps.extend([gap] * len(pts))
        except Exception:  # noqa: BLE001 - unsampled: its box's middle, new wherever it is
            if ebox is not None:
                out.append(tuple(0.5 * (ebox[:3] + ebox[3:])))
                gaps.append(math.inf)
    return np.asarray(out, dtype=float).reshape(-1, 3), np.asarray(gaps, dtype=float)


def corner_making(original, simplified, features) -> list[str]:
    """The removed features that leave a NEW sharp inside corner around them: a rounded edge squared off, or faces
    extended over a removed round until they meet (Nema-17: two convex rounds left two 127-degree inside corners).
    Each is a stress singularity in the customer's stress analysis, and the stiffness check cannot see it.

    BY WHERE THE CORNERS ARE, NOT HOW MANY (a count moved with how the kernel splits edges: an old corner cut in two
    refused a harmless removal, two pieces joined again hid a new one). EACH FEATURE BY ITS OWN SIZE: its padded box
    is sampled every half of ITS radius, so a tiny round removed beside it never changes its verdict. Inside-corner
    points after the removal in that box are new when one lies farther than CORNER_NEW_RADII of its radii from every
    inside-corner point before, or when a connected piece of them off every old one is longer than
    CORNER_NEW_PIECE_RADII of its radii. A point on an edge too long to sample finely, or one the kernel could not
    sample, counts as new."""
    feats = list(features)
    if not feats:
        return []
    from scipy.spatial import cKDTree

    boxes = np.asarray([[*f.bbox[:3], *f.bbox[3:]] for f in feats], dtype=float)

    def padded(k: int, radii: float) -> np.ndarray:
        pad = radii * float(feats[k].radius)
        return np.r_[boxes[k, :3] - pad, boxes[k, 3:] + pad]
    # only what a feature's widest box reaches is ever sampled below
    reach = [padded(k, CORNER_PAD_RADII + CORNER_NEW_RADII) for k in range(len(feats))]
    after_edges = concave_edges(simplified, near=reach)
    if not after_edges:
        return []
    before_edges = concave_edges(original, near=reach)

    making = []
    for k, f in enumerate(feats):
        r = max(float(f.radius), 1e-9)
        step = 0.5 * r
        box = padded(k, CORNER_PAD_RADII)
        after, gap = concave_edge_samples(after_edges, step, box)
        inside = np.all((after >= box[:3]) & (after <= box[3:]), axis=1)
        near, gap = after[inside], gap[inside]
        if not len(near):
            continue
        # the old corners within reach of a new point in the box: beyond CORNER_NEW_RADII the distance is "new" anyway
        before, before_gap = concave_edge_samples(before_edges, step, padded(k, CORNER_PAD_RADII + CORNER_NEW_RADII))
        before = before[np.isfinite(before_gap)]                 # an unsampled old edge locates nothing
        d = cKDTree(before).query(near)[0] if len(before) else np.full(len(near), np.inf)
        d[gap > 1.01 * step] = np.inf                             # too sparse (or unsampled) to tell old from new: new
        if np.any(d > CORNER_NEW_RADII * r) or _longest_piece(near, gap, d > step) > CORNER_NEW_PIECE_RADII * r:
            making.append(f.id)
    return making


def _longest_piece(points: np.ndarray, gap: np.ndarray, off: np.ndarray) -> float:
    """The longest run of consecutive `off` samples that join up - each within one and a half spacings of the last
    (samples come edge by edge, in order along each, so a jump is another edge or a stretch outside the box) - as its
    samples times their spacing."""
    best = run = 0.0
    for i in range(len(points)):
        if not off[i]:
            run = 0.0
            continue
        joined = i > 0 and off[i - 1] and float(np.linalg.norm(points[i] - points[i - 1])) <= 1.5 * max(gap[i], gap[i - 1])
        run = (run if joined else 0.0) + float(gap[i])
        best = max(best, run)
    return best


CORNER_WHY = "removing it leaves a sharp inside corner"
#: why a feature of an assembly stays when removing it would push material into another of its solids
OVERLAP_WHY = "removing it would push material into another solid of the part"


class Assembly:
    """An assembly's solids as the removal is checked against them (overlap_making): the parts (verify.SolidPart), the
    solid each face is on (verify.face_solids, recognise's order) and every face's signature in that order."""

    def __init__(self, parts, on_solid: Sequence[int], all_sigs: Sequence) -> None:
        self.parts, self.on_solid, self.all_sigs = list(parts), list(on_solid), list(all_sigs)


def overlap_making(assembly: Assembly, simplified, features, tol: float,
                   seen: dict | None = None, deadline: float | None = None,
                   late: list | None = None) -> list[str]:
    """The removed `features` (FeatureCandidates) of an assembly that push material into ANOTHER of its solids - a hole
    filled round the pin that sat in it. Each solid a feature came off is found again in `simplified`
    (verify.match_solids); what it gained (it, less the original solid) is met with every other original solid, and
    where the two share material, the features of that solid whose boxes reach it are named. A rounded edge's box can
    hold another solid (a hub's round round its shaft) whose filled sliver never reaches it: only material actually
    shared counts. [] when nothing is shared, or when the solids cannot be found again (the check refuses that part
    itself: verify.SOLIDS_CHANGED).

    `seen` carries each solid's answer between the rounds of _without_new_corners, by the solid and the features that
    came off it: a solid whose removal a round did not change answers as it did (each solid is removed from on its
    own: remove_features), and only the solids whose features changed are met with their neighbours again.

    ON THE REMOVAL'S CLOCK: no Boolean starts past `deadline`, and a solid not judged by then is not named but its
    features go to `late` - they stay in the part, as a feature whose kernel call the clock stopped does
    (voron0_minisb_bowden, 14 Dec: 302 s of Booleans in four calls, with no clock at all)."""
    from meshpipeline.cad.simplify import verify as V

    on = assembly.on_solid
    touched = {i for c in features for i in c.faces}
    untouched = {p.index: [assembly.all_sigs[i] for i, k in enumerate(on) if k == p.index and i + 1 not in touched]
                 for p in assembly.parts}
    after = V.match_solids(assembly.parts, simplified, untouched, tol)
    if after is None:
        return []
    by_solid: dict[int, list] = {}
    for c in features:
        where = {on[i - 1] for i in c.faces if 1 <= i <= len(on)}
        if len(where) == 1:
            by_solid.setdefault(where.pop(), []).append(c)
    making: list[str] = []
    copies: dict[int, Any] = {}       # each original solid copied once for this call's Booleans (_overlap_of)
    for p in assembly.parts:
        mine = by_solid.get(p.index)
        if not mine:
            continue
        key = (p.index, frozenset(c.id for c in mine))
        if seen is not None and key in seen:
            making += [fid for fid in seen[key] if fid not in making]
            continue
        found = (None if deadline is not None and time.monotonic() >= deadline
                 else _overlap_of(p, mine, after[p.index], assembly, tol, copies, deadline=deadline))
        if found is None:
            if late is not None:
                late += [c.id for c in mine if c.id not in late]
            continue
        if seen is not None:
            seen[key] = found
        making += [fid for fid in found if fid not in making]
    return making


def _overlap_of(p, mine: Sequence, after_solid, assembly: Assembly, tol: float, copies: dict,
                deadline: float | None = None) -> list[str] | None:
    """The features of solid `p` (`mine`) whose removal, `after_solid`, pushes material into another of the assembly's
    solids (overlap_making). ITS BOOLEANS ON COPIES: an OpenCASCADE Boolean may widen its arguments' tolerances
    (verify.prepare), and these solids are the ones the check meshes next - the removed solid itself, and the original
    solids an assembly's untouched ones share (fclib_pneumatic_cylinder, 13 Dec: one original solid read 897.64 and
    896.27 on two runs that differed only in which Booleans met it). None when `deadline` passed before every
    neighbour was met: not judged."""
    from meshpipeline.cad.simplify import verify as V

    def copy_of(q):
        if q.index not in copies:
            copies[q.index] = V._copy(q.solid)
        return copies[q.index]

    making: list[str] = []
    gained = _cut(V._copy(after_solid), copy_of(p))
    if gained is None or V.volume(gained) <= 0.0:
        return making
    # EACH PIECE GAINED ON ITS OWN: one sliver per removed feature, scattered over the solid - their one box
    # touched nearly every neighbour, and low_cost_robot_follower's removal spent 55 s of its 60 on 119 Booleans
    # of the whole gain against them (13 Dec). The same material met with the same solids, piece by piece
    for piece in _pieces_of(gained):
        pb = V.bbox_of(piece)
        for q in assembly.parts:
            if q.index == p.index or not V._boxes_touch(pb, V.bbox_of(q.solid), tol):
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return None
            shared = V.common(piece, copy_of(q))
            if shared is None or V.volume(shared) <= OVERLAP_SHARE * min(V.volume(p.solid), V.volume(q.solid)):
                continue
            sb = V.bbox_of(shared)
            near = [c.id for c in mine if V._boxes_touch(c.bbox, sb, tol)]
            making += [fid for fid in (near or [c.id for c in mine]) if fid not in making]
    return making


def _pieces_of(shape) -> list:
    """The solids of `shape` that hold material, or the shape itself when it has none (a Boolean's result may be a
    compound of solids, or one solid, or faces only)."""
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.cad.simplify import verify as V
    out, ex = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        if V.volume(ex.Current()) > 0.0:
            out.append(ex.Current())
        ex.Next()
    return out or [shape]


#: material shared with another solid below this share of the smaller of the two is the Booleans' own noise
OVERLAP_SHARE = 1e-6


def _cut(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    c = BRepAlgoAPI_Cut(a, b)
    c.Build()
    return c.Shape() if c.IsDone() else None


def _without_new_corners(shape, simplified, removed: list[str], by_id: Mapping, sigs: Mapping, tol: float,
                         failed: dict, deadline: float | None = None,
                         bounds: Mapping | None = None,
                         assembly: Assembly | None = None, memo: dict | None = None,
                         corners: bool = True) -> tuple[object, list[str]]:
    """NO NEW INSIDE CORNER, and in an `assembly` NO SOLID PUSHED INTO ANOTHER (overlap_making): the features whose
    removal does either are put back and the rest removed again from the original, until no removal does (a smaller
    set extends its faces differently, so each round is checked again). Each round puts back at least one feature, so
    it ends. Each removal again keeps to `deadline`: a feature not tried by then stays in the part as late.
    (shape, removed ids); `failed` gains why. `corners=False` keeps only the overlap rule: a sharp inside corner is a
    stress singularity, nothing to a flow mesh, whose cells the CFD gate counts instead (cad/simplify/cfd_package)."""
    seen: dict = {}                 # each solid's overlap answer, by the features that came off it (overlap_making)
    while removed:
        making = corner_making(shape, simplified, [by_id[fid] for fid in removed]) if corners else []
        why = CORNER_WHY
        late: list[str] = []        # the features of solids the clock left unjudged for overlap: back, as late
        if not making and assembly is not None:
            making, why = (overlap_making(assembly, simplified, [by_id[fid] for fid in removed], tol, seen=seen,
                                          deadline=deadline, late=late),
                           OVERLAP_WHY)
        if not making and not late:
            break
        failed.update(dict.fromkeys(making, why))
        failed.update(dict.fromkeys(late, REMOVE_LATE_WHY))
        rest = [fid for fid in removed if fid not in making and fid not in late]
        simplified, removed, refailed = (remove_features(shape, [(fid, sigs[fid]) for fid in rest], tol,
                                                         deadline=deadline, bounds=bounds, memo=memo)
                                         if rest else (shape, [], {}))
        failed.update(refailed)
    return simplified, list(removed)


def adds_material(c) -> bool | None:
    """Whether removing the candidate adds material: a hole is filled, a convex round or chamfer is squared off (True);
    a concave fillet's or chamfer's corner is cut away (False). None for anything else. The check's bound rests on it and checks
    it by Booleans (verify._bound_package)."""
    if c.kind == FeatureKind.hole:
        return True
    if c.kind in (FeatureKind.blend, FeatureKind.chamfer):
        return not c.concave
    return None


def _ran_out(verdict) -> tuple[int, str]:
    """(how many removed features the check's clock left unsolved, which whole-part solve it stopped: "driver" -
    every feature unsolved - "package" - an unmeasured package keeps nothing - or "")."""
    from meshpipeline.cad.simplify import verify as V

    if V.out_of_time(verdict.abstained or ""):
        return len(verdict.verdicts), "driver"
    unsolved = sum(1 for e in verdict.estimates if not e.ok and V.out_of_time(e.why or ""))
    package = str((verdict.package or {}).get("why") or "")
    return unsolved, ("package" if V.out_of_time(package) else "")


def _rows(chosen, skipped, failed, verdict) -> list[dict]:
    """One operation row per candidate the attempt considered: what happened to it, and why."""
    by_id = {v.id: v for v in (verdict.verdicts if verdict is not None else ())}
    est = {e.id: e for e in (verdict.estimates if verdict is not None else ())}
    rows = []
    for c in chosen:
        row = {"name": "remove_feature", "feature": c.id, "kind": c.kind.value, "radius": c.radius,
               "est_surface_cells": c.est_surface_cells}
        if c.id in failed:
            row.update(status="not_removed", mutated=False, reason=failed[c.id])
        elif c.id in by_id:
            v = by_id[c.id]
            e = est.get(c.id)
            row.update(status="kept" if v.accepted else "rejected", mutated=v.accepted,
                       reason=v.reason, estimate=v.estimate,
                       cut_mismatch=e.cut_mismatch if e else None, detail=v.detail or (e.why if e else ""))
        else:
            row.update(status="not_verified", mutated=False, reason="not_verified")
        rows.append(row)
    rows += [{"name": "remove_feature", "feature": s["feature"], "status": "skipped",
              "mutated": False, "reason": s["reason"]} for s in skipped]
    return rows


def _prepare_solids(parts, chosen: list, skipped: list[dict], solid_of: Mapping[str, int], *, kids, deadline: float,
                    measurements: dict, cap: int | None = None) -> list:
    """An assembly's solids that carry a chosen feature, each trimmed for its own load case and measured
    (verify.prepare, into its SolidPart) and gated on its size (verify.too_large_to_check), as a part of one solid is.
    A solid that cannot be trimmed in time or is too large to check keeps its features (skipped, `check_trim` or
    `too_large`); the chosen features left are returned, and the part is refused - with the first solid's reason -
    when none is. The trims share one TRIM_TIMEOUT_S, as the whole part's one trim had it.

    THE CAP COUNTS ONLY WHAT CAN BE CHECKED: `chosen` in the order the check reaches them, each solid prepared when
    its first feature comes up, and the first `cap` features on solids that can be checked are returned - the rest
    skipped `over_feature_cap`, their solids never prepared. framework13_display (13 Dec) gave 22 of its 24 places to
    features of a solid too large to check, and turned 170 others away over the cap."""
    from meshpipeline.cad.simplify import verify as V

    by_index = {p.index: p for p in parts}
    trim_end = min(deadline, time.monotonic() + V.TRIM_TIMEOUT_S)
    state: dict[int, str | None] = {}          # each solid reached: None when it can be checked, else why not
    first: tuple[str, str] | None = None
    kept: list = []
    reached: list = []
    room = len(chosen) if cap is None else max(0, int(cap))
    for c in chosen:
        if len(kept) >= room:
            skipped.append({"feature": c.id, "reason": "over_feature_cap"})
            continue
        k = solid_of.get(c.id, -1)
        if k not in state:
            state[k] = None
            p = by_index.get(k)
            if p is not None and time.monotonic() >= trim_end:
                # THE SOLIDS ARE PREPARED ON THE TRIMS' CLOCK: none started past it, its features kept as late - the
                # cap walks every eligible feature, and voron_v1_printer's 1,412 measured solids past the bench's 40
                # minutes (13 Dec)
                state[k] = "check_trim"
                first = first or (V.TRIM_LATE_WHY, "check_trim")
            elif p is not None:
                trimmed = None
                # TOO LARGE BEFORE ITS TRIM: the trims share one clock, never spent on a solid that cannot be checked
                try:
                    too_large = V.too_large_untrimmed(p.solid, p.lc, int(scfg.CAD_SIMPLIFY_MAX_SOLVE_TETS))
                except Exception:  # noqa: BLE001 - a solid it cannot measure untrimmed is trimmed and measured as before
                    too_large = ""
                if too_large:
                    state[k] = "too_large"
                    first = first or (too_large, "too_large")
                elif kids is not None:
                    trimmed, why, late = kids.trim(p.solid, p.lc, p.diag, max(0.0, trim_end - time.monotonic()))
                    if trimmed is None:
                        state[k] = "check_trim"
                        first = first or (why if late else f"the part could not be trimmed for the test load: {why}",
                                          "check_trim")
                if state[k] is None:
                    try:
                        p.prepared = V.prepare(p.solid, p.lc, trimmed=trimmed)
                    except Exception as exc:  # noqa: BLE001 - ONE SOLID the kernel cannot measure keeps its features, never the part's end
                        logger.warning("simplify: solid %d could not be measured for the check (%s) - its features "
                                       "stay", p.index, type(exc).__name__)
                        state[k] = "check_prepare"
                        first = first or (f"the part could not be measured for the check: {type(exc).__name__}",
                                          "check_prepare")
                if state[k] is None:
                    too_large = V.too_large_to_check(p.solid, p.lc, int(scfg.CAD_SIMPLIFY_MAX_SOLVE_TETS),
                                                     prepared=p.prepared)
                    if too_large:
                        p.prepared = None
                        state[k] = "too_large"
                        first = first or (too_large, "too_large")
        reached.append(c)
        if state[k] is None:
            kept.append(c)
        else:
            skipped.append({"feature": c.id, "reason": state[k]})
    measurements["solids"] = [{"solid": p.index, "load_case": p.lc.to_dict(), "diagonal": p.diag,
                               "features": [c.id for c in reached if solid_of.get(c.id) == p.index],
                               **({"refused": state[p.index]} if state[p.index] else {})}
                              for p in parts if p.index in state]
    if not kept:
        why, kind = first or ("no solid of the part could be checked", "too_large")
        measurements["operations"] = _rows([], skipped, {}, None)
        measurements["refusal"] = kind
        raise SimplifyRefused(why, measurements=measurements)
    return kept


@_kernel_in_children
def simplify_step_file(source: Path, destination: Path, *, feature_ids: Sequence[str] | None = None,
                       verifier: Callable | None = None, held_faces: Sequence[int] = (),
                       loaded_faces: Sequence[int] = (), picks: Mapping | None = None,
                       started_at: float | None = None, priority: Mapping[str, int] | None = None,
                       keep: Collection[str] | None = None) -> SimplifyReport:
    """Simplify `source` into `destination`, or refuse. The input is never modified. `priority`: a planner's places
    for some candidates (eligible), the order the removal and the check reach them in; None keeps the rule order.

    Raises SimplifyUnavailable when simplification is switched off or the kernel or the solver is
    missing, and SimplifyRefused when nothing could be kept - the two are not the same answer and
    must not be reported as one. `verifier` replaces verify.verify_package (tests). `held_faces` and
    `loaded_faces` are the faces the customer named (1-based, the part's TopExp order, as the face map numbers
    them): the check solves under them and never removes a feature on or next to them; with either empty, or
    one that is not a face of this part, it uses the standard test load and says so. `picks` names them the
    way the stage does instead (application/geometry_confirmation.confirmed_simplify_choice), resolved against
    this part by resolve_picks."""
    if not scfg.CAD_SIMPLIFY_ENABLED:
        # REFUSED BEFORE ANY KERNEL CALL. A deployment that has not opted in cannot defeature a
        # customer's CAD by any path through this module.
        raise SimplifyUnavailable(
            "CAD simplification is switched off in this deployment (CAD_SIMPLIFY_ENABLED)")
    if picks and picks.get("noted_lost"):
        # A FACE PICKED IN THE NOTES COULD NOT BE PLACED (application/pipeline_run._with_noted_faces): its features
        # cannot be kept by a box nobody can draw, and a face asked to be meshed finely is never removed first - so
        # nothing is, before any kernel call
        # (`noted_unread`: the store could not give the picks at all - said as that, never as a face not found)
        unread = bool(picks.get("noted_unread"))
        raise SimplifyRefused("the faces picked in the notes could not be read" if unread
                              else "a face picked in the notes could not be placed on the part",
                              measurements={"refusal": "noted_unread" if unread else "noted_lost"})
    # THE ONE ABSOLUTE DEADLINE, from the attempt node's own start (`started_at`, its monotonic clock - the same
    # process): a thread that started late (a busy pool) never spends the staging proof's reserve; at entry when not
    # given. Every solve below spends a slice of this.
    # (a quarter of a short clock at most: a deployment that sets one still gets a removal and a check)
    timeout = float(scfg.CAD_SIMPLIFY_TIMEOUT_S)
    began = time.monotonic() if started_at is None else min(float(started_at), time.monotonic())
    deadline = began + timeout - DEADLINE_MARGIN_S - min(STAGING_RESERVE_S, 0.25 * timeout)
    _occ()
    src, dest = Path(source), Path(destination)
    if src.resolve() == dest.resolve():
        raise SimplifyUnavailable("simplification writes a new file; it never overwrites the input")

    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify import verify as V
    from meshpipeline.cad.simplify.recognise import recognise

    if verifier is None and (missing := V.tools_available()):
        # THE CHECK'S TOOLS, before any kernel call: a host without them would otherwise spend the removal's minutes
        # to be told at the check what was known at entry
        raise SimplifyUnavailable(f"the simulation check cannot run here: {missing}")
    shape = _read_shape(src)
    candidates, diag = recognise(shape)
    if feature_ids is not None:
        wanted = set(feature_ids)
        candidates = [c for c in candidates if c.id in wanted]
    pick_protect: list[tuple[float, ...]] = []
    if picks:
        pick_protect, unplaced = pick_boxes(shape, picks)
        if unplaced:
            # A MARK NO BOX CAN BE DRAWN FOR protects nothing - stored without the part's size (a confirmation from
            # before it was kept) or without its face - and a marked face is never simplified unprotected: refused, as
            # a noted face that cannot be placed is, before any removal
            raise SimplifyRefused(f"{unplaced} of the faces marked or picked could not be placed on the part",
                                  measurements={"refusal": "marks_unplaced"})
    pick_note = ""
    if picks and (picks.get("held") or picks.get("loaded")) and not (held_faces or loaded_faces):
        held_faces, loaded_faces, pick_note = resolve_picks(shape, picks)
    lc, load_source, load_note, note_kind = _load_case(shape, held_faces, loaded_faces)
    marks_lost = bool(pick_note)
    if pick_note and _lost_marks_are_the_cause(picks or {}, load_source, note_kind):
        # faces that were lost are the cause when the load fell back; under the customer's own load, a note
        load_note, note_kind = pick_note, NOTE_PICKS_LOST
    elif pick_note:
        # the fallback has its own cause (one role marked, or no load could be made): it stays the reason given, and
        # the lost marks are said beside it
        load_note = f"{load_note}; {pick_note}"
    # THE MARKED FACES ARE KEPT under any load: under the customer's own, near_ends keeps them; when their marks fell
    # back to the standard load (one role, or no load case could be made of them), they are protected here
    marked = list(held_faces) + list(loaded_faces)
    face_boxes = [V.bbox_of(f) for _, f in V.face_sigs(shape)] if marked and load_source != "user" else []
    protect: list[Sequence[float]] = [face_boxes[i - 1] for i in marked if 1 <= i <= len(face_boxes)]
    # and every mark where it was made, found or not: a lost one still keeps the features beside it
    protect += pick_protect
    # AN ASSEMBLY UNDER THE STANDARD LOAD IS CHECKED SOLID BY SOLID (verify.verify_by_solid): each feature under its own
    # solid's load case - its end bands are that solid's - and none whose faces lie on more than one solid
    parts = V.solid_parts(shape) if load_source != "user" else None
    solid_of: dict[str, int] = {}
    on_solid: list[int] = []
    load_of = None
    if parts is not None:
        on_solid = V.face_solids(shape, [p.solid for p in parts])
        for c in candidates:
            where = {on_solid[i - 1] if 1 <= i <= len(on_solid) else -1 for i in c.faces}
            solid_of[c.id] = where.pop() if len(where) == 1 else -1
        by_index = {p.index: p for p in parts}

        def load_of(c):
            p = by_index.get(solid_of.get(c.id, -1))
            return (p.lc, p.diag) if p is not None else None
    occupied, seats = _fastener_context(shape, candidates, diag)
    # an assembly's cap is applied as its solids are prepared (_prepare_solids): a feature on a solid the check cannot
    # reach takes no place in it
    cap = int(scfg.CAD_SIMPLIFY_MAX_FEATURES)
    chosen, skipped = eligible(candidates, lc, diag, max_features=cap if parts is None else len(candidates),
                               protect=protect, load_of=load_of, priority=priority, occupied=occupied, keep=keep,
                               seats=seats)
    measurements: dict = {"diagonal": diag, "load_case": lc.to_dict(), "load_source": load_source,
                          "budget": scfg.CAD_SIMPLIFY_BUDGET, "screen_margin": scfg.CAD_SIMPLIFY_SCREEN_MARGIN}
    if occupied:
        measurements["occupied"] = dict(occupied)
    if seats:
        measurements["fastener_seats"] = dict(seats)
    if load_note:
        measurements["load_note"] = load_note
        measurements["load_note_kind"] = note_kind
        if marks_lost and note_kind != NOTE_PICKS_LOST:
            measurements["marks_lost"] = True
    if not chosen:
        measurements["operations"] = _rows([], skipped, {}, None)
        measurements["refusal"] = "no_candidates"
        raise SimplifyRefused("no candidate feature may be removed from this part", measurements=measurements)
    # A PART THE CHECK CAN NEVER SOLVE IS REFUSED BEFORE ANY REMOVAL (verify.too_large_to_check): the removal's own
    # clock would otherwise be spent first. Geometry only, so it holds whatever check is plugged in
    # ITS END TRIM IS A BOOLEAN OF THE WHOLE PART, made in a child when the kernel runs in children: abc_00016055_000's
    # ran 15 minutes before the part was refused as too large (8 Dec)
    kids = _KERNEL.get()
    prepared = None
    if parts is not None:
        # each solid a feature is on, trimmed and measured as the whole part is below: a solid that cannot be keeps its
        # features, and the part is refused only when no solid can be checked
        chosen = _prepare_solids(parts, chosen, skipped, solid_of, kids=kids, deadline=deadline,
                                 measurements=measurements, cap=cap)
    else:
        trimmed = None
        if kids is not None:
            trimmed, why, late = kids.trim(shape, lc, diag,
                                           max(0.0, min(V.TRIM_TIMEOUT_S, deadline - time.monotonic())))
            if trimmed is None:
                measurements["operations"] = _rows(chosen, skipped, {}, None)
                measurements["refusal"] = "check_trim"
                raise SimplifyRefused(why if late else f"the part could not be trimmed for the test load: {why}",
                                      measurements=measurements)
        # THE ORIGINAL MEASURED ONCE (verify.prepare): this gate and the check read the same trimmed copy and wall
        prepared = V.prepare(shape, lc, trimmed=trimmed)
        too_large = V.too_large_to_check(shape, lc, int(scfg.CAD_SIMPLIFY_MAX_SOLVE_TETS), prepared=prepared)
        if too_large:
            measurements["operations"] = _rows(chosen, skipped, {}, None)
            measurements["refusal"] = "too_large"
            raise SimplifyRefused(too_large, measurements=measurements)

    # each feature's faces by what they ARE (FeatureCandidate.faces are 1-based in TopExp order,
    # the order face_sigs walks), so they can be found again in a region or a rebuilt part
    all_sigs = [s for s, _ in V.face_sigs(shape)]
    sigs = {c.id: tuple(all_sigs[i - 1] for i in c.faces) for c in chosen}
    tol = 1e-5 * diag

    # THE REMOVAL'S OWN CLOCK (CAD_SIMPLIFY_REMOVE_S): no kernel call starts after it, and one running is stopped
    # REMOVE_GRACE_S past it (its child killed: _defeature)
    t_remove = time.monotonic()
    removal_deadline = min(deadline, t_remove + float(scfg.CAD_SIMPLIFY_REMOVE_S))
    bounds = {c.id: material_bound(c) for c in chosen}
    memo: dict = {}                 # each solid's removal, kept for the rounds that follow (remove_features)
    simplified, removed, failed = remove_features(shape, [(c.id, sigs[c.id]) for c in chosen], tol,
                                                  deadline=removal_deadline, bounds=bounds, memo=memo)
    # where the attempt's time went, for the run's record (pipeline/simplify_result: `seconds`)
    measurements["seconds"] = {"remove": round(time.monotonic() - t_remove, 1)}
    by_cid = {c.id: c for c in chosen}
    assembly = Assembly(parts, on_solid, all_sigs) if parts is not None else None
    simplified, removed = _without_new_corners(shape, simplified, removed, by_cid, sigs, tol, failed,
                                               deadline=removal_deadline, bounds=bounds, assembly=assembly,
                                               memo=memo)
    if not removed:
        measurements["operations"] = _rows(chosen, skipped, failed, None)
        corner = CORNER_WHY
        late = sum(1 for w in failed.values() if w == REMOVE_LATE_WHY)
        if late:
            measurements["remove_out_of_time"] = late
            measurements["remove_s"] = float(scfg.CAD_SIMPLIFY_REMOVE_S)
        # THE CORNERS ARE THE CAUSE when every failure is one, or a corner and the rest late: the late ones came off
        # in the first removal and were only put back for the redo the corners forced, which started past the clock
        whys = set(failed.values())
        corners = bool(failed) and corner in whys and whys <= {corner, REMOVE_LATE_WHY}
        # EVERY REMOVAL PUSHED INTO ANOTHER SOLID (an assembly: overlap_making), alone or beside the corners
        overlaps = bool(failed) and OVERLAP_WHY in whys and whys <= {OVERLAP_WHY, corner}
        why = ("every removal would push material into another solid of the part, or leave a sharp inside corner"
               if overlaps and corner in whys
               else "every removal would push material into another solid of the part" if overlaps
               else "every removal would leave a sharp inside corner" if corners and whys == {corner}
               else "removing some would leave a sharp inside corner, and the rest could not be removed again within "
                    f"the {scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit" if corners
               else f"the features could not be removed within the {scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit"
               if late else "the kernel removed none of the chosen features")
        measurements["refusal"] = ("overlap" if overlaps else "inside_corner" if corners else "late" if late
                                   else "removal_failed")
        raise SimplifyRefused(why, measurements=measurements)
    try:
        measurements["t0"] = t0_checks(shape, simplified)
    except SimplifyRefused as exc:
        # THE TRIM'S OWN SLICE of the removal clock, inside the attempt's: the first removal may have spent all of its
        # own (one kernel call per feature when the joint call fails), and a smaller set must still be tried
        trim_deadline = min(deadline, time.monotonic() + float(scfg.CAD_SIMPLIFY_REMOVE_S))
        why_none: dict[str, str] = {}
        trimmed = (_within_volume_cap(shape, removed, sigs, tol, exc.measurements, deadline=trim_deadline,
                                      why_none=why_none, bounds=bounds)
                   if _only_volume(exc) else None)
        if trimmed is None:
            # ...and when its clock, not the volume, stopped it - a feature left unmeasured - the refusal says so:
            # never "too much volume". One measured over the cap is the volume, however late its measuring ended
            failed.update(why_none)
            late = sum(1 for w in why_none.values() if w == REMOVE_LATE_WHY)
            measurements.update(t0=exc.measurements, operations=_rows(chosen, skipped, failed, None),
                                refusal="late" if late else _t0_kind(exc))
            if late:
                measurements.update(remove_out_of_time=late, remove_s=float(scfg.CAD_SIMPLIFY_REMOVE_S))
                raise SimplifyRefused(f"the features that fit the volume cap could not be removed within the "
                                      f"{scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit",
                                      measurements=measurements) from None
            raise SimplifyRefused(str(exc), measurements=measurements) from None
        simplified, removed, too_much = trimmed
        failed.update(too_much)
        if simplified is None:
            # THE SET THAT FITS COULD NOT BE REMOVED: the kernel's failure (or the trim's clock), never "too much volume"
            measurements.update(t0=exc.measurements, operations=_rows(chosen, skipped, failed, None))
            if time.monotonic() >= trim_deadline:
                measurements.update(refusal="late", remove_out_of_time=len(too_much),
                                    remove_s=float(scfg.CAD_SIMPLIFY_REMOVE_S))
                raise SimplifyRefused(f"the features that fit the volume cap could not be removed within the "
                                      f"{scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit",
                                      measurements=measurements) from None
            measurements["refusal"] = "removal_failed"
            raise SimplifyRefused("the features that fit the volume cap could not be removed",
                                  measurements=measurements) from None
        # the cut-down set was removed again from the original: its own corners are checked
        simplified, removed = _without_new_corners(shape, simplified, removed, by_cid, sigs, tol, failed,
                                                   deadline=trim_deadline, bounds=bounds, assembly=assembly)
        if not removed:
            measurements["operations"] = _rows(chosen, skipped, failed, None)
            if time.monotonic() >= trim_deadline:
                measurements.update(refusal="late", remove_out_of_time=len(trimmed[1]),
                                    remove_s=float(scfg.CAD_SIMPLIFY_REMOVE_S))
                raise SimplifyRefused(f"the features that fit the volume cap could not be removed within the "
                                      f"{scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit", measurements=measurements)
            measurements["refusal"] = "inside_corner"
            raise SimplifyRefused("every removal inside the volume cap would leave a sharp inside corner",
                                  measurements=measurements)
        try:
            measurements["t0"] = t0_checks(shape, simplified)
        except SimplifyRefused as again:
            measurements.update(t0=again.measurements, operations=_rows(chosen, skipped, failed, None),
                                refusal=_t0_kind(again))
            raise SimplifyRefused(str(again), measurements=measurements) from None

    by_id = {c.id: c for c in chosen}
    to_verify = [V.FeatureToVerify(fid, by_id[fid].kind.value, by_id[fid].radius, by_id[fid].bbox, sigs[fid],
                                   adds=adds_material(by_id[fid])) for fid in removed]
    verify = verifier or V.verify_package
    # THE CHECK'S OWN CLOCK (CAD_SIMPLIFY_CHECK_S), started here: a feature not verified by then stays in the part -
    # longer under the customer's own supports and loads (CAD_SIMPLIFY_CHECK_MARKED_S says why)
    check_s = float(scfg.CAD_SIMPLIFY_CHECK_MARKED_S if load_source == "user" else scfg.CAD_SIMPLIFY_CHECK_S)
    t_check = time.monotonic()
    check_deadline = min(deadline, t_check + check_s)
    measurements["check_s"] = check_s
    try:
        if parts is not None:
            # each solid's faces no removal touched, to find it again among the simplified part's solids
            touched = {i for fid in removed for i in by_id[fid].faces}
            untouched = {p.index: [all_sigs[i] for i, k in enumerate(on_solid) if k == p.index and i + 1 not in touched]
                         for p in parts}
            verdict = V.verify_by_solid(parts, simplified, to_verify, solid_of=solid_of, untouched=untouched,
                                        budget=float(scfg.CAD_SIMPLIFY_BUDGET),
                                        margin=float(scfg.CAD_SIMPLIFY_SCREEN_MARGIN), deadline=check_deadline,
                                        max_tets=int(scfg.CAD_SIMPLIFY_MAX_SOLVE_TETS), verifier=verify)
        else:
            verdict = verify(shape, simplified, to_verify, budget=float(scfg.CAD_SIMPLIFY_BUDGET),
                             margin=float(scfg.CAD_SIMPLIFY_SCREEN_MARGIN), deadline=check_deadline,
                             max_tets=int(scfg.CAD_SIMPLIFY_MAX_SOLVE_TETS), load=lc, prepared=prepared)
    except V.VerifyUnavailable as exc:
        raise SimplifyUnavailable(f"the simulation check cannot run here: {exc}") from exc
    measurements["verification"] = verdict.to_dict()
    measurements["operations"] = _rows(chosen, skipped, failed, verdict)
    measurements.setdefault("seconds", {})["check"] = round(time.monotonic() - t_check, 1)
    unsolved, stopped = _ran_out(verdict)
    if unsolved:
        measurements["check_out_of_time"] = unsolved
    if stopped:
        measurements["check_stopped"] = stopped
    accepted = list(verdict.accepted)
    if not accepted:
        why = (f"the simulation check could not verify the removals within its {check_s:.0f} s limit"
               if stopped or unsolved == len(to_verify)
               else verdict.abstained or "the simulation check accepted no removed feature within the budget")
        raise SimplifyRefused(why, measurements=measurements)

    if set(accepted) != set(removed):
        # KEEP ONLY WHAT PASSED: rebuilt from the ORIGINAL, so a rejected feature is not left half
        # removed by a shape that was defeatured with it
        # ...on a removal slice of its own inside the attempt's deadline: the check may have spent its whole clock
        rebuild_deadline = min(deadline, time.monotonic() + float(scfg.CAD_SIMPLIFY_REMOVE_S))
        # an assembly's solids whose accepted features are those that came off them are not removed from again: the
        # memo holds that very removal, from the same original (remove_features)
        simplified, rebuilt, refailed = remove_features(shape, [(fid, sigs[fid]) for fid in accepted], tol,
                                                        deadline=rebuild_deadline, bounds=bounds, memo=memo)
        if set(rebuilt) != set(accepted):
            measurements["rebuild_failed"] = dict(refailed)
            late = sum(1 for w in refailed.values() if w == REMOVE_LATE_WHY)
            if late:
                measurements.update(refusal="late", remove_out_of_time=late,
                                    remove_s=float(scfg.CAD_SIMPLIFY_REMOVE_S))
                raise SimplifyRefused(f"the accepted features could not be removed again within the "
                                      f"{scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit", measurements=measurements)
            measurements["refusal"] = "removal_failed"
            raise SimplifyRefused("the accepted features could not be removed again on their own",
                                  measurements=measurements)
        # removed without the others, their faces can extend differently: a new inside corner refuses the part,
        # since dropping more would leave a set the check did not measure
        making = corner_making(shape, simplified, [by_cid[fid] for fid in accepted])
        if making:
            measurements["rebuild_corners"] = making
            measurements["refusal"] = "inside_corner"
            raise SimplifyRefused("removing only the accepted features would leave a sharp inside corner",
                                  measurements=measurements)
        unjudged: list[str] = []
        pushing = (overlap_making(assembly, simplified, [by_cid[fid] for fid in accepted], tol,
                                  deadline=rebuild_deadline, late=unjudged)
                   if assembly is not None else [])
        if unjudged and not pushing:
            measurements.update(refusal="late", remove_out_of_time=len(unjudged),
                                remove_s=float(scfg.CAD_SIMPLIFY_REMOVE_S))
            raise SimplifyRefused(f"the accepted features could not be checked against the other solids within the "
                                  f"{scfg.CAD_SIMPLIFY_REMOVE_S:.0f} s removal limit", measurements=measurements)
        if pushing:
            measurements["rebuild_overlaps"] = pushing
            measurements["refusal"] = "overlap"
            raise SimplifyRefused("removing only the accepted features would push material into another solid of "
                                  "the part", measurements=measurements)
        try:
            measurements["t0"] = t0_checks(shape, simplified)
        except SimplifyRefused as exc:
            measurements["t0"] = exc.measurements
            measurements["refusal"] = _t0_kind(exc)
            raise SimplifyRefused(str(exc), measurements=measurements) from None

    from meshpipeline.cad.repair.conservative import RepairRefused, _write_step
    from meshpipeline.cad.unit_evidence import parser_applied_unit
    try:
        _write_step(simplified, dest, unit=parser_applied_unit(src))
    except RepairRefused as exc:
        measurements["refusal"] = "write"
        raise SimplifyRefused(str(exc), measurements=measurements) from None

    kept = tuple(by_id[fid] for fid in removed if fid in set(accepted))
    measurements["features_kept"] = [c.id for c in kept]
    return SimplifyReport(
        candidates=kept,
        summary=_summary(kept, verdict, measurements["t0"]),
        operations=tuple(measurements["operations"]),
        diagnostics=measurements)


def _summary(kept, verdict, t0: dict) -> str:
    holes = sum(c.kind is FeatureKind.hole for c in kept)
    blends = sum(c.kind is FeatureKind.blend for c in kept)
    chamfers = sum(c.kind is FeatureKind.chamfer for c in kept)
    share = verdict.spent / verdict.budget if verdict.budget else 0.0
    # an assembly is checked solid by solid, each against its own budget (verify.verify_by_solid): the figure is the
    # solid that moved most
    solids = len((verdict.driver or {}).get("solids") or ()) if (verdict.driver or {}).get("by_solid") else 0
    answer = (f"each of the {solids} solids checked under its own test load, the stiffness answer of the one that moves "
              f"most moves by" if solids else "the stiffness answer moves by")
    return (f"Removed {len(kept)} features ({holes} holes, {blends} blends, {chamfers} chamfers); the local simulation "
            f"check estimates {answer} {abs(verdict.estimated_change):.3%} "
            f"({share:.0%} of the {verdict.budget:.2%} budget). Volume changed by "
            f"{t0.get('volume_change', 0.0):+.3%}.")
