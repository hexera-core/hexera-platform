# Responsibility: PER-BODY DIAGNOSIS (owner 2026-11-30), the first step of v5's diagnose: when the whole part fails a
#                 mesher, find the BODY (and face) that fails on its own, and aim that member's defects there.
# Owns: `Alone` (one body / contact pair / region meshed alone), `failing_members`, `body_order`, `fails_alone`,
#       `undecided` / `pair_members` (which members a contact pair is meshed by),
#       `restrict` / `merge` / `blockers_summary` (pure), and the driver `diagnose_alone` that `diagnose.diagnose`
#       calls first.
# Boundaries: no OCCT here. The bodies, pairs and regions are written alone by `diagnose_kernel.v5_body_parts` /
#             `v5_region_part`; they are meshed by the panel's own runner (`verdict.panel.run_panel`) with the panel's
#             own members, under the doomed cap and through the verdict cache; their failures are located by the
#             ONE site finder (`sites.find_sites`) on the whole part's workspace and become defects by the ONE defect
#             builder (`seq.defects_of`). It decides no class: `diagnose` classifies what this returns like any other
#             defect, and the existing class menus and tournaments repair it.
"""Per-body diagnosis: mesh each body alone to find the body that blocks the file.

WHY (PR #582's measurement, 32 contact files, the four check members on each body alone and each contact pair alone):
the meshers that fail a multi-body part mostly fail ONE BODY BY ITSELF. On the shaft-in-bore part the shaft body alone
fails gmsh_prod and gmsh_default (its long cylinder meshes into duplicated facets) and the housing alone fails at a
sliver; the whole-part failure named the coaxial shaft-in-bore pair instead. Contacts were rarely the blocker.

WHAT IT DOES, per diagnosis round, inside `limits.PER_BODY_SHARE` of the class loop's wall:
1. the members that fail the whole part, cheapest first (the input panel's own seconds);
2. MULTI-BODY: each body written alone and meshed by those members (the panel runner, the doomed cap, the verdict
   cache: an unchanged body is not meshed twice), the bodies the whole-part failure named first, then the smallest;
3. a member that fails NO body alone: the contact pairs (bodies within one element size) meshed alone, closest first;
4. SINGLE-BODY: the same per REGION - the body inside a box round each whole-part mesher failure (`PER_REGION_GROW_H`
   element sizes round it), meshed alone by the member that failed there;
5. LOCATE: every alone failure goes through `sites.find_sites` on the WHOLE part (the members print the same face
   boxes and points whether the body is alone or not, so the fingerprints land on the whole part's faces), kept to
   the body's (pair's, region's) own faces; a failure that located nothing is aimed at the body's faces;
6. EMIT: `seq.defects_of` makes the defects, each carrying `measurement["alone"]` (what was meshed alone, its element
   size, who failed). They REPLACE the whole-part defects of the same member that touch a failing body (the same
   failure, located where it actually is); a whole-part defect of that member on bodies that pass alone stays.

WHY THIS FEEDS THE SAME ENGINE. The defects are ordinary mesher defects: `diagnose` classifies them by the same rules
(at the body's own element size, with close pairs kept to the body: a body that fails alone cannot be failing at a
partner), the detectors measure their cause (a sliver, a short edge, a closed or curved face), the class menus pick
the rows, and the local check (`local_verify`) meshes the touched body alone with the member that failed - the very
measurement that named it, so a repair is judged where the failure is.
"""

from __future__ import annotations

import dataclasses
import math
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

from meshpipeline.cad.repair_v4 import limits as LIM
from meshpipeline.cad.repair_v4.local_verify import Defect

#: the member kinds that are a failure ABOUT THE GEOMETRY of what was meshed alone (`verdict.panel`): not the doomed
#: cap's `capped_after_doom` (undecided), not the pool's `infrastructure`
UNDECIDED_KINDS = frozenset({"capped_after_doom", "infrastructure"})
#: a failure that located nothing is aimed at the body's faces, at most this many (`facet_local.MAX_SITE_FACES`)
MAX_AIM_FACES = 24
#: the order members are tried in when the input panel gave no seconds (the panel's own DOOM_ORDER)
DEFAULT_ORDER = ("gmsh_default", "gmsh_prod", "gmsh_alt", "netgen_occ")
#: what `alone` defects' ids are suffixed with, so they never collide with a whole-part site's id
ID_MARK = "@alone:"
EVENT = "per_body"


