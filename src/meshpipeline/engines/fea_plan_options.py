# Responsibility: PLAN-fea-22, THE SIZE CHOICE - for an FEA part whose full-rules mesh needs more than the standard
# mesh job, the two meshes the user picks between (the full-rules one, on the machine it needs, and a quicker one
# sized to the standard machine with the low-stress zones coarsened first), each with its size, machine, time and
# what falls short, and which one the evidence recommends; and the two plans themselves, kept so the run reuses them.
# Boundaries: plans only (engines/fea_driver.choose_plan, the run's own planning); it meshes nothing and stores
# nothing itself. The check runs it in a child it can stop (`bounded`), on the file staged as the run stages it, and
# stores the plans it made (`PLANS_FILE`) for the run.
# Collaborates with: engines/fea_driver.py (choose_plan, the memory and time models; drive applies the pick, or the
# recommendation when nothing was picked), contracts/mesh_machine.py (which machine), application/geometry_check.py
# (runs it for the stage, stores the plans), application/fea_check.py (serves it).
"""THE SIZE CHOICE (PLAN-fea-22, 27-28 Oct).

The rules size a mesh for accuracy; the machine follows (RUN-1). When the full-rules mesh fits the standard mesh
job there is nothing to choose. When it needs a bigger machine, the user sees both meshes and picks:

- FULL: every zone at its rule size, on the machine its memory needs, with its time.
- QUICKER: sized to the standard machine, coarsened kind by kind in PLAN-fea-8's order (shape-only rounds and
  relief, then capped sharp corners, then walls and the parts' own sizes, the stress raisers last), with every
  zone it leaves short of its rule named.

THE RECOMMENDATION is read off what the quicker mesh gives up. When it coarsens only zones whose stress is not a
result anyone reads - rounds and relief kept for their shape, and sharp corners whose stress never settles however
fine (PLAN-fea-5) - the quicker mesh is recommended: the walls keep their elements through them and every fillet,
hole and notch its rule size, so the stresses an engineer reads are the same (the textbook cases in
tests/unit/engines/test_fea_textbook.py measure it). When it would coarsen a wall, a part's own size or a stress
raiser, the full mesh is recommended. Either way the user picks - BEFORE the run: once the run starts it never waits
for anyone (Areen, 28 Oct). With nothing picked (the stage had not sized it yet, or no answer came), the run takes
the recommended mesh itself and says so.

THE TIME is said as what such a run usually takes and its upper end (Areen, 28 Oct): "usually about X minutes, up to
Y" - the usual one at the fill rate measured end to end on the lab (FEA_USUAL_FILL_RATES), the upper one at the
part's slow rate (PLAN-fea-13) - and that a retry can take longer (a pass the ladder repeats).

PLANNED ONCE: the plans the stage makes are kept (PLANS_FILE, keyed by the staged solid and the code that plans it),
and the run reuses them instead of planning again when its own staged solid and code are the same.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

FULL, QUICKER = "full", "quicker"
#: the zone kinds whose coarsening changes no stress an engineer reads (see the module text)
LOW_STRESS = frozenset({"round", "relief", "corner"})
VERSION = 2
#: how long the check may spend sizing the two meshes (a child process, stopped at it). It is the sizing's own time,
#: after the stage is shown - never what the naming has left: the stage says "Sizing the mesh..." meanwhile, and a
#: run started before it is done takes the recommended mesh itself (lab, 28 Oct: on 4 vCPUs the 32 corpus parts
#: offered a choice took 72-3,136 s to size; 29 of 32 within 1,800 s)
BUDGET_S = 1800.0
#: TIME-11: the sizing child stops itself this long after its parent's clock (`bounded` stops it at the clock
#: itself; this only ends a child whose parent is gone), and runs at this lower CPU priority
CHILD_GRACE_S = 60.0
CHILD_NICE = 10
#: the plans kept for the run (application/geometry_check stores it beside the check)
PLANS_FILE = "fea_plans.json"
#: NOTE-26: the stage card's count for nothing typed, and the AI step's answer it was planned with, kept beside them
#: (application/plan_cost.stand; the run reads the answer: fea_driver.plan_step_ai)
STAND_FILE = "fea_stand.json"
_KIND_WORDS = {"round": "rounds kept for their shape", "relief": "raised or sunk lettering and texture",
               "corner": "capped sharp corners (their stress never settles however fine)", "wall": "walls",
               "wall_spot": "thin spots", "taper": "walls that thin towards an edge", "part": "the parts' own sizes", "hole": "holes", "fillet": "fillets",
               "notch": "notches", "junction": "roots and necks", "section": "sections at roots and necks",
               "blend": "blends at roots and necks"}


def standard_elements() -> int:
    """The element limit that keeps a plan on the standard mesh job: the most elements whose mesher AND solver
    files fit the job's usable memory (contracts/mesh_machine.choose, PLAN-fea-16's memory model - Cloud Run keeps
    the files in memory too), over PLAN-fea-8's aim, so a plan that fits its limit runs there."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as P

    gib = 1024.0 ** 3
    room = MM.usable_gib(None) * gib - FD.MEMORY_MARGIN * FD.MEMORY_BASE_MB * 1024.0 * 1024.0
    per = FD.MEMORY_MARGIN * FD.BYTES_PER_ELEMENT + FD.WORKSPACE_BYTES_PER_ELEMENT
    return max(0, int(room / per / P.LIMIT_AIM))


