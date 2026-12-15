# Responsibility: Build the CFD simplification package of a STEP part: every feature a flow mesh may lose, removed together, written as a new STEP - what the CFD cost gate meshes to count the cells it saves (docs/simplification/CFD-NOTES.md).
# Boundaries: geometry only; decides nothing about flow and meshes nothing. It never overwrites its input, keeps the owner's fastener seats, and keeps to the removal's clock.
# Collaborates with: cad/simplify/recognise.py (the candidates), cad/simplify/simplify.py (_fastener_context, remove_features, the overlap rule, t0_checks), cad/repair/conservative.py (_write_step).
"""THE CFD PACKAGE: what a flow mesh may lose, all at once.

The FEA simplification removes what a stiffness check allows, feature by feature, and keeps the part's smallest
feature - the one snappy's feature refinement follows - so it saves no CFD cells (DEVLOG, 14 Dec). The CFD gate asks a
different question of the whole package: mesh it as the run would, and keep it only if it saves cells. So the package
is every candidate the rules let through, with no stiffness check and no test load:

- kept, as in the FEA path: a slot end, a hole another solid passes through (occupancy), a fastener's seat (owner,
  13 Dec), a feature the reviewer keeps, and one on more than one solid of an assembly;
- not applied, being the FEA check's own: the test load's end zones, and the inside corner (a stress singularity,
  nothing to a flow mesh - snappy refines a sharp edge, and the gate counts what that costs);
- applied, being the geometry's: an assembly's removal never pushes one solid into another (overlap_making), and the
  part must come out a valid closed solid. Its volume change is measured, never capped: the flow check decides that
  (sk08's four holes are a ninth of its volume, and moved its drag 2-4%).
"""
from __future__ import annotations

import time
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.cad.simplify.contracts import FeatureKind
from meshpipeline.cad.simplify.simplify import _kernel_in_children

#: why a candidate is not in the package, by the rule that keeps it (or the cap, past CAD_SIMPLIFY_CFD_MAX_FEATURES),
#: or because the package was asked for other kinds of feature (`kinds`: out_of_scope)
KEPT = {"not_removable", "occupied", "fastener_seat", "reviewer_kept", "across_solids", "over_feature_cap",
        "out_of_scope"}
#: the features that shape the flow over a surface - its rounds and its chamfers, which set where a flow separates
#: (holeplate_r4, 15 Dec: its four outline rounds sharpened moved drag 0.79%, its twelve holes filled 0.04%) - as
#: against the holes the HOLES package removes alone
SHAPING = frozenset({FeatureKind.blend, FeatureKind.chamfer})


@dataclass
class CfdPackage:
    """What build_package made: the features removed, every other candidate and why it stayed, and the measures."""
    removed: list[str] = field(default_factory=list)
    #: what kind each removed feature is (FeatureKind's value)
    removed_kinds: dict[str, str] = field(default_factory=dict)
    kept: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    candidates: int = 0
    volume_change: float | None = None
    seconds: float = 0.0

    def to_dict(self) -> dict:
        return {"removed": list(self.removed), "removed_count": len(self.removed),
                "removed_kinds": dict(self.removed_kinds), "kept": dict(self.kept),
                "failed": dict(self.failed), "candidates": self.candidates, "volume_change": self.volume_change,
                "seconds": round(self.seconds, 1)}


class PackageRefused(RuntimeError):
    """No package: nothing could be removed, or what was removed is not a valid closed part."""

    def __init__(self, why: str, package: CfdPackage):
        super().__init__(why)
        self.package = package