@dataclass
class Alone:
    """One thing meshed alone: a body, a contact pair or a region of one body."""

    what: str                           # "body" | "pair" | "region"
    bodies: tuple[str, ...]             # stable body ids
    faces: list[str]                    # stable face ids it holds (a region: the body's faces inside the box)
    h_mm: float | None                  # the element size the members mesh it at (a tenth of its own diagonal)
    results: list[Any] = field(default_factory=list)   # the members' `MemberResult`s
    cached: bool = False
    seconds: float = 0.0
    of_defect: str | None = None        # a region: the whole-part defect it was cut round

    def failing(self) -> list[Any]:
        return [r for r in self.results if fails_alone(r)]

    def row(self) -> dict:
        """What the event and the report carry."""
        return {"what": self.what, "bodies": list(self.bodies), "faces": len(self.faces),
                "h_mm": round(self.h_mm, 6) if self.h_mm else None, "cached": self.cached,
                "seconds": round(self.seconds, 2), **({"of_defect": self.of_defect} if self.of_defect else {}),
                "members": {r.name: (r.status if r.status == "pass" else f"{r.status}:{r.error_kind}")
                            for r in self.results}}


def fails_alone(result: Any) -> bool:
    """A member result that says the thing meshed alone FAILS: a fail or a crash on the geometry, not the doomed cap,
    not the pool, not a timeout on this module's own short clock."""
    return (getattr(result, "status", "pass") in ("fail", "crashed")
            and str(getattr(result, "error_kind", "")) not in UNDECIDED_KINDS)


def undecided(alone: list[Alone], member: str) -> set[str]:
    """The bodies whose alone mesh by `member` said nothing - cut by the doomed cap, the pool, a timeout - neither a
    pass nor a failure about the geometry. Pure."""
    return {a.bodies[0] for a in alone if a.what == "body"
            for r in a.results if r.name == member and getattr(r, "status", "pass") != "pass" and not fails_alone(r)}


def pair_members(clear: list[str], pair: tuple[str, str], alone: list[Alone]) -> list[str]:
    """The members a contact pair is meshed by: the `clear` ones (no body fails them alone) for which NEITHER body of
    the pair was undecided alone. A body the member could not finish alone makes the pair (that body and more) at
    least as slow, so it is not meshed again: measured on f9501251fb30, Netgen's run on the housing B7 alone was cut
    by the doomed cap, and the three pairs with B7 then timed out 36 + 36 + 29 s of the per-body share, deciding
    nothing. Pure."""
    return [m for m in clear if not set(pair) & undecided(alone, m)]


def failing_members(verdict: Any) -> list[str]:
    """The members the whole part fails ON ITS GEOMETRY, cheapest first by the panel's own seconds. Pure.

    Not a member the doomed cap cut (`capped_after_doom`) or the pool lost: it said nothing about the part, and
    meshing every body with it measured nothing either. CRS v5 blocker round 2 (shaft, lab 2026-12-01): Netgen was
    capped on f9501251fb30's whole part, passed all 7 bodies alone, and cost 208 s of the 320 s per-body step (the
    housing alone 117 s, two pairs timed out) every round. Once the decided members pass, the cap no longer applies
    and the next round's panel says whether Netgen fails."""
    rank = {n: i for i, n in enumerate(DEFAULT_ORDER)}
    failing = [r for r in getattr(verdict, "panel", None) or []
               if getattr(r, "status", "pass") != "pass" and str(getattr(r, "error_kind", "")) not in UNDECIDED_KINDS]
    failing.sort(key=lambda r: (float(getattr(r, "seconds", 0.0) or 0.0), rank.get(r.name, len(rank))))
    return [str(r.name) for r in failing]


def body_order(bodies: list[dict], named: set[str]) -> list[dict]:
    """Bodies the whole-part failure named first, then the smallest (fewest faces: the cheapest to mesh). Pure."""
    return sorted(bodies, key=lambda b: (b["body"] not in named, len(b["faces"]), b["body"]))


def h_of_box(box: list[float] | tuple[float, ...] | None) -> float | None:
    """The element size the members mesh a shape with this box at: the production mesh's base size, a tenth of the
    diagonal (`fea_plan.base_size`, the same rule `search.h_mm_for` applies to the whole part). Pure."""
    if not box or len(box) != 6:
        return None
    from meshpipeline.engines.fea_plan import base_size

    diag = math.dist(box[:3], box[3:])
    return base_size(diag / 1000.0) * 1000.0 if diag > 0 else None


