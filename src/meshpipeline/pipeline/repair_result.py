# Responsibility: Read the repair engine's result (`RepairResultV5`, CRS v5 beta spec "Contract")
#                 off what the repair recorded, decide whether it waits for a person, and render the
#                 job API's `repair` section from it - in plain words only.
# Owns: where the engine's result is looked for, the review decision (needs review vs the bypass),
#       the review items a waiting repair parks with, and the section's shape.
# Boundaries: PURE over dicts. It repairs nothing, reads no storage and never raises out of its
#             public functions: a result it cannot read is "no result", and the section says what
#             is known. Every string a customer reads passes contracts/repair_plain.
# Collaborates with: cad/repair/conservative.py (`repair_step_file`, whose report carries the
#                    result), pipeline/repair_attempt.py (the decision's caller),
#                    application/final_result.py (where the section is kept), api/v1/simulation.py
#                    (where it is served), application/repair_review_park.py (the park).
from __future__ import annotations

import dataclasses
import logging
import math
from collections.abc import Mapping
from typing import Any

from meshpipeline.contracts.repair_plain import (
    FLAG_WORDS,
    OUTCOMES,
    STATUS_WORDS,
    STATUSES,
    leaks,
    plain,
    type_key,
    type_words,
)

logger = logging.getLogger(__name__)

#: Where the engine's result may sit in the repair's measurements. PR 1 of the beta defines the
#: exact key; every spelling it might take is read, the first that holds a result wins.
RESULT_KEYS = ("repair_result_v5", "repair_result", "result_v5", "v5_result")
#: ...and the attribute names it may hang off the report object itself.
RESULT_ATTRS = ("repair_result_v5", "result_v5", "repair_result", "v5")

#: The op a person's acceptance of a waiting change travels as on the review re-run
#: (api/v1/repair_review.py turns an accepted item into a directive carrying its proposal's op).
#: It is NEVER handed to the repair planner: repair_attempt filters it out and reads it here.
ACCEPT_OP = "accept_change"

#: ...and the op a waiting change the person LEFT (or did not answer) travels as on the re-run.
LEAVE_OP = "leave_change"

#: The review item origin a waiting repair's items carry, so the review screen and the re-run can
#: tell them from the rules planner's.
REVIEW_ORIGIN = "change_review"


