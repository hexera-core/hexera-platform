# Responsibility: Compose the bars and axes a mesh is judged against, from the engine and the purpose together.
# Owns: criteria lookup, evaluation against measurements, and the rendered rubric the reviewer reads.
# Boundaries: it composes and evaluates criteria; it measures nothing itself.
# Collaborates with: engines/review_types.py, engines/purposes.py and agents/reviewer/.
from __future__ import annotations

from meshpipeline.engines.registry import engine_label, engine_names, get_spec
from meshpipeline.engines.review_types import Criterion


def criteria_for(engine: str) -> tuple[Criterion, ...]:
    from meshpipeline.engines.registry import spec_or_default
    return tuple(spec_or_default(engine).criteria)


def evaluate(engine: str, measurements: dict) -> list[dict]:
    rows = []
    for c in criteria_for(engine):
        rows.append({
            "key": c.key, "label": c.label, "gating": c.gating,
            "ok_when": ("empty" if c.op == "empty" else f"{c.op} {c.threshold}"),
            "measured": measurements.get(c.key),
            "passed": c.evaluate(measurements),
            "rationale": c.rationale,
            "evidence_url": c.evidence_url,
        })
    return rows


def production_grade(engine: str, measurements: dict) -> tuple[bool, dict | None]:
    for row in evaluate(engine, measurements):
        if row["gating"] and row["passed"] is False:
            return False, row
    return True, None


#: Gating criteria that describe the native PROCESS rather than the mesh: its exit code and
#: whether the budget stopped it.
#:
#: THIS USED TO SAY THEY CANNOT BE MEASURED AFTER THE BUILD, and that was false. The process has
#: exited by the time a manifest is written; its RECORD has not. `contracts.mesh_execution` keeps
#: every native run of the attempt and publishes it through `native_runs`, which outlives the
#: process by design - nothing on the manifest path had ever asked. `engines.manifest.write_manifest`
#: now reads it, so a manifest at schema 2.2 or above carries both keys and they are judged like
#: any other declared bar.
#:
#: The set is KEPT, for two reasons that have nothing to do with the gate. A manifest written
#: before 2.2 carries neither key, and an absent key reads as not-evaluated, which
#: `gate_declared_criteria` turns into a refusal - so every mesh delivered before this change
#: would fail retroactively if the skip simply went away. And two other readers want the
#: distinction for its own sake: `verdict_limits.gating_rows` keeps process facts out of the
#: verdict's MESH-limits table, and `review_delivery._quality_rows` keeps them out of the
#: candidate-ranking rows. Both exclusions stay unconditional.
BUILD_TIME_KEYS = frozenset({"rc", "timed_out"})

#: The first manifest schema whose quality block carries the build keys.
_BUILD_KEYS_FROM = (2, 2)


def _carries_build_keys(manifest: dict) -> bool:
    """Was this manifest written by a version that records the build's exit?

    Asked of the manifest rather than of the keys' presence on purpose: "absent because this
    engine never recorded it" and "absent because the mesher never exited" must not look the same,
    and only the schema version can tell them apart.
    """
    try:
        parts = str(manifest.get("schema_version") or "0").split(".")
        return tuple(int(p) for p in parts[:2]) >= _BUILD_KEYS_FROM
    except (TypeError, ValueError):
        return False


def measurements_from_manifest(manifest: dict) -> dict:
    quality = manifest.get("quality") or {}
    fc = manifest.get("patch_face_counts") or {}
    roles = manifest.get("patch_types") or {}
    # wall_faces is manifest-derived, not engine-reported: it is the face total over the patches the
    # delivered mesh actually roles as `wall` - the BODY's walls. An external mesh's ground plane is
    # a box face the domain made; its faces say nothing about whether the body was captured.
    from meshpipeline.engines.ground_plane import is_ground
    _external = str(manifest.get("flow_topology") or "") != "internal"
    wall_faces = sum(fc.get(p, 0) for p, r in roles.items()
                     if r == "wall" and not (_external and is_ground(p, r))) or None
    # `fatal` is passed through exactly as the engine reported it and is deliberately NOT defaulted
    # to []. An absent fatal list means checkMesh never ran, which must read as not-measured (and so
    # fail the gate below) rather than as a clean bill of health.
    return {**{k: v for k, v in quality.items() if k != "bounds"},
            "wall_faces": wall_faces}