def _kinds_words(kinds) -> str:
    words = [_KIND_WORDS.get(k, k) for k in kinds]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def minutes_words(usual: int | None, upper: int | None) -> str:
    """A run's time as the stage and the run say it: what it usually takes and its upper end (Areen, 28 Oct)."""
    def one(m: int) -> str:
        m = max(1, m)
        return ("1 minute" if m == 1 else f"{m} minutes") if m < 90 else f"{m / 60.0:.1f} hours"
    if not upper:
        return ""
    if usual and usual < upper:
        return f"usually about {one(int(usual))}, up to {one(int(upper))}"
    return f"up to about {one(int(upper))}"


def row(record: dict, plan: dict, key: str) -> dict:
    """One option as the stage shows it: its elements, machine, time (usually, and the upper end at the part's slow
    fill rate) and what it leaves short of the rules."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines import fea_driver as FD

    est = int((plan.get("estimate") or {}).get("elements") or 0)
    process, files = FD.memory_need(float(est))
    memory = MM.choose(process_gib=process, workspace_gib=files, why="memory model")
    rate, cls = FD.fill_rate(record)
    # THE MACHINE THE RUN WILL USE, decided as the run decides it (fea_driver.drive): memory (RUN-1), time (RUN-5)
    # and speed (RUN-10: a big plan on more cores) - and its time at THAT machine's cores (fea_driver.rate_on)
    machine = MM.for_time(memory, planned_s=FD.planned_seconds(plan, rate), wall_s=FD.ceiling_for(None),
                          elements=float(est))
    secs = FD.planned_seconds(plan, FD.rate_on(rate, machine)) or 0.0
    usual = FD.planned_seconds(plan, FD.rate_on(FD.FEA_USUAL_FILL_RATES[cls], machine)) or 0.0
    shorts = [z for z in plan.get("zones") or [] if z.get("short")]
    kinds = sorted({str(z["kind"]) for z in shorts})
    return {"key": key, "elements": est, "at_least": bool((plan.get("estimate") or {}).get("at_least")),
            "where": machine["where"], "machine": machine.get("machine"), "cpus": MM.cpus_of(machine),
            "cores": MM.cores_of(machine), "why": machine.get("why"),
            "need_gib": round(float(memory.get("need_gib") or process), 1),
            "memory_gib": float(machine.get("memory_gib") or 0.0),
            # `standard`: it runs on the standard machine; `fits_standard`: its MEMORY fits it (PLAN-fea-22's choice
            # is about memory - a plan sent to more cores for speed alone is no reason to offer a quicker mesh)
            "standard": machine["where"] != "gce", "fits_standard": memory["where"] != "gce",
            "minutes": int(math.ceil(secs / 60.0)),
            "usual_minutes": int(math.ceil(usual / 60.0)),
            "short_kinds": kinds, "short_zones": len(shorts), "short": list(plan.get("resolution_short") or [])[:6],
            "at_minimums": bool((plan.get("coarsened") or {}).get("at_minimums"))}


def nothing_to_choose(full: dict) -> str:
    """Why there is no choice, true to the machine the full-rules mesh names: it fits the standard machine's memory -
    and when RUN-10 sends it to a faster machine to finish sooner, that is said too (the C5 knuckle's card: "fits the
    standard machine" over "on a faster machine (16 cores)")."""
    if full.get("standard", True):
        return "The full-accuracy mesh fits the standard machine: there is nothing to choose."
    return (f"The full-accuracy mesh fits in the standard machine's memory, so there is nothing to choose; it runs "
            f"{_machine_words(full)} to finish sooner.")


def _fits(r: dict) -> bool:
    """Whether a row's MEMORY fits the standard machine (a row kept from before RUN-10 has only `standard`)."""
    return bool(r.get("fits_standard", r.get("standard")))


def decide(record: dict, full_plan: dict, quicker_plan) -> tuple[dict, dict | None]:
    """The size choice from the plans (see the module text): ({"choice", "full", "quicker", "recommended", "why"},
    the quicker plan or None). `quicker_plan` is the plan or a callable making it - called only when the full-rules
    mesh needs a bigger machine than the standard job."""
    full = row(record, full_plan, FULL)
    out: dict = {"version": VERSION, "rule": "PLAN-fea-22", "full": full, "quicker": None, "choice": False,
                 "recommended": FULL}
    if _fits(full):
        out["why"] = nothing_to_choose(full)
        return out, None
    qplan = quicker_plan() if callable(quicker_plan) else quicker_plan
    quick = row(record, qplan, QUICKER) if qplan is not None else None
    if quick is None or not _fits(quick) or quick["at_minimums"]:
        # (None: TIME-12 - even at every zone's validity minimum the mesh cannot fit the standard machine, told
        # before the quicker mesh was planned: it would not be offered, so it was not made)
        out["why"] = ("Even with every zone at its validity minimum the mesh needs more than the standard machine, "
                      "so there is no quicker mesh: the full-accuracy one is made.")
        return out, qplan
    out.update(quicker=quick, choice=True)
    gave_up = [k for k in quick["short_kinds"] if k not in LOW_STRESS]
    quick_time = minutes_words(quick["usual_minutes"], quick["minutes"])
    full_time = minutes_words(full["usual_minutes"], full["minutes"])
    if not quick["short_kinds"]:
        out.update(recommended=QUICKER, why="The quicker mesh keeps every zone at its full-accuracy size.")
    elif not gave_up:
        out.update(recommended=QUICKER,
                   why=(f"The quicker mesh coarsens only {_kinds_words(quick['short_kinds'])}. Every wall keeps its "
                        "elements through it and every fillet, hole and notch its full-accuracy size, so the stresses you "
                        f"read are the same - {quick_time} {_machine_words(quick)} instead of "
                        f"{full_time} {_machine_words(full)}."))
    else:
        out.update(recommended=FULL,
                   why=(f"The quicker mesh would leave {_kinds_words(gave_up)} coarser than accuracy needs "
                        f"({quick['short_zones']} zones). The full-accuracy mesh keeps them, {_machine_words(full)}, "
                        f"{full_time}."))
    return out, qplan


def options(record: dict, surface, diag_m: float, *, ai: dict | None = None) -> dict:
    """The size choice for a measured part (see the module text): {"choice": bool, "full": row, "quicker": row |
    None, "recommended": FULL | QUICKER, "why": words}."""
    return options_and_plans(record, surface, diag_m, ai=ai)[0]


def options_and_plans(record: dict, surface, diag_m: float, *, ai: dict | None = None,
                      unit_mm: float | None = None) -> tuple[dict, dict]:
    """The size choice and the plans it was read from ({"full": plan, "quicker": plan | None}). With `unit_mm` (the
    file's own unit in mm: the check's sizing), the offers to mesh over small features are planned too (PLAN-fea-46)
    and kept in the size choice's "offers"."""
    from meshpipeline.engines import fea_size_field as SF

    with SF.sizing():          # TIME-12: both plans share the counting processes and the surface distances
        return _options_and_plans(record, surface, diag_m, ai=ai, unit_mm=unit_mm)


def _options_and_plans(record: dict, surface, diag_m: float, *, ai: dict | None = None,
                       unit_mm: float | None = None) -> tuple[dict, dict]:
    import time

    from meshpipeline.engines import fea_driver as FD

    # RUN-18: the full row is the full-accuracy mesh as it is, past the size built without asking too - its size is
    # what the user sees to pick it (fea_driver.size_choice holds it when nothing is picked)
    t0 = time.time()
    full_plan = FD.choose_plan(record, surface, diag_m, ai=ai, guard=False)
    full_s = time.time() - t0

    def quicker() -> dict | None:
        # TIME-12: DECIDED BEFORE IT IS PAID FOR - a quicker mesh that cannot fit the standard machine even at every
        # zone's validity minimum is never offered (decide), so it is told by one short count and not planned
        cap = standard_elements()
        if not FD.could_fit(record, surface, diag_m, cap=cap, ai=ai):
            return None
        return FD.choose_plan(record, surface, diag_m, ai=ai, cap=cap)

    out, qplan = decide(record, full_plan, quicker)
    if unit_mm:
        # PLAN-fea-46: THE OFFERS TO MESH OVER SMALL FEATURES, each the user's own ask planned once more (at most
        # fea_feature_offers.BUDGET_S more on this step; none when one plan takes past ONE_PLAN_S)
        from meshpipeline.engines import fea_feature_offers as FO
        out["offers"] = FO.offers(record, surface, diag_m, full_plan, unit_mm=float(unit_mm), ai=ai, full_s=full_s)
    return out, {FULL: full_plan, QUICKER: qplan}


# #
# WHAT THE USER'S REQUIREMENTS COST, said before the run (a cast knuckle, 25 Nov: "finer at the fillets" took a plan of
# about 1 million elements to 10 million on the 128 GB machine, and nothing said so before the run)
# #
def _count_words(n: int) -> str:
    if n >= 1_000_000:
        m = n / 1_000_000.0
        return f"about {m:.1f} million" if m < 10 else f"about {m:.0f} million"
    return f"about {float(f'{max(n, 1):.2g}'):,.0f}"


def _machine_words(r: dict) -> str:
    """Where a row runs, as the run's live line says it (contracts/narration.machine_words): by its cores (RUN-10)."""
    if r.get("standard"):
        return "on the standard machine"
    if r.get("cores"):
        from meshpipeline.contracts import mesh_machine as MM
        return f"on {MM.phrase(r)}"              # RUN-10: "on a faster machine (16 cores)"
    if r.get("cpus"):
        return f"on a {int(r['cpus'])}-core machine"   # a row kept from before its cores were told
    return f"on a larger machine ({float(r.get('memory_gib') or 0.0):g} GB)"


def _costed(record: dict, plan: dict, key: str) -> dict:
    """row() for the plan step: its machine also by time (RUN-5, contracts/mesh_machine.for_time, as the run decides
    it), and the pass's own time limit (LAD-fea-15, fea_driver.pass_work)."""
    from meshpipeline.engines import fea_driver as FD

    r = row(record, plan, key)                       # its machine already as the run decides it (RUN-1/5/10)
    rate, cls = FD.fill_rate(record)
    work = FD.pass_work(plan, rate=rate, cls=cls, machine={"where": r["where"], "machine": r["machine"]})
    r.update(budget_minutes=int(math.ceil(float(work["ceiling_s"]) / 60.0)))
    return r


def requirements_plan(record: dict, surface, diag_m: float, *, asked: dict | None, part_sizes: dict | None,
                      ai: dict | None = None, target: dict | None = None, state: dict | None = None,
                      kept: dict | None = None, key: str = "") -> tuple[dict, dict, list]:
    """THE PLAN THE RUN WOULD MAKE with these requirements, by the run's own steps and nothing else: its inputs
    (fea_driver.requirement_inputs - the picked faces, the sizes, the controls the notes and the team's standard set,
    the places asked finer) and its own first planning (fea_driver.size_choice - the user's sizes or count planned;
    with neither, the size picked on the stage or the recommended one, the stage's kept plans reused when they were
    made for this solid and this code). `state`: the run's own (its fea_plan_choice). Returns (the record as
    planned, the plan, the places asked finer - fea_part_sizes.finer_outcomes)."""
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as P
    from meshpipeline.engines import promises as PK
    from meshpipeline.engines.fea_requirements import part_ids

    # NOTE-36: THE RUN'S OWN STEPS, in the run's order (fea_driver.drive): the model spec's sizes, the inputs with the
    # notes (a pick's words never size the whole part, NOTE-31), then the promise check - the card said "about 360k,
    # finest 0.442 mm" for the 104k the run built, its cost planned without the notes (dev, 11 Dec)
    part_sizes = FD.spec_sizes(part_sizes, state, one_part=len(part_ids(P.zones(record))) <= 1)
    given = FD.requirement_inputs(record, asked, part_sizes, surface, diag_m, state=state)
    sizes = given["sizes"]
    try:
        sizes, _kept = PK.mend_solid(state, asked, given["part_sizes"], sizes, given["record"], surface, diag_m)
    except Exception:  # noqa: BLE001 - costed as before
        import logging
        logging.getLogger(__name__).warning("plan options: promises not checked for the cost", exc_info=True)
    plan, _said = FD.size_choice(state or {}, given["record"], surface, diag_m, levers=[],
                                 ceiling_s=FD.ceiling_for(None), ai=ai, kept=kept, key=key, target=target,
                                 sizes=sizes or None)
    return given["record"], plan, given["finer"]


def requirements_cost(record: dict, surface, diag_m: float, *, before: dict | None, asked: dict | None,
                      part_sizes: dict | None, ai: dict | None = None, target: dict | None = None,
                      state: dict | None = None, kept: dict | None = None, key: str = "") -> dict:
    """WHAT THE REQUIREMENTS DO TO THE MESH, BEFORE THE RUN: the plan the run would make with them
    (requirements_plan - the run's own inputs and planning; the same estimate, PLAN-fea-16 memory model, RUN-1/2/5
    machine and LAD-fea-15 time the run uses; no number of its own), against `before`: the plan as it stood before
    them - a plan (its row is made here), a row already made (the cost of the reading before this one, NOTE-26), or
    None when it is not known (then "before" is None and nothing is compared).

    `asked`: the notes' reading (mesh_requirements' section, NOTE-7); `part_sizes`: the parts reading
    (fea_part_sizes.decide's section, AI-fea-9: a size or "finer" in one named place); `ai`: the AI decision when one
    was made (AI-fea-1's refinements count only then - the plan step has none unless it asked); `target`: an element
    count the notes name (fea_driver.element_target). Plans once (a size field histogram: seconds on a small part,
    minutes on a big one - run it where the stage's own sizing runs, `bounded`).

    Returns {"before": row, "after": row, "factor": after / before elements, "bigger_machine": bool, "words": "...",
    "finer": [...]}: each row as the stage's (row(): elements, machine, where, standard, memory_gib, minutes = the
    upper end at the part's slow fill rate, usual_minutes) plus budget_minutes (when the pass is stopped, LAD-fea-15);
    "finer": per place asked "finer" with no number (PLAN-fea-36, fea_part_sizes.finer_outcomes): its target (half
    the mesh round it), the size the rules already give it, whether it changed, and the plain line the run says."""
    rec, after_plan, finer = requirements_plan(record, surface, diag_m, asked=asked, part_sizes=part_sizes, ai=ai,
                                               target=target, state=state, kept=kept, key=key)
    a = _costed(rec, after_plan, "after")
    over = over_ask_words(a["elements"])
    if before is None:
        return {"before": None, "after": a, "factor": None, "bigger_machine": False,
                "words": f"That puts the mesh at {_count_words(a['elements'])} elements, {_machine_words(a)}.{over}",
                "finer": finer}
    b = dict(before) if "elements" in before else _costed(record, before, "before")
    factor = a["elements"] / b["elements"] if b.get("elements") else None
    bigger = (float(a["memory_gib"]) > float(b.get("memory_gib") or 0.0) or
              (bool(b.get("standard")) and not a["standard"]))
    when = minutes_words(a["usual_minutes"], a["minutes"])
    words = (f"That takes the mesh from {_count_words(b['elements'])} to {_count_words(a['elements'])} elements, "
             f"{_machine_words(a)}, {when}." if _count_words(a["elements"]) != _count_words(b["elements"]) else
             f"That keeps the mesh at {_count_words(a['elements'])} elements, {_machine_words(a)}, {when}.")
    return {"before": b, "after": a, "factor": round(factor, 2) if factor else None, "bigger_machine": bool(bigger),
            "words": words + over, "finer": finer}


def over_ask_words(elements: int) -> str:
    """RUN-18, ASKED BEFORE THE RUN: the user's own sizes or count lead past the size built without asking - they win
    (the run builds them), and the stage says so first, so pressing Proceed is the answer."""
    from meshpipeline.engines import fea_driver as FD

    limit = FD.ask_above()
    if int(elements or 0) <= limit:
        return ""
    return (f" That is more than the {FD._millions(limit)} built without asking: press Proceed to build it, or type a "
            "coarser size or a count.")


# #
# PLANNED ONCE: the plans kept for the run
# #

_PLANNING_SOURCES = ("engines/fea_driver.py", "engines/fea_plan.py", "engines/fea_size_field.py",
                     "engines/fea_ai.py", "engines/fea_ladder.py", "engines/fea_plan_options.py",
                     "cad/fea_measure.py", "cad/fea_assembly.py", "cad/fea_features.py", "cad/fea_joins.py")


def planning_code() -> str:
    """A digest of the code that plans an FEA mesh: plans kept by other code are never reused."""
    import meshpipeline
    root = Path(meshpipeline.__file__).resolve().parent
    h = hashlib.sha256(f"v{VERSION}".encode())
    for rel in _PLANNING_SOURCES:
        p = root / rel
        h.update(rel.encode())
        h.update(p.read_bytes() if p.exists() else b"-")
    return h.hexdigest()[:16]


def plans_key(ws: Path, *, connection: str, gap_joins: bool) -> str:
    """What the kept plans were made for: the staged solid as the run reads it (geometry.brep, else geometry.step),
    the assembly's connection and small-gap answer, and the planning code."""
    ws = Path(ws)
    staged = ws / "geometry.brep" if (ws / "geometry.brep").exists() else ws / "geometry.step"
    h = hashlib.sha256(staged.read_bytes())
    h.update(f"|{connection}|{bool(gap_joins)}|{planning_code()}".encode())
    return h.hexdigest()


def kept_plan(kept: dict | None, key: str, pick: str) -> dict | None:
    """The kept plan for `pick` when it was made for this key, else None (the run plans it itself)."""
    if not isinstance(kept, dict) or kept.get("key") != key or pick not in (FULL, QUICKER):
        return None
    plan = kept.get(pick)
    return plan if isinstance(plan, dict) else None


def plan_staged(ws: Path, *, connection: str = "bonded", gap_joins: bool = True, source_path: str = "",
                plans_out: Path | None = None, unit_mm: float | None = None) -> dict:
    """The size choice for the part staged in `ws` (geometry.step / geometry.brep in metres), planned as the run
    plans it: closed shells read as solids, the staged solid measured, an assembly prepared as the stage's default
    answers have it. With `plans_out`, the plans are kept there for the run (PLANS_FILE)."""
    from meshpipeline.engines import fea_driver as FD

    key = plans_key(ws, connection=connection, gap_joins=gap_joins) if plans_out else ""
    FD.solids_from_shells(ws)
    record, surface, diag_m = FD.measure_staged(ws)
    if int(record.get("bodies") or 1) > 1:
        record = FD.prepare_assembly(ws, record, surface, connection=connection, source_path=source_path,
                                     gap_joins=gap_joins)
    out, plans = options_and_plans(record, surface, diag_m, unit_mm=unit_mm)
    if plans_out:
        Path(plans_out).write_text(json.dumps({"key": key, **plans}, default=str))
    return out


def stage_file(src: Path, ws: Path, *, to_metres: float) -> None:
    """Stage an uploaded CAD file as the run stages it (engines/gmsh/gmsh_runner): read at its metre scale, written
    as geometry.step and geometry.brep."""
    import gmsh

    mine = not gmsh.isInitialized()
    if mine:
        gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plan_options")
        gmsh.option.setNumber("Geometry.OCCScaling", float(to_metres))
        from meshpipeline.cad.iges_read import gmsh_import_path
        try:
            # an IGES reaches gmsh as the product's own reading of it (cad/iges_read), as the run stages it
            with gmsh_import_path(src) as imported:
                gmsh.model.occ.importShapes(str(imported))
        finally:
            gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.write(str(ws / "geometry.brep"))
        gmsh.model.remove()
    finally:
        if mine:
            gmsh.finalize()


def bounded(src: Path, *, to_metres: float, budget_s: float = BUDGET_S, plans_out: Path | None = None,
            told: dict | None = None, workers_cap: int | None = None) -> dict | None:
    """The size choice for an uploaded CAD file, sized in a child process stopped `budget_s` after it starts, so a
    part whose planning takes longer never holds the check. With `plans_out`, the child keeps the plans there.
    None when it was not sized (out of time, or it failed): the run then sizes it and takes the recommended mesh;
    `told["out_of_time"]` is set when its clock stopped it (TIME-11). The child also stops itself a little past
    `budget_s` (`--limit-s`), so a parent killed meanwhile never leaves it running. `workers_cap` (TIME-21, a sizing
    VM only): its counting processes may be that many instead of fea_size_field.MAX_WORKERS. Never raises."""
    import logging
    import os
    import subprocess

    import meshpipeline
    from meshpipeline.sandbox.safe_exec import run_guarded, scrubbed_subprocess_env

    log = logging.getLogger(__name__)
    here = str(Path(meshpipeline.__file__).resolve().parents[1])
    env = scrubbed_subprocess_env({"PYTHONPATH": os.pathsep.join(dict.fromkeys([here] + [p for p in sys.path if p]))})
    cmd = [sys.executable, "-m", "meshpipeline.engines.fea_plan_options", str(src), "--to-metres", f"{to_metres!r}",
           "--limit-s", f"{float(budget_s) + CHILD_GRACE_S:.0f}"]
    if plans_out:
        cmd += ["--plans-out", str(plans_out)]
    if workers_cap:
        cmd += ["--workers-cap", str(int(workers_cap))]
    try:
        p = run_guarded(cmd, env=env, capture_output=True, text=True, timeout=float(budget_s))
        text = p.stdout or ""
    except subprocess.TimeoutExpired:
        log.info("fea plan options: not sized within %.0f s - sized when the mesh runs", budget_s)
        if told is not None:
            told["out_of_time"] = True
        return None
    except Exception as exc:  # noqa: BLE001 - the stage then says it is sized when the mesh runs
        log.warning("fea plan options: could not be sized (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None
    for line in reversed(text.splitlines()):
        if line.startswith("{"):
            try:
                got = json.loads(line)
            except ValueError:
                continue
            return got if isinstance(got, dict) and "full" in got else None
    return None


# #
# TIME-21: A BIG SIZING ON A MACHINE OF ITS OWN - the same sizing (`bounded`, the same child, the same code) run from
# a packed folder: the check's canonical file and its unit go in, the size choice and the kept plans come back
# #
#: the packed inputs (the file's name in the folder, its metre scale, the sizing's clock) and what comes back
PACKED_FILE = "fea_sizing.json"
OPTIONS_FILE = "fea_options.json"


def pack(src: Path, ws: Path, *, to_metres: float, budget_s: float) -> Path:
    """The sizing's inputs in `ws`: the file under its own name (the assembly reads its part names from it, so the
    name is kept as the check's) and PACKED_FILE. Returns `ws`."""
    import shutil

    ws = Path(ws)
    ws.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, ws / Path(src).name)
    (ws / PACKED_FILE).write_text(json.dumps({"version": VERSION, "file": Path(src).name,
                                              "to_metres": float(to_metres), "budget_s": float(budget_s)}))
    return ws


def run_packed(ws: Path, *, workers_cap: int | None = None) -> dict:
    """Size the part packed in `ws` (pack) exactly as the check sizes it (`bounded`: the same child, its clock, the
    plans kept in ws/PLANS_FILE), and write OPTIONS_FILE: {"options": the size choice or None, "out_of_time",
    "planning_code" (the code that sized it: a result from other code is never used), "workers" (the counting
    processes it had: as many as the machine holds, fea_size_field.machine_workers), "seconds"}. The input file is
    removed (it need not travel back). `workers_cap`: that count instead of the machine's (tests). Never raises."""
    import time

    ws = Path(ws)
    started = time.time()
    told: dict = {}
    options = None
    from meshpipeline.engines.determinism import job_cpus
    from meshpipeline.engines.fea_size_field import machine_workers
    cap = int(workers_cap) if workers_cap else machine_workers()
    try:
        spec = json.loads((ws / PACKED_FILE).read_text())
        src = ws / Path(str(spec["file"])).name
        options = bounded(src, to_metres=float(spec["to_metres"]), budget_s=float(spec["budget_s"]),
                          plans_out=ws / PLANS_FILE, told=told, workers_cap=cap)
        src.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001 - not sized: said in the result, the worker sizes it
        told["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    out = {"options": options, "out_of_time": bool(told.get("out_of_time")), "error": told.get("error", ""),
           "planning_code": planning_code(), "workers": max(1, min(cap, job_cpus())),
           "seconds": round(time.time() - started, 1)}
    (ws / OPTIONS_FILE).write_text(json.dumps(out))
    return out


def _main(argv: list[str]) -> int:
    import os
    import signal
    import tempfile

    src = Path(argv[0])
    to_metres = float(argv[argv.index("--to-metres") + 1]) if "--to-metres" in argv else 1e-3
    plans_out = Path(argv[argv.index("--plans-out") + 1]) if "--plans-out" in argv else None
    if "--workers-cap" in argv:
        # TIME-21: on a sizing VM the counting processes follow the machine (fea_size_field.machine_workers)
        from meshpipeline.engines.fea_size_field import set_workers_cap
        set_workers_cap(int(argv[argv.index("--workers-cap") + 1]))
    # TIME-11: THE CHILD ENDS ITSELF a little past its parent's clock (SIGALRM's default action ends the process),
    # so a parent killed meanwhile (its task's hard limit, its worker gone) never leaves it sizing on a worker core
    if "--limit-s" in argv and hasattr(signal, "SIGALRM"):
        signal.alarm(max(1, int(float(argv[argv.index("--limit-s") + 1]))))
    # and it gives way to the worker's other slot and to the chat's own work on the same machine (its histogram
    # and joins workers inherit it): a task the user waits on gets the cores first
    try:
        os.nice(CHILD_NICE)
    except (AttributeError, OSError):
        pass
    with tempfile.TemporaryDirectory(prefix="fea_plan_options_") as tmp:
        ws = Path(tmp)
        stage_file(src, ws, to_metres=to_metres)
        # PLAN-fea-46: the offers' size classes are said in the file's own unit ("under 1 mm", "under 0.05 in")
        out = plan_staged(ws, source_path=str(src), plans_out=plans_out, unit_mm=1000.0 * to_metres)
    print(json.dumps(out), flush=True)
    return 0


__all__ = ["BUDGET_S", "FULL", "LOW_STRESS", "OPTIONS_FILE", "PACKED_FILE", "PLANS_FILE", "STAND_FILE", "QUICKER",
           "bounded", "decide", "kept_plan", "minutes_words", "options", "options_and_plans", "pack", "plan_staged",
           "planning_code", "plans_key", "nothing_to_choose", "requirements_cost", "requirements_plan", "row",
           "run_packed", "stage_file", "standard_elements"]


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