def whole_bodies(defects: list[Defect], face_body: dict[str, str]) -> dict[str, set[str]]:
    """member -> the bodies the whole-part mesher defects of that member name (by their faces or bodies). Pure."""
    out: dict[str, set[str]] = {}
    for d in defects:
        if d.kind != "mesher" or not d.member:
            continue
        got = out.setdefault(d.member, set())
        for e in d.entities:
            if e[:1] == "B":
                got.add(e)
            elif e in face_body:
                got.add(face_body[e])
    return out


def restrict(site: Any, faces: list[str], alone: Alone) -> Any:
    """`site` (found on the whole part from an alone result) kept to the alone shape's own faces; a site that located
    nothing there (coarse, or a point that resolved elsewhere) is aimed at those faces. Its id carries `ID_MARK`."""
    own = set(faces)
    kept = [e for e in site.entities if e in own]
    graph = dict(site.graph or {})
    if not kept:
        kept = list(faces[:MAX_AIM_FACES])
        graph["coarse"] = {"reason": f"{'/'.join(site.meshers_failing)} failed {alone.what} "
                                     f"{'+'.join(alone.bodies)} alone without saying where: its faces",
                           "members": list(site.meshers_failing), "whole_part": False}
    graph["mesher_faces"] = [e for e in (graph.get("mesher_faces") or []) if e in own] or [
        e for e in kept if e[:1] == "F"]
    tag = "+".join(alone.bodies) if alone.what != "region" else f"region:{alone.of_defect}"
    return dataclasses.replace(site, id=f"{site.id}{ID_MARK}{tag}", entities=kept, graph=graph)


def alone_info(alone: Alone, member_results: list[Any]) -> dict:
    return {"what": alone.what, "bodies": list(alone.bodies), "h_mm": alone.h_mm,
            "members": {r.name: str(r.error_kind or r.status) for r in member_results},
            **({"of_defect": alone.of_defect} if alone.of_defect else {})}


def is_alone(d: Defect) -> bool:
    return bool((d.measurement or {}).get("alone"))


def h_for(d: Defect, h_mm: float) -> float:
    """The element size `d` is diagnosed at: the alone shape's own for an alone defect, else the part's. Pure."""
    alone = (d.measurement or {}).get("alone") or {}
    return float(alone.get("h_mm") or h_mm)


def within(pairs: list[dict], d: Defect) -> list[dict]:
    """An alone defect's close pairs kept to its own bodies: a body that fails ALONE is not failing at a partner. Every
    pair for any other defect. Pure."""
    alone = (d.measurement or {}).get("alone") or {}
    if alone.get("what") not in ("body", "pair"):
        return pairs
    mine = set(alone.get("bodies") or ())
    return [p for p in pairs if p.get("body_a") in mine and p.get("body_b") in mine]


def merge(defects: list[Defect], found: list[Defect], replaced: set[str]) -> list[Defect]:
    """The round's defects with the alone ones in: every defect whose id is in `replaced` out, the alone defects first
    (`diagnose.order` is stable, so inside a class they go before the whole-part ones). Pure."""
    return [*found, *(d for d in defects if d.id not in replaced)]


def blockers_summary(alone: list[Alone], whole: dict[str, set[str]], members: list[str]) -> dict:
    """Per member: the bodies that fail alone, the bodies the whole-part failure named, and whether the two DIFFER
    (no failing body among those named - the whole-part diagnosis pointed somewhere else). Pure."""
    out: dict[str, dict] = {}
    for m in members:
        failing = sorted({b for a in alone if a.what == "body" for r in a.failing() if r.name == m for b in a.bodies})
        pairs = sorted({"+".join(a.bodies) for a in alone if a.what == "pair" for r in a.failing() if r.name == m})
        regions = sorted({str(a.of_defect) for a in alone if a.what == "region" for r in a.failing() if r.name == m})
        passed = sorted({str(a.of_defect) for a in alone if a.what == "region" and not a.failing()
                         and any(r.name == m and r.status == "pass" for r in a.results)})
        named = sorted(whole.get(m) or ())
        out[m] = {"fail_alone": failing, "pairs_fail_alone": pairs, "whole_part_named": named,
                  "different": bool(failing) and not (set(failing) & set(named)),
                  **({"regions_fail_alone": regions, "regions_pass_alone": passed} if regions or passed else {})}
    return out


