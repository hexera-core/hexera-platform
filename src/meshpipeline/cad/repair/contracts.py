# Responsibility: Define the stable product report emitted by CAD repair inspection.
# Boundaries: typed report shape only; it reads no geometry and mutates nothing.
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum


class RepairMode(str, Enum):
    inspect = "inspect"
    repair = "repair"


class RepairProfile(str, Enum):
    conservative = "conservative"
    mesh_ready = "mesh_ready"
    manual_review = "manual_review"


class RepairTarget(str, Enum):
    standalone = "standalone"
    meshing = "meshing"


class RepairGoal(str, Enum):
    """What a repair run is FINISHING FOR. One loop, three finishing verdicts.

    A SEPARATE ENUM FROM `RepairTarget`, deliberately. `RepairTarget` is read by the inspect path
    and carried in the policy payload as a statement about what the caller WANTS from a file;
    adding a third member to it would change what those readers can receive. This enum is read
    only by `cad/repair/goal.py`, which decides how a finished run is judged:

    - `standalone`: clean CAD back. Kernel-clean plus a fast meshability score plus the semantic
      review; the product mesher is not involved.
    - `meshing`: make it meshable, then mesh. The verdict is the handback, and the product mesher
      runs once, at the end, on the winner.
    - `benchmark`: evaluation. The standalone verdict's shape, on the sealed track.
    """

    standalone = "standalone"
    meshing = "meshing"
    benchmark = "benchmark"


class RepairStatus(str, Enum):
    clean = "clean"
    repairable = "repairable"
    repaired = "repaired"
    unrepairable = "unrepairable"
    inconclusive = "inconclusive"


class DefectSeverity(str, Enum):
    info = "info"
    warning = "warning"
    error = "error"
    fatal = "fatal"


class DefectCode(str, Enum):
    invalid_brep = "invalid_brep"
    open_shell = "open_shell"
    wire_gap = "wire_gap"
    small_edge = "small_edge"
    small_face = "small_face"
    degenerate_edge = "degenerate_edge"
    curve_inconsistency = "curve_inconsistency"
    self_intersection = "self_intersection"
    non_manifold_surface = "non_manifold_surface"
    # A face or shell whose normal points the wrong way. ShapeFix repairs it, so it is repairable -
    # but it is NOT the same defect as a non-manifold surface and must not be reported as one.
    bad_orientation = "bad_orientation"
    # A sub-shape carrying a tolerance far above the rest of the part. Often the written trace of
    # a gap somebody already "fixed" by widening the tolerance until the kernel stopped objecting.
    tolerance_outlier = "tolerance_outlier"
    duplicate_surface_data = "duplicate_surface_data"
    engine_staging_failure = "engine_staging_failure"
    # Why gmsh would not mesh the part (cad/repair/mesh_probe.py), one per kind the probe names.
    # A shape can pass every kernel check and still fail here, so these are defects in their own
    # right, located on the face gmsh named when that face can be identified, unlocated otherwise.
    mesh_overlapping_facets = "mesh_overlapping_facets"
    mesh_edge_through_face = "mesh_edge_through_face"
    mesh_open_loop = "mesh_open_loop"
    mesh_periodic_surface = "mesh_periodic_surface"
    mesh_no_volume = "mesh_no_volume"
    mesh_timeout = "mesh_timeout"
    mesh_probe_error = "mesh_probe_error"
    mesh_other = "mesh_other"


@dataclass(frozen=True, slots=True)
class RepairPolicy:
    mode: RepairMode
    profile: RepairProfile
    target: RepairTarget
    engine: str = ""

    def to_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "profile": self.profile.value,
            "target": self.target.value,
            "engine": self.engine,
        }


@dataclass(frozen=True, slots=True)
class RepairInput:
    source_id: str
    sha256: str
    suffix: str
    interpretation_id: str
    unit: str
    basis: str
    size_bytes: int

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "sha256": self.sha256,
            "suffix": self.suffix,
            "interpretation_id": self.interpretation_id,
            "unit": self.unit,
            "basis": self.basis,
            "size_bytes": int(self.size_bytes),
        }


