# Responsibility: The CRS v5 beta's RESULT CONTRACT - `RepairResultV5`, what a job's repair says to the customer - and
#                 the plain-language mapping from v5's internal defects, statuses and events to it.
# Owns: `RepairResultV5`, `Problem`, the class -> plain type table, the status/reason wording, `ProgressMapper` (the v5
#       event stream as plain `repair_progress` events).
# Boundaries: no geometry, no kernel. It reads what the loop already recorded (`SeqCounters.history`, `MatchLog`, the
#             verdicts) and never decides anything about the part. THE HARD RULE (beta UX spec, "User-facing
#             language"): no text built here names internal architecture - no tournament, entrant, heat, rule seed,
#             fallback, conformal pass, class identifier, op name or exception text. Admin views read the full trace,
#             which travels beside this contract, never inside its text.
# Collaborates with: repair_v5/engine.py (builds it), cad/repair/conservative.py (carries it on the RepairReport),
#                    docs/superpowers/specs/2026-11-26-crs-v5-beta-ux.md ("Contract").
"""The CRS v5 beta result contract and its plain-language mapping."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from meshpipeline.cad.repair_v4.limits import AUTO_ACCEPT_MM

#: the defect class -> (the plain `type` key the contract carries, the words a user reads). Spec table, verbatim.
PROBLEM_TYPES: dict[str, tuple[str, str]] = {
    "close_faces": ("thin_gap", "thin gap"),
    "overlap_self_intersection": ("overlapping_parts", "overlapping parts"),
    "surface_crossing": ("intersecting_surfaces", "intersecting surfaces"),
    "facet_crossing_local": ("folded_surface", "folded surface"),
    "low_quality": ("tiny_feature", "tiny or sliver feature"),
    "open_shell_volume": ("hole_or_open_surface", "hole or open surface"),
    "invalid_brep_tolerance": ("damaged_geometry", "damaged geometry"),
    "closed_periodic_face": ("seam_problem", "seam problem"),
    "unknown": ("unidentified", "problem we couldn't identify"),
}
UNKNOWN_TYPE = PROBLEM_TYPES["unknown"]

#: the plain `type` key -> the words a user reads (what the UI shows for `Problem.type`)
TYPE_TEXT: dict[str, str] = dict(PROBLEM_TYPES.values())

ENGINES = ("v5", "v3")
CHOICES = ("meshing", "standalone", "off")
OUTCOMES = ("repaired", "partly_repaired", "unchanged", "unrepairable")
STATUSES = ("fixed", "not_fixed", "left_as_is")
STAGES = ("checking", "repairing", "broader_repair", "verifying", "done")

FIXED_TEXT = "Fixed"
#: why a problem was not fixed, by the loop's `skipped_why` key. Every key the loop can count is here or falls to the
#: tried-and-failed wording below (an op that declined or failed, a candidate that broke something else).
_LEFT_AS_IS: dict[str, str] = {
    "wall": "Left as is: there wasn't enough time to repair this one",
    "slice": "Left as is: there wasn't enough time to repair this one",
    "no_rule": "Left as is: we don't have a safe automatic repair for this kind of problem yet",
    "no_entrant": "Left as is: we don't have a safe automatic repair for this kind of problem yet",
    "unaimable": "Left as is: we don't have a safe automatic repair for this kind of problem yet",
    "unrepairable": "Left as is: this can't be repaired automatically without changing your design",
    "local_check_unavailable": "Left as is: we couldn't check a repair here safely",
    "start_verdict_inconclusive": "Left as is: we couldn't check a repair here safely",
    "layer1_entity_unmapped": "Left as is: we couldn't pin down exactly where this problem is",
    "unlocatable_after_earlier_repair": "Left as is: we couldn't pin down exactly where this problem is",
    "cluster_cap": "Left as is: there wasn't enough time to repair every part of this one",
}
NOT_FIXED_TEXT = "Couldn't fix this one: every repair we tried either didn't hold or caused a new problem"
#: CRS v5 fix #2: a repair that moved a badly shaped spot elsewhere without curing it (`skipped_why` "moved")
MOVED_TEXT = "Improved, but not fixed: the badly shaped spot moved to another place on the part"
NOT_REACHED_TEXT = "Left as is: there wasn't enough time to repair this one"
NOT_KEPT_TEXT = ("We found a repair for this, but the repaired part as a whole didn't pass our final check, "
                 "so your original is kept")
UNCHECKED_REPAIR_TEXT = "Left as is: we couldn't identify this problem precisely enough to repair it"
#: the one problem a part that does not mesh with Hexera reports when no check could say where or why (`from_v5`)
UNLOCATED_TEXT = "Left as is: Hexera couldn't mesh this part, and we couldn't pin down where the problem is"

#: words the user may NEVER read in any text this module builds (the spec's hard rule), on top of
#: `contracts.narration.leaks` (paths, snake_case keys, meshers, models)
INTERNAL_WORDS = re.compile(
    r"\b(?:tournament\w*|entrant\w*|heats?|rule seed|seed|fallback|conformal\w*|search_ai|exception|traceback|"
    r"error|kernel|occt|opencascade|v[345])\b|\w+(?:Error|Exception)\b", re.I)


def is_plain(text: str) -> bool:
    """Whether `text` may be shown to a user: no internal word and nothing `narration.leaks` refuses."""
    from meshpipeline.contracts.narration import leaks

    return bool(text) and not INTERNAL_WORDS.search(text) and not leaks(text)


@dataclass(frozen=True)
class Location:
    faces: tuple[str, ...] = ()
    bodies: tuple[str, ...] = ()
    points: tuple[tuple[float, float, float], ...] = ()


@dataclass(frozen=True)
class Problem:
    id: str
    type: str
    location: Location
    status: str
    reason_text: str
    change_mm: float | None = None


@dataclass(frozen=True)
class RepairResultV5:
    """The beta's result contract ("Contract", docs/superpowers/specs/2026-11-26-crs-v5-beta-ux.md). PR 1 defines it;
    the API (PR 2) and the UI (PR 3) read it from the job's repair result (`repair_attempt.repair_result_v5`)."""

    engine: str
    choice: str
    outcome: str
    problems: tuple[Problem, ...] = ()
    #: DEPRECATED (owner decision 2026-12-05): the four-mesher panel's counts. New results leave both None; results
    #: stored before carry numbers, and the console still reads them for those (`meshes_with_hexera` absent).
    meshers_passing: int | None = None
    meshers_total: int | None = None
    #: THE customer's mesher answer (owner decision 2026-12-05): does the delivered part (the input, when nothing was
    #: delivered) mesh with HEXERA - valid, and Hexera's own FEA mesh pass accepts it (`assemble.Verdict.target`).
    #: None when it was not measured (a v3 run, an inconclusive check). It says nothing about any other mesher.
    meshes_with_hexera: bool | None = None
    max_change_mm: float | None = None
    #: NO RIGID MOVEMENT LIMIT (owner, 2026-11-29): nothing caps how far a repair may move the part. This is the
    #: AUTO-ACCEPT THRESHOLD the run used (mm): a change up to it was applied without review, a change past it needs
    #: review (or was auto-accepted under the bypass). It is NOT a limit and was never refused. Until 2026-11-29 it
    #: carried layer 3's fidelity bound min(0.1 mm, 0.001 x diagonal).
    allowed_change_mm: float | None = None
    volume_ratio: float | None = None
    size_ratio: float | None = None
    flags: tuple[str, ...] = ()
    seconds: float = 0.0
    spend_usd: float = 0.0
    needs_review: bool = False
    auto_accepted: bool = False
    #: the verifier's ONE plain paragraph for the customer: what changed and why it is still their part (CRS v5 plan
    #: 2026-12-02 section 4). Empty when nothing was delivered or the verifier did not run.
    summary: str = ""
    #: CHANGE AND REPORT (owner, 2026-12-04): what the delivered output changed, one plain line each (features removed,
    #: thickened or merged and their sizes; the part's size, volume and body-count deltas), from
    #: `change_report.plain_lines`. Empty when nothing was delivered.
    changes: tuple[str, ...] = ()
    #: the final same-part check in plain words (`change_report.plain_check`): still your part, or "changes may be
    #: significant" - the part is delivered either way. "" when nothing was delivered.
    check: str = ""
    #: the verifier's reasons a customer may read (`change_report.plain_reasons`), at most three
    check_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["problems"] = [{**asdict(p), "location": {"faces": list(p.location.faces),
                                                      "bodies": list(p.location.bodies),
                                                      "points": [list(x) for x in p.location.points]}}
                           for p in self.problems]
        out["flags"] = list(self.flags)
        out["changes"] = list(self.changes)
        out["check_reasons"] = list(self.check_reasons)
        return out

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RepairResultV5:
        """The contract back from `to_dict` (the v5 child process hands its result over as JSON)."""
        problems = tuple(
            Problem(id=str(p["id"]), type=str(p["type"]),
                    location=Location(faces=tuple(p["location"].get("faces") or ()),
                                      bodies=tuple(p["location"].get("bodies") or ()),
                                      points=tuple((float(x[0]), float(x[1]), float(x[2]))
                                                   for x in p["location"].get("points") or ())),
                    status=str(p["status"]), reason_text=str(p["reason_text"]), change_mm=p.get("change_mm"))
            for p in d.get("problems") or ())
        lists = ("problems", "flags", "changes", "check_reasons")
        return cls(**{**{k: v for k, v in d.items() if k not in lists},
                      "problems": problems, "flags": tuple(d.get("flags") or ()),
                      "changes": tuple(str(x) for x in d.get("changes") or ()),
                      "check_reasons": tuple(str(x) for x in d.get("check_reasons") or ())})

    @property
    def fixed(self) -> int:
        return sum(1 for p in self.problems if p.status == "fixed")