# --- the driver: kernel and panel calls through the pool ------------------------------------------------------------

def _base_pool(pool: Any) -> Any:
    while hasattr(pool, "_pool"):
        pool = pool._pool
    return pool


#: ROUND-TO-ROUND MEMO of DEFINITIVE alone answers: (the alone STEP's sha256, member name, member config) -> its
#: result. CRS v5 blocker round 2 (shaft): measured on f9501251fb30, per-body diagnosis cost ~280 s per round and the
#: bodies a round's repairs did not touch were meshed again every round - the verdict cache below never hit, because
#: its key holds the member timeout (a fair slot of what is left, different every round) and it is only written at the
#: full per-body timeout (never, on a 7-body part: 15 s slots). A PASS, and a FAILURE ABOUT THE GEOMETRY
#: (`fails_alone`), do not depend on the timeout they were had under (the meshers are deterministic on the same STEP
#: bytes, `stages.step_for`): they are reused for the same geometry whatever the slot. A timeout, the doomed cap or
#: the pool decide nothing and are never kept.
_DEFINITIVE: dict[tuple[str, str, str], Any] = {}
_DEFINITIVE_MAX = 1024


def definitive(result: Any) -> bool:
    """A member result about the GEOMETRY meshed alone, whatever the timeout: a pass, or a fail/crash on it. Pure."""
    return getattr(result, "status", None) == "pass" or fails_alone(result)


def _memo_key(sha: str, member: Any) -> tuple[str, str, str]:
    import json

    return (sha, str(member.name), json.dumps(getattr(member, "config", None), sort_keys=True, default=str))


def _remember(key: tuple[str, str, str], result: Any) -> None:
    if not definitive(result):
        return
    if len(_DEFINITIVE) >= _DEFINITIVE_MAX:
        _DEFINITIVE.pop(next(iter(_DEFINITIVE)))
    _DEFINITIVE[key] = result


def _mesh(pool: Any, brep: str, names: list[str], *, timeout_s: float) -> tuple[list[Any], bool]:
    """`names` on the BREP written alone: the panel's runner, members, doomed cap and verdict cache. (results, from
    the cache). Members with a DEFINITIVE answer on the same STEP bytes (`_DEFINITIVE`) are not meshed again; when one
    of those failed, the rest run under the doomed cap, exactly as they would have behind it."""
    from meshpipeline.cad.repair_v4.local_verify import _member
    from meshpipeline.cad.repair_v4.stages import step_for
    from meshpipeline.cad.repair_v4.verdict import cache as C
    from meshpipeline.cad.repair_v4.verdict.assemble import DOOMED_CAP_S
    from meshpipeline.cad.repair_v4.verdict.panel import run_panel

    step = step_for(pool, brep)
    members = [_member(n) for n in names]
    cache = C.default_verdict_cache()
    sha = config = None
    try:
        sha = C.file_sha256(step)
    except Exception:  # noqa: BLE001 - no key: no memo, the members run
        sha = None
    known = {m.name: _DEFINITIVE[_memo_key(sha, m)] for m in members if sha and _memo_key(sha, m) in _DEFINITIVE}
    if known and len(known) == len(members):
        return [known[n] for n in names], True
    todo = [m for m in members if m.name not in known]
    todo_names = [m.name for m in todo]
    if known and sha:
        doomed = any(getattr(r, "status", "pass") != "pass" for r in known.values())
        got = list(run_panel(pool, step, todo, timeout_s=min(timeout_s, DOOMED_CAP_S) if doomed else timeout_s,
                             doomed_cap_s=DOOMED_CAP_S, order=todo_names))
        by_name = {**known, **{r.name: r for r in got}}
        for m in todo:
            _remember(_memo_key(sha, m), by_name[m.name])
        return [by_name[n] for n in names], False
    try:
        if sha:
            config = C.panel_config_hash(members, timeout_s, C.mesher_versions(_base_pool(pool)),
                                         extra={"doomed_cap_s": DOOMED_CAP_S, "order": list(names)})
            hit = cache.get(sha, config)
        else:
            hit = None
    except Exception:  # noqa: BLE001 - a cache that cannot answer is a miss, never a verdict
        hit = None
    if hit is not None:
        return list(hit), True
    results = list(run_panel(pool, step, members, timeout_s=timeout_s, doomed_cap_s=DOOMED_CAP_S, order=names))
    if sha:
        for m, r in zip(members, results, strict=False):
            _remember(_memo_key(sha, m), r)
    if sha and config and timeout_s >= _full_timeout():
        try:
            cache.put(sha, config, results)
        except Exception:  # noqa: BLE001 - the measurement stands; only its memo is lost
            pass
    return results, False


