# Responsibility: Decide what each finding of a concluded review may do: block the job, ask for a rebuild, or stand as a concern.
# Owns: the wrong-problem taxonomy, the builder's levers as a review may name them, the brief-citation
#   check, the measured vetoes, and the per-finding judgement.
# Boundaries: pure. Validity is the gates'; this only reads a review's findings, the brief and the
#   measurements the gates already took.
"""A REVIEW MAY FAIL A JOB ONLY WHEN THE MESH IS THE WRONG PROBLEM.

The deterministic gates - structure, quality bars, passages, boundaries present and typed, the trial
solve - decide whether a mesh is VALID. Over a mesh that passed them all, a review can say four
things, and this module decides which one each finding that did not pass is:

* BLOCKING - the mesh represents a different problem than the user asked for. Only one of the fixed
  WRONG_PROBLEM classes below, backed by an inspection of the mesh, quoting the confirmed fact or
  brief requirement it contradicts, and not contradicted by a measurement the gates already took.
* IMPROVE - a rebuild is asked for: the finding quotes a brief requirement, names one of the
  builder's real levers and says what to change. A blocking finding may ask for one too. Whether the
  change really produces a different case is the builder's to find out - a retry that would write
  the case already reviewed is stopped before it meshes.
* CONCERN - everything else: partial, coarser than ideal, locally rough, or a claim the review could
  not tie to the brief. Listed plainly on the delivery; never a rebuild, never a failure.
* (PASS - the axis is met; not judged here.)

Night of 2026-10-01: a literal reviewer model failed good meshes on bars of its own - "the config
has no wake region", "2.4 of 5 layers is not five" - and passed the same numbers on the next
attempt. Under these rules those findings are concerns: the mesh is delivered with them listed.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

#: THE WRONG-PROBLEM TAXONOMY - the only grounds on which a review may fail a job. Fixed and
#: general: a class names a way a mesh can stand for a different problem than the one confirmed,
#: never a part or a criterion. Each maps to the plain words the user reads.
WRONG_PROBLEM: dict[str, str] = {
    "wrong_side_meshed": "the wrong side of the body was meshed (the cells fill the solid, or the "
                         "outside instead of the flow passage)",
    "missing_geometry": "a part of the confirmed geometry is missing from the mesh",
    "wrong_scale": "the mesh is at the wrong scale for the confirmed part size and units",
    "wrong_flow_setup": "the flow setup contradicts what was confirmed (openings swapped, the flow "
                        "direction or the outer-domain margins wrong, or the body touching the "
                        "outer boundary)",
    "wrong_boundaries": "a boundary contradicts what was confirmed (an opening typed as a wall or "
                        "the reverse, a ground or symmetry plane missing, misplaced or cutting the "
                        "body)",
    "no_flow_path": "there is no flow path from the inlet to the outlet through the fluid",
    "shape_changed": "the meshed surface materially differs from the CAD shape",
    "junk_regions": "the mesh has disconnected cell regions apart from the flow region",
    "requirement_absent": "something the brief requires is entirely absent from the mesh",
}
#: What a finding names when it is not a wrong-problem claim.
NOT_WRONG_PROBLEM = "none"

#: THE BUILDER'S LEVERS, in the words a finding may name. Every engine's builder authors the
#: refinement and writes the approved boundaries; layers and the domain exist only where the
#: engine and the workflow have them (builder_levers).
LEVERS: tuple[str, ...] = ("domain", "refinement", "layers", "boundaries")
#: What a finding names when it asks for no change.
NO_LEVER = "none"

#: A quote shorter than this cannot identify a requirement ("mesh", "the wake").
MIN_QUOTE_CHARS = 10


def builder_levers(spec, purpose: str) -> tuple[str, ...]:
    """The levers this engine's builder has for this workflow, from what both DECLARE."""
    from meshpipeline.engines.purposes import topology_of
    have = {"refinement", "boundaries"}
    delivered = getattr(spec, "delivered_mesh", None)
    if delivered is not None and getattr(delivered, "prism_layers", False):
        have.add("layers")
    if topology_of(purpose or "") == "external":
        have.add("domain")       # an outer domain the builder sizes; a cavity or a solid has none
    return tuple(lever for lever in LEVERS if lever in have)


