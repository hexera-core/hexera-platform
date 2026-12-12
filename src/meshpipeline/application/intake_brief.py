# Responsibility: Build the requirements summary the user approves, and the checks it asserts.
# Boundaries: presentation of a decided intent; it decides nothing.
from __future__ import annotations

import logging
import re
from typing import Any, Final

logger = logging.getLogger(__name__)

# The check vocabulary. Closed on purpose: a check is a statement the
# application can stand behind, not a free-form label.
PASS: Final = "pass"        # noqa: S105 - a check verdict, not a credential
FAIL: Final = "fail"
UNKNOWN: Final = "unknown"          # not evaluable from what was finalized
STATUSES: Final[frozenset[str]] = frozenset({PASS, FAIL, UNKNOWN})

# Session attributes that are authorization or accountability internals. Named
# here so the exclusion is a declaration, not an accident of which fields the
# builder below happens to read.
NEVER_EXPOSED: Final[tuple[str, ...]] = (
    "intake_gate",          # admission preview token + confirmed engine selection
    "llm_metadata",         # per-call provider accounting
    "messages",             # the conversation log; the UI already has its own turns
    "owner_id",
    "intake_events",        # canonical accountability records
)


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        v = value.strip()
        return v or None
    if isinstance(value, (list, dict)):
        return value or None
    return value


def _patches(session: Any) -> list[dict[str, str]] | None:
    raw = getattr(session, "intake_patches", None) or []
    out: list[dict[str, str]] = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        role = str(p.get("type") or p.get("role") or "").strip()
        if name:
            out.append({"name": name, "role": role})
    return out or None


#: Text that is the system's own bookkeeping, never a sentence for the user: a parameter key, a
#: field name, an instruction to the intake model. A check's detail carrying any of it is kept off
#: the card (in the check's "internal" field and the log) - the card says only what a person reads.
_INTERNAL = re.compile(r"engine_params|intake_params|missing required param|ask the user|param '\w+'")


def user_detail(detail: str) -> tuple[str, str]:
    """(what the card shows, what stays internal) for a check's detail."""
    text = str(detail or "").strip()
    if text and _INTERNAL.search(text):
        return "", text
    return text, ""


