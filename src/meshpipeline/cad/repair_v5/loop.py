# Responsibility: CRS v5's ONE repair path: diagnose every defect into a class (`diagnose`), run ONE tournament per
#                 defect over its class menu (`tournament`), one full panel per round, and - if the part is still
#                 not clean and time remains - v4's AI search from search_ai's start, then from the class state.
# Owns: `CLASS_REPAIRS` (class -> its menu, rule repair first), `table_key`, `v5_table`, `prefer_edits` (removals
#       ahead of splits on a small defect), `repair_v5`, `V5Outcome`,
#       `remeasuring` (the local check for faults layer 1 cannot see), the wall split with the fallback, and the
#       fallback's starts (`fallback_starts`).
# Boundaries: the loop is `repair_v4.seq.repair_sequentially` (handed `diagnose` and the tournament as its
#             `repair_defect`), the classes are `diagnose`'s, the fallback is whatever search the caller hands in
#             (the eval hands `search.search` with the search_ai generators). The delivery gate and the
#             catastrophic-loss guard on the delivered part stay with the caller, exactly as for every arm.
"""Recognise, repair with a dedicated operation, verify cheap-first, keep or revert - then v4's search if needed.

The class sets a MENU (`CLASS_REPAIRS`, rule repair first) and each defect gets one tournament over it
(`tournament.Tournament`: rule seed + the menu's other repairs + parameter variants, at most six, every candidate
logged). An `unknown` defect's menu is v4's measured per-code row, so v5 never has fewer repairs than v4 had.

The fallback is what makes v5 never worse than v4's best: it is search_ai from search_ai's OWN start with search_ai's
whole wall, then from the class loop's best state with what that leaves (`fallback_starts`: the class state goes
first only where the loop made an invalid part valid), and the best of the class state and every search is kept, so
whatever the loop kept is the floor. The class loop's wall is EXTRA (CRS v5 r2): it may use `SEQ_SHARE` x the
search wall as a hard cap, and the fallback then gets the search_ai arm's whole own search wall (bounded only by the
file wall).
"""

from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from meshpipeline.cad.repair_v4 import limits as LIM
from meshpipeline.cad.repair_v4 import seq as Q
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.verdict import wall
from meshpipeline.cad.repair_v4.verdict.assemble import InconclusiveVerdict, PanelWallExhausted, better_on_finished
from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable
from meshpipeline.cad.repair_v4.workspace import Workspace
from meshpipeline.cad.repair_v5 import brep_faults as F
from meshpipeline.cad.repair_v5 import conformal as C
from meshpipeline.cad.repair_v5 import diagnose as D
from meshpipeline.cad.repair_v5 import edit_check as EC
from meshpipeline.cad.repair_v5 import events as EV
from meshpipeline.cad.repair_v5 import facet_local as FL
from meshpipeline.cad.repair_v5 import gap_close as GC
from meshpipeline.cad.repair_v5 import narrow as N
from meshpipeline.cad.repair_v5 import open_shell as S
from meshpipeline.cad.repair_v5 import quality as QL
from meshpipeline.cad.repair_v5 import tournament as T

Repair = Q.Repair