_SPLIT = re.compile(r"\.\.\.|…")


def _norm(text: str) -> str:
    # NFKC folds y⁺ to y+ and similar; punctuation and quote styles never decide a citation
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = re.sub(r"[^\w+%.]+", " ", t)
    return re.sub(r"\s+", " ", t).strip(" .")


def brief_quote_found(quote: str, brief_text: str) -> bool:
    """Is `quote` really in the brief? Word for word after folding case, spacing and punctuation;
    an ellipsis may join fragments, which must appear in order. Too short to identify a requirement
    is not a citation."""
    fragments = [_norm(f) for f in _SPLIT.split(str(quote or ""))]
    fragments = [f for f in fragments if f]
    if not fragments or sum(len(f) for f in fragments) < MIN_QUOTE_CHARS:
        return False
    if sum(len(f.split()) for f in fragments) < 2:
        return False
    haystack = _norm(brief_text)
    pos = 0
    for f in fragments:
        at = haystack.find(f, pos)
        if at < 0:
            return False
        pos = at + len(f)
    return True


def _inspected(finding, ledger) -> bool:
    """Backed by something the reviewer LOOKED at - an inspection or a view of this mesh. A gate or
    a metric never is: those are the gates' own verdicts, and the review does not re-judge them."""
    from meshpipeline.contracts.evidence_ledger import RenderViewEvidence, TargetInspectionEvidence
    if ledger is None:
        return False
    for eid in getattr(finding, "evidence_ids", ()) or ():
        rec = ledger.get(eid)
        if (isinstance(rec, (TargetInspectionEvidence, RenderViewEvidence))
                and getattr(rec, "usable", False)):
            return True
    return False


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


#: Why a wrong-problem claim on a valid FEA mesh stands only as a concern.
FEA_NEVER_FAILED = ("the measured checks call this FEA mesh valid - a review explains it and adds "
                    "concerns, it never fails it")


def fea_valid(measured: Mapping | None) -> bool:
    """Whether the measurements say this is an FEA job's VALID mesh (measurements_from)."""
    m = measured if isinstance(measured, Mapping) else {}
    from meshpipeline.engines.fea_review import is_fea
    return is_fea(m.get("purpose")) and m.get("fea_valid") is True


#: The FEA axes a measurement settles outright, and the measurement that does (engines/fea_review).
SETTLED_AXES = {"fea_faces_named": "fea_faces_complete"}


def settled_by_measurement(axis_key: str, measured: dict | None) -> str:
    """Why a measurement the run took SETTLES this axis as met, in plain words, or "". A finding on such an axis
    that did not pass is recorded as passed: the face count is a count, never a judgement (fb44fed7, 27 Oct: a
    valid 11-part mesh read "FAIL" over 142 named faces against 146, the 4 others skins MESH-8 left out)."""
    m = measured or {}
    key = SETTLED_AXES.get(str(axis_key))
    if key and m.get(key) is True:
        return ("measured: every CAD face is a named group in every solver file or accounted for - "
                + (str(m.get("fea_faces_words") or "").strip() or "left out for a measured reason"))
    return ""


def settle(findings, measured: dict | None) -> tuple:
    """The findings with every one a measurement settles recorded as passed, its reason appended."""
    import dataclasses

    out = []
    for f in findings or ():
        why = "" if getattr(f, "passed", True) else settled_by_measurement(getattr(f, "axis_key", ""), measured)
        if why and dataclasses.is_dataclass(f) and not isinstance(f, type):
            f = dataclasses.replace(f, passed=True, wrong_problem="", builder_change="", change_request="",
                                    finding=(str(getattr(f, "finding", "") or "") + f" [Settled - {why}]").strip())
        out.append(f)
    return tuple(out)