def _full_timeout() -> float:
    from meshpipeline.cad.repair_v4.verdict import wall

    return LIM.PER_BODY_MEMBER_TIMEOUT_S * wall.member_scale()


def _timeout(left: float, slots: int = 1) -> float | None:
    """The member timeout for the next alone mesh: the per-body clock, clipped to what is left of the share and of
    the FILE wall, and to a FAIR SLOT of what is left - `slots` is the member runs still to come (bodies left x
    members), never under `PER_BODY_MIN_MEMBER_S`. None when too little is left to start. Measured on timed_out
    (a1dfb0918): one big body whose first member hung took the whole share (6892359075ba B1, 0e8e2236c74f B1), so
    no other body was judged."""
    from meshpipeline.cad.repair_v4.verdict import wall

    if left < LIM.PER_BODY_MIN_START_S:
        return None
    t = min(_full_timeout(), left, max(LIM.PER_BODY_MIN_MEMBER_S, left / max(1, slots)))
    try:
        t, _clipped = wall.clip_member_timeout(1, t)
    except wall.TooLateToStart:
        return None
    return t


def _call(pool: Any, fn: str, payload: dict, timeout_s: float) -> dict | None:
    result = pool.call(fn, payload, timeout_s=max(1.0, timeout_s))
    return result.value if result.ok and result.value is not None else None


@dataclass
class Report:
    """What one round's per-body diagnosis did: the event's and the report's fields."""

    mode: str = "off"                   # off | bodies | regions
    members: list[str] = field(default_factory=list)
    alone: list[Alone] = field(default_factory=list)
    blockers: dict = field(default_factory=dict)
    replaced: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    stopped: str = ""
    seconds: float = 0.0

    def fields(self) -> dict:
        return {"mode": self.mode, "members": self.members, "alone": [a.row() for a in self.alone],
                "blockers": self.blockers, "replaced": self.replaced, "added": self.added,
                "different": sorted(m for m, b in self.blockers.items() if b.get("different")),
                "stopped": self.stopped, "seconds": round(self.seconds, 1)}

    def line(self) -> str:
        if self.mode == "off":
            return ""
        fail = {m: b["fail_alone"] or b["pairs_fail_alone"] or b.get("regions_fail_alone") or []
                for m, b in self.blockers.items()}
        return (f"per-body ({self.mode}): {len(self.alone)} meshed alone in {self.seconds:.0f} s; "
                + ", ".join(f"{m}: {'/'.join(v) if v else 'none alone'}" for m, v in fail.items())
                + (f"; {self.stopped}" if self.stopped else ""))