#: THE CLASS -> MENU MAP, keyed by `diagnose.DefectClass`. The FIRST repair is the class's RULE SEED (it always
#: enters its tournament and wins ties); the rest are the menu's other entrants. Seeded from what is MEASURED today;
#: each class's dedicated ops join its row as they land. Parameters come from the defect's measurement and cause
#: (`seq.params_for`); the tournament adds variants one step either side of them.
CLASS_REPAIRS: dict[str, tuple[Repair, ...]] = {
    # v5 step 8: what the conformal pass leaves, PAIR BY PAIR (the tournament plays a cluster per pair): the Boolean
    # chosen by volume (a duplicate dropped, a mostly-inside body fused, else the smaller cut by the larger) as the
    # rule seed; then fragment-and-drop-small; then the oracle's two body rows (conformalise and fuse tied at 5 files)
    "overlap_self_intersection": (("boolean_by_volume",), ("fragment_drop_small",), ("conformalise",), ("fuse",)),
    # sew first, then fill the free loop
    "open_shell_volume": (("sew",), ("fill_loop",)),
    "invalid_brep_tolerance": (("tighten_tolerances",), ("rebuild_edge_as_intersection",)),
    # v5 step 7: any close non-adjacent pair the facet sag can bridge. The rule seed refines BOTH faces' facets
    # until each sags under a quarter of the measured gap (split_by_proximity, aimed at the diagnosed pairs); the
    # menu is the owner's: split_angle, the shared-angle split, tweak (two bodies), defeature
    "close_faces": (("split_by_proximity",), ("split_angle",), ("split_aligned",), ("tweak",), ("defeature",)),
    # round 2: facets crossing within a face / across a shared edge / at touching faces, no measured cause: split the
    # face, refit it, merge across the edge, then defeature (the rows by measured cause are below)
    FL.CLASS: FL.GENERAL_ROW,
    # v5 step 9: imprint the intersection on both faces (the owner's rule seed); then v4's measured winners for
    # edge_through_face (defeature, conformalise) and a merge of the pair
    "surface_crossing": (("imprint_crossing",), ("defeature",), ("conformalise",), ("unify_same_domain",)),
    # round 2 (step-13: split_closed still_there and split_angle invalidated on 00610541's F316): the seam rebuilt
    # from its surface (declines unless a seam is off it) and ShapeFix_Face join the split
    "closed_periodic_face": (("split_closed",), ("rebuild_seam",), ("split_angle",), ("fix_poles",)),
    # split_by_proximity made every low_quality repair in two waves; reapproximate never applied
    "low_quality": (("split_by_proximity",), ("remove_small",)),
}
#: CODE-SPECIFIC ROWS inside a class, keyed `<class>:<code>` (or `<class>:closed`), used where the code (or the
#: cause) says the class's general row is the wrong tool. Existing ops only.
CLASS_REPAIRS.update({
    # no free loop left: the shell is closed, so the volume is made, not a loop filled
    "open_shell_volume:closed": (("sew",), ("make_volume",)),
    "open_shell_volume:non_positive_volume": (("orient_and_close",), ("sew",)),
    # v5 step 5: invalid_brep_tolerance by the detectors' fault KIND (`cause["kind"]`, brep_faults.KIND_REPAIRS):
    # tighten_tolerances / trim_unbounded / fix_poles / to_canonical as the rule seed (no `rescale`: units are
    # report-only, owner decision A, 2026-11-25)
    **{f"invalid_brep_tolerance:{kind}": row for kind, row in F.KIND_REPAIRS.items()},
    # round 2: a periodic failure on a face whose seam is off its surface: the seam rebuilt first
    "closed_periodic_face:bad_seam": (("rebuild_seam",), ("split_closed",), ("split_angle",)),
    # v5 step 7: a near-coaxial pair (shaft in bore): the SHARED-ANGLE split of both faces is the rule seed (C23:
    # it took f9501251fb30's shaft-in-bore from overlapping_facets to a mesh), segments from the gap and the sag
    "close_faces:coaxial": (("split_aligned",), ("split_by_proximity",), ("split_angle",), ("tweak",),
                            ("defeature",)),
    # v5 step 10: low_quality by the detectors' measured KIND (`quality.faults_of`): the merge is a real topology
    # edit with the deviation measured; a sliver above the feature angle is protected (merge_sliver declines)
    # sliver fix: ONE ladder for every sliver cause (`quality.SLIVER_LADDER`; facet_crossing_local's sliver row too)
    "low_quality:sliver": QL.SLIVER_LADDER,
    "low_quality:small_face": QL.SLIVER_LADDER,
    "low_quality:small_edge": (("collapse_edge",), ("remove_small",), ("split_by_proximity",)),
    "low_quality:tiny_solid": (("fuse",), ("drop_solid",)),
    "low_quality:floating_solid": (("drop_solid",),),
    # round 2 fix E (`narrow.py`): a NARROW REGION at the mesher's worst elements (two non-adjacent edges or faces
    # closer than e): merge the strip into its neighbour (deviation <= e), defeature it, collapse its short edges
    "low_quality:narrow_region": (("merge_sliver",), ("defeature",), ("collapse_edge",), ("remove_small",)),
    # nothing small at the worst elements, but a CURVED STRIP there (`quality.strip_of`: a fillet turning ~90 deg across
    # less than an element): split it (a pure split, nothing moves; 84148b671b4f 3/4 -> 4/4 in the lab), then the
    # general row
    f"low_quality:{QL.CURVED_STRIP}": (("split_angle",), ("split_by_proximity",), ("remove_small",)),
    # v5 step 9: surface_crossing by the detectors' crossing KIND (`crossing.crossing_kind`)
    "surface_crossing:duplicate_faces": (("remove_duplicate_faces",), ("conformalise",), ("imprint_crossing",),
                                         ("defeature",)),
    "surface_crossing:true_crossing": (("imprint_crossing",), ("conformalise",), ("defeature",)),
    "surface_crossing:near_coincident": (("unify_same_domain",), ("conformalise",), ("imprint_crossing",),
                                         ("defeature",)),
    # v5 step 8 (overlap.py's detectors): a cluster holding a DUPLICATE body drops the copy first
    "overlap_self_intersection:duplicate_body": (("drop_duplicate_body",), ("boolean_by_volume",),
                                                 ("fragment_drop_small",)),
    # a cluster of two or more pairs, played WHOLE first (`tournament.Tournament._whole`): one General Fuse, every
    # piece kept by volume and body identity; the pair tournaments run only when it does not survive
    f"overlap_self_intersection:{T.WHOLE_CLUSTER}": (("resolve_cluster",),),
    # a self-intersecting SOLID (layer 1 names the body; the detector aims at its interference faces): rebuild it
    # from its own faces and drop the slivers, then the face ops at the located faces
    "overlap_self_intersection:self_intersection": (("fragment_drop_small",), ("rebuild_face",), ("defeature",)),
    # ... and when one of those faces' own boundary crosses itself, the face is rebuilt from that boundary first
    "overlap_self_intersection:self_intersecting_face": (("rebuild_face",), ("fragment_drop_small",),
                                                         ("defeature",)),
    # v5 step 11: open_shell_volume by the shell detectors' cause KIND (`open_shell.KIND_REPAIRS`): sew_gap at the
    # measured gap, fill_loop on the smallest unpartnered loop, make_volume, orient_and_close, split_non_manifold
    **{f"open_shell_volume:{kind}": row for kind, row in S.KIND_REPAIRS.items()},
    # round 2: facet_crossing_local by the measured CAUSE (`facet_local.KIND_REPAIRS`): split_angle on a curved face,
    # split_closed on a closed one, split_continuity at a C1 break, reapproximate a bad parameterisation, to_canonical
    # a spline that is really analytic, unify_same_domain across a near-tangent edge, imprint touching faces
    **{f"{FL.CLASS}:{kind}": row for kind, row in FL.KIND_REPAIRS.items()},
    # CLOSE AIR GAPS (owner 2026-11-30, `gap_close`): close_faces by the measured cause KIND. An air gap (two bodies,
    # or one body with air between) is CLOSED, any size: glue (conformalise, a slip apart), fill_gap, tweak (two bodies, not coaxial);
    # the splits only where the facet sag can bridge the gap (they left it "still there" 106 times in
    # snap-nrm-202611290944). A material wall of one body keeps the splits and defeature - never tweak (one body)
    **{f"close_faces:{kind}": row for kind, row in GC.ROWS.items()},
})

#: the prefix an `unknown` defect's table key carries: `unknown:<code>`. A class name and a code can be the same
#: string (`low_quality` is both), so the legacy per-code rows live under their own keys.
UNKNOWN_PREFIX = "unknown:"


def table_key(defect: Defect) -> str:
    """The key the loop's table is looked up by: `<class>:<code>` where such a row exists, `open_shell_volume:closed`
    when the cause counts no free loop, else the class; for `unknown` (or undiagnosed) `unknown:<code>`."""
    cls = defect.cls or "unknown"
    if cls == "unknown":
        return f"{UNKNOWN_PREFIX}{defect.code}"
    kind = (defect.cause or {}).get("kind")
    if kind and f"{cls}:{kind}" in CLASS_REPAIRS:
        return f"{cls}:{kind}"
    if f"{cls}:{defect.code}" in CLASS_REPAIRS:
        return f"{cls}:{defect.code}"
    if cls == "open_shell_volume" and defect.cause.get("free_loops") == 0:
        return "open_shell_volume:closed"
    if cls == "close_faces" and (defect.cause or {}).get("coaxial"):
        return "close_faces:coaxial"
    return cls