# --------------------------------------------------------------------------- problems


def plain_type(cls: str | None) -> str:
    return PROBLEM_TYPES.get(str(cls or "unknown"), UNKNOWN_TYPE)[0]


def type_words(cls: str | None) -> str:
    return PROBLEM_TYPES.get(str(cls or "unknown"), UNKNOWN_TYPE)[1]


MAX_POINTS = 20


def location_of(defect: Any) -> Location:
    ids = [str(e) for e in (getattr(defect, "entities", ()) or ())]
    for pair in getattr(defect, "pairs", ()) or ():
        ids.extend(str(e) for e in pair)
    ids = list(dict.fromkeys(ids))
    pts = tuple(tuple(float(c) for c in p)[:3] for p in (getattr(defect, "xyz", ()) or ())[:MAX_POINTS])
    return Location(faces=tuple(i for i in ids if i.startswith("F")),
                    bodies=tuple(i for i in ids if i.startswith("B")),
                    points=tuple((p[0], p[1], p[2]) for p in pts if len(p) == 3))


def _key(defect: Any) -> str:
    # the same key the `diagnosed` event lists, so the progress lane counts what this list counts
    from meshpipeline.cad.repair_v5.events import problem_key

    return problem_key(defect)


def _status_of(last: dict[str, Any] | None) -> tuple[str, str]:
    """(status, reason_text) from a defect's LAST history entry (`SeqCounters.history`)."""
    if last is None or last["what"] in ("found", "unskipped"):
        return "left_as_is", NOT_REACHED_TEXT
    if last["what"] in ("fixed", "resolved"):
        return "fixed", FIXED_TEXT
    why = str(last.get("why") or "")
    if why in _LEFT_AS_IS:
        return "left_as_is", _LEFT_AS_IS[why]
    if why == "moved":
        return "not_fixed", MOVED_TEXT
    return "not_fixed", NOT_FIXED_TEXT


