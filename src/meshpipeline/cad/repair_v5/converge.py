# Responsibility: CRS v5 fix #2 (low_quality that moves around): when a repair moves a low_quality defect's worst
#                 element away without the mesher passing, RE-LOCATE it at the new worst elements and repair THERE,
#                 inside the same candidate, for a bounded number of moves.
# Owns: `Follow` (the tournament's `follow` hook), `MAX_MOVES`, `MAX_TRIES_PER_MOVE`, `keep_valid_overrides`.
# Boundaries: applying a repair is `seq.apply_repair`, the local check is the tournament's own `verify` (handed in),
#             locating the region at the worst elements is `narrow` (one kernel call), the menu is `loop`'s table. The
#             candidate's keep/rank/log stays with `tournament`; this only extends the candidate.
"""A low-quality defect IS its worst elements, and the defect is resolved only when the mesher that failed passes.

Measured on the snap-nrm wave (7c00602ed): a heat scored a low_quality defect "gone" when the worst element moved 8
to 30 mm away with a better min SICN, though the member still failed (84148b671b4f: SICN 0.000137 -> 0.000432 at
gmsh_prod, still < 0.01, panel 3/4). Now such a candidate is `moved` - kept as progress, never as a repair - and this
hook chases the element: at its new place it measures what lies there (`narrow.region_of`), aims the defect at it
and plays that region's class row on the moved state, judged by the same local check against the state the
tournament started from. It stops when the member passes (the candidate is then a real repair), when the element
stops moving with a better SICN, when nothing small or narrow lies at the new place (the next round re-diagnoses it
there with the full site detector), after `MAX_MOVES` moves, or when the tournament's slice of the wall is spent.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from meshpipeline.cad.repair_v4 import seq as Q
from meshpipeline.cad.repair_v4.local_verify import Defect, LocalResult, relocate
from meshpipeline.cad.repair_v4.sites import _reverse
from meshpipeline.cad.repair_v4.workspace import Workspace
from meshpipeline.cad.repair_v5 import narrow as N
from meshpipeline.cad.repair_v5 import quality as QL

#: moves chased inside one candidate (the round loop re-diagnoses beyond them). PROVISIONAL
MAX_MOVES = 2
#: repairs of the new region's row tried per move, rule repair first. PROVISIONAL
MAX_TRIES_PER_MOVE = 2
#: ops that take `keep_valid` (`remove_small`): v5 always asks for it, v4's searches never do
KEEP_VALID_OPS = frozenset({"remove_small"})


def keep_valid_overrides(repair: Q.Repair, overrides: tuple[dict, ...] = ()) -> tuple[dict, ...]:
    """`overrides` with `keep_valid` set on every step whose op takes it (CRS v5 fix #2: v5 never keeps a removal
    that breaks the part; the op declines it instead of a local check finding brep_invalid after it). Pure."""
    if not any(op in KEEP_VALID_OPS for op in repair):
        return overrides
    out = [dict(overrides[i]) if i < len(overrides) and overrides[i] else {} for i in range(len(repair))]
    for i, op in enumerate(repair):
        if op in KEEP_VALID_OPS:
            out[i]["keep_valid"] = True
    return tuple(out)


def _sicn(local: LocalResult) -> float | None:
    v = (local.detail or {}).get("member_min_sicn")
    return float(v) if v is not None else None


def is_moved(defect: Defect, local: LocalResult) -> bool:
    """The local check says the member still fails, but the worst element left the defect's region with a better min
    SICN (`narrow.moved`, as `loop.moving` wrote it into the detail)."""
    return (defect.cls == QL.LOW_QUALITY and not local.gone and not local.new_hard
            and bool((local.detail or {}).get("moved")))


@dataclasses.dataclass
class Follow:
    """The tournament's `follow` hook. `menu_of` is the loop's table lookup (`loop.table_key`); `h_mm` the element
    size the file was diagnosed at (a defect whose cause carries no fault has no `e` of its own)."""

    menu_of: Callable[[Defect], tuple[Q.Repair, ...]]
    h_mm: float = 0.0
    run_stage: Any = None
    max_moves: int = MAX_MOVES
    max_tries: int = MAX_TRIES_PER_MOVE

    def __call__(self, pool: Any, ws0: Workspace, applied: Any, defect: Defect, local: LocalResult, *,
                 verify: Callable[..., LocalResult], op_timeout: Callable[[], float],
                 local_timeout: Callable[[], float], in_time: Callable[[], bool]) -> tuple[Any, LocalResult, str] | None:
        """(the extended candidate, its local result, what was done) or None when nothing was chased."""
        if not is_moved(defect, local):
            return None
        h = QL.h_of(defect) or float((defect.cause or {}).get("h_mm") or 0.0) or self.h_mm
        cur, cur_local, done = applied, local, []
        for move in range(1, self.max_moves + 1):
            points = [p for p in (cur_local.detail or {}).get("member_points") or [] if p]
            if not points or not h or not in_time():
                break
            region = N.region_of(N.measure(pool, cur.ws, points, h_mm=h), _reverse(cur.ws), h_mm=h)
            if region is None:
                done.append(f"move {move}: nothing small or narrow at the new worst elements")
                break
            here = relocate(pool, ws0, cur.ws, defect) or defect
            here = N.attach_regions([dataclasses.replace(here, cls=QL.LOW_QUALITY)], {here.id: (points, region)})[0]
            stepped = False
            for repair in tuple(self.menu_of(here))[:self.max_tries]:
                if not in_time():
                    break
                try:
                    nxt = Q.apply_repair(pool, cur.ws, repair, here, timeout_s=op_timeout(), run_stage=self.run_stage,
                                         overrides=keep_valid_overrides(repair))
                except (*Q.APPLY_FAILED, *Q.UNAVAILABLE) as why:
                    done.append(f"move {move}: {'+'.join(repair)} not applied ({type(why).__name__})")
                    continue
                try:
                    got = verify(pool, ws0, nxt.ws, defect, None, timeout_s=local_timeout())
                except Q.UNAVAILABLE as why:
                    done.append(f"move {move}: {'+'.join(repair)} not checked ({type(why).__name__})")
                    break
                combined = Q._Applied(nxt.ws, [*cur.diffs, *nxt.diffs],
                                      tuple(dict.fromkeys([*cur.touched, *nxt.touched])), [*cur.params, *nxt.params])
                if got.new_hard:
                    done.append(f"move {move}: {'+'.join(repair)} made a new defect")
                    continue
                if got.gone:
                    done.append(f"move {move}: {'+'.join(repair)} at {region.why} -> the member passes")
                    return combined, got, "; ".join(done)
                before, after = _sicn(cur_local), _sicn(got)
                if is_moved(defect, got) and after is not None and (before is None or after > before):
                    done.append(f"move {move}: {'+'.join(repair)} -> moved again, min SICN {before} -> {after}")
                    cur, cur_local, stepped = combined, got, True
                    break
                done.append(f"move {move}: {'+'.join(repair)} -> no better")
            if not stepped:
                break
        if cur is applied:
            return None if not done else (applied, local, "; ".join(done))
        return cur, cur_local, "; ".join(done)