def v5_table(*, legacy: dict[str, tuple[Repair, ...]]) -> dict[str, tuple[Repair, ...]]:
    """ONE lookup table for the tournaments: the class menus, plus v4's per-code rows for `unknown` defects. Not
    capped here: the tournament caps its entrants and logs every one it leaves out."""
    return {**{f"{UNKNOWN_PREFIX}{k}": tuple(v) for k, v in legacy.items()}, **CLASS_REPAIRS}


# --- PREFER GEOMETRY EDITS (CRS v5 lenient rules, plan section 5, PR E) -------------------------------------------
#: the SPLIT ops: they subdivide faces so the facets sag less and move nothing, but leave the small feature in place
SPLIT_OPS = frozenset({"split_turn", "split_angle", "split_aligned", "split_by_proximity", "split_closed",
                       "split_continuity"})
#: the REMOVAL / MERGE ops that go ahead of the splits on a small defect (`edit_check.REMOVAL_OPS`: defeature,
#: merge_sliver, remove_small, and cut_knife - the knife edge's thin tip cut off, `ops/local_facets.CutKnife`)
REMOVAL_OPS = EC.REMOVAL_OPS


def split_first(defect: Defect, key: str) -> bool:
    """Do the splits stay first whatever the defect's size? Only for a shaft-in-bore or coaxial row (owner,
    2026-12-02): there the shared-angle split IS the repair (C23: split_aligned took f9501251fb30's shaft-in-bore to
    a mesh) and a removal would take material off a fitted pair. Coaxial = the row's key (`close_faces:coaxial`,
    `close_faces:*_coaxial*`), the cause's `coaxial` flag or a near-coaxial face pair; shaft = a body meshed alone
    with its crossing face aimed for `split_aligned` (`per_body.annotate`)."""
    cause = defect.cause or {}
    if "coaxial" in key or cause.get("coaxial"):
        return True
    if any(isinstance(p, dict) and p.get("split_aligned_coaxial") for p in cause.get("face_pairs") or ()):
        return True
    return bool(cause.get("alone") and cause.get("aligned_faces"))


def defect_size_mm(defect: Defect) -> float | None:
    """The defect's MEASURED size: the diagonal of its located box (the union of its faces' boxes, rule 4's
    "bbox diagonal of the removed group"). None when it has no box, or only a point (nothing sized it)."""
    box = defect.box
    if not box or len(box) != 6:
        return None
    try:
        d = math.dist(box[:3], box[3:])
    except (TypeError, ValueError):
        return None
    return d if math.isfinite(d) and d > 0.0 else None


def prefer_edits(defect: Defect, row: tuple[Repair, ...], *, key: str,
                 part_diag_mm: float | None) -> tuple[Repair, ...]:
    """`row` with its REMOVAL rows (`REMOVAL_OPS`, no split in them) moved ahead of the first split row, when the
    defect's measured size is within rule 4 (max(2 mm, 1% of the part diagonal), `edit_check.feature_limit_mm`) and
    the row is not a shaft-in-bore or coaxial row (`split_first`). Order is otherwise kept, so the first removal
    becomes the rule seed. An unsized defect, a large one, or a row with no split before a removal is unchanged."""
    if not row or split_first(defect, key):
        return row
    size = defect_size_mm(defect)
    diag = part_diag_mm or (defect.measurement or {}).get("diagonal_mm")
    if size is None or size > EC.feature_limit_mm(float(diag) if diag else None):
        return row
    first = next((i for i, r in enumerate(row) if set(r) & SPLIT_OPS), None)
    if first is None:
        return row
    tail = row[first:]
    moved = tuple(r for r in tail if set(r) & REMOVAL_OPS and not set(r) & SPLIT_OPS)
    if not moved:
        return row
    return (*row[:first], *moved, *(r for r in tail if r not in moved))


#: the fault kinds a validity defect is judged by RE-MEASURING (`brep_faults`), because layer 1's local check cannot
#: see them: tolerances and splines are not hard codes, an unbounded part stops the checker
REMEASURED_KINDS = frozenset({"large_tolerance", "pole", "bad_spline", "unbounded", "missing_edge", "bad_seam"})
#: of those, the kinds layer 1's local check DOES see (as brep_invalid): gone only when both say so
LAYER1_SEEN_KINDS = frozenset({"missing_edge"})


def remeasuring(base: Callable[..., Any], source: str | None = None) -> Callable[..., Any]:
    """`base` (the local check), and for a VALIDITY defect of a `REMEASURED_KINDS` fault the detectors' own answer on
    the repaired state: gone = no fault of that kind left on the defect's (carried) entities, or on the part for a
    whole-part kind. Without this a repair of a fault layer 1's local check cannot see reads as "gone" whatever it
    did. A re-measurement that fails keeps `base`'s answer and says so in the detail."""
    def verify(pool: Any, ws_before: Workspace, ws_after: Workspace, defect: Defect, touched: Any = None,
               **kw: Any) -> Any:
        local = base(pool, ws_before, ws_after, defect, touched, **kw)
        kind = (defect.cause or {}).get("kind")
        import dataclasses

        from meshpipeline.cad.repair_v4.local_verify import _forward, _new_diffs

        if defect.kind == "validity" and defect.code in ROUND_TRIP_CODES and not any(
                str(b).split(" ", 1)[0] == defect.code for b in (local.detail or {}).get("before") or ()):
            return _through_round_trip(pool, ws_before, ws_after, defect, local)
        if defect.kind == "validity" and defect.cls == QL.LOW_QUALITY and kind in QL.KINDS:
            return _quality_remeasured(pool, ws_before, ws_after, defect, local)
        if defect.kind == "validity" and defect.cls == S.CLASS:
            # step 11: layer 1's local check sees solids only; a free shell, a missing solid or a gap between loose
            # faces is judged by the shell detectors on both states
            return S.remeasured(pool, ws_before, ws_after, defect, local)
        if defect.kind != "validity" or kind not in REMEASURED_KINDS:
            return local

        faults, facts = D.measure_faults(pool, ws_after, header_unit=D.header_unit_of(source))
        if facts is None:
            return dataclasses.replace(local, detail={**local.detail, "remeasured": "unavailable"})
        carried = _forward([*defect.entities, *((defect.cause or {}).get("aim") or [])],
                           _new_diffs(ws_before, ws_after))
        left = [f for f in faults if f.kind == kind and (kind in F.WHOLE_PART_KINDS or not f.entities
                                                         or set(f.entities) & carried)]
        # a missing edge IS seen by layer 1 (brep_invalid on its faces): the detector's answer must agree with it
        gone = not left and (local.gone or kind not in LAYER1_SEEN_KINDS)
        return dataclasses.replace(local, gone=gone, detail={
            **local.detail, "remeasured": [f.why for f in left] or "fault gone"})
    return verify