def change_by_defect(matches: Iterable[Any]) -> dict[str, float]:
    """The largest deviation of a WINNING candidate per defect id (mm): how far that repair moved the part."""
    out: dict[str, float] = {}
    for m in matches:
        if getattr(m, "result", None) == "won" and getattr(m, "deviation_mm", None) is not None:
            did = str(m.defect_id)
            out[did] = max(out.get(did, 0.0), float(m.deviation_mm))
    return out


def problems_from(history: Iterable[dict[str, Any]], *, matches: Iterable[Any] = (), delivered: bool,
                  clean: bool) -> tuple[Problem, ...]:
    """One `Problem` per distinct defect the loop found (code + site id, first seen first), with its final status.

    THE FINAL STATE OVERRIDES the per-defect history both ways, because the delivered part is what the customer gets:
    a part delivered CLEAN has every problem fixed (the broader repair may have fixed what the class repairs left), and
    a part NOT delivered has nothing fixed - a repair that held locally but was not kept is `not_fixed`, said so."""
    order: list[str] = []
    defects: dict[str, Any] = {}
    last: dict[str, dict[str, Any]] = {}
    for entry in history:
        k = _key(entry["defect"])
        if k not in defects:
            order.append(k)
        defects[k] = entry["defect"]          # the latest diagnosis carries the freshest class and location
        last[k] = entry
    moved = change_by_defect(matches)
    out: list[Problem] = []
    for n, k in enumerate(order, start=1):
        d = defects[k]
        status, reason = _status_of(last.get(k))
        if delivered and clean:
            status, reason = "fixed", FIXED_TEXT
        elif not delivered and status == "fixed":
            status, reason = "not_fixed", NOT_KEPT_TEXT
        change = moved.get(str(getattr(d, "id", ""))) if status == "fixed" and delivered else None
        out.append(Problem(id=f"p{n}", type=plain_type(getattr(d, "cls", None)), location=location_of(d),
                           status=status, reason_text=reason, change_mm=None if change is None else round(change, 6)))
    return tuple(out)