def _sub(obj: Any, key: str) -> Mapping[str, Any]:
    """`obj[key]` when it is a mapping, else {} - a record read defensively, never trusted."""
    value = obj.get(key) if isinstance(obj, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def _as_dict(value: Any) -> dict | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            out = to_dict()
            return dict(out) if isinstance(out, Mapping) else None
        except Exception:  # noqa: BLE001
            return None
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        try:
            return dataclasses.asdict(value)
        except Exception:  # noqa: BLE001
            return None
    return None


def extract(measured: Mapping | None = None, report: Any = None) -> dict | None:
    """The engine's result as a dict, or None (today's v3 run, or nothing readable)."""
    try:
        for attr in RESULT_ATTRS:
            got = _as_dict(getattr(report, attr, None)) if report is not None else None
            if got:
                return got
        # PR 1 (cad/repair/conservative.py) carries it in the report's `diagnostics`
        diagnostics = getattr(report, "diagnostics", None) if report is not None else None
        for key in RESULT_KEYS:
            got = _as_dict(diagnostics.get(key)) if isinstance(diagnostics, Mapping) else None
            if got:
                return got
        for key in RESULT_KEYS:
            got = _as_dict((measured or {}).get(key))
            if got:
                return got
    except Exception:  # noqa: BLE001 - an unreadable result is no result
        logger.debug("repair result: unreadable", exc_info=True)
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _count(value: Any) -> int | None:
    number = _num(value)
    return None if number is None else max(int(number), 0)


def over_threshold(problem: Mapping, allowed_mm: float | None) -> bool:
    change = _num(problem.get("change_mm"))
    return (change is not None and allowed_mm is not None and change > allowed_mm
            and str(problem.get("status") or "") == "fixed")


def review_threshold_mm(attempt: Mapping, allowed_mm: float | None) -> float | None:
    """The change past which a repair waits for a person, as this run applies it: the smaller of the run's
    declared auto-accept threshold (`auto_accept_mm`, which the engine's own `needs_review` is judged against)
    and the allowance `needs_review` here compares the measured change with. Either alone when only one is
    known; None when neither is. What the console says a review starts at - a threshold, never a cap."""
    known = [x for x in (_num(attempt.get("auto_accept_mm")), allowed_mm) if x is not None]
    return min(known) if known else None


def needs_review(result: Mapping | None) -> bool:
    """Whether the engine's result changed the part past what is accepted without a person: its
    own `needs_review`, or - when it does not say - any fixed problem moved past the allowance."""
    if not result:
        return False
    # THE MEASURED CHANGE DECIDES, whatever the engine's own flag says: the engine judges review
    # against the run's DECLARED threshold, which is usually none, so a 0.274 mm change against a
    # 0.05 mm allowance came back `needs_review: false` (found on PR 3's slug). A change past the
    # allowance always waits for a person unless the run carries the bypass.
    if result.get("needs_review") is True:
        return True
    if str(result.get("outcome") or "") in ("unchanged", "unrepairable"):
        return False            # nothing was kept, so nothing changed the part
    allowed = _num(result.get("allowed_change_mm"))
    biggest = _num(result.get("max_change_mm"))
    if biggest is not None and allowed is not None and biggest > allowed:
        return True
    return any(over_threshold(p, allowed) for p in result.get("problems") or ()
               if isinstance(p, Mapping))


#: The review item that stands for a change to the whole part, when the engine needs a review the
#: per-problem movements do not explain (a broader repair, a volume or size change).
WHOLE_PART_ID = "whole_part"


def accepted_ids(directives) -> frozenset[str]:
    """The waiting changes a person accepted on the review re-run (each `accept_change`'s targets)."""
    out: set[str] = set()
    for d in directives or ():
        if isinstance(d, Mapping) and d.get("op") == ACCEPT_OP:
            out.update(str(t) for t in (d.get("targets") or ()) if t)
            if d.get("defect_fingerprint"):
                out.add(str(d["defect_fingerprint"]))
    return frozenset(out)


def left_by_person(directives) -> bool:
    """Whether, on this review re-run, a person left (or never answered) a waiting change."""
    return any(isinstance(d, Mapping) and d.get("op") == LEAVE_OP for d in directives or ())


def accepted_by_person(directives, result: Mapping | None = None) -> bool:
    """Whether a person accepted EVERY change waiting for them - never "some acceptance means all".

    The review re-run carries an `accept_change` for each change accepted and a `leave_change` for
    each one left or unanswered (api/v1/repair_review.run_review). Any leave and the repair is not
    applied. With no leave, every waiting change was accepted - the person approved the repair,
    whatever numbering the re-run's own result gives its problems (a re-run can find them in
    another order). A directive set with acceptances but no leave marker at all (an older park)
    is read item by item against this result's waiting items."""
    accepted = accepted_ids(directives)
    if left_by_person(directives) or not accepted:
        return False
    if result is None or any(isinstance(d, Mapping) and d.get("op") == ACCEPT_OP
                             and d.get("item_id") for d in directives or ()):
        return True
    waiting = {str(item["fingerprint"]) for item in review_items(result)}
    return bool(waiting) and waiting <= accepted


#: The attempt outcome of a run whose approved repair could not be restored (application/repair_held.py): the
#: run ends there, says so plainly and offers a re-run - it never repairs again on its own.
CANDIDATE_LOST = "candidate_lost"

#: `review_answer`'s two answers.
APPROVED, KEPT_ORIGINAL = "approved", "kept_original"


def review_answer(directives) -> str | None:
    """The person's answer to a WAITING CHANGE, as the review re-run carries it: APPROVED (every waiting change
    accepted), KEPT_ORIGINAL (any left or unanswered), or None - not a run answering a change review.
    An answered run restores the repair the person reviewed (application/repair_held.py); it never repairs again."""
    if not any(isinstance(d, Mapping) and d.get("op") in (ACCEPT_OP, LEAVE_OP) for d in directives or ()):
        return None
    return APPROVED if accepted_by_person(directives) else KEPT_ORIGINAL


def held_candidate(directives) -> dict | None:
    """The held repair the review was about (`candidate` on its accept/leave directives), or None."""
    for d in directives or ():
        if isinstance(d, Mapping) and d.get("op") in (ACCEPT_OP, LEAVE_OP) \
                and isinstance(d.get("candidate"), Mapping):
            return dict(d["candidate"])
    return None


def without_acceptances(directives) -> tuple:
    """The directives the repair planner may play: a person's accept or leave is not an operation."""
    return tuple(d for d in directives or () if not (isinstance(d, Mapping)
                                                      and d.get("op") in (ACCEPT_OP, LEAVE_OP)))


def review_items(result: Mapping) -> list[dict]:
    """One review item per change that waits for a person: what it was, where, how far it moved
    the part, and the proposal a person accepts (`ACCEPT_OP`). The repair review screen shows
    them with the before/after the repair viewer serves."""
    allowed = _num(result.get("allowed_change_mm"))
    items: list[dict] = []
    for raw in result.get("problems") or ():
        if not isinstance(raw, Mapping) or not over_threshold(raw, allowed):
            continue
        pid = str(raw.get("id") or f"p{len(items) + 1}")
        location = _sub(raw, "location")
        faces = [f for f in (location.get("faces") or ()) if f is not None]
        kind = type_key(raw.get("type"))
        change = _num(raw.get("change_mm"))
        items.append({
            "group_key": f"{REVIEW_ORIGIN}:{kind}",
            "defect_code": kind,
            "severity": "warning",
            "entity_type": "face",
            "entity_index": _face_index(faces[0]) if faces else 0,
            "fingerprint": pid,
            "measurements": {"change_mm": change, "allowed_change_mm": allowed,
                             "faces": [str(f) for f in faces][:50],
                             "points": [list(p) for p in (location.get("points") or ())
                                        if isinstance(p, (list, tuple))][:20]},
            "message": (f"Fixing this {type_words(kind)} moved the part by "
                        f"{_mm(change)}, more than the {_mm(allowed)} we apply without your "
                        "approval"),
            "origin": REVIEW_ORIGIN,
            "proposal": {"op": ACCEPT_OP, "targets": [pid], "source": "repair"},
            "camera": {},
        })
    if not items and needs_review(result):
        # A REVIEW NO SINGLE PROBLEM EXPLAINS (a broader repair, the part's volume or size moved):
        # one item for the whole part, so the park always has something to approve
        biggest = _num(result.get("max_change_mm"))
        items.append({
            "group_key": f"{REVIEW_ORIGIN}:{WHOLE_PART_ID}",
            "defect_code": WHOLE_PART_ID,
            "severity": "warning",
            "entity_type": "part",
            "entity_index": 0,
            "fingerprint": WHOLE_PART_ID,
            "measurements": {"change_mm": biggest, "allowed_change_mm": allowed,
                             "volume_ratio": _num(result.get("volume_ratio")),
                             "size_ratio": _num(result.get("size_ratio"))},
            "message": (f"The repair changed your part by up to {_mm(biggest)} overall, more "
                        "than is applied without your approval"),
            "origin": REVIEW_ORIGIN,
            "proposal": {"op": ACCEPT_OP, "targets": [WHOLE_PART_ID], "source": "repair"},
            "camera": {},
        })
    return items


def _face_index(face: Any) -> int:
    digits = "".join(ch for ch in str(face) if ch.isdigit())
    return int(digits) if digits else 0


def _mm(value: float | None) -> str:
    if value is None:
        return "an unmeasured amount"
    return f"{value:.3g} mm"


def _point_list(raw: Any) -> list[list[float]]:
    return [[float(c) for c in p][:3] for p in (raw or ())
            if isinstance(p, (list, tuple)) and len(p) >= 3
            and all(_num(c) is not None for c in p[:3])][:50]


def _problem(raw: Mapping, allowed_mm: float | None, pins: Mapping | None = None) -> dict:
    status = str(raw.get("status") or "")
    status = status if status in STATUSES else "not_fixed"
    kind = type_key(raw.get("type"))
    location = _sub(raw, "location")
    change = _num(raw.get("change_mm"))
    pid = str(raw.get("id") or "")
    points = _point_list(location.get("points"))
    if not points and pins and pid in pins:
        # A PROBLEM LOCATED ONLY BY FACES OR BODIES gets their centre (application/repair_viewer
        # pins), so every problem the console lists can be pinned in the 3D view
        points = _point_list([pins[pid]])
    return {
        "id": pid,
        "type": kind,
        "type_text": type_words(kind),
        "location": {"faces": [str(f) for f in (location.get("faces") or ())][:200],
                     "bodies": [str(b) for b in (location.get("bodies") or ())][:50],
                     "points": points},
        "status": status,
        "reason_text": plain(raw.get("reason_text"), STATUS_WORDS[status]),
        "change_mm": change,
        "over_allowed": change is not None and allowed_mm is not None and change > allowed_mm,
    }


def _flag(value: Any) -> str | None:
    """A flag the customer reads: the engine's flag key in plain words (`FLAG_WORDS`), a flag that
    already is plain words, or None (never shown by its key)."""
    text = " ".join(str(value or "").split())
    text = FLAG_WORDS.get(text, text)
    return text if text and not leaks(text) else None


#: Why the volume changed, when the repair joined overlapping parts: the overlap was counted once
#: per part before, so a smaller volume is the same material counted once - not damage.
OVERLAP_VOLUME_REASON = ("The volume changed because overlapping parts were joined: the space "
                         "they shared was counted twice before")


def _flags(raw: Any, problems: list[dict], volume_ratio: float | None = None) -> list[str]:
    """The result's flags in plain words; a volume LOSS explained when the part had overlapping
    parts (PR 3's job: -16% read as damage, but it was the double-counted overlap joined - by the
    overlap's own repair or by the broader one, so the problem's status does not decide it)."""
    joined = (volume_ratio is not None and volume_ratio < 1.0
              and any(p.get("type") == "overlap_self_intersection" for p in problems))
    out: list[str] = []
    for value in raw if isinstance(raw, (list, tuple)) else ():
        text = (OVERLAP_VOLUME_REASON if joined and str(value) == "volume_changed"
                else _flag(value))
        if text and text not in out:
            out.append(text)
    return out


def _counts(problems: list[dict]) -> dict:
    out = {"found": len(problems), "fixed": 0, "not_fixed": 0, "left_as_is": 0}
    for p in problems:
        out[p["status"]] = out.get(p["status"], 0) + 1
    return out


def _v3_section(attempt: Mapping) -> dict:
    """What today's (pre-v5) repair can say in the section's shape: no per-problem list - its
    defects are not the classes the spec names - but the outcome, the counts and the time."""
    ops = [o for o in attempt.get("operations") or () if isinstance(o, Mapping)]
    kept = sum(1 for o in ops if o.get("status") == "kept")
    remaining = len([d for d in attempt.get("defects_remaining") or () if isinstance(d, Mapping)])
    if not attempt.get("attempted"):
        outcome = "unrepairable" if attempt.get("outcome") == "refused" else "unchanged"
    elif attempt.get("resolved"):
        outcome = "repaired"
    else:
        outcome = "partly_repaired" if kept else "unchanged"
    # COUNTS ONLY FROM A REPAIR THAT RAN: a declined one records no defect list of its own (its
    # findings went to review items), and "0 found" beside "30 need an engineer's look" is false
    counts = ({"found": kept + remaining, "fixed": kept, "not_fixed": remaining, "left_as_is": 0}
              if attempt.get("attempted") else {})
    return {"engine": "v3", "outcome": outcome, "problems": [], "counts": counts,
            "meshers_passing": None, "meshers_total": None, "meshes_with_hexera": None, "max_change_mm": None,
            "allowed_change_mm": None, "volume_ratio": None, "size_ratio": None, "flags": [],
            "seconds": None, "spend_usd": None}


def meshes_with_hexera(result: Mapping) -> bool | None:
    """Does the repaired part mesh with Hexera (`RepairResultV5.meshes_with_hexera`)? A result stored before the field
    existed answers from its panel counts - every member passing, which included Hexera's own gmsh settings - so a
    historic job still reads sensibly; None when neither says."""
    got = result.get("meshes_with_hexera")
    if isinstance(got, bool):
        return got
    passing, total = _count(result.get("meshers_passing")), _count(result.get("meshers_total"))
    if total:
        return passing == total
    return None


def section(state: Mapping, *, choice: str) -> dict:
    """The job API's `repair` section for a finished run: the engine's result fields (spec
    "Contract") plus `choice`, `auto_accepted`, `needs_review` - plain words throughout.

    NEVER RAISES: a run whose repair recorded nothing readable gets the choice and `ran: False`."""
    try:
        return _section(state, choice=choice)
    except Exception:  # noqa: BLE001 - the section is a view; a broken one is a smaller one
        logger.warning("repair result: the section could not be built", exc_info=True)
        return {"choice": choice, "ran": False, "needs_review": False, "auto_accepted": False}


def _section(state: Mapping, *, choice: str) -> dict:
    from meshpipeline.pipeline.repair_goal import bypass_review
    # THE RUN'S OWN BYPASS, whatever the repair came to: a repair that declined records no review
    # decision, and the job must still say it was dispatched with the bypass
    base: dict[str, Any] = {"choice": choice, "ran": False, "needs_review": False,
                            "auto_accepted": False, "review_bypass": bypass_review(state)}
    if choice == "off":
        # THE CUSTOMER SKIPPED REPAIR: recorded on the run, in the words the run said it in
        from meshpipeline.pipeline.repair_goal import SKIPPED_TEXT
        return {**base, "skipped_by_request": True, "summary": SKIPPED_TEXT}
    attempt = _sub(state, "repair_attempt")
    if not attempt:
        return base
    if attempt.get("outcome") == CANDIDATE_LOST:
        # THE APPROVED REPAIR COULD NOT BE RESTORED: nothing was applied, and the closing says so
        return {**base, "candidate_lost": True,
                "candidate_unreachable": bool(_sub(attempt, "detail").get("unreachable"))}
    record = _sub(attempt, "result")
    # the review decision's copy, else the engine's own on the attempt record (PR 1 writes it there
    # on every exit, a refused repair included - `repair_attempt.repair_result_v5`)
    result: Mapping[str, Any] | None = _sub(record, "engine_result") or None
    for key in RESULT_KEYS:
        if result:
            break
        result = _sub(attempt, key) or None
    if not record and result:
        record = {"needs_review": needs_review(result),
                  "auto_accepted": bool(result.get("auto_accepted"))}
    out: dict[str, Any] = {**base, "ran": True,
                           "needs_review": bool(record.get("needs_review")),
                           "auto_accepted": bool(record.get("auto_accepted")),
                           "review_bypass": bool(record.get("review_bypass")
                                                 or base["review_bypass"]),
                           "waiting_for_review": bool(record.get("waiting_for_review")),
                           # whether the change was applied, and whether a person approved it
                           # (a review re-run) - a change that needed review is NOT "approved"
                           # merely because it was reviewed for
                           "applied": bool(record.get("applied", True)),
                           "accepted_by_person": bool(record.get("accepted_by_person")),
                           # the person kept their original on the review: nothing was applied
                           "declined_by_person": bool(record.get("declined_by_person")),
                           # CHANGE AND REPORT (owner 2026-12-04): past the auto-accept threshold with
                           # no review screen here - applied, reported and flagged, never withheld
                           "applied_without_review": bool(record.get("applied_without_review"))}
    if not result:
        return {**out, **_v3_section(attempt)}
    allowed = _num(result.get("allowed_change_mm"))
    pins = _sub(state, "repair_pins")
    problems = [_problem(p, allowed, pins) for p in result.get("problems") or ()
                if isinstance(p, Mapping)]
    outcome = str(result.get("outcome") or "")
    engine = str(result.get("engine") or "v5")
    out.update({
        "engine": engine if engine in ("v5", "v3") else "v5",
        "outcome": outcome if outcome in OUTCOMES else ("repaired" if problems and all(
            p["status"] == "fixed" for p in problems) else "unchanged"),
        "problems": problems,
        # COUNTS ONLY WHERE THE ENGINE LISTED THE PROBLEMS: v5 lists every one it found (an empty
        # list from v5 is a clean part); its v3 fallback lists none, and "0 found" from it would
        # say "nothing needed fixing" about a part v3 refused (found on the personal slug)
        "counts": _counts(problems) if problems or engine == "v5" else {},
        # DEPRECATED (owner decision 2026-12-05): the four-mesher panel's counts, carried only by results stored
        # before; `meshes_with_hexera` is what the customer reads
        "meshers_passing": _count(result.get("meshers_passing")),
        "meshers_total": _count(result.get("meshers_total")),
        "meshes_with_hexera": meshes_with_hexera(result),
        "max_change_mm": _num(result.get("max_change_mm")),
        "allowed_change_mm": allowed,
        "review_threshold_mm": review_threshold_mm(attempt, allowed),
        "volume_ratio": _num(result.get("volume_ratio")),
        "size_ratio": _num(result.get("size_ratio")),
        "flags": _flags([*(result.get("flags") or ()),
                         *((APPLIED_WITHOUT_REVIEW,) if out["applied_without_review"] else ())],
                        problems, _num(result.get("volume_ratio"))),
        "seconds": _num(result.get("seconds")),
        "spend_usd": _num(result.get("spend_usd")),
        # the verifier's one paragraph: what changed and why it is still the customer's part (CRS v5 plan
        # 2026-12-02 section 4), shown only when it passes the plain-words guard
        "summary": _summary(result.get("summary")),
        "changes_significant": "changes_significant" in (result.get("flags") or ()),
        # CHANGE AND REPORT (owner, 2026-12-04): what the delivered part changed, one plain line each, and the
        # final same-part check with the reasons a customer may read - every line through the plain-words guard
        "changes": _plain_lines(result.get("changes")),
        "check": _plain_lines([result.get("check")])[0] if _plain_lines([result.get("check")]) else "",
        "check_reasons": _plain_lines(result.get("check_reasons")),
    })
    return out


#: the flag a customer reads on a change applied past the auto-accept threshold with no review here
APPLIED_WITHOUT_REVIEW = "applied_without_review"

#: the most plain change lines a customer reads
MAX_CHANGE_LINES = 12


def _plain_lines(values: Any) -> list[str]:
    """Each value as one tidy line, kept only when it passes the guard (and is no longer than a paragraph)."""
    out: list[str] = []
    for v in values or ():
        line = " ".join(str(v or "").split())
        if line and len(line) <= SUMMARY_MAX_CHARS and not leaks(line):
            out.append(line)
    return out[:MAX_CHANGE_LINES]


#: the most characters of the verifier's paragraph a customer reads
SUMMARY_MAX_CHARS = 900


def _summary(value: Any) -> str:
    """The verifier's customer paragraph as one paragraph, or "" when it is missing, too long or not plain."""
    text = " ".join(str(value or "").split())
    return text if text and len(text) <= SUMMARY_MAX_CHARS and not leaks(text) else ""


def summary_text(sec: Mapping) -> str:
    """The section's one line, as the lane's last line says it."""
    from meshpipeline.pipeline.repair_progress import done_line
    counts = _sub(sec, "counts")
    if not sec.get("ran"):
        if sec.get("choice") == "off":
            from meshpipeline.pipeline.repair_goal import SKIPPED_TEXT
            return SKIPPED_TEXT
        return "Repair finished"
    return done_line(_count(counts.get("fixed")), _count(counts.get("found")))


__all__ = ["ACCEPT_OP", "APPROVED", "CANDIDATE_LOST", "KEPT_ORIGINAL", "REVIEW_ORIGIN", "accepted_by_person",
           "extract", "held_candidate", "needs_review", "over_threshold", "review_answer", "review_items",
           "review_threshold_mm", "section", "summary_text", "without_acceptances"]