def review_passes(findings, measured: dict | None) -> bool:
    """Whether an accepted review PASSES: every finding passed (after settle), or the job is an FEA job whose mesh
    the measurements call valid - its verdict is the measured checks' (application/final_result.limits_decide_for),
    and what did not pass stands as concerns. No AI finding turns a valid FEA mesh into a FAIL."""
    return fea_valid(measured) or not any(getattr(f, "passed", True) is False for f in findings or ())


def measured_veto(wrong_problem: str, axis_key: str, measured: dict | None) -> str:
    """A measurement the gates already took that CONTRADICTS a wrong-problem claim, in plain words,
    or "". Only checks that are certain: a claim no measurement speaks to stands on its evidence."""
    m = measured or {}
    if wrong_problem == "junk_regions":
        regions = _num(m.get("regions"))
        if regions is not None and regions <= 1:
            return "the mesh was measured as one connected region"
    if wrong_problem == "wrong_scale":
        body, ruler = _num(m.get("body_length_m")), _num(m.get("reference_length_m"))
        if body and ruler and 0.2 <= body / ruler <= 5.0:
            return (f"the measured body length ({body:.4g} m) matches the confirmed reference "
                    f"length ({ruler:.4g} m) in scale")
    if wrong_problem in ("shape_changed", "missing_geometry") and m.get("cad_follows_body") in ("concern", "rebuild"):
        # LAD-cfd-tmp12 (4 Dec standing rule): THE CAD CHECK IS A NOTE ON A DELIVERED MESH, NEVER A REASON TO FAIL
        # ONE. Measured as not following the part, how far it is off is told beside the valid mesh (the CAD check's
        # own record), so a review's shape or missing-part claim on what that check measured stands as a concern
        return ("the CAD check measured how closely this mesh follows your CAD, and what it found is told with the "
                "mesh")
    if wrong_problem == "shape_changed":
        # VER-21: THE CAD CHECK'S BODY-RELATIVE MEASURE DECIDES WHAT IT MEASURES (VER-20). Measured as following
        # the part, a shape claim is not accepted.
        body = m.get("cad_follows_body")
        if body == "pass":
            return ("the CAD check measured the wall within the part's own thickness, and within half a percent of "
                    "its size, of the CAD")
        raw = m.get("surface_deviation")
        sd: dict = raw if isinstance(raw, dict) else {}
        p95 = _num(sd.get("p95_ratio"))
        beyond = _num(sd.get("frac_beyond_one_cell"))
        if p95 is not None and p95 <= 1.0 and (beyond is None or beyond <= 0.01):
            return "the measured surface deviation keeps the wall within one cell of the CAD"
    if wrong_problem == "requirement_absent" and "layer" in str(axis_key).lower():
        coverage = _num(m.get("layer_coverage_pct"))
        if coverage is not None and coverage > 1.0:
            return f"prism layers were measured on {coverage:.1f}% of the wall - present, not absent"
        if coverage is not None:
            # LAD-cfd-tmp12: layer coverage is a note on a delivered mesh - even none at all is told, never a failure
            return f"prism layers were measured on {coverage:.1f}% of the wall, and that is told with the mesh"
    return ""


@dataclass(frozen=True)
class Judgement:
    axis_key: str
    #: the WRONG_PROBLEM class this finding was accepted under, or "" - only these can fail a job
    blocking: str = ""
    #: whether it may ask the builder for a rebuild
    improve: bool = False
    #: why it stands only as a concern (or why a claimed class was not accepted), in plain words
    reason: str = ""
    #: "material" or "minor" - how prominently a concern is shown on the delivery
    severity: str = "minor"

    @property
    def concern(self) -> bool:
        return not self.blocking