def diagnose_alone(pool: Any, ws: Any, verdict: Any, defects: list[Defect], *, h_mm: float, budget_s: float,
                   clock: Callable[[], float], find_sites: Callable[..., list] | None = None,
                   locate_pool: Any = None,
                   ) -> tuple[list[Defect], list[Any], Report]:
    """(the round's defects with the alone ones merged in, the sites they were built from, what was done). `budget_s`
    bounds every call made here. A call that fails degrades to "not measured" and leaves `defects` as they were."""
    from meshpipeline.cad.repair_v4 import seq as Q
    from meshpipeline.cad.repair_v4.sites import _reverse
    from meshpipeline.cad.repair_v4.sites import find_sites as _find

    find = find_sites or _find
    report = Report()
    members = failing_members(verdict)
    mesher = [d for d in defects if d.kind == "mesher"]
    if not members or not mesher or budget_s <= 0:
        return defects, [], report
    t0 = clock()
    until = t0 + budget_s

    def left() -> float:
        return until - clock()

    report.members = members
    reverse = _reverse(ws)
    n_bodies = sum(1 for sid in ws.ids if sid[:1] == "B" and sid in ws.indices)
    work = tempfile.mkdtemp(prefix="per_body_")
    found: list[Alone] = []
    face_body: dict[str, str] = {}
    if n_bodies > 1:
        report.mode = "bodies"
        got = _call(pool, "v5_body_parts", {"brep_path": ws.brep_path, "out_dir": work, "budget_s": left()}, left())
        if got is None:
            report.stopped = "the bodies could not be written alone"
        else:
            bodies = []
            for b in got.get("bodies") or []:
                sid = reverse.get(("B", int(b["solid"])))
                if sid is None:
                    continue
                faces = [reverse[("F", int(f))] for f in b["faces"] if ("F", int(f)) in reverse]
                for f in faces:
                    face_body[f] = sid
                bodies.append({"body": sid, "faces": faces, "brep": b["brep"], "box": b.get("box"),
                               "solid": int(b["solid"])})
            named = set().union(*whole_bodies(mesher, face_body).values()) if mesher else set()
            todo = body_order(bodies, named)[:LIM.PER_BODY_MAX_BODIES]
            for k, b in enumerate(todo):
                timeout = _timeout(left(), (len(todo) - k) * len(members))
                if timeout is None:
                    report.stopped = "the per-body share of the wall was spent"
                    break
                t = clock()
                results, cached = _mesh(pool, b["brep"], members, timeout_s=timeout)
                found.append(Alone("body", (b["body"],), b["faces"], h_of_box(b.get("box")), results, cached,
                                   clock() - t))
            # a member that fails NO body alone (every body judged): the contact pairs, closest first
            judged = {a.bodies[0] for a in found}
            if len(judged) == len(bodies):
                clear = [m for m in members if not any(r.name == m for a in found for r in a.failing())]
                if clear and _timeout(left()) is not None:
                    got_pairs = _call(pool, "v5_body_parts", {
                        "brep_path": ws.brep_path, "out_dir": work, "solids": [], "reach_mm": h_mm,
                        "max_pairs": LIM.PER_BODY_MAX_PAIRS, "export_pairs": True, "budget_s": left()}, left())
                    pair_breps = (got_pairs or {}).get("pair_breps") or []
                    for k, p in enumerate(pair_breps):
                        a, b = reverse.get(("B", int(p["a"]))), reverse.get(("B", int(p["b"])))
                        timeout = _timeout(left(), (len(pair_breps) - k) * len(clear))
                        if a is None or b is None or timeout is None:
                            continue
                        names = pair_members(clear, (a, b), found)
                        if not names:
                            continue
                        boxes = [x.get("box") for x in bodies if x["body"] in (a, b)]
                        t = clock()
                        results, cached = _mesh(pool, p["brep"], names, timeout_s=timeout)
                        faces = [f for x in bodies if x["body"] in (a, b) for f in x["faces"]]
                        found.append(Alone("pair", (a, b), faces, h_of_box(_union(boxes)), results, cached,
                                           clock() - t))
    else:
        report.mode = "regions"
        body = next((sid for sid in ws.ids if sid[:1] == "B" and sid in ws.indices), None)
        regions = [d for d in mesher if d.box and d.member][:LIM.PER_REGION_MAX]
        for k, d in enumerate(regions):
            timeout = _timeout(left(), len(regions) - k)
            if body is None or timeout is None:
                report.stopped = report.stopped or "the per-body share of the wall was spent"
                break
            grow = LIM.PER_REGION_GROW_H * h_mm
            at = d.box or (0.0,) * 6
            box = [*(c - grow for c in at[:3]), *(c + grow for c in at[3:])]
            out = os.path.join(work, f"region_{len(found)}.brep")
            got = _call(pool, "v5_region_part", {"brep_path": ws.brep_path, "solid": ws.indices[body], "box": box,
                                                 "out": out}, left())
            if not got or got.get("empty"):
                continue
            faces = [reverse[("F", int(f))] for f in got.get("faces") or [] if ("F", int(f)) in reverse]
            for f in faces:
                face_body[f] = body
            t = clock()
            results, cached = _mesh(pool, got["brep"], [str(d.member)], timeout_s=timeout)
            found.append(Alone("region", (body,), faces, h_of_box(box), results, cached, clock() - t, of_defect=d.id))
    report.alone = found
    report.blockers = blockers_summary(found, whole_bodies(mesher, face_body),
                                       members if report.mode == "bodies" else sorted({str(d.member) for d in mesher
                                                                                       if d.member}))
    # LOCATING is not meshing: it runs in the diagnosis window (`locate_pool`), not in the per-body share the meshing
    # spent. Measured on crossing_sliver (3c69ea0cd): gated on the share, the alone failures of 6 of the 7 multi-body
    # files were never located (f9501251fb30's shaft F9 among them) and fell back to the body's first faces
    out_defects, out_sites, replaced = _emit(locate_pool if locate_pool is not None else pool, ws, verdict, mesher,
                                             found, face_body, h_mm=h_mm, find=find, defects_of=Q.defects_of)
    report.replaced = sorted(replaced)
    report.added = [d.id for d in out_defects]
    report.seconds = clock() - t0
    return merge(defects, out_defects, replaced), out_sites, report