def predicting(base: Callable[..., Any]) -> Callable[..., Any]:
    """`base` (the local check) with the close_faces class's FAST LOCAL CHECK in front (v5 step 7): the predictor on
    what the defect's close pairs became. Facets still crossing at the failing member -> still there, without a
    mesh; none crossing -> `base` decides (the local mesh), and the prediction rides in the detail either way. A
    prediction that could not be had leaves `base` alone."""
    def verify(pool: Any, ws_before: Workspace, ws_after: Workspace, defect: Defect, touched: Any = None,
               **kw: Any) -> Any:
        local = defect.cls == FL.CLASS and bool((defect.cause or {}).get("watch") or (defect.cause or {}).get("aim"))
        if not local and (defect.cls != "close_faces" or not (defect.cause or {}).get("face_pairs")):
            return base(pool, ws_before, ws_after, defect, touched, **kw)
        import dataclasses

        last = (getattr(ws_after, "history", None) or [None])[-1]
        if not local and getattr(last, "op", None) in GC.JOINING_OPS:
            # a gap closure makes the pair TOUCH (a shared face, or a fill between them): the predictor's 2D meshes of
            # what the faces became would count the shared face against itself. The local mesh decides
            got = base(pool, ws_before, ws_after, defect, touched, **kw)
            return dataclasses.replace(got, detail={**got.detail, "fast_check": "skipped: the gap was closed"})

        from meshpipeline.cad.repair_v4.local_verify import LocalResult

        t0 = time.monotonic()
        # round 2: facet_crossing_local's fast check is its own predictor on what the crossing faces became
        after = (FL.predicted_after(pool, ws_before, ws_after, defect) if local
                 else D.predicted_after(pool, ws_before, ws_after, defect))
        before = (defect.cause or {}).get("predicted_before")
        judged_by = defect.member if after is not None and defect.member in after else None
        crossing = (after[judged_by] if judged_by else sum(after.values())) if after is not None else None
        detail = {"predicted_before": before, "predicted_after": after}
        if crossing:
            return LocalResult(False, [], {**detail, "fast_check": f"facets still cross ({crossing} at "
                                                                   f"{judged_by or 'all members'})"},
                               round(time.monotonic() - t0, 3))
        local = base(pool, ws_before, ws_after, defect, touched, **kw)
        return dataclasses.replace(local, detail={**local.detail, **detail})
    return verify


def moving(base: Callable[..., Any]) -> Callable[..., Any]:
    """`base` (the local check), and for a low_quality MESHER defect that the member still fails on: `moved` in the
    detail when the worst elements left the defect's region with a better min SICN (`narrow.moved`, round 2 fix E).
    CRS v5 fix #2: that is NOT gone - the defect is resolved only when the member passes. The tournament keeps such a
    candidate as `moved` progress, never as a repair, and the next round re-diagnoses the element where it went."""
    def verify(pool: Any, ws_before: Workspace, ws_after: Workspace, defect: Defect, touched: Any = None,
               **kw: Any) -> Any:
        local = base(pool, ws_before, ws_after, defect, touched, **kw)
        if local.gone or local.new_hard or defect.cls != QL.LOW_QUALITY:
            return local
        why = N.moved(defect, local.detail or {})
        if why is None:
            return local
        import dataclasses

        return dataclasses.replace(local, detail={**local.detail, "moved": why, "remeasured": why})
    return verify


#: layer-1 codes the BREP-level local check can be BLIND to: layer 1 judges the STEP re-export read back, and an
#: invalid face can exist only after that round trip (measured on jig, v5 step 5: on 532be4434c61 and 78cbab541afb
#: tighten_tolerances read "gone" locally on a brep_invalid the BREP never had, and the full check still failed).
ROUND_TRIP_CODES = frozenset({"brep_invalid"})


def _through_round_trip(pool: Any, ws_before: Workspace, ws_after: Workspace, defect: Defect, local: Any) -> Any:
    """`local` re-judged by layer 1 itself (the STEP round trip) on the repaired state: gone = no finding of the
    defect's code left on its carried entities (any, when it carries none). Used only when the local check did not
    see the code before the repair either, i.e. could not see this defect at all."""
    import dataclasses

    from meshpipeline.cad.repair_v4.local_verify import _forward, _new_diffs
    from meshpipeline.cad.repair_v4.stages import step_for
    from meshpipeline.cad.repair_v4.verdict.valid import check_valid

    report = check_valid(pool, step_for(pool, ws_after.brep_path), original_units=None)
    carried = _forward(defect.entities, _new_diffs(ws_before, ws_after))
    left = [f for f in report.hard if f.code == defect.code
            and (not carried or not f.entities or set(Q.layer1_ids(ws_after, list(f.entities))[0]) & carried)]
    return dataclasses.replace(local, gone=not left, detail={
        **local.detail, "remeasured": "layer 1 through the STEP round trip (the local check could not see it): "
                                      + (f"{len(left)} {defect.code} left" if left else "gone")})