# --------------------------------------------------------------------------- the whole result


VOLUME_FLAG = 0.25     # the spec's gaming flags: a volume change over 25% ...
SHRINK_FLAG = 0.10     # ... or a bounding box that shrank by over 10% are REVIEW flags (never a refusal)
#: CLOSE AIR GAPS (owner 2026-11-30): a delivered part in which a gap between faces or bodies was closed is reviewed
GAP_CLOSED = "gap_closed"
#: CONTACT REPAIR (2026-11-30): a contact opened to a clearance (`open_gap`), and a delivered part with fewer bodies
#: than its input (a fuse: the body count changed) are reviewed too
GAP_OPENED = "gap_opened"
BODIES_MERGED = "bodies_merged"
#: owner 2026-12-04: a delivered part whose thin wall was thickened (`thicken_wall`) is reviewed
WALL_THICKENED = "wall_thickened"
#: CRS rule 3: the delivered part's metric check (`verdict.same_part`) failed - reviewed, never refused ...
SAME_PART_FAIL = "same_part_fail"
#: ... and, as its own flag, the destroyed-part signal (the old catastrophic-loss thresholds) fired
PART_DESTROYED = "part_destroyed"
#: the verifier said the delivered output is NOT the same part: it is still delivered (the best valid output the
#: search found), flagged so (owner, 2026-12-02 decision 5). The flag alone does not hold the part for review.
CHANGES_SIGNIFICANT = "changes_significant"
#: flags that are said to the customer but never, by themselves, hold a delivered part for review. CHANGE AND REPORT
#: (owner, 2026-12-04): a failed same-part check - the metrics' (`same_part_fail`, `part_destroyed`) or the
#: verifier's (`changes_significant`) - never by itself keeps the customer's original: the clean output is delivered
#: and the change reported (`RepairResultV5.changes` / `check`). A change past the auto-accept threshold still waits
#: for review as before (`review_of`).
NO_REVIEW_FLAGS = frozenset({CHANGES_SIGNIFICANT, SAME_PART_FAIL, PART_DESTROYED})


def flags_of(volume_ratio: float | None, size_ratio: float | None) -> tuple[str, ...]:
    flags: list[str] = []
    if volume_ratio is not None and abs(volume_ratio - 1.0) > VOLUME_FLAG:
        flags.append("volume_changed")
    if size_ratio is not None and size_ratio < 1.0 - SHRINK_FLAG:
        flags.append("size_shrank")
    return tuple(flags)


def outcome_of(*, delivered: bool, clean: bool, problems: tuple[Problem, ...], input_clean: bool) -> str:
    if delivered:
        return "repaired" if clean else "partly_repaired"
    if input_clean or not problems:
        return "unchanged"
    return "unrepairable"