def judge(finding, *, brief_text: str, levers: tuple[str, ...], ledger,
          measured: dict | None = None) -> Judgement | None:
    """BLOCKING, IMPROVE and CONCERN for one finding that did not pass; None for one that passed."""
    if getattr(finding, "passed", True):
        return None
    key = str(getattr(finding, "axis_key", ""))
    quote = str(getattr(finding, "brief_requirement", "") or "").strip()
    cited = brief_quote_found(quote, brief_text)
    looked = _inspected(finding, ledger)
    severity = ("material" if str(getattr(finding, "severity", "") or "").lower() == "material"
                else "minor")

    claim = str(getattr(finding, "wrong_problem", "") or "").strip().lower()
    blocking, reason = "", ""
    if claim and claim != NOT_WRONG_PROBLEM:
        if claim not in WRONG_PROBLEM:
            reason = "it names no recognised way the mesh could be the wrong problem"
        elif not quote:
            reason = "it cites no confirmed fact or brief requirement it contradicts"
        elif not cited:
            reason = "the fact it quotes is not in your brief or the confirmed setup"
        elif not looked:
            reason = "it is not backed by an inspection of the mesh"
        else:
            reason = measured_veto(claim, key, measured)
            if not reason:
                blocking = claim
        if not blocking:
            severity = "material"    # a wrong-problem claim that could not be confirmed is shown prominently

    lever = str(getattr(finding, "builder_change", "") or "").strip().lower()
    improve = bool(cited and looked and lever in levers
                   and str(getattr(finding, "change_request", "") or "").strip())
    if fea_valid(measured):
        # AN FEA MESH THE MEASUREMENTS CALL VALID IS NEVER FAILED BY A REVIEW, and never rebuilt on
        # one: its plan is the deterministic driver's (engines/fea_driver), and the review explains
        # it and adds concerns. 14 of 24 valid FEA meshes on 2026-10-22 were failed as "the wrong
        # problem" over the preview's single surface group.
        if blocking or claim not in ("", NOT_WRONG_PROBLEM):
            reason = FEA_NEVER_FAILED
            severity = "material"
        blocking, improve = "", False
    if not blocking and not reason:
        reason = ("" if improve else
                  "it cites no requirement from your brief" if not quote else
                  "the requirement it quotes is not in your brief" if not cited else
                  "it names no change the builder can make" if lever not in levers else
                  "it does not say what to change"
                  if not str(getattr(finding, "change_request", "") or "").strip() else
                  "it is not backed by an inspection of the mesh")
    return Judgement(key, blocking=blocking, improve=improve, reason=reason, severity=severity)


def judge_all(findings, *, brief_text: str, levers: tuple[str, ...], ledger,
              measured: dict | None = None) -> dict[str, Judgement]:
    """{axis_key: Judgement} for every finding that did not pass."""
    out: dict[str, Judgement] = {}
    for f in findings or ():
        j = judge(f, brief_text=brief_text, levers=levers, ledger=ledger, measured=measured)
        if j is not None:
            out[j.axis_key] = j
    return out