def _quality_remeasured(pool: Any, ws_before: Workspace, ws_after: Workspace, defect: Defect, local: Any) -> Any:
    """`local` re-judged by the low_quality detector (v5 step 10) for a defect made from a layer-1 SOFT finding,
    which layer 1's local check cannot see (soft codes are not in it): gone = the aimed entity carried to nothing,
    or nothing it carried to (scoped to the defect's carried faces) is still under `e` as the same kind."""
    import dataclasses

    from meshpipeline.cad.repair_v4.local_verify import _forward, _new_diffs

    diffs = _new_diffs(ws_before, ws_after)
    aim = list((defect.cause or {}).get("aim") or defect.entities)
    carried = _forward(aim, diffs) & set(ws_after.ids)
    if not carried:
        return dataclasses.replace(local, gone=True, detail={**local.detail, "remeasured": "the aimed entity is gone"})
    h = QL.h_of(defect)
    near = [*defect.entities, *((defect.cause or {}).get("faces") or [])]
    faces = sorted({ws_after.indices[s] for s in (_forward(near, diffs) | carried) & set(ws_after.ids)
                    if s[:1] == "F" and s in ws_after.indices})
    facts = QL.measure(pool, ws_after, h_mm=h, faces=faces or None) if h else None
    if facts is None:
        return dataclasses.replace(local, detail={**local.detail, "remeasured": "unavailable"})
    from meshpipeline.cad.repair_v4.sites import _reverse

    left = QL.still_there(QL.faults_of(facts, _reverse(ws_after), h_mm=h or 0.0), defect, carried)
    return dataclasses.replace(local, gone=not left, detail={
        **local.detail, "remeasured": [f.why for f in left] or "no small entity left there"})


#: the class loop's wall as a share of the search wall, ON TOP of it (CRS v5 r2: the fallback keeps the whole search
#: wall, so v5 never gives search_ai less time than its own arm has). Data in `limits.py` (the owner's split)
SEQ_SHARE = LIM.CLASS_LOOP_SHARE
# --- CRS v5 r2: PHASE SHARES of the class loop's wall (`wall_s * seq_share`), per round, so every class gets a turn.
# Measured on the step-13 wave (4a263b160, 95 dev rows; 45 files left 222 defects never tried): of those 45 files'
# wall, the conformal pass took 13%, diagnosis (sites + detectors) 13%, tournaments 16%; on 14 files the pass alone
# and on 3 the diagnosis alone (9ceb64b12b9c: 1219 s) used the loop's whole share before any defect was tried.
#: the conformal pass's measurements and steps (its own full check, the keep rule, runs after); with the share past
#: which no guard or full check of it is started - both data in `limits.py` (the pre-round budget)
CONFORMAL_SHARE = LIM.PRE_ROUND_STEPS_SHARE
CONFORMAL_CHECK_BY_SHARE = LIM.PRE_ROUND_CHECK_BY_SHARE
CONFORMAL_END_SHARE = LIM.PRE_ROUND_END_SHARE
#: locating and diagnosing the round's defects: past this share the remaining kernel measurements are not started
#: (each degrades its cause, as a failed measurement always did) so the defects still get their tournaments. r2h: a
#: defect whose measurement was cut keeps its code's class (`diagnose.by_code_when_cut`), never `unknown`
DIAGNOSIS_SHARE = LIM.DIAGNOSIS_SHARE
#: per-body diagnosis (`per_body`, owner 2026-11-30): its share of the class loop's wall, inside the diagnosis window
PER_BODY_SHARE = LIM.PER_BODY_SHARE
# --- CRS v5 r2h: every phase in its own bounded share (owner decision 2026-11-26). Step-14 wave (df39e5e29, 145 v5
# files, 160,823 s): fallback 50.0%, staged healer 14.6%, tournaments 11.8%, diagnosis 5.0%, conformal 4.9%, input
# verdict 4.6%, final gates 3.6%, heal confirm 2.6%, round panels 1.8%; the loss guard alone 17% (26,646 s).
#: the FULL checks inside the class loop (the conformal pass's keep rule, the round-end panels) are counted in their
#: own share of the loop's wall, ON TOP of it: up to this share, their seconds move the tournaments' deadline later,
#: so a full check never shrinks a defect's slice (fix A's conformal check pushed a round past the loop's wall)
PANEL_SHARE = 0.25
#: the staged healer's share of the (size-scaled) FILE wall; stages past it are skipped and recorded (`stages`)
HEAL_SHARE = 0.15
#: the delivery's reserve on the file wall, kept after the class loop and the fallback: data in `limits.py`
#: (`deliver_reserve_s`: the input verdict's seconds x a factor, never under a measured floor)
deliver_reserve_s = LIM.deliver_reserve_s