def build_checks(brief: dict[str, Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(cid: str, label: str, status: str, detail: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"{status!r} is not a check status")
        shown, internal = user_detail(detail)
        row = {"id": cid, "label": label, "status": status,
               "detail": shown, "stage": "intake",
               "sequence": len(checks) + 1}
        if internal:
            logger.info("intake brief: check %s detail kept off the card: %s", cid, internal[:300])
            row["internal"] = internal
        checks.append(row)

    purpose = brief.get("purpose")
    engine = brief.get("engine")
    input_kind = brief.get("input_kind")
    dimensionality = brief.get("dimensionality")
    patches = brief.get("boundary_assignments") or []

    # 1. the requirement text and the reviewer's criteria both exist
    has_req = bool(brief.get("requirements_text"))
    has_brief = bool(brief.get("review_brief_text"))
    add("requirements_captured",
        "Requirements captured and acceptance criteria written",
        PASS if (has_req and has_brief) else FAIL,
        "" if (has_req and has_brief) else
        "the submission is missing its requirement summary or its reviewer criteria")

    # 2. engine x purpose x input admissibility - the real compatibility gate
    if engine and purpose and input_kind:
        try:
            from meshpipeline.agents.intake.validation import check_engine_compatibility
            r = check_engine_compatibility(str(engine), str(purpose), str(input_kind))
            ok = r.get("result") == "supported"
            if brief.get("check_mode") == "thermal":
                # a thermal model's sheet speaks in words, not in the registry's keys
                from meshpipeline.engines.registry import engine_label
                add("engine_compatible",
                    f"{engine_label(str(engine), start=True)} meshes this thermal model for a conjugate "
                    "heat-transfer solve", PASS if ok else FAIL, "" if ok else str(r.get("explanation") or ""))
            else:
                # a supported engine needs no explanation on the card (the admission's message is
                # about what is still open, which the intake settles - FEA sets its element order)
                # in words, never the registry's keys ("snappy", "external_cfd", "solid-body")
                from meshpipeline.engines.cell_census import planned_engine_words
                from meshpipeline.engines.purposes import purpose_label
                from meshpipeline.engines.registry import engine_label
                # LAD-cfd-tmp3: no "hex core" on a flow the CAD-fitted mesher builds no cube core for
                label = engine_label(str(engine), start=True)
                who = planned_engine_words(str(engine), str(purpose), label)
                # NOTE-spec20: a model with hex or mixed parts is named by what will be built
                from meshpipeline.application.model_spec import plan_engine_words
                who = plan_engine_words(brief.get("model_kinds")) or who
                if who != label:
                    who = who[:1].upper() + who[1:]
                said = f"{who} can mesh this part for {purpose_label(str(purpose))}"
                if ok and brief.get("loose_surfaces") and str(purpose) == "external_cfd":
                    # LOOSE-3: a wrapped mesh is never silent - how loose surfaces are meshed for flow around them
                    from meshpipeline.application.loose_surface import meshed_words
                    said = meshed_words(str(engine))
                add("engine_compatible", said, PASS if ok else FAIL, "" if ok else str(r.get("explanation") or ""))
        except Exception:
            # A gate that cannot run is not a gate that passed.
            add("engine_compatible", "Engine, purpose and input are compatible",
                UNKNOWN, "the compatibility gate could not be evaluated")
    else:
        add("engine_compatible", "Engine, purpose and input are compatible",
            UNKNOWN, "engine, purpose or input kind was never settled")

    # 3. boundary roles are the ones this purpose admits
    if purpose and patches:
        try:
            from meshpipeline.engines.purposes import PURPOSES, purpose_keys
            if purpose in set(purpose_keys()):
                allowed = set(PURPOSES[purpose].boundary_roles)
                bad = sorted({p["role"] for p in patches if p.get("role") not in allowed})
                from meshpipeline.engines.purposes import purpose_label
                add("boundary_roles_valid",
                    f"{len(patches)} boundary assignment(s) valid for {purpose_label(str(purpose))}",
                    PASS if not bad else FAIL,
                    "" if not bad else f"roles not admitted by {purpose}: {', '.join(bad)}")
            else:
                add("boundary_roles_valid", "Boundary roles are valid for the purpose",
                    UNKNOWN, f"{purpose} is not a known purpose")
        except Exception:
            add("boundary_roles_valid", "Boundary roles are valid for the purpose",
                UNKNOWN, "the boundary vocabulary could not be resolved")
    elif purpose and _is_fea(purpose):
        # AN FEA PART declares no boundaries on purpose: supports and loads are the user's to set in
        # their own solver, on faces the deck names one by one
        add("boundary_roles_valid", "Supports and loads: set in your own solver (every face is named)", PASS)
    elif purpose and brief.get("check_mode") == "thermal":
        # A WHOLE THERMAL MODEL declares no boundaries on purpose: the air box's sides are the
        # file's, open to the room unless the file puts a fan, a vent or a wall there
        add("boundary_roles_valid", "The air box's sides are kept as the file has them", PASS)
    elif purpose:
        # A purpose that needs no patches is not a failure; say so rather than pass.
        add("boundary_roles_valid", "Boundary roles are valid for the purpose",
            UNKNOWN, "no boundary assignments were declared")

    # 4. dimensionality is one the system models
    if dimensionality:
        try:
            from meshpipeline.pipeline.enums import Dimensionality
            ok = dimensionality in {d.value for d in Dimensionality}
            add("dimensionality_known", f"Dimensionality {dimensionality} is supported",
                PASS if ok else FAIL,
                "" if ok else f"{dimensionality} is not a modelled dimensionality")
        except Exception:
            add("dimensionality_known", "Dimensionality is supported", UNKNOWN, "")

    # 5. names are unique - the viewer maps a selection back by name
    names = [p["name"] for p in patches]
    if names:
        dupes = sorted({n for n in names if names.count(n) > 1})
        add("boundary_names_unique", "Boundary names are unique",
            PASS if not dupes else FAIL,
            "" if not dupes else f"duplicated: {', '.join(dupes)}")

    # 6. the brief was structurally admitted. This reports WHETHER authorization
    #    exists, never the token that carries it.
    add("submission_authorized", "Submission authorized for dispatch",
        PASS if brief.get("submitted") else UNKNOWN,
        "" if brief.get("submitted") else "the brief has not been submitted yet")

    return checks


_REPAIR_LABELS = {"meshing": "Repair + mesh", "standalone": "Repair CAD only", "off": "Mesh only"}


def repair_goal_of(session: Any) -> str:
    """The run's repair choice as the card should show it: the intake's (the approval or the
    pending submission's `repair_goal`, set from the chat), else the geometry check's (its
    declaration's `repair_goal` word), else "meshing" - the same precedence the approval uses."""
    import re
    gate = getattr(session, "intake_gate", None)
    gate = gate if isinstance(gate, dict) else {}
    for key in ("approval", "pending"):
        raw_snap = gate.get(key)
        snap: dict = raw_snap if isinstance(raw_snap, dict) else {}
        raw_payload = snap.get("payload")
        payload: dict = raw_payload if isinstance(raw_payload, dict) else {}
        said = str(payload.get("repair_goal") or "").strip().lower()
        if said in _REPAIR_LABELS:
            return said
    for message in reversed(getattr(session, "messages", None) or []):
        text = str(message.get("content") if isinstance(message, dict) else message or "")
        declared = re.findall(r"\(repair_goal (standalone|off)\)", text)
        if declared:
            return str(declared[-1])
    return "meshing"


def auto_accept_of(session: Any) -> bool:
    """Whether the run was confirmed with "accept repairs without asking": the geometry check's
    declaration says so in its repair sentence (geometry_confirmation.REPAIR_BYPASS_WORDS). The
    approval checks the organisation's permission again before it reaches a payload."""
    from meshpipeline.application.geometry_confirmation import REPAIR_BYPASS_WORDS
    for message in reversed(getattr(session, "messages", None) or []):
        text = str(message.get("content") if isinstance(message, dict) else message or "")
        if "(repair_goal " in text or REPAIR_BYPASS_WORDS in text:
            return REPAIR_BYPASS_WORDS in text
    return False


def repair_plan_rows(*, auto_accept: bool = False) -> list[dict[str, str]]:
    """THE REPAIR PLAN a "Repair CAD only" card shows in place of a mesh plan: what we check, what
    we may change, when a change waits for the customer, and what they get. Plain words only (the
    beta UX spec's language rule): no op, class or engine names."""
    from meshpipeline.cad.repair_v4.limits import AUTO_ACCEPT_MM
    review = ("Repairs are applied without asking - you chose to accept them automatically."
              if auto_accept else
              f"Changes over {AUTO_ACCEPT_MM:g} mm wait for your approval before we apply them.")
    return [
        {"label": "What we'll check",
         "text": "Your CAD, for problems that stop it meshing: thin gaps, holes or open surfaces, "
                 "overlapping parts, intersecting surfaces, tiny or sliver features, damaged "
                 "geometry and seam problems."},
        {"label": "What we may change",
         "text": "Only what fixes those problems. Your original file is kept."},
        {"label": "Review", "text": review},
        {"label": "You get", "text": "A repaired STEP file and a repair report. No mesh is made."},
    ]


def _is_fea(purpose: Any) -> bool:
    from meshpipeline.engines import fea_review
    return bool(fea_review.is_fea(purpose))


#: NOTE-xx: the plan card's element words - the solid's tetrahedra by order, a shell's plates (application/shell_check
#: SHELL_ELEMENTS / TRIA_ELEMENTS), a flow mesh's cells by engine (snappyHexMesh / cfMesh: hex-dominant)
_TET_WORDS: Final = {1: "4-node tets", 2: "10-node tets"}
_SHELL_WORDS: Final = "4-node quads, a few triangles"
_TRIA_WORDS: Final = "3-node triangles"
_FLOW_WORDS: Final = {"snappy": "hex-dominant cells", "snappyhexmesh": "hex-dominant cells",
                      "cfmesh": "hex-dominant cells"}


def _mm(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return float(f"{f:.3g}") if f > 0 else None


def _shell_numbers(facts: Any, stage_plan: dict | None) -> dict[str, Any]:
    """A shell's count and size for the plan card: the shell plan's own (application/plan_cost.shell_planned - the one
    function the check card and the shell mesh count with), costed with the typed asks (`facts`: plan_cost.shell_facts
    on the checklist's cost) or with nothing typed (`stage_plan["shell"]`); {} when no shell count is held."""
    if isinstance(facts, dict) and facts.get("shell") and int(facts.get("elements") or 0) > 0:
        out: dict[str, Any] = {"planned": int(facts["elements"])}
        if _mm(facts.get("base_mm")):
            out["base_size_mm"] = _mm(facts.get("base_mm"))
            out["base_size_why"] = "from you" if set(facts.get("from_you") or ()) & {"count", "sizes"} else "our default"
        return out
    held = (stage_plan or {}).get("shell") if isinstance(stage_plan, dict) else None
    if isinstance(held, dict) and int(held.get("elements") or 0) > 0:
        return {"planned": int(held["elements"])}
    return {}


RULE_WHOLE_ASK = "NOTE-spec27"


def _whole_ask_mm(part_matches: dict | None) -> float | None:
    """NOTE-spec27: the element size the user's notes set for the whole mesh, as the checklist's reading holds it
    (application/part_matches.reader_asks: the "global" ask, applied as a setting), in mm; None with none. Pure."""
    for a in (part_matches or {}).get("asks") or () if isinstance(part_matches, dict) else ():
        if isinstance(a, dict) and a.get("field") == "global" and a.get("how") == "set" and _mm(a.get("mm")):
            return _mm(a.get("mm"))
    return None


def mesh_plan_of(brief: dict, part_matches: dict | None = None, stage_plan: dict | None = None, *,
                 triangles: bool = False, costing: bool = False) -> dict | None:
    """NOTE-xx: THE PLAN CARD'S MESH ROWS before Proceed - {"elements" (plain words), "base_size_mm", "base_size_why"
    ("from you" when the user's count or sizes set it, else "our default"), "finest_size_mm", "planned" (the count),
    "noun" ("elements" / "shell elements" / "cells")}, each only when the product holds it; None when it holds none.
    An FEA solid: the plan the user's typed asks cost (application/plan_cost.plan_facts, kept with the checklist's
    reading as `part_matches["cost"]["after"]["plan"]`) - so it changes with every typed ask - else the stage's own
    sizing (fea_check.planned_sizes, `stage_plan`). A shell: the plates (`triangles`: an all-triangle shell settled,
    shell_check.card_elements) and the shell plan's own count (`_shell_numbers`), never the solid plan's. A flow mesh:
    the cells, and no number (none is planned before the run). Every number from state, never made up. Pure."""
    purpose = brief.get("purpose")
    if not _is_fea(purpose):
        words = _FLOW_WORDS.get(str(brief.get("engine") or "").lower().replace("_", "").replace("-", ""))
        return {"elements": words, "noun": "cells"} if words else None
    if brief.get("model_reading"):
        # NOTE-spec30: the words are being read into the model - no element, size or count of a plan not asked for
        from meshpipeline.application.model_spec import READING_WORDS
        return {"elements": READING_WORDS, "noun": "elements"}
    mesh_as = str(brief.get("mesh_as") or "")
    got = ((part_matches or {}).get("cost") or {}).get("after") if isinstance(part_matches, dict) else None
    after: dict = got if isinstance(got, dict) else {}
    facts = after.get("plan")
    if mesh_as:
        from meshpipeline.application import purpose_map as pm
        from meshpipeline.application.shell_check import CARD_LABELS
        plates = _TRIA_WORDS if triangles else _SHELL_WORDS
        if mesh_as == CARD_LABELS.get(pm.MESH_MIXED):
            return {"elements": f"{plates}; tets where it is thick", "noun": "elements"}
        if mesh_as not in CARD_LABELS.values():
            # NOTE-spec17: the user's own mix of parts (application/model_spec.mix_words)
            kinds = set(brief.get("model_kinds") or ())
            if kinds:
                # NOTE-spec20: each kind of part by what it is built of (a hex part is not "tets")
                solid = ("; hexahedra on the hex parts" if "solid_hex" in kinds else "") + (
                    "; tets on the solid parts" if "solid" in kinds else "")
            else:
                solid = "; tets on the solid parts" if "solid" in mesh_as.lower() else ""
            return {"elements": f"{plates} on the shell parts{solid}", "noun": "elements"}
        return {"elements": plates, "noun": "shell elements", **_shell_numbers(facts, stage_plan)}
    out: dict[str, Any] = {"noun": "elements"}
    if isinstance(facts, dict) and facts.get("base_mm"):
        order = 1 if str(facts.get("element") or "").startswith("4-node") else 2
        out["elements"] = _TET_WORDS[order]
        out["base_size_mm"] = _mm(facts.get("base_mm"))
        mine = set(facts.get("from_you") or ())
        out["base_size_why"] = "from you" if mine & {"count", "sizes"} else "our default"
        fine = [v for v in (_mm(facts.get("finest_mm")), *(_mm(e) for e in facts.get("edges_mm") or ())) if v]
        if fine:
            out["finest_size_mm"] = min(fine)
        n = int(facts.get("elements") or after.get("elements") or 0)
        if n:
            out["planned"] = n
        if facts.get("thin_walls_card") or facts.get("thin_walls"):
            # PLAN-fea-45: the walls the size typed holds under 2 through - one short card row, before Proceed (the
            # full sentence, with the way back, is the chat's)
            out["thin_walls"] = str(facts.get("thin_walls_card") or facts["thin_walls"])
        if costing:
            out["base_size_why"] += UPDATING
            out.pop("planned", None)
            out.pop("thin_walls", None)         # (the reading before this one's: said again when this one is costed)
    elif isinstance(stage_plan, dict) and stage_plan.get("known"):
        held = stage_plan.get("element_order")
        if held in _TET_WORDS:
            out["elements"] = _TET_WORDS[held]
        if _mm(stage_plan.get("coarsest_mm")):
            out["base_size_mm"] = _mm(stage_plan.get("coarsest_mm"))
            out["base_size_why"] = "our default"
        if _mm(stage_plan.get("finest_mm")):
            out["finest_size_mm"] = _mm(stage_plan.get("finest_mm"))
        if int(stage_plan.get("planned") or 0):
            out["planned"] = int(stage_plan["planned"])
        if costing and out.get("base_size_why"):
            out["base_size_why"] += UPDATING
            out.pop("planned", None)
    if "solid_hex" in set(brief.get("model_kinds") or ()):
        # NOTE-spec20: a hex model's rows - bricks, at the size held; the count and the finest size planned are the
        # tetrahedral plan's and are not shown for bricks (none is planned before the run)
        from meshpipeline.application.model_spec import PLAN_HEX_ELEMENTS

        hexed = PLAN_HEX_ELEMENTS + ("; tetrahedra on the other solid parts"
                                     if "solid" in set(brief.get("model_kinds") or ()) else "")
        out["elements"] = hexed
        out.pop("planned", None)
        out.pop("finest_size_mm", None)
        # NOTE-spec23: the size the bricks are built at - the model's own size on a part before a size typed for the
        # whole mesh (engines/model_build.read_bodies, NOTE-spec1). With neither, the bricks are sized from the part
        # when the run starts (its widest plate), not by the tetrahedral plan: that plan's default is not shown
        held = brief.get("model_sizes")
        mine = sorted(v for v in (_mm(s) for s in (held.values() if isinstance(held, dict) else ())) if v)
        typed = isinstance(facts, dict) and "sizes" in set(facts.get("from_you") or ())
        # NOTE-spec27 (dev, 11 Dec: "hex mesh, 2 mm" showed "Base size 2 mm: from you" on 3 parts of 7): the size
        # typed for the whole mesh is read from the notes' own reading (the checklist's asks), which is there as soon
        # as the words are read - the costing that carried it lands later, or not at all on a brick part
        asked = _whole_ask_mm(part_matches)
        if mine:
            out["base_size_mm"] = mine[-1]
            out["base_size_why"] = "from you"
            if mine[0] < mine[-1]:
                out["finest_size_mm"] = mine[0]
        elif asked:
            out["base_size_mm"] = asked
            out["base_size_why"] = "from you"
        elif not typed:
            out.pop("base_size_mm", None)
            out.pop("base_size_why", None)
    return out if len(out) > 1 else None


#: NOTE-50: WHAT WAS TYPED IS STILL BEING COSTED (the reading runs, or its cost does: about 30 s on a small part). The
#: card said "Base size 11.5 mm: our default ... about 360k" for the 23 s between "5 mm nominal element size" and Proceed
#: (dev, 11 Dec, K01) - numbers the typed size had already replaced, shown as the plan. Until the cost lands the base
#: row says it is being updated, and no count is shown
RULE_COSTING = "NOTE-50"
UPDATING = " - updating for what you typed"


def costing_now(part_matches: dict | None, typed: bool) -> bool:
    """NOTE-50: whether the user's typed asks are still being read or costed (the card's numbers are about to change).
    Pure."""
    pm = part_matches if isinstance(part_matches, dict) else {}
    return bool(typed) and (bool(pm.get("cost_pending")) or pm.get("status") in ("reading", "ready")
                            or bool(pm.get("stale")))


def build_brief(session: Any, *, part_matches: dict | None = None,
                stage_plan: dict | None = None) -> dict[str, Any] | None:
    """The request card. `part_matches`: the parts checklist (application/part_matches.view, read off the event
    loop by the caller): "Reading your notes…" while the notes are tied to the parts, then the rows
    "words → parts → size" and the phrases it could not place; left out when the notes name no part.
    `stage_plan`: an FEA part's sizing as the stage made it (fea_check.planned_sizes, read off the loop too) - the plan
    card's numbers (`mesh_plan`, mesh_plan_of) until a typed ask is costed."""
    if session is None or not _clean(getattr(session, "request_txt", None)):
        return None

    brief: dict[str, Any] = {
        "purpose":              _clean(getattr(session, "purpose", None)),
        "engine":               _clean(getattr(session, "mesh_engine", None)),
        "input_kind":           _clean(getattr(session, "input_kind", None)),
        "dimensionality":       _clean(getattr(session, "dimensionality", None)),
        "mesh_fidelity":        _clean(getattr(session, "requested_mesh_fidelity", None)),
        "label":                _clean(getattr(session, "domain", None)),
        "boundary_assignments": _patches(session),
        "engine_params":        _clean(getattr(session, "engine_params", None)),
        "requirements_text":    _clean(getattr(session, "request_txt", None)),
        "review_brief_text":    _clean(getattr(session, "review_brief_txt", None)),
        "submitted":            bool(getattr(session, "intake_submitted", False)),
    }
    # WHY THE BOUNDARIES ARE WHAT THEY ARE, when the uploaded file declares them and the brief
    # still gives them the file's roles (the geometry declaration's reason, read back here)
    from meshpipeline.application.geometry_confirmation import roles_reason_of
    brief["boundaries_reason"] = _clean(roles_reason_of(getattr(session, "messages", None) or [],
                                                        brief.get("boundary_assignments") or []))
    # WHAT THE CHECK TOLD THE USER (CHECK-1, CHECK-3): a doubt about the part, what a fitting's flow region leaves
    # out - on the plan card too, so it never vanishes between the check and the run (s10's "reducer")
    from meshpipeline.application.geometry_confirmation import check_said_of
    brief["check_said"] = check_said_of(getattr(session, "messages", None) or []) or None
    # A WHOLE THERMAL MODEL'S JOB SHEET: the job in an electronics-cooling engineer's words, from
    # the file's own numbers and the detail level - what the user approves
    view = _thermal_view(session)
    triangles = False
    if view is not None:
        from meshpipeline.application.thermal_wording import job_sheet
        brief["check_mode"] = "thermal"
        brief["job_sheet"] = _clean(job_sheet(
            view, level=brief.get("mesh_fidelity") or _declared_detail(session),
            engine=brief.get("engine") or "snapgrid"))
    if _is_fea(brief.get("purpose")):
        # an FEA mesh has no detail level (one rules-based plan, PLAN-fea-14): no row for it
        brief["mesh_fidelity"] = None
        # SHSTAGE-5: a part settled as a shell, or as shell + solid, says so on the card (a solid is the default)
        from meshpipeline.application.shell_check import card_elements, card_engine_settings, card_mesh_as
        _declared = _fea_declaration(getattr(session, "messages", None) or [])
        brief["mesh_as"] = _clean(card_mesh_as(_declared))
        triangles = card_elements(_declared) == "triangles"
        # ...and its engine settings true to it: the plates are linear (3-node triangles when SHSTAGE-8 settled
        # them); the element order is the solid's beside them
        if brief["mesh_as"] and brief.get("engine_params"):
            brief["engine_params_label"] = _clean(card_engine_settings(brief["mesh_as"], brief["engine_params"],
                                                                       elements=card_elements(_declared)))
        # NOTE-spec17: parts the user said to mesh differently ("this one solid, everything else a shell") - the
        # plan says which, the same as the "Your model" card beside it
        from meshpipeline.application.model_spec import plan_kinds, plan_mix, plan_sizes
        brief["mesh_as"] = _clean(plan_mix(session)) or brief["mesh_as"]
        # NOTE-spec20: the treatments the model sets, so the card names the engine and the elements truly
        brief["model_kinds"] = plan_kinds(session)
        # NOTE-spec23: ...and the sizes it sets, so the card's base size is the one the bricks are built at
        brief["model_sizes"] = plan_sizes(session)
        # NOTE-spec30: until the words are read into the model the first time, the card says so - never a
        # tetrahedral plan for words that may have asked for bricks or a shell
        from meshpipeline.application.card_read import first_read_pending
        brief["model_reading"] = first_read_pending(session)
    # THE CELL-LIMIT ANSWER IN WORDS on the card, never the parameter's own ("narrow gaps: within_limit")
    if brief.get("engine_params") and not brief.get("engine_params_label"):
        brief["engine_params_label"] = _clean(_params_words(brief["engine_params"]))
    # THE REPAIR CHOICE (CRS v5 beta, Decision 1): "Repair CAD only" is a repair plan, not a mesh
    # plan - the card says which, and what the run will do, so the console can draw it as such
    goal = repair_goal_of(session)
    brief["repair_goal"] = goal
    brief["repair_goal_label"] = _REPAIR_LABELS[goal]
    if goal == "standalone":
        brief["repair_plan"] = repair_plan_rows(auto_accept=auto_accept_of(session))
    # absent stays absent: a field Intake never settled is not a blank row
    brief = {k: v for k, v in brief.items() if v is not None}
    brief["submitted"] = bool(getattr(session, "intake_submitted", False))
    # THE USER'S OWN NOTES, as typed (contracts/user_notes): listed on the card under the plan, with
    # the box that adds one. Words only - never where they were captured or when.
    # with the files attached (by name: never their read text) and the faces picked
    from meshpipeline.contracts.user_notes import clean as _clean_notes
    from meshpipeline.contracts.user_notes import shown as _shown
    brief["user_notes"] = [{"id": n["id"], "text": n["text"], "source": n["source"], **_shown(n)}
                           for n in _clean_notes(getattr(session, "user_notes", None))]
    # NOTE-4 BEFORE APPROVAL: which parts the notes mean, for the user to see (and fix) before Approve. Every row's
    # quote is the user's own words (cad/part_words reads the notes only), so the notes listed are theirs alone -
    # never a sentence of the intake's summary shown as a note
    if part_matches:
        brief["part_matches"] = part_matches
    # NOTE-xx: THE PLAN CARD'S MESH ROWS, before Proceed and again after every typed ask (its cost rides on the checklist)
    if goal != "standalone":
        plan = mesh_plan_of(brief, part_matches, stage_plan, triangles=triangles,
                            costing=costing_now(part_matches, bool(brief.get("user_notes"))))
        if plan:
            brief["mesh_plan"] = plan
    # LOOSE-3: a model that is mostly loose surfaces says so on the card (its Input row, and how flow around it is meshed)
    from meshpipeline.application import loose_surface
    count = loose_surface.of_session(str(getattr(session, "id", "") or ""))
    if count:
        brief["loose_surfaces"] = count
    brief["checks"] = build_checks(brief)
    _add_display_labels(brief)
    return brief


def _params_words(params: Any) -> str | None:
    """The engine settings as the card says them, when one of them has words of its own (the cell-limit
    answer); None leaves the console's own reading of them."""
    from meshpipeline.engines.gap_sizing import FULL_RULE, NARROW_GAPS_PARAM, WITHIN_LIMIT
    if not isinstance(params, dict) or NARROW_GAPS_PARAM not in params:
        return None
    said = {WITHIN_LIMIT: "Narrow gaps: kept within the cell limit", FULL_RULE: "Narrow gaps: full detail"}
    out = []
    for k, v in params.items():
        if k == NARROW_GAPS_PARAM:
            out.append(said.get(str(v), f"Narrow gaps: {v}"))
        else:
            out.append(f"{str(k).replace('_', ' ')}: {v}")
    return ", ".join(out)


def _fea_declaration(messages: list) -> str:
    """The conversation's latest geometry declaration, "" when there is none."""
    from meshpipeline.application.geometry_confirmation import _is_declaration
    for m in reversed(list(messages)):
        if isinstance(m, dict) and _is_declaration(m):
            return str(m.get("content") or "")
    return ""


def _thermal_view(session: Any) -> dict | None:
    """The thermal view the geometry check read from the file (application/thermal_view), when
    the conversation's declaration is a whole thermal model's; None otherwise, or when the check
    cannot be read - the brief is then the generic one."""
    from meshpipeline.application.geometry_confirmation import thermal_declared

    if not thermal_declared(getattr(session, "messages", None) or []):
        return None
    try:
        from meshpipeline.application.geometry_check import read_check

        view = (read_check(str(getattr(session, "id", ""))) or {}).get("thermal")
    except Exception:  # noqa: BLE001 - a brief without its job sheet is still the brief
        return None
    return view if isinstance(view, dict) and view else None


def _declared_detail(session: Any) -> str:
    """The detail level the user picked on the thermal model's panel, as the declaration says it
    ("mesh_fidelity standard"); "" when it says none."""
    import re

    from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK

    for m in reversed(list(getattr(session, "messages", None) or [])):
        if not isinstance(m, dict):
            continue
        text = str(m.get("content") or "")
        if m.get("role") == "assistant" and text.startswith(CONFIRMED_MARK):
            found = re.search(r"\(mesh_fidelity (draft|standard|max)\)", text)
            return found.group(1) if found else ""
    return ""


def _add_display_labels(brief: dict[str, Any]) -> None:
    from meshpipeline.engines.purposes import input_kind_label, purpose_label
    from meshpipeline.engines.registry import engine_label

    for key, to_label in (("purpose", purpose_label), ("engine", engine_label),
                          ("input_kind", input_kind_label)):
        raw = brief.get(key)
        if raw:
            brief[f"{key}_label"] = to_label(raw)
    if isinstance(brief.get("loose_surfaces"), dict) and brief.get("input_kind") in ("solid-body", "solid-assembly"):
        # LOOSE-3: never "Solid body" on a model that is mostly loose surfaces
        from meshpipeline.application.loose_surface import input_words
        brief["input_kind_label"] = input_words(brief["loose_surfaces"])
    # NOTE-spec20: a model with hex or mixed parts is named by what will be built
    from meshpipeline.application.model_spec import plan_engine_words

    if brief.get("engine_label") and plan_engine_words(brief.get("model_kinds")):
        brief["engine_label"] = plan_engine_words(brief.get("model_kinds"))
    if brief.get("engine_label") and brief.get("model_reading"):
        # NOTE-spec30: the engine is named once the words are read
        from meshpipeline.application.model_spec import READING_WORDS
        brief["engine_label"] = READING_WORDS

    # The tier always applies, so the brief states it even when defaulted rather than omitting the
    # row. Derived from the declared authority, not a second copy of the default rule.
    from meshpipeline.pipeline.enums import (
        DEFAULT_MESH_FIDELITY,
        MeshFidelitySource,
        fidelity_value_text,
    )
    requested = brief.get("mesh_fidelity")
    brief["mesh_fidelity_label"] = fidelity_value_text(
        effective=requested or DEFAULT_MESH_FIDELITY,
        source=MeshFidelitySource.USER if requested else MeshFidelitySource.DEFAULT)