@_kernel_in_children
def build_package(source: Path, destination: Path, *, keep: Collection[str] = (),
                  remove_s: float | None = None, max_features: int | None = None,
                  kinds: Collection[FeatureKind] | None = None) -> CfdPackage:
    """Remove the CFD package from the STEP `source` and write it to `destination`. `keep`: candidate ids that stay
    (a reviewer's). `kinds`: only features of these kinds are removed (the rest stay, out_of_scope); every kind when
    None. Raises PackageRefused when there is nothing to write.

    SMALLEST FIRST, up to CAD_SIMPLIFY_CFD_MAX_FEATURES: snappy's feature level follows the part's smallest feature
    (cad/analysis.recommend_refinement), so only removing the smallest lowers it. Each removal kernel call runs in a
    child the removal's clock stops (CAD_SIMPLIFY_CFD_REMOVE_S): pedal_driven_pump's 899 candidates ran past 20 minutes
    in this process."""
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.repair.conservative import _write_step
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    from meshpipeline.cad.simplify.recognise import recognise
    from meshpipeline.cad.unit_evidence import parser_applied_unit

    t0 = time.monotonic()
    src, dest = Path(source), Path(destination)
    if src.resolve() == dest.resolve():
        raise ValueError("the package is written as a new file; it never overwrites the input")
    shape = _read_shape(src)
    candidates, diag = recognise(shape)
    out = CfdPackage(candidates=len(candidates))
    parts = V.solid_parts(shape)
    on_solid = V.face_solids(shape, [p.solid for p in parts]) if parts is not None else []
    occupied, seats = S._fastener_context(shape, candidates, diag)
    chosen = []
    for c in candidates:
        where = {on_solid[i - 1] if 1 <= i <= len(on_solid) else -1 for i in c.faces} if on_solid else {0}
        why = ("not_removable" if c.kind is FeatureKind.slot_end or not c.removable
               else "occupied" if c.id in occupied
               else "fastener_seat" if c.id in seats
               else "reviewer_kept" if c.id in keep
               else "out_of_scope" if kinds is not None and c.kind not in kinds
               else "across_solids" if len(where) != 1 or -1 in where
               else "")
        if why:
            out.kept[c.id] = why
        else:
            chosen.append(c)
    chosen.sort(key=lambda c: (float(c.feature_size), c.id))
    cap = int(scfg.CAD_SIMPLIFY_CFD_MAX_FEATURES if max_features is None else max_features)
    for c in chosen[max(0, cap):]:
        out.kept[c.id] = "over_feature_cap"
    chosen = chosen[:max(0, cap)]
    if not chosen:
        out.seconds = time.monotonic() - t0
        raise PackageRefused("no candidate feature may be removed for the flow mesh", out)
    all_sigs = [g for g, _ in V.face_sigs(shape)]
    sigs = {c.id: tuple(all_sigs[i - 1] for i in c.faces) for c in chosen}
    by_id = {c.id: c for c in chosen}
    bounds = {c.id: S.material_bound(c) for c in chosen}
    tol = 1e-5 * diag
    deadline = time.monotonic() + float(scfg.CAD_SIMPLIFY_CFD_REMOVE_S if remove_s is None else remove_s)
    memo: dict = {}
    # FAIL FAST, CALL BY CALL: a removal that does not finish in a few seconds is counted as one the kernel could not
    # make, and the clock goes on to the rest (S.CALL_CAP)
    token = S.CALL_CAP.set(float(scfg.CAD_SIMPLIFY_CFD_CALL_S))
    try:
        simplified, removed, failed = S.remove_features(shape, [(c.id, sigs[c.id]) for c in chosen], tol,
                                                        deadline=deadline, bounds=bounds, memo=memo)
        assembly = S.Assembly(parts, on_solid, all_sigs) if parts is not None else None
        simplified, removed = S._without_new_corners(shape, simplified, removed, by_id, sigs, tol, failed,
                                                     deadline=deadline, bounds=bounds, assembly=assembly, memo=memo,
                                                     corners=False)
    finally:
        S.CALL_CAP.reset(token)
    out.failed = dict(failed)
    out.removed = list(removed)
    out.removed_kinds = {fid: by_id[fid].kind.value for fid in removed if fid in by_id}
    if not removed:
        out.seconds = time.monotonic() - t0
        raise PackageRefused("the kernel removed none of the package's features", out)
    try:
        t = S.t0_checks(shape, simplified)
    except S.SimplifyRefused as exc:
        # the volume cap is the FEA attempt's: here only a part that is not a valid closed solid is refused
        t = dict(exc.measurements or {})
        if (not t.get("valid", True) or not t.get("closed", True) or t.get("unmeasured")
                or t.get("solids_before") != t.get("solids_after")):
            out.seconds = time.monotonic() - t0
            raise PackageRefused(str(exc), out) from None
    out.volume_change = t.get("volume_change")
    _write_step(simplified, dest, unit=parser_applied_unit(src))
    out.seconds = time.monotonic() - t0
    return out


__all__ = ["KEPT", "SHAPING", "CfdPackage", "PackageRefused", "build_package"]