def _union(boxes: list) -> list[float] | None:
    boxes = [b for b in boxes if b and len(b) == 6]
    if not boxes:
        return None
    return [*(min(b[i] for b in boxes) for i in range(3)), *(max(b[i] for b in boxes) for i in range(3, 6))]


def _emit(pool: Any, ws: Any, verdict: Any, mesher: list[Defect], found: list[Alone], face_body: dict[str, str], *,
          h_mm: float, find: Callable[..., list], defects_of: Callable[..., list[Defect]]) -> tuple[list[Defect], list[Any], set[str]]:
    """The alone failures as located defects, the sites behind them, and the whole-part defects they replace."""
    valid = getattr(verdict, "valid", None)
    bare = dataclasses.replace(cast(Any, valid), hard=[]) if dataclasses.is_dataclass(valid) else SimpleNamespace(
        hard=[], soft=list(getattr(valid, "soft", ()) or []))
    out: list[Defect] = []
    sites_out: list[Any] = []
    replaced: set[str] = set()
    for alone in found:
        failing = alone.failing()
        if alone.what == "region":
            d = next((x for x in mesher if x.id == alone.of_defect), None)
            if d is None:
                continue
            if not failing:
                continue            # the region passes alone: the whole-part defect needs the rest of the part; kept
        if not failing:
            continue
        fake = SimpleNamespace(valid=bare, panel=failing)
        try:
            sites = find(pool, ws, fake, h_mm=h_mm)
        except Exception:  # noqa: BLE001 - a site finder that failed leaves the failure aimed at the faces
            sites = []
        if not sites:
            sites = [_bare_site(alone, failing)]
        sites = [restrict(s, alone.faces, alone) for s in sites]
        info = alone_info(alone, failing)
        for d in defects_of(fake, sites, ws):
            if d.kind != "mesher":
                continue
            out.append(dataclasses.replace(d, measurement={**(d.measurement or {}), "alone": info}))
        sites_out += sites
        names = {r.name for r in failing}
        if alone.what == "region":
            replaced.add(str(alone.of_defect))
            continue
        mine = set(alone.bodies)
        for d in mesher:
            if d.member not in names:
                continue
            bodies = {face_body.get(e, e if e[:1] == "B" else "") for e in d.entities} - {""}
            if not bodies or bodies & mine:
                replaced.add(d.id)
    return out, sites_out, replaced


def _bare_site(alone: Alone, failing: list[Any]) -> Any:
    from meshpipeline.cad.repair_v4.types import Site

    failures = [{"mesher": r.name, "error_kind": r.error_kind, "tag": "",
                 "message": str(getattr(r, "message", "") or "")[:200]} for r in failing]
    return Site("S@alone", "unlocated", list(alone.faces[:MAX_AIM_FACES]), [], sorted({r.name for r in failing}), None,
                {"failures": failures, "hard_codes": []}, None)


def annotate(defects: list[Defect]) -> list[Defect]:
    """After classification: an alone defect's cause says what was meshed alone (the why-analysis reads it), and a
    crossing located on ONE face gets that face as `aligned_faces` (split_aligned's shared-angle split of the face in
    its own frame: PR #582, the shaft body's duplicated facets cleared by split_aligned on its cylinder). Pure."""
    out = []
    for d in defects:
        alone = (d.measurement or {}).get("alone")
        if not alone:
            out.append(d)
            continue
        cause = {**(d.cause or {}), "alone": alone}
        faces = [e for e in d.entities if e[:1] == "F"]
        if not cause.get("aligned_faces") and len(faces) == 1:
            cause["aligned_faces"] = faces
        out.append(dataclasses.replace(d, cause=cause))
    return out