def gate_declared_criteria(engine: str, manifest: dict) -> tuple[bool, str]:
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.gates import refuse
    if not manifest:
        return False, refuse("[QUALITY] no mesh manifest to judge quality from - the mesh was not "
                             "quality-checked; run_mesh again", FailureCause.ENGINE_CRASHED)
    measurements = measurements_from_manifest(manifest)
    bars = {c.key: c for c in criteria_for(engine)}
    for row in evaluate(engine, measurements):
        if not row["gating"]:
            continue
        if row["key"] in BUILD_TIME_KEYS and not _carries_build_keys(manifest):
            # written before the build keys were recorded: skip rather than refuse it for a
            # measurement its own version could not take
            continue
        if row["passed"] is None:
            return False, refuse(
                f"[QUALITY] {row['label']}: `{row['key']}` is missing from the quality report "
                f"(measured={row['measured']!r}) - the mesh was not quality-checked against a bar "
                f"it must clear. Re-run run_mesh so the engine reports it.",
                FailureCause.MESH_QUALITY, unmeasured=[row["label"]])
        if row["passed"] is False:
            # THE NUMBERS AND THE LIMIT travel as facts, so the user reads "the worst
            # non-orthogonality is 78 degrees, and the limit is 70" - not "quality checks".
            bar = bars.get(row["key"])
            facts: dict = {"checks": [{
                "key": row["key"], "label": row["label"], "measured": row["measured"],
                "op": getattr(bar, "op", ""), "threshold": getattr(bar, "threshold", None)}]}
            if row["key"] == "fatal":
                facts = {"fatal": list(row["measured"] or [])}
            return False, refuse(
                f"[QUALITY] {row['label']}: measured {row['measured']!r}, required "
                f"{row['ok_when']} - {row['rationale']} (source: {row['evidence_url']})",
                FailureCause.MESH_QUALITY, **facts)
    return True, ""


def render_report(rows: list[dict], *, include_advisory: bool = True) -> str:
    lines = []
    for r in rows:
        if not include_advisory and not r["gating"]:
            continue
        # THE STAMP SAYS WHICH KIND OF ROW IT IS, because FAIL on a row that cannot refuse the
        # mesh is a claim the row is not entitled to make. Job af095180's reviewer raised
        # `passage_resolution`, which is `gating=False` and has never refused anything, and what
        # it was handed read "[FAIL] Every passage has the cells across it the flow fidelity asks
        # for (advisory)": a requirement-shaped label, FAIL, and the word advisory third. The 13
        # in that sentence is not even this engine's rule - it is 2 / VMTK's edge_length_factor,
        # and cfMesh corrects it UP to 15.
        #
        # GATING ROWS ARE UNTOUCHED. PASS and FAIL still mean exactly what they meant, so nothing
        # that can refuse a mesh is softened by this; only a row that cannot is stopped from
        # borrowing the word. A shortfall on an advisory row reads NOTE, which is what it is.
        # This is not measured to move any verdict - a reviewer is a model reading prose, and the
        # last change to this axis rewrote the rationale and the concern came back anyway.
        kind = "required" if r["gating"] else "advisory"
        status = ({True: "PASS", False: "FAIL", None: "n/a"} if r["gating"]
                  else {True: "PASS", False: "NOTE", None: "n/a"})[r["passed"]]
        lines.append(
            f"- [{status}] {r['label']} ({kind}): measured={r['measured']} "
            f"bar={r['ok_when']} - {r['rationale']} (source: {r['evidence_url']})")
    return "\n".join(lines)


# #
# REVIEW RUBRIC - the SEMANTIC layer of the QA map (the interpretation-needing
# concerns; the machine-checkable subset is the criteria above). Composed from the
# ENGINE's mesh-class axes ∪ the user-declared PURPOSE's use-case axes, deduped by
# axis name, owner stamped at composition. The shared reviewer prompt embeds the
# render of this - it holds NO engine/domain vocabulary itself.
# #
#: THE HUMAN-FEEDBACK AXIS. Composed here, at the shared engine ∪ purpose authority, and not
#: copied into five engine bundles: a human disputing a mesh is cross-cutting, and five identical
#: copies would be five things to keep in step. It appends - every engine and purpose axis still
#: applies in full, because a human's complaint adds criteria and replaces none.
HUMAN_FEEDBACK_AXIS_NAME = "human_flagged_regions"


def human_feedback_axis(phase: str):
    from meshpipeline.contracts.human_flags import PHASE_REBUILT
    from meshpipeline.engines.review_types import ReviewAxis

    rebuilt = phase == PHASE_REBUILT
    return ReviewAxis(
        name=HUMAN_FEEDBACK_AXIS_NAME,
        validation_axis="quality",
        guidance=(
            "The engineer who owns this study flagged specific regions on the mesh they were "
            + ("given, and this is the REBUILD they asked for. For every flag: navigate to it, "
               "measure the rebuilt mesh there, compare against the baseline recorded on the "
               "parent mesh and against what the builder says it changed, and record a per-flag "
               "result. A flag you cannot judge is not a flag you cleared."
               if rebuilt else
               "delivered. For every flag: navigate to it, measure what is actually there, and "
               "record whether the concern is present. This establishes the baseline the rebuild "
               "will be judged against.")),
        concern=("whether the changes the engineer asked for were actually made"
                 if rebuilt else "whether the engineer's reported problems are present"),
        failure_signals=(
            ("a flagged region still shows the reported defect",
             "a flagged region was not inspected at all",
             "the builder claims a change the mesh does not show")
            if rebuilt else
            ("a flagged region shows the reported defect",
             "a flagged region could not be inspected")),
        evidence=("render", "quality_metrics", "brief"),
    )