@dataclass(frozen=True, slots=True)
class RepairDefect:
    code: DefectCode
    severity: DefectSeverity
    message: str
    count: int = 1
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "code": self.code.value,
            "severity": self.severity.value,
            "message": self.message,
            "count": int(self.count),
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class RepairMeasurement:
    name: str
    value: object
    unit: str = ""

    def to_dict(self) -> dict:
        out = {"name": self.name, "value": self.value}
        if self.unit:
            out["unit"] = self.unit
        return out


@dataclass(frozen=True, slots=True)
class RepairReport:
    defects: tuple[RepairDefect, ...]
    measurements: tuple[RepairMeasurement, ...]
    operations: tuple[dict, ...]
    summary: str
    diagnostics: dict = field(default_factory=dict)
    #: THE LOCATED FAILURE POINTS: one entry per defective entity, with which entity it is, where
    #: it sits, how big it is, and whether it is on the part's outside or inside a cavity
    #: (cad/repair/localize.py). `defects` above is the SUMMARY - one entry per defect kind, with a
    #: count - and this is the detail a repair aims at and a reviewer reads.
    #:
    #: Empty is not "no defects": the surface path and older reports carry none, and a shape that
    #: OpenCASCADE calls invalid without attributing it to any entity legitimately has none
    #: either. That distinction is load-bearing for triage, which may only recommend an automatic
    #: repair for a defect it can point at.
    entities: tuple[dict, ...] = ()

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "defects": [d.to_dict() for d in self.defects],
            "measurements": [m.to_dict() for m in self.measurements],
            "operations": [dict(op) for op in self.operations],
            "diagnostics": dict(self.diagnostics),
            "entities": [dict(e) for e in self.entities],
        }

    @classmethod
    def from_dict(cls, payload: dict) -> RepairReport:
        """The report `to_dict` wrote, read back: how a repair HELD FOR REVIEW is restored on the
        approved run rather than repaired a second time (application/repair_held.py)."""
        return cls(
            defects=tuple(RepairDefect(code=DefectCode(d["code"]),
                                       severity=DefectSeverity(d["severity"]),
                                       message=str(d.get("message") or ""),
                                       count=int(d.get("count") or 1),
                                       details=dict(d.get("details") or {}))
                          for d in payload.get("defects") or ()),
            measurements=tuple(RepairMeasurement(name=str(m["name"]), value=m.get("value"),
                                                 unit=str(m.get("unit") or ""))
                               for m in payload.get("measurements") or ()),
            operations=tuple(dict(op) for op in payload.get("operations") or ()),
            summary=str(payload.get("summary") or ""),
            diagnostics=dict(payload.get("diagnostics") or {}),
            entities=tuple(dict(e) for e in payload.get("entities") or ()))


@dataclass(frozen=True, slots=True)
class RepairResult:
    status: RepairStatus
    input: RepairInput
    policy: RepairPolicy
    report: RepairReport
    output: dict | None = None

    def to_dict(self) -> dict:
        return {
            "status": self.status.value,
            "input": self.input.to_dict(),
            "policy": self.policy.to_dict(),
            "report": self.report.to_dict(),
            "output": dict(self.output) if self.output is not None else None,
        }


def status_from_defects(defects: Sequence[RepairDefect]) -> RepairStatus:
    severities = {d.severity for d in defects}
    if DefectSeverity.fatal in severities:
        return RepairStatus.unrepairable
    if DefectSeverity.error in severities:
        return RepairStatus.repairable
    return RepairStatus.clean


def clean_report(
    summary: str,
    measurements: Sequence[RepairMeasurement] = (),
    diagnostics: dict | None = None,
) -> RepairReport:
    return RepairReport(
        defects=(),
        measurements=tuple(measurements),
        operations=({"name": "inspect", "mutated": False},),
        summary=summary,
        diagnostics=diagnostics or {},
    )