class NoRepeatPass:
    """The round's pre-pass (`conformal.ConformalPass`), NOT RUN AGAIN after a round where it ran, was judged by its
    full check and made no drop (`still_there`), while the targeted failures it would be judged on (overlaps,
    crossing meshers, hard codes) are no more than they were then. CRS v5 blocker round 2 (shaft): on f9501251fb30 the
    pass took 175-270 s of every round (measure, imprint, guard, its own full check) to revert with "overlaps 0->0,
    crossings 1->1: no drop" - and the second round the part needed (the housing's mirrored fillet pair) never fitted.
    The tournaments between rounds repair defects in place; when they add an overlap or a crossing the pass runs again."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self._no_drop_at: Any = None       # the `conformal.PassFacts` of the round whose pass made no drop

    def __call__(self, pool: Any, ws: Workspace, verdict: Any, *, counters: Any,
                 step: Callable[[str], None]) -> tuple[Workspace, Any] | None:
        now = C.facts_of(verdict)
        was = self._no_drop_at
        if was is not None and now.overlaps <= was.overlaps and now.crossings <= was.crossings and now.hard <= was.hard:
            step(f"conformal pass: not run again (it made no drop last round, and overlaps {now.overlaps}, crossings "
                 f"{now.crossings} are no more than then)")
            return None
        log = getattr(self.inner, "log", None)
        seen = len(log.records) if log is not None else 0
        got = self.inner(pool, ws, verdict, counters=counters, step=step)
        mine = [r for r in (log.records[seen:] if log is not None else []) if r.op == C.TIER]
        self._no_drop_at = now if got is None and mine and mine[-1].result == "still_there" else None
        return got


#: one phase's pool: calls clipped to the phase's end, none started after it (moved to `seq` in CRS v5 r2h, where
#: `apply_repair` bounds a whole repair with it too)
DeadlinePool = Q.DeadlinePool
def fit_loop_wall(loop_wall: float, file_left: float | None, reserve_s: float | None,
                  fallback_s: float = 0.0) -> tuple[float, str]:
    """(the class loop's wall, why it was shortened or ""). r2h: the delivery (its full panel) keeps `reserve_s` of
    the FILE wall: the loop plus its full checks' share (`PANEL_SHARE`) must end in time for it. On the r2h VM run
    af9fc48e7581 reached `deliver` with 110 s of its 900 s left and lost the file to a panel that could not start.
    TIME SPLIT B (owner, 2026-11-30): the fallback keeps `fallback_s` (`MIN_FALLBACK_S` when one is configured) of
    the file wall too, so a longer class loop never leaves it too little to start. Pure."""
    kept = (reserve_s or 0.0) + fallback_s
    if not kept or file_left is None:
        return loop_wall, ""
    room = max(0.0, (file_left - kept) / (1.0 + PANEL_SHARE))
    if room >= loop_wall:
        return loop_wall, ""
    return room, (f"class loop: {room:.0f} s, not {loop_wall:.0f} s - the file wall keeps {reserve_s or 0.0:.0f} s for "
                  f"the delivery's full panel" + (f" and {fallback_s:.0f} s for the fallback" if fallback_s else ""))


#: a fallback with less than this left is not started (a search that cannot finish one expansion measures nothing).
#: Data in `limits.py`; the class loop is shortened to leave it this much of the file wall (`fit_loop_wall`)
MIN_FALLBACK_S = LIM.MIN_FALLBACK_S

#: (start state, its full verdict, wall seconds left) -> a `search.SearchResult`-shaped result
Fallback = Callable[[Workspace, Any, float], Any]
#: the AI's description of the `unknown` defects: the diagnosed defects -> the same, `ai` filled on the unknowns
#: (`describe_ai.describe_unknown` bound to the file's ledger and route). It never changes a class.
AIDescribe = Callable[[list[Defect]], list[Defect]]


@dataclass
class V5Outcome:
    seq: Q.SeqOutcome
    #: the fallback's result, or None when it did not run
    fallback: Any
    #: why the fallback did or did not run, for the row
    fallback_why: str
    best: Workspace
    verdict: Any
    #: every tournament candidate of the run: applied or why not (`tournament.Match`)
    matches: T.MatchLog = field(default_factory=T.MatchLog)
    #: what the detectors reported per diagnosis (the units verdict whatever it is, the faults found)
    notes: list[str] = field(default_factory=list)
    #: the fallback's best beat the class loop's state (`fallback` is then the result it came from)
    fallback_improved: bool = False

    @property
    def clean(self) -> bool:
        return bool(getattr(self.verdict, "clean", False))

    @property
    def stopped_on_wall(self) -> bool:
        """The class loop stopped on the FILE wall (a panel or local mesh it could not start); arms reads it."""
        return self.seq.stopped_on_wall

    def lines(self) -> list[str]:
        """The readable trace: defect -> cause -> tournament -> every candidate, every round, the match counts, then
        the fallback."""
        return [*self.notes, *self.seq.lines(), f"matches: {self.matches.counts()}", f"fallback: {self.fallback_why}"]


def repair_v5(
    pool: Any,
    start: Workspace,
    original: str,
    *,
    judge: Any,
    sites_of: Callable[[Any, Workspace, Any], list],
    h_mm: float,
    wall_s: float,
    fallback: Fallback | None = None,
    ai_describe: AIDescribe | None = None,
    diagnose: Q.Diagnose | None = None,
    start_verdict: Any = None,
    run_stage: Any = None,
    clock: Callable[[], float] = time.monotonic,
    trace: Any = None,
    seq_share: float = SEQ_SHARE,
    verify: Any = None,
    guard: T.Guard = T.loss_guard,
    sources: Any = T.DEFAULT_SOURCES,
    budget: Any = T.budget_for,
    conformal: bool = True,
    reserve_s: float | None = None,
    **seq_kwargs: Any,
) -> V5Outcome:
    """`diagnose` defaults to `diagnose.diagnose` at `h_mm`; tests hand in their own (no kernel), and fakes for
    `verify` (default `local_verify.verify_local`), `guard` (default `tournament.loss_guard`) and `budget`.
    `wall_s` is the file's wall as the caller sized it (already scaled for part size): it is not rescaled here.
    `conformal` runs the conformal assembly pass (`conformal.ConformalPass`, step 6) at the top of every round.
    `reserve_s` (r2h): the seconds the FILE wall keeps after the class loop for the delivery's full panel; the loop
    (with its full checks' share) is shortened to fit when the file wall is the tighter bound."""
    t0 = clock()
    loop_wall = wall_s * seq_share
    notes: list[str] = []
    loop_wall, why = fit_loop_wall(loop_wall, wall.remaining_s(), reserve_s,
                                   MIN_FALLBACK_S if fallback is not None else 0.0)
    if why:
        notes.append(why)
    panel_s = PANEL_SHARE * loop_wall          # the full checks' own share, on top of the loop's wall (r2h)
    diag_window: dict[str, Any] = {"until": None, "spent": {}}
    pair_cache: D.PairCache = {}             # per-site close-pair facts, reused across rounds (CRS v5 r2)

    def timed_sites(pool: Any, ws: Workspace, verdict: Any) -> list:
        # the round's diagnosis window opens with locating its sites (CRS v5 r2: `DIAGNOSIS_SHARE`)
        diag_window["until"] = min(clock() + DIAGNOSIS_SHARE * loop_wall, t0 + loop_wall + panel_s)
        diag_window["spent"] = {}
        return sites_of(DeadlinePool(pool, diag_window["until"], clock, diag_window["spent"]), ws, verdict)

    table = v5_table(legacy=Q.RULE_TABLE)
    stage = run_stage if run_stage is not None else Q.stage_runner()
    matches = T.MatchLog()
    local_check = predicting(remeasuring(moving(verify if verify is not None else Q.verify_local), original))
    def menu_of(d: Defect) -> tuple[Repair, ...]:
        key = table_key(d)
        return prefer_edits(d, table.get(key, ()), key=key, part_diag_mm=getattr(start, "part_diag_mm", None))

    runner = T.Tournament(menu_of=menu_of, verify=local_check, guard=guard,
                          run_stage=stage, log=matches, sources=tuple(sources), budget=budget, clock=clock,
                          deadline=t0 + loop_wall, trace=trace, panel_credit_s=panel_s,
                          **{k: seq_kwargs[k] for k in ("op_timeout_s", "local_timeout_s") if k in seq_kwargs})

    def diagnosed(pool: Any, ws: Workspace, verdict: Any, sites: list, defects: list[Defect]) -> list[Defect]:
        def report(**facts: Any) -> None:
            units = facts.get("units") or {}
            line = (f"units: {units.get('verdict')} ({units.get('why')}); faults: "
                    f"{', '.join(f['kind'] for f in facts.get('faults') or []) or 'none'}"
                    + ("" if facts.get("facts_measured", True) else " [facts unmeasured]"))
            if not notes or notes[-1] != line:
                notes.append(line)
            if (facts.get("per_body") or {}).get("line"):
                notes.append(facts["per_body"]["line"])
            if trace is not None:
                trace.record("v5_brep_facts", **facts)

        until = diag_window["until"] if diag_window["until"] is not None else t0 + loop_wall
        timed = DeadlinePool(pool, until, clock, diag_window["spent"])
        out = (diagnose(pool, ws, verdict, sites, defects) if diagnose is not None
               else D.diagnose(timed, ws, verdict, sites, defects, h_mm=h_mm, source_step=original, report=report,
                            pair_cache=pair_cache, per_body_s=PER_BODY_SHARE * loop_wall, clock=clock))
        spent = {k: round(v, 1) for k, v in sorted(diag_window["spent"].items(), key=lambda kv: -kv[1])}
        skipped = {k: v for k, v in spent.items() if k.startswith("skipped:")}
        if skipped:
            notes.append(f"diagnosis: its share of the wall was spent; measurements not started: {skipped}")
            # r2h: a defect left `unknown` keeps the class its code names - time never makes a defect unknown
            out = D.by_code_when_cut(out, "the diagnosis share of the wall cut its measurement short")
        if trace is not None:
            trace.record("v5_phase", phase="diagnosis", kernel_s=spent)
        return ai_describe(out) if ai_describe is not None else out

    if start_verdict is None and fallback is not None:
        # the fallback may start from `start` (CRS v5 r2 fix I), so its full verdict is kept: judged here, once,
        # exactly as the loop would judge it, and handed to the loop
        start_verdict = judge.full(pool, start, original)
        judged_start = True
    else:
        judged_start = False
    # CRS v5 HARD PHASE LIMITS: the class loop, its full checks included, ENDS at its wall plus the full checks' share
    # (`wall.phase`: panels clip to it or are not started, kernel calls still running at it are cut). Before, only
    # starting work was stopped there, and a round-end panel could run into the time kept for the fallback and the
    # delivery (Greptile P1 on #575)
    loop_end = t0 + loop_wall + panel_s
    pre_round = (NoRepeatPass(C.ConformalPass(judge=judge, original=original, log=matches, guard=guard, clock=clock,
                                 deadline=t0 + loop_wall, trace=trace, budget_s=CONFORMAL_SHARE * loop_wall,
                                 check_by_s=CONFORMAL_CHECK_BY_SHARE * loop_wall,
                                 end_s=CONFORMAL_END_SHARE * loop_wall,
                                 **{k: seq_kwargs[k] for k in ("op_timeout_s",) if k in seq_kwargs}))
                 if conformal else None)
    with wall.phase(_monotonic_at(loop_end, clock)):
        outcome = Q.repair_sequentially(
            pool, start, original, judge=judge, sites_of=timed_sites, run_stage=stage, verify=local_check,
            start_verdict=start_verdict, wall_s=loop_wall, clock=clock, trace=trace,
            diagnose=diagnosed, repair_defect=runner, pre_round=pre_round, panel_credit_s=panel_s, **seq_kwargs)
    best, verdict = outcome.best, outcome.verdict
    if judged_start:
        outcome.counters.full_checks += 1
    if trace is not None:
        trace.record("v5_phase", phase="class_loop", seconds=dict(outcome.counters.phase_s),
                     full_s=round(outcome.counters.full_s, 1), loop_wall_s=round(loop_wall, 1))
    # CRS v5 r2 (coordinator, from the step-13 wave): the fallback gets the search_ai arm's OWN search wall, whatever
    # the class loop spent - the loop's share is EXTRA, on top of it, never taken out of it. At 4a263b160 the fallback
    # got wall_s minus the loop's time: on 4 of the 5 files v5 lost to search_ai the loop kept NOTHING and left the
    # fallback 286-527 s of search_ai's 600 s. Only the FILE wall still bounds it.
    left = wall_s
    file_left = wall.remaining_s()       # the FILE wall (step 4), when the harness set one: the tighter bound wins
    if file_left is not None:
        left = min(left, file_left - (reserve_s or 0.0))     # r2h: and the delivery's reserve stays untouched
    improved = False
    if bool(getattr(verdict, "clean", False)):
        why, result = "not run: the class repairs made the part clean", None
    elif fallback is None:
        why, result = "not run: no fallback search configured", None
    elif left < MIN_FALLBACK_S:
        why, result = f"not run: {left:.0f} s of wall left (< {MIN_FALLBACK_S:g} s)", None
    else:
        EV.enter("fallback", wall_left_s=round(left, 1), **EV.NO_DEFECT)
        # HARD: the fallback (both starts, every in-flight check, the search's own final verdict) ends within `left`,
        # so the delivery keeps its reserve (`wall.phase`; before, the search's last checks ran 50-400 s past it)
        with wall.phase(time.monotonic() + left):
            result, best, verdict, improved, why = _run_fallback(fallback, judge, start, start_verdict, best,
                                                                 verdict, left, clock)
    EV.emit("fallback_end", ran=result is not None, reason=why)
    if trace is not None:
        trace.record("v5_fallback", line=why)
    return V5Outcome(seq=outcome, fallback=result, fallback_why=why, best=best, verdict=verdict, matches=matches,
                     notes=notes, fallback_improved=improved)


def _monotonic_at(at: float, clock: Callable[[], float]) -> float:
    """`at` on `clock` as a `time.monotonic` instant (the phase deadline is monotonic; tests hand in their own clock)."""
    return time.monotonic() + (at - clock())


def fallback_starts(judge: Any, start: Workspace, start_verdict: Any, best: Workspace,
                    verdict: Any) -> list[tuple[str, Workspace, Any]]:
    """The fallback's starts, in order, as (name, state, its full verdict).

    MEASURED (CRS v5 r2 fix I, the round-2 wave df39e5e29): v5 lost both files it lost to search_ai (0daa964f7139,
    7ab61ea7d641) because its fallback searched from the CLASS-REPAIRED state for its whole wall and ended unclean,
    while search_ai, from the START state, cleaned them in 32 s and 274 s. On both the class state was no more VALID
    than the start (0daa964f7139 had MORE panel passes, 3 against 1, and still lost), and of the 30 fallbacks run
    from a class-repaired state none was clean where search_ai was not. So: search_ai's OWN start first - the fallback
    is then search_ai, whole wall included - and the class-repaired state second with what that search leaves;
    unless the class loop made a part VALID that was not (score key 0), where it goes first, as before.

    LANE F: the class state also goes first when it is STRICTLY better than the start on the panel members it
    finished (`assemble.better_on_finished`: more passes, no member that passed on the start failing, layer 1 no
    worse). Measured (lane B, run subset-lane_b_cluster-202612040923-d067): on 5 files the class loop reached 3 of 4
    members, the fallback spent its whole wall from the 1-of-4 start, and the 3-of-4 state never got a search."""
    if best is start or start_verdict is None:
        return [("class-repaired" if best is not start else "start", best, verdict)]
    ordered = [("start", start, start_verdict), ("class-repaired", best, verdict)]
    first = (_valid_key(judge, verdict) > _valid_key(judge, start_verdict)
             or better_on_finished(start_verdict, verdict))
    return ordered[::-1] if first else ordered


def _valid_key(judge: Any, verdict: Any) -> int:
    s = _score(judge, verdict)
    return int(s[0]) if s else -1


def _score(judge: Any, verdict: Any) -> tuple | None:
    """`judge.score`; for an INCONCLUSIVE verdict its lower bound (lane F: the members that did not finish counted as
    not passing, so a state kept for being strictly better on the members that did is ranked by what it measured,
    never above it); None when even that cannot be had (ranks below every measured one)."""
    try:
        return tuple(judge.score(verdict))
    except InconclusiveVerdict:
        try:
            return tuple(judge.score(dataclasses.replace(verdict, inconclusive=False)))
        except Exception:  # noqa: BLE001 - not a dataclass verdict (a test's), or still unscorable
            return None
    except Exception:  # noqa: BLE001 - an unscorable verdict ranks below every measured one
        return None


def _rank(judge: Any, verdict: Any) -> tuple:
    """Clean first; between two CLEAN states the one that changed the part least (owner, 2026-11-29: no rigid
    movement limit, prefer the smallest change); otherwise the judge's score (`assemble.delivery_rank`)."""
    from meshpipeline.cad.repair_v4.verdict.assemble import delivery_rank

    return delivery_rank(verdict, _score(judge, verdict))


def _run_fallback(fallback: Fallback, judge: Any, start: Workspace, start_verdict: Any, best: Workspace,
                  verdict: Any, left: float, clock: Callable[[], float]) -> tuple[Any, Workspace, Any, bool, str]:
    """(the result kept, best state, its verdict, whether the fallback improved on the class loop, the row's line).
    The first start gets the whole `left`; the second only what the first left (and the file wall allows), and only
    when the first did not end clean. The best of the class loop's state and every search's best is kept (ties: the
    class loop's)."""
    starts = fallback_starts(judge, start, start_verdict, best, verdict)
    runs: list[tuple[str, float, Any]] = []
    skipped: list[str] = []
    budget = left
    for k, (name, ws0, v0) in enumerate(starts):
        if k:
            file_left = wall.remaining_s()
            budget = budget if file_left is None else min(budget, file_left)
            if budget < MIN_FALLBACK_S:
                break
        t = clock()
        try:
            got = fallback(ws0, v0, budget)
        except PanelWallExhausted as cut_by:
            # a check the search could not do without (its start's verdict) was cut at the fallback's hard end: the
            # search measured nothing, the class loop's state stands
            cut = f"search_ai from the {name} state cut at its phase's end ({cut_by})"
            if not runs:
                return None, best, verdict, False, "; ".join([*skipped, cut]) + "; no better than the class loop"
            break
        except (InconclusiveVerdict, CheckerUnavailable) as lost:
            # LANE F: the checker could not judge something INSIDE the search (its start's panel, re-judged later
            # and clipped harder). That is not the input and not the output: the file is not lost to it - the class
            # loop's state stands, and the next start (if any) still runs. Measured: 5 of 7 files ended
            # `checker_failed` here, every one holding a 3-of-4 state.
            skipped.append(f"search_ai from the {name} state could not be judged ({type(lost).__name__}: {lost})")
            budget -= clock() - t
            continue
        runs.append((name, budget, got))
        budget -= clock() - t
        if bool(getattr(runs[-1][2], "clean", False)):
            break
    if not runs:
        return None, best, verdict, False, "; ".join(skipped) + "; no better than the class loop"
    kept, improved = runs[0][2], False
    for _name, _s, r in runs:
        if bool(getattr(r, "changed", False)) and _rank(judge, r.best_verdict) > _rank(judge, verdict):
            kept, best, verdict, improved = r, r.best, r.best_verdict, True
    lines = [f"search_ai from the {name} state with {s:.0f} s: "
             f"{'clean' if getattr(r, 'clean', False) else 'not clean'} ({getattr(r, 'reason', '?')})"
             for name, s, r in runs]
    lines += skipped
    if len(starts) > len(runs) + len(skipped) and not bool(getattr(runs[-1][2], "clean", False)):
        lines.append(f"the {starts[len(runs) + len(skipped)][0]} start not run: {max(budget, 0.0):.0f} s left")
    why = "; ".join(lines) + ("; improved on the class loop" if improved else "; no better than the class loop")
    return kept, best, verdict, improved, why