def _drop_unservable_evidence_hints(ax, spec):
    """Strip evidence hints that name a tool this engine's review surface cannot serve.

    "inspect_region" is the interior-slice tool, and the reviewer runtime kind-gates it on
    the session's REGION inspection targets. A purpose axis composed onto an engine that
    declares no REGION target (gmsh, vmtk) would render "evidence to weigh: inspect_region"
    into the brief and send the reviewer to a tool every call of which is refused - the
    no-progress death of job 63ff3d42. An axis must never demand evidence its engine cannot
    supply, so composition drops the hint; engines that serve slices keep it verbatim.
    """
    import dataclasses

    from meshpipeline.contracts.review_evidence import TargetKind

    if any(t.kind is TargetKind.REGION for t in spec.inspection_targets):
        return ax
    kept = tuple(e for e in (ax.evidence or ()) if e != "inspect_region")
    if kept == tuple(ax.evidence or ()):
        return ax
    return dataclasses.replace(ax, evidence=kept)


def compose_review_rubric(engine: str, purpose_key: str = "", user_dispute=None,
                          phase: str = "") -> tuple:
    import dataclasses

    from meshpipeline.engines.purposes import PURPOSES

    eng = (engine or "").lower()
    _spec = get_spec(eng)
    eng_axes = tuple(_spec.review_rubric)
    _pur = PURPOSES.get(purpose_key or "")
    pur_axes = tuple(_pur.review_axes) if _pur else ()

    # a purpose whose own checklist replaces some engine axes (the structural FEA checklist) drops them
    superseded = set(getattr(_pur, "supersedes_engine_axes", ()) or ()) if _pur else set()

    out: list = []
    seen: set[str] = set()
    for ax, owner in ((a, f"engine:{eng}") for a in eng_axes):
        if ax.name in seen or ax.name in superseded:
            continue
        seen.add(ax.name)
        out.append(dataclasses.replace(_drop_unservable_evidence_hints(ax, _spec), owner=owner))
    for ax in pur_axes:
        if ax.name in seen:   # an engine axis of the same name wins (more specific to the mesh)
            continue
        seen.add(ax.name)
        out.append(dataclasses.replace(_drop_unservable_evidence_hints(ax, _spec),
                                       owner=f"purpose:{purpose_key}"))

    # APPENDED LAST, and only when a human actually raised flags. Absent a dispute the composed
    # rubric is byte-for-byte what it always was, so no ordinary run changes shape.
    from meshpipeline.contracts.human_flags import PHASE_PARENT, expected_ordinals
    if expected_ordinals(user_dispute):
        # The PHASE is the caller's fact (it knows whether this is the parent mesh or the rebuild)
        # and is passed as an argument rather than smuggled into the user's own dispute dict, which
        # is their data and travels into the dispatch payload verbatim.
        axis = human_feedback_axis(phase or PHASE_PARENT)
        if axis.name not in seen:
            out.append(dataclasses.replace(axis, owner="human:dispute"))
    return tuple(out)


def render_review_rubric(axes) -> str:
    if not axes:
        return "(no review axes declared for this engine/purpose)"
    lines: list[str] = []
    for ax in axes:
        lines.append(f"- [{ax.validation_axis}] {ax.name} ({ax.owner}): {ax.guidance}")
        if ax.failure_signals:
            lines.append("    failure signals: " + "; ".join(ax.failure_signals))
        if ax.evidence:
            lines.append("    evidence to weigh: " + ", ".join(ax.evidence))
        # make the grounding explicit so the reviewer knows a visual_only axis is a genuine
        # eye judgment (the render), not a number it might confabulate.
        if getattr(ax, "visual_only", False):
            lines.append("    visual judgment: no single number captures this - judge from the "
                         "render, and say so if the view can't support the call")
    return "\n".join(lines)


def render_defaults_block(engine: str = "") -> str:
    engines = [engine.lower()] if engine else sorted(engine_names())
    parts: list[str] = []
    for e in engines:
        parts.append(f"[{engine_label(e)}] production-grade criteria:")
        for c in criteria_for(e):
            kind = "required" if c.gating else "advisory"
            bar = "empty" if c.op == "empty" else f"{c.op} {c.threshold}"
            parts.append(f"  - {c.label} ({kind}, bar: {c.key} {bar}) - {c.rationale} "
                         f"(source: {c.evidence_url})")
    return "\n".join(parts)
