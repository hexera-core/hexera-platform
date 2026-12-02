# Responsibility: CRS v5's CHEAP "still the same part" check DURING the search (lenient-rules plan section 5, PR E):
#                 one tournament candidate's op record handed to `same_part.same_part_cheap`. A candidate that CLEARLY
#                 fails is dropped from its tournament; "unreliable" never drops anything (the verifier decides).
# Owns: `CheapSamePart` (how a heat calls the check), `cheap_check` (the default), `rank_verdict` (the answer a
#       tournament ranks by), `REMOVAL_OPS` (the ops the ladder
#       puts ahead of splits on a small defect) and `feature_limit_mm` (rule 4's size, from `same_part`).
# Boundaries: the metrics are `repair_v4/verdict/same_part.py`'s (PR C); this module only decides what of the
#             candidate's record they are given. Volume numbers are the loss guard's (`tournament.loss_guard`).
"""The cheap check, wired to one candidate.

`same_part_cheap` reads the candidate's OWN diffs (its removed-group sizes, its body ids) and the body counts
either side of it. The loss guard's volume numbers are against the lineage's ORIGINAL input, so they are passed only
when no EARLIER op of the lineage joined overlapping bodies: after such a join the plain ratio counts the input's
overlaps twice, and a candidate that did not itself join would read as a false volume fail. Then the volume metric is
"unreliable", never a fail.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from meshpipeline.cad.repair_v4.verdict import same_part as SP

#: the metrics the cheap form MEASURES on every candidate (it always reports bbox and destroyed_part unreliable).
#: removed_features is left out of the RANK: no op records its removed-group sizes yet (`same_part.REMOVED_SIZES`),
#: so every removal reads "unreliable" there, and ranking on it would put every split (nothing removed: a pass)
#: ahead of every removal - the opposite of preferring edits. A measured removed_features FAIL still drops it.
CHEAP_MEASURED = ("body_count", "union_volume")

PASS, FAIL, UNRELIABLE = SP.PASS, SP.FAIL, SP.UNRELIABLE

#: the ops that REMOVE or MERGE geometry: same_part's feature removals (defeature, remove_small, cut_knife - the
#: knife edge's thin tip cut off, `ops/local_facets.CutKnife`) plus merge_sliver (a sliver merged into its neighbour)
REMOVAL_OPS = SP.FEATURE_REMOVAL_OPS | {"merge_sliver"}


def feature_limit_mm(part_diag_mm: float | None) -> float:
    """Rule 4's size: max(2 mm, 1% of the part diagonal); 2 mm when the diagonal is not known."""
    if not part_diag_mm or part_diag_mm <= 0:
        return SP.FEATURE_ABS_MM
    return max(SP.FEATURE_ABS_MM, SP.FEATURE_DIAG_SHARE * float(part_diag_mm))


class CheapSamePart(Protocol):
    """How a heat calls the check: the state before the candidate, the candidate's state, its diffs, and the loss
    guard's numbers against the original input (None: not measured)."""

    def __call__(self, before: Any, after: Any, diffs: Sequence[Any], *, volume_ratio: float | None,
                 part_kept: float | None) -> SP.SamePartResult: ...


def _op(d: Any) -> str:
    return str(d.get("op") if isinstance(d, dict) else getattr(d, "op", "") or "")


def cheap_check(before: Any, after: Any, diffs: Sequence[Any], *, volume_ratio: float | None,
                part_kept: float | None) -> SP.SamePartResult:
    """`same_part_cheap` on one candidate (module docstring)."""
    lineage = list(getattr(after, "history", None) or ())
    earlier = lineage[:max(0, len(lineage) - len(diffs))]
    if any(_op(d) in SP.OVERLAP_JOIN_OPS for d in earlier):
        volume_ratio = part_kept = None
    diag = getattr(after, "part_diag_mm", None) or getattr(before, "part_diag_mm", None)
    return SP.same_part_cheap(list(diffs), part_diag_mm=diag, bodies_before=SP.body_count_of(before),
                              bodies_after=SP.body_count_of(after), volume_ratio=volume_ratio, part_kept=part_kept)


def rank_verdict(result: SP.SamePartResult) -> str:
    """The answer a tournament RANKS by: the cheap form never says "pass" overall (it cannot measure the bbox or the
    destroyed-part signal), so every surviving candidate would rank alike. Here a candidate whose body count and
    union volume (`CHEAP_MEASURED`) both pass ranks as a pass, ahead of one with either unreliable. Dropping still
    reads `result.clearly_fails` only."""
    if result.verdict == FAIL:
        return FAIL
    measured = [result.metric(name) for name in CHEAP_MEASURED]
    if all(m is not None and m.status == PASS for m in measured):
        return PASS
    return result.verdict