def review_of(*, delivered: bool, max_change_mm: float | None, threshold_mm: float | None,
              flags: tuple[str, ...]) -> tuple[bool, bool]:
    """(needs_review, auto_accepted). A delivered repair that moved the part beyond the auto-accept threshold, or
    carries a flag, goes to review; anything else delivered is auto-accepted. Nothing delivered needs no review."""
    if not delivered:
        return False, False
    beyond = (max_change_mm is not None and threshold_mm is not None and max_change_mm > threshold_mm)
    needs = bool(beyond or any(f not in NO_REVIEW_FLAGS for f in flags))
    return needs, not needs


def _opt(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def from_v5(*, choice: str, input_verdict: Any, final_verdict: Any, delivered: bool, history: Iterable[dict],
            matches: Iterable[Any], seconds: float, spend_usd: float,
            auto_accept_mm: float | None = None, gap_closed: bool = False,
            gap_opened: bool = False, wall_thickened: bool = False, same_part: Any = None, summary: str = "",
            changes_significant: bool = False, verifier_decided: bool = False,
            change_report: Mapping[str, Any] | None = None) -> RepairResultV5:
    """The contract for a v5 run. `final_verdict` is the delivered part's full verdict (the input's when nothing was
    delivered). `gap_closed`: the delivered part's history closes a gap (`gap_close.closed_any`) - CLOSE AIR GAPS
    (owner 2026-11-30): every closure goes to review, whatever the deviation layer 3 measures for it. `gap_opened`:
    it opens a contact (`gap_close.opened_any`); a delivered part with fewer bodies than the input (layer 3's
    counts) is flagged `bodies_merged` - both reviewed (contact repair, 2026-11-30). `same_part`: the delivered part's
    `verdict.same_part.SamePartResult`; a fail is flagged `same_part_fail` (and `part_destroyed` when the destroyed-part
    signal fired) and goes to review (CRS rule 3) - UNLESS the verifier decided (`verifier_decided`): its verdict wins
    over the metrics, so then only its own "not the same part" is flagged (`changes_significant`, delivered without
    holding the part for review). `summary`: the verifier's customer paragraph, kept only when it is plain.
    `change_report`: `change_report.build`'s record of the delivered output; its plain lines become `changes`,
    `check` and `check_reasons` (CHANGE AND REPORT, owner 2026-12-04)."""
    from meshpipeline.cad.repair_v5 import change_report as CR

    clean = bool(getattr(final_verdict, "clean", False))
    meshes = meshes_with_hexera(final_verdict)
    problems = problems_from(history, matches=matches, delivered=delivered, clean=clean)
    if not problems and meshes is False and not bool(getattr(input_verdict, "clean", False)):
        # the part does not mesh with Hexera and no check located why (`product` mode: Hexera's mesh pass names no
        # place, and the cheap checks the repair aims with passed): ONE whole-part problem says so, rather than an
        # empty list that reads as "nothing was wrong"
        problems = (Problem(id="p1", type=UNKNOWN_TYPE[0], location=Location(), status="left_as_is",
                            reason_text=UNLOCATED_TEXT),)
    faithful = getattr(final_verdict, "faithful", None) if delivered else None
    max_change = _opt(getattr(faithful, "max_dev_mm", None))
    volume_ratio = _opt(getattr(faithful, "volume_ratio", None))
    size_ratio = _opt(getattr(faithful, "bbox_ratio", None))
    before, after = getattr(faithful, "bodies_before", None), getattr(faithful, "bodies_after", None)
    merged = isinstance(before, int) and isinstance(after, int) and after < before
    flags = (flags_of(volume_ratio, size_ratio) + ((GAP_CLOSED,) if delivered and gap_closed else ())
             + ((GAP_OPENED,) if delivered and gap_opened else ())
             + ((WALL_THICKENED,) if delivered and wall_thickened else ()) + ((BODIES_MERGED,) if delivered and merged else ())
             + ((SAME_PART_FAIL,) if delivered and not verifier_decided
                and getattr(same_part, "verdict", None) == "fail" else ())
             + ((PART_DESTROYED,) if delivered and not verifier_decided
                and bool(getattr(same_part, "destroyed", False)) else ())
             + ((CHANGES_SIGNIFICANT,) if delivered and changes_significant else ()))
    # NO RIGID MOVEMENT LIMIT (owner, 2026-11-29): the only line is the review one - the run's declared threshold, else
    # the product's default (`limits.AUTO_ACCEPT_MM`). It used to fall back to layer 3's bound.
    threshold = auto_accept_mm if auto_accept_mm is not None else AUTO_ACCEPT_MM
    needs_review, auto_accepted = review_of(delivered=delivered, max_change_mm=max_change, threshold_mm=threshold,
                                            flags=flags)
    return RepairResultV5(
        engine="v5", choice=choice,
        outcome=outcome_of(delivered=delivered, clean=clean, problems=problems,
                           input_clean=bool(getattr(input_verdict, "clean", False))),
        problems=problems,
        meshes_with_hexera=meshes,
        max_change_mm=max_change, allowed_change_mm=threshold, volume_ratio=volume_ratio, size_ratio=size_ratio,
        flags=flags, seconds=round(float(seconds), 1), spend_usd=round(float(spend_usd), 4),
        needs_review=needs_review, auto_accepted=auto_accepted,
        summary=" ".join(summary.split()) if delivered and summary and is_plain(summary) else "",
        changes=CR.plain_lines(change_report) if delivered and change_report else (),
        check=CR.plain_check(change_report) if delivered and change_report else "",
        check_reasons=CR.plain_reasons(change_report) if delivered and change_report else ())


def meshes_with_hexera(verdict: Any) -> bool | None:
    """The customer's mesher answer from a final verdict (`assemble.Verdict.meshes_with_hexera`): None when it says
    nothing about the file (absent, inconclusive), else whether it is clean - which a final verdict decides by Hexera's
    own mesh pass."""
    if verdict is None or bool(getattr(verdict, "inconclusive", False)):
        return None
    got = getattr(verdict, "meshes_with_hexera", None)
    return bool(got) if got is not None else bool(getattr(verdict, "clean", False))


def from_v3(*, choice: str, delivered: bool, seconds: float, max_change_mm: float | None = None,
            auto_accept_mm: float | None = None, nothing_needed: bool = False) -> RepairResultV5:
    """The contract for a run v3 finished after v5 failed (`engine` "v3"). v3 does not diagnose by class, so it lists
    no problems; the customer still learns whether their part was repaired."""
    needs_review, auto_accepted = review_of(delivered=delivered, max_change_mm=max_change_mm,
                                            threshold_mm=auto_accept_mm, flags=())
    outcome = "repaired" if delivered else "unchanged" if nothing_needed else "unrepairable"
    return RepairResultV5(engine="v3", choice=choice, outcome=outcome,
                          max_change_mm=max_change_mm, seconds=round(float(seconds), 1),
                          needs_review=needs_review, auto_accepted=auto_accepted)


# --------------------------------------------------------------------------- progress


@dataclass
class ProgressMapper:
    """The v5 event log (`repair_v5.events`, one record per event) as plain `repair_progress` events:
    {stage, problem_index, problem_total, problem_type, text}. Feed it every record (`events.add_listener`); it
    returns the progress event a record means, or None (most records mean nothing to a user, and a line that would
    repeat the last one is not repeated)."""

    found: int | None = None
    last_text: str = ""
    seen: list[dict[str, Any]] = field(default_factory=list)
    #: every problem said so far, by the key the result's problem list uses (code:site id) -> its number. A problem
    #: is numbered once, the first time a check finds it, so "problem 3 of 5" here is `p3` in the result
    numbers: dict[str, int] = field(default_factory=dict)
    _pending: list[str] = field(default_factory=list)

    def __call__(self, rec: dict[str, Any]) -> dict[str, Any] | None:
        got = self._map(rec)
        if got is None or got["text"] == self.last_text or not is_plain(got["text"]):
            return None
        self.last_text = got["text"]
        self.seen.append(got)
        return got

    @staticmethod
    def _event(stage: str, text: str, index: int | None = None, total: int | None = None,
               ptype: str | None = None, **extra: Any) -> dict[str, Any]:
        return {"stage": stage, "problem_index": index, "problem_total": total, "problem_type": ptype, "text": text,
                **extra}

    @staticmethod
    def _problems(n: int) -> str:
        return f"{n} problem{'s' if n != 1 else ''}"

    @staticmethod
    def _key(rec: dict[str, Any]) -> str | None:
        """The problem key (`events.problem_key`) of the defect an event names, or None when it names none."""
        from types import SimpleNamespace

        from meshpipeline.cad.repair_v5.events import problem_key

        code, did = rec.get("defect_code"), rec.get("defect_id")
        return None if code is None or did is None else problem_key(SimpleNamespace(code=code, id=did))

    def _number(self, key: str | None) -> int | None:
        if key is None:
            return None
        return self.numbers.setdefault(key, len(self.numbers) + 1)

    def _diagnosed(self, rec: dict[str, Any]) -> dict[str, Any]:
        """A check's count, said AS THE RESULT WILL COUNT IT: the result lists every distinct problem any round
        found, so a later round adds the problems it newly found ("Found 2 more problems") and the total grows -
        it is never reset to that round's own count (prod, 0057_00578564: "Found 1 problem to fix", result 5)."""
        # the round's problems arrive by name in `diagnosed_keys` chunks just before its count (`keyed`); an older
        # event carried them in its own `keys`
        keys: Any = None
        if rec.get("keyed"):
            keys, self._pending = self._pending, []
        elif isinstance(rec.get("keys"), list):
            keys = rec["keys"]
        if not isinstance(keys, list):
            # an engine that does not name its problems: each round's own count, as before
            n = int(rec.get("defects") or 0)
            if self.found is None:
                self.found = n
                return self._event("checking", f"Found {self._problems(n)} to fix" if n
                                   else "No problems left to fix", total=n)
            return self._event("checking", f"Checking again: {self._problems(n)} left", total=n)
        before = len(self.numbers)
        for key in keys:
            self._number(str(key))
        total, new = len(self.numbers), len(self.numbers) - before
        first = self.found is None or before == 0
        self.found = total
        if first:
            return self._event("checking", f"Found {self._problems(total)} to fix" if total
                               else "No problems left to fix", total=total)
        if new:
            return self._event("checking", f"Found {new} more problem{'s' if new != 1 else ''}", total=total,
                               problems_new=new)
        return self._event("checking", "Checked again: no new problems", total=total, problems_new=0)

    def _map(self, rec: dict[str, Any]) -> dict[str, Any] | None:
        event, phase = rec.get("event"), rec.get("phase")
        if event == "v5_start":
            return self._event("checking", "Checking your CAD")
        if event == "diagnosed_keys":
            self._pending.extend(str(k) for k in rec.get("keys") or () if not str(k).startswith("...["))
            return None
        if event == "diagnosed":
            return self._diagnosed(rec)
        if event == "phase" and phase == "conformal":
            return self._event("repairing", "Lining up parts that should touch")
        if event == "phase" and phase == "tournament":
            words = type_words(rec.get("defect_class"))
            index, total = rec.get("problem_index"), rec.get("problem_total")
            if self.numbers and self._key(rec) is not None:
                # the problem's number in the whole run, not its place in this round's queue
                index, total = self._number(self._key(rec)), len(self.numbers)
            text = f"Repairing a {words}" if not words.startswith("problem") else "Repairing a problem"
            if index and total:
                text += f" - problem {index} of {total}"
            return self._event("repairing", text, index, total, plain_type(rec.get("defect_class")))
        if event == "defect_result":
            ptype = plain_type(rec.get("defect_class"))
            index = self.numbers.get(self._key(rec) or "") if self.numbers else None
            return self._event("repairing", "Fixed" if rec.get("what") in ("fixed", "resolved")
                               else "Couldn't fix this one - left as is", index,
                               len(self.numbers) if index else None, ptype=ptype)
        if event == "phase" and phase == "fallback":
            return self._event("broader_repair", "Trying a broader repair")
        if event == "phase" and phase in ("round_panel", "deliver", "verify"):
            return self._event("verifying", "Checking the repaired part")
        if event == "v5_done":
            fixed, total = int(rec.get("fixed") or 0), int(rec.get("total") or 0)
            text = (f"Repair finished: {fixed} of {total} fixed" if total else "Repair finished: nothing needed fixing")
            return self._event("done", text, total=total)
        return None


__all__ = ["CHOICES", "ENGINES", "OUTCOMES", "PROBLEM_TYPES", "STAGES", "STATUSES", "TYPE_TEXT", "Location", "Problem",
           "ProgressMapper", "RepairResultV5", "from_v3", "from_v5", "is_plain", "problems_from"]