def measurements_from(manifest: Mapping | None, state: Mapping | None) -> dict:
    """The measurements the vetoes read, from the manifest the gates wrote and the approved facts."""
    def _mapping(value) -> Mapping:
        return value if isinstance(value, Mapping) else {}

    mf, st = _mapping(manifest), _mapping(state)
    q = _mapping(mf.get("quality"))
    out: dict = {"regions": q.get("regions"), "layer_coverage_pct": q.get("layer_coverage_pct"),
                 "surface_deviation": q.get("surface_deviation"),
                 "reference_length_m": st.get("reference_length_m")}
    # THE JOB'S SAVED PURPOSE (the intake's mapping) and, for an FEA job, the measured validity -
    # the hard pass/fail the review may explain but never overturn (engines/fea_review)
    from meshpipeline.engines import fea_review
    purpose = str(st.get("purpose") or "")
    if purpose:
        out["purpose"] = purpose
    if fea_review.is_fea(purpose):
        out["fea_valid"] = fea_review.measured_valid(q)
        # EVERY CAD FACE NAMED OR ACCOUNTED FOR (engines/fea_review.face_accounting), as the run measured it
        acc = _mapping(q.get("fea_faces"))
        if acc:
            out["fea_faces_complete"] = acc.get("complete") is True
            out["fea_faces_words"] = fea_review.faces_words(acc)
    # NOTE-xx: THE TYPED ASKS' OUTCOMES (the route's asked-against-built report in quality.json), so the review's
    # line never says the brief passes over asks that were not met (3 Dec: "it passes" beside "0 met")
    # - only what someone typed: a row we proposed ourselves (`proposed`) is no ask of theirs
    # WORD-tmp1: counted by the one tally the headline and the closing message read (mesh_requirements.asks_tally)
    from meshpipeline.engines.mesh_requirements import asks_tally
    tally = asks_tally(_mapping(q.get("requirements")))
    if tally["total"]:
        out["asks_total"] = tally["total"]
        out["asks_missed"] = tally["missed"]
    # VER-21: the CAD check's verdict on following the body (VER-20), the measure a shape claim is held to
    fid = _mapping(_mapping(q.get("cad_fidelity")).get("verdicts")).get("follows_body")
    if fid:
        out["cad_follows_body"] = str(fid)
    box = _mapping(mf.get("geometry")).get("body_box")
    if isinstance(box, dict):
        try:
            out["body_length_m"] = max(float(box["xmax"]) - float(box["xmin"]),
                                       float(box["ymax"]) - float(box["ymin"]),
                                       float(box["zmax"]) - float(box["zmin"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def asks_for_rebuild(axis_findings) -> bool:
    """Whether a recorded review asks for a rebuild. A record written before findings were judged
    (an in-flight job across a deploy) carries no `improve` key and keeps the old meaning: any
    finding that did not pass asked for one."""
    rows = [f for f in (axis_findings or []) if isinstance(f, dict)]
    if not any("improve" in f for f in rows):
        # unjudged: a FAIL with no recorded findings, or any finding that did not pass, rebuilds
        return not rows or any(f.get("passed") is False for f in rows)
    return any(f.get("improve") is True for f in rows)


def blocking_findings(axis_findings) -> list[dict]:
    """The recorded findings that make the mesh the wrong problem - the only ones that fail a job."""
    return [f for f in (axis_findings or [])
            if isinstance(f, dict) and f.get("passed") is False
            and str(f.get("blocking") or "") in WRONG_PROBLEM]


__all__ = ["review_passes", "SETTLED_AXES", "settle", "settled_by_measurement", "FEA_NEVER_FAILED", "LEVERS", "MIN_QUOTE_CHARS", "NOT_WRONG_PROBLEM", "NO_LEVER", "WRONG_PROBLEM",
           "Judgement", "asks_for_rebuild", "blocking_findings", "brief_quote_found", "fea_valid",
           "concern_retry_spent",
           "builder_levers", "judge", "judge_all", "measured_veto", "measurements_from"]


def concern_retry_spent(state) -> bool:
    """ONE IMPROVEMENT RETRY FOR CONCERNS PER RUN. True when the review that just concluded found
    nothing that makes the mesh the wrong problem, and an EARLIER review of this run already did
    the same and asked for an improvement (which the run has spent). The run then ends and
    delivers its best valid mesh with the concerns listed (application/review_delivery) - a
    concern never buys a second rebuild, and never another engine (pipeline/engine_fallback)."""
    if blocking_findings(list(state.get("reviewer_axis_findings") or [])):
        return False
    now = int(state.get("retry_count", 0) or 0)
    for h in state.get("review_history") or []:
        if not isinstance(h, dict) or int(h.get("attempt") or 0) >= now:
            continue
        rows = [f for f in (h.get("findings") or []) if isinstance(f, dict)]
        if h.get("verdict") == "FAIL" and not blocking_findings(rows) and asks_for_rebuild(rows):
            return True
    return False
