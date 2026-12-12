# Responsibility: THE MODEL ROUTE (NOTE-spec1, NOTE-spec4): a model spec that asks for an analysis model - bolts,
# supports, loads, or a body meshed as hex - is built by the model builder (engines/model_build.py): plate bodies as
# projected shells, hex bodies swept (bricks, and tetrahedra + pyramids only where a spot will not sweep), every bolt a
# zero-length CBUSH between two spiders, the supports, the gravity cases, and the Nastran / CalculiX / Abaqus decks of
# each analysis. Delivered as the shell route delivers (shell.msh for the viewer, shell.bdf / shell.inp /
# shell_abaqus.inp, shell_run.json), with the analysis decks beside them, and what became of each ask kept in
# model_spec_outcome.json and said.
# Boundaries: runs inside the shell run's own process (engines/shell_run.run hands over when wanted() says so).
# Deterministic, no model, no store. One body that cannot be meshed as asked is mended there (the next best, said);
# it never ends the run. CalculiX checks the decks when it is installed, after the files are written.
# Collaborates with: contracts/model_spec.py (the spec), engines/model_spec.py (its adapter), engines/model_build.py,
# engines/model_deck.py, engines/model_check.py, engines/body_treatment.py (solids_of, the outcome file),
# engines/shell_run.py (the record and file names), engines/fea_driver.py (routes the run here).
"""THE MODEL ROUTE: THE USER'S MODEL, BUILT AS AN ANALYSIS MODEL."""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from meshpipeline.contracts import element_words as EW

logger = logging.getLogger(__name__)

RULE = "NOTE-spec4"
#: the analysis model and its decks (docs/RULES.md)
RULE_DECK = "NOTE-spec12"
FOLDER = "_model"
#: the analysis decks offered beside the shell.* files: (the builder's key, the file in the workspace)
DECKS = (("nastran_sol103", "model_sol103_modal.bdf"), ("nastran_sol101", "model_sol101_static.bdf"),
         ("calculix_modal", "model_modal.inp"), ("calculix_static", "model_static.inp"),
         ("abaqus_modal", "model_abaqus_modal.inp"), ("abaqus_static", "model_abaqus_static.inp"))
#: which deck stands as shell.bdf / shell.inp / shell_abaqus.inp (the first analysis the spec asks)
PRIMARY = {"modal": ("nastran_sol103", "calculix_modal", "abaqus_modal"),
           "static": ("nastran_sol101", "calculix_static", "abaqus_static")}

HEX_MADE = "{name}: swept hex mesh ({hexa:,} hexahedra, {penta:,} wedges; {share:.0%} hexahedra).{along}{wedges}"
#: NOTE-spec32: why a swept body has wedges, in the line that counts them - the corner columns where two slanted faces
#: meet (engines/model_build: creases). dev, 12 Dec (madeup_ch_small, 4 mm): "48 wedges" was said with no reason
HEX_WEDGES_WHY = (" {head} where two slanted faces meet: an element edge follows the line between the two "
                  "faces, so no element is folded across it.")
RULE_WEDGES = "NOTE-spec32"
#: NOTE-spec18: the sweep's direction said in plain words - it is where the rows of bricks run, and when it is not
#: through the part's largest flat face the reason is the holes it keeps (dev, 11 Dec: the note was in no line)
HEX_ALONG = " The hexahedra are stacked along {axis}."
HEX_ALONG_HOLES = " The hexahedra are stacked along {axis}, the direction its holes run, so every hole is kept open."
RULE_WORDS = "NOTE-spec18"
HEX_LOCAL = ("{name}: hex where it sweeps ({bricks}), {tets:,} tetrahedra joined by {pyr:,} pyramids "
             "round the spots that do not sweep.")
#: PLAN-hex18: a chamfer smaller than an element is not resolved at the size set - said to the user in plain words
#: (dev, 12 Dec: the builder's own notes reach no screen), with what to do about it
HEX_SMALL_EDGES = ("{name}: {n} smaller than one element at this size, so {each} is a single line of nodes on the "
                   "chamfer, not a row of elements. A finer size gives {them} a row of {their} own.")
#: PLAN-hex11: a brick part built finer than the size set, because its rows and rings fit at no coarser one
BRICK_FITTED = ("{name}: built at {built:g} mm, not the {asked:g} mm you set - {why}, and at {built:g} mm the whole "
                "part is hexahedra.")


def bricks_said(hexa: int, penta: int) -> str:
    """The bricks of a mesh in words, its wedges named when it has any (dev, 11 Dec: the sentence left out the 44
    wedges the tile listed): "1,406 bricks", "1,406 bricks and 44 wedges"."""
    return f"{int(hexa):,} hexahedra" + (f" and {int(penta):,} wedges" if int(penta) else "")
#: NOTE-spec21: one plain sentence - why bricks were not possible, what was made instead. The mesher's own error text
#: is ours (the record's `why`, the log), never the user's (dev, 11 Dec: "... (Exception: No corresponding point 882
#: for periodic connection of surface 553 to 555 (min. distance = 0.0002001): meshed with tetrahedra instead")
#: (one sentence: the result's first line keeps a line's first sentence, and "meshed with tetrahedra" is the news)
HEX_TETS = "{name} could not be meshed with hexahedra, so it is meshed with tetrahedra instead: {why}."
#: NOTE-spec25: a part the file gives no name is "Your part" (the only one) or "Part 2" - never the id "Part_1"
ONE_PART = "Your part"
NO_SWEEP = "our hex mesh stacks one cross-section straight through a part, and this shape has none"
NO_FIT = "stacking one cross-section straight through it does not give its shape"
#: NOTE-spec21: a size asked in one place, in a model whose bodies are all solids (bricks, or bricks and tetrahedra):
#: each is built at one size here
BRICK_LOCAL = "The size you set {where} is not applied: in this model each solid part is built at one size."
#: NOTE-spec22: the next best for a finer size in one place of a brick part - the whole part at that size
BRICK_LOCAL_WHOLE = ("{name}: the {asked:g} mm you set in one place is used for the whole part ({was:g} mm "
                     "before) - a hex mesh is built at one size per part.")
BRICK_LOCAL_CAPPED = ("{name}: you set {asked:g} mm in one place - a hex mesh is built at one size per part, and "
                      "the whole part at {asked:g} mm would pass 3 million hexahedra, so it is built at {built:g} mm "
                      "({was:g} mm before).")
#: the state key (engines/fea_driver.mesh_as_of) and the record key of a model handed to the standard solid route
TO_SOLID_KEY = "model_to_solid"
RULE_TO_SOLID = "NOTE-spec21"
SHELL_SOLID = ("{name}: a shell was asked, but its mid-surface could not be meshed ({why}) - as a last fallback it "
               "is meshed as a solid.")
SHELL_MID = "{name}: not a plate of flat steps ({why}): meshed as a shell on its mid-surface."


def wanted(spec: Mapping | None) -> bool:
    """Whether the spec asks for what only the model builder makes: a connection, a support, a load, or a hex body."""
    from meshpipeline.contracts import model_spec as MS

    return MS.builds_model(spec)        # (NOTE-spec11: the card's "in the file" reads the same test)


# -------------------------------------------------------------------------------------------------- the viewer

def _skin(blocks: list) -> list[tuple[int, ...]]:
    from meshpipeline.engines.plate_fallback import free_faces

    got: dict[str, list] = {}
    for bl in blocks:
        got.setdefault(bl.kind, []).append(bl.conn)
    return free_faces({k: np.vstack(v) for k, v in got.items()})


def write_msh(path: Path, m, labels: Mapping[str, str]) -> list[dict]:
    """The model for the viewer: gmsh MSH 2.2 in metres, one surface group per body - a shell body's quads and
    triangles, a solid body's outer skin. Returns the faces as engines/shell_run.write_msh does."""
    x = m.nodes / 1000.0
    groups: list[tuple[str, str, bool, list, float | None, int]] = []
    order: list[str] = []
    for bl in m.blocks:
        if bl.body not in order:
            order.append(bl.body)
    for body in order:
        blocks = [bl for bl in m.blocks if bl.body == body]
        if all(bl.kind in ("CQUAD4", "CTRIA3") for bl in blocks):
            els = [tuple(int(n) for n in c) for bl in blocks for c in bl.conn]
            walls = [float(m.props[bl.pid]["t"]) for bl in blocks for _c in bl.conn]
            groups.append((body, f"Model_{body}", False, els, float(np.median(walls)) if walls else None,
                           len(els)))
        else:
            n = sum(len(bl.conn) for bl in blocks)
            groups.append((body, f"Model_{body}_solid", True, _skin(blocks), None, n))
    used = sorted({n for g in groups for e in g[3] for n in e})
    L = ["$MeshFormat", "2.2 0 8", "$EndMeshFormat", "$PhysicalNames", str(len(groups))]
    L += [f'2 {k} "{g[1]}"' for k, g in enumerate(groups, 1)]
    L += ["$EndPhysicalNames", "$Nodes", str(len(used))]
    L += [f"{n} {x[n - 1][0]:.9g} {x[n - 1][1]:.9g} {x[n - 1][2]:.9g}" for n in used]
    L.append("$EndNodes")
    rows, eid = [], 0
    for k, g in enumerate(groups, 1):
        for e in g[3]:
            eid += 1
            rows.append(f"{eid} {3 if len(e) == 4 else 2} 2 {k} {k} " + " ".join(map(str, e)))
    L += ["$Elements", str(len(rows)), *rows, "$EndElements"]
    path.write_text("\n".join(L) + "\n")
    return [{"tag": k, "name": g[1], "elements": int(g[5]), "wall_mm": g[4], "part": g[0],
             "part_name": labels.get(g[0], g[0]), **({"solid": True} if g[2] else {})}
            for k, g in enumerate(groups, 1)]


# ------------------------------------------------------------------------------------------------- the outcome

def outcome(spec: Mapping, rec: Mapping) -> tuple[dict, list[str]]:
    """What became of each ask: {"bodies": {id: {"treatment", "status", "why", "made"}}, "connections", "constraints",
    "loads"} and the lines to say (the next bests, and what the model holds)."""
    from meshpipeline.contracts import model_spec as MS

    asked = MS.treatments(spec)
    labels = dict(rec.get("labels") or {})
    out: dict = {"bodies": {}}
    told: list[str] = []
    for pid, br in (rec.get("bodies") or {}).items():
        name = labels.get(pid, pid)
        t = asked.get(pid)
        mesh = str(br.get("mesh") or "")
        row = {"treatment": t, "status": "applied", "why": "", "made": mesh or br.get("treatment")}
        if t == "solid_hex":
            if mesh == "swept hexahedra":
                told.append(HEX_MADE.format(name=name, hexa=int(br.get("hexa") or 0), penta=int(br.get("penta") or 0),
                                            share=float(br.get("hex_share") or 0), along=along_words(br),
                                            wedges=wedges_why(br)))
            elif "fallback" in mesh and not br.get("fallback"):
                row.update(status="next_best", why="hex where it sweeps, tetrahedra + pyramids round the rest")
                told.append(HEX_LOCAL.format(name=name, tets=int(br.get("tetra") or 0),
                                             bricks=bricks_said(br.get("hexa") or 0, br.get("penta") or 0),
                                             pyr=int(br.get("pyramids") or 0)))
            else:
                why = plain(br.get("fallback")) or "no prism part"          # (NOTE-spec26: never the mesher's words)
                row.update(status="next_best", why=f"meshed with tetrahedra: {why}")
                told.append(HEX_TETS.format(name=said_name(labels, pid, len(rec.get("bodies") or {})),
                                            why=no_bricks_why(br)))
            small = br.get("tapered_holes") or {}
            if mesh and small.get("kept") and int(small.get("small_edges") or 0) > 0:
                one = int(small["small_edges"]) == 1
                told.append(HEX_SMALL_EDGES.format(
                    name=name, n="1 chamfer is" if one else f"{int(small['small_edges'])} chamfers are",
                    each="it" if one else "each", them="it" if one else "them", their="its" if one else "their"))
        elif t == "shell" and br.get("shell_not_projected"):
            row.update(status="next_best", why=str(br["shell_not_projected"]))
            told.append(SHELL_SOLID.format(name=name, why=str(br["shell_not_projected"])))
        elif t == "shell" and br.get("mid_surface"):
            told.append(SHELL_MID.format(name=name, why=str(br["mid_surface"])))
        elif t == "leave_out":
            row["made"] = "left out"
        if br.get("material_not_known"):
            told.append(f"{name}: {br['material_not_known']}.")
        out["bodies"][pid] = row
    bolts = rec.get("bolts") or {}
    made, skipped = len(bolts.get("made") or []), len(bolts.get("skipped") or [])
    if spec.get("connections"):
        out["connections"] = {"status": "applied" if made and not skipped else "next_best" if made else "not_possible",
                              "made": made, "skipped": skipped,
                              "why": "" if not skipped else f"{skipped} joint(s) found no mesh nodes round a hole"}
        if made:
            kinds = sorted({str(x.get("spider") or "RBE2") for x in bolts.get("made") or []})
            told.append(f"{made} bolts as zero-length CBUSH between two {' / '.join(kinds)} spiders"
                        + (f" ({skipped} left out: no mesh nodes round the hole)" if skipped else "") + ".")
            if any("default" in str(x.get("source") or "") for x in bolts.get("stiffness") or []):
                # NOTE-spec12: a default stiffness is said, never passed off as the customer's
                told.append("Bolt stiffness is our default from each bolt's size and plates (a handbook estimate): "
                            "put in your own values if you have them.")
        else:
            out["connections"]["why"] = "no coaxial holes where the bodies meet"
            told.append("No bolt joint found: no coaxial holes where the bodies meet - the bodies are not joined.")
    cons = (rec.get("constraints") or {}).get("constraints") or []
    if spec.get("constraints"):
        out["constraints"] = [{"at": c.get("at"), "status": "applied" if c.get("made") else "not_possible",
                               "why": c.get("why") or "", "how": c.get("how") or ""} for c in cons]
        places = spec.get("places") or {}
        for c in cons:
            feature = str(c.get("at") or "").split(":", 1)[-1]
            where = str((places.get(feature) or {}).get("name") or feature)
            face = re.match(r"^(Part_\d+)_Face_\d+$", feature)
            if face:
                # (a face the user picked: named by its body, never by its id)
                where = f"the face you picked on {labels.get(face.group(1), face.group(1))}"
                told.append(f"Held at {where}: {c.get('how')}." if c.get("made") else f"Not held at {where}: "
                            f"{c.get('why')}.")
                continue
            told.append(f"Held at {where}: {c.get('how')} ({c.get('holes')} holes)." if c.get("made")
                        else f"Not held at {where}: {c.get('why')}.")
    if spec.get("loads"):
        out["loads"] = {"status": "applied", "cases": len(rec.get("grav_cases") or [])}
    return out, told


# --------------------------------------------------------------------------------------------------- the run

def run(ws: Path | str, step: Path | str, *, mm_per_unit: float, source: str = "", spec: Mapping | None = None,
        solve: bool = True, hand_over: bool = True) -> dict:
    """The model the spec asks for, delivered as a shell run is (module docstring). Writes engines/shell_run.RECORD;
    returns the record. Never raises. `hand_over` (NOTE-spec21): a model of solid bodies no brick could be made of
    comes back not made with TO_SOLID_KEY, for the standard solid route (engines/fea_driver) to mesh."""
    from meshpipeline.engines import body_treatment as BT
    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import model_check as MC
    from meshpipeline.engines import shell_progress as PROG
    from meshpipeline.engines import shell_run as SR

    ws = Path(ws)
    started = time.time()
    PROG.start(ws)
    rec: dict = {"made": False, "mm_per_unit": float(mm_per_unit), "bodies_route": RULE, "model_route": True}
    told: list[str] = []
    out = ws / FOLDER
    out.mkdir(parents=True, exist_ok=True)
    spec = dict(spec or {})
    m = built = decks = None
    try:
        PROG.step("midsurface", "Reading the bodies: plates, holes and bolt joints")
        solids = MB.scaled(BT.solids_of(step, mm_per_unit), float(mm_per_unit))
        ids = [f"Part_{k + 1}" for k in range(len(solids))]
        PROG.step("shell_thick", "Meshing each body as your model says")
        m, built = MB.build(None, out / "work", names=ids, spec_raw=spec, title=str(source or "Hexera model")[:60],
                            solids=solids, whole_size_mm=whole_size_mm(ws), hand_over=hand_over,
                            local_mm=local_by_body(ws, spec, ids))
        labels = dict(built.get("labels") or {})
        from meshpipeline.engines.shell_delivery import part_names

        cad = part_names(ws)
        labels = {k: (v if v != k else cad.get(k, k)) for k, v in labels.items()}
        built["labels"] = labels
        handed = to_solid(built)
        # NOTE-spec26: the mesher's own error text set aside before anything is said or written of a body
        keep_raw(ws, built, handed=bool(built.get("handed")))
        if built.get("handed"):
            # NOTE-spec21: no brick could be made and nothing else needs the model builder: the standard solid route
            # meshes the part with the user's whole plan. The mesher's own words are kept for us (DETAIL_FILE, the
            # log) - never in this record, which goes into the user's bundle
            # (said once, as the result's first line: engines/shell_run.asked_not_made)
            rec.update(made=False, why=" ".join(handed), rule=RULE_TO_SOLID, spec_told=handed,
                       **{TO_SOLID_KEY: True})
            (out / "model_record.json").write_text(json.dumps(built, indent=1, default=_plain))
            rec["words"] = rec["why"]
            raise _Handed
        built["grav_cases"] = [lab for lab, _v in m.grav]
        PROG.step("writing", "Writing the analysis decks")
        decks = MB.write_decks(m, built, out)
        for key, name in DECKS:
            if key in decks:
                shutil.copyfile(out / decks[key]["file"], ws / name)
        first = next((a for a in built.get("analysis") or [] if a in PRIMARY), "modal")
        for key, name in zip(PRIMARY[first], ("shell.bdf", "shell.inp", "shell_abaqus.inp"), strict=True):
            if key in decks:
                shutil.copyfile(out / decks[key]["file"], ws / name)
        faces = write_msh(ws / SR.MSH, m, labels)
        # RESULT-4: the msh holds only the solids' skin - their every element is kept for the view, so its counts are
        # of the whole mesh (engines/fea_view_quality.model_fields)
        from meshpipeline.engines.fea_view_quality import save_model_solid
        save_model_solid(ws, m)
        (ws / "shell.json").write_text(json.dumps({"mids": [{"id": f["name"], "body": f["part"]} for f in faces]},
                                                  indent=1))
        counts = m.count()
        try:
            # NOTE-spec19: every solid element's shape measured (a "passed" on positive volumes alone said nothing
            # of a brick's corners); a measure that cannot run is said as not measured, never the end of the run
            from meshpipeline.engines import solid_shape as SS

            solid_q = SS.measure(m)
        except Exception as e:  # noqa: BLE001 - the measure is a reading, the mesh is made
            logger.warning("model route: solid shape not measured: %s", e)
            solid_q = {}
        n_el = int(sum(v for k, v in counts.items() if k.startswith(("C", "S")) and k not in ("CBUSH",)))
        shell_el = int(counts.get("CQUAD4", 0) + counts.get("CTRIA3", 0))
        x = m.nodes
        walls = sorted({round(float(p["t"]), 3) for p in m.props.values() if p["kind"] == "PSHELL"})
        result, told = outcome(spec, built)
        if all(v.get("treatment") in ("solid", "solid_hex", "leave_out") for v in built["bodies"].values()):
            _local = local_sizes(ws, spec)
            _whole = [(labels.get(k) or k, v["local_as_whole"]) for k, v in built["bodies"].items()
                      if isinstance(v.get("local_as_whole"), Mapping) and v.get("mesh") == "swept hexahedra"]
            for _name, _w in _whole:
                # NOTE-spec22: the next best, said with its numbers
                told.append((BRICK_LOCAL_CAPPED if _w.get("capped") else BRICK_LOCAL_WHOLE).format(
                    name=_name, asked=float(_w["asked_mm"]), was=float(_w["was_mm"]), built=float(_w["built_mm"])))
            for _k, _v in built["bodies"].items():
                _fit = _v.get("size_fitted")
                if isinstance(_fit, Mapping) and _v.get("mesh") == "swept hexahedra":
                    # PLAN-hex11: said with both numbers, and why
                    told.append(BRICK_FITTED.format(name=said_name(labels, _k, len(built["bodies"])),
                                                    built=float(_fit["built_mm"]), asked=float(_fit["asked_mm"]),
                                                    why=str(_fit.get("why") or "it does not fit at that size")))
            if _local and not _whole:
                # NOTE-spec21: said = applied, or told why not
                told.append(BRICK_LOCAL.format(where=_local))
        hexa = int(counts.get("CHEXA", 0))
        _built = built_sizes(m)
        rec.update(made=all((ws / f).exists() for f in ("shell.bdf", "shell.inp", "shell_abaqus.inp", SR.MSH)),
                   nodes=len(x), elements=n_el, quads=int(counts.get("CQUAD4", 0)),
                   trias=int(counts.get("CTRIA3", 0)), walls_mm=walls, faces=faces,
                   parts=[{"id": f["part"], "name": f["part_name"], "cad_name": f["part_name"] != f["part"],
                           "elements": f["elements"], "mids": [f["name"]], "properties": [], "tags": [f["tag"]]}
                          for f in faces],
                   bounds_m=[float(v) for v in (*(x.min(axis=0) / 1000), *(x.max(axis=0) / 1000))],
                   quality=None, solid_quality=solid_q, counts=counts, units="mm-t-s (the decks)", files_unit="mm",
                   exports={k: {"file": n} for k, n in DECKS if k in (decks or {})},
                   kept_solid={"regions": 0, "bodies": [b for b, r in built["bodies"].items()
                                                         if r.get("mesh") and "shell" not in r["mesh"]],
                               "counts": {"shell_elements": shell_el, "solid_elements": n_el - shell_el,
                                          "overlap_elements": 0}},
                   model={k: built.get(k) for k in ("joints_found", "bolt_circles", "constraints", "cad_volume_mm3",
                                                    "filled_cross_holes_mm3", "analysis", "modes", "fmax_hz")},
                   # (NOTE-spec24: with the size each body was set to, whose it was, and the size measured on it)
                   bodies_made={k: {**{kk: v.get(kk) for kk in ("treatment", "mesh", "hexa", "penta", "tetra",
                                                                  "pyramids", "hex_share", "quads", "trias",
                                                                  "thickness_mm", "material", "fallback", "seeded",
                                                                  "mid_surface", "shell_not_projected", "size_mm",
                                                                  "size_from", "local_as_whole", "size_fitted")
                                       if v.get(kk) is not None},
                                    **({"built_mm": _built[k]} if k in _built else {})}
                                for k, v in built["bodies"].items()},
                   spec_outcome=result, treatments=_treatments(built), hexa=hexa)
        rec["words"] = words(rec, told)
        rec["spec_told"] = told
        (out / "model_record.json").write_text(json.dumps(built, indent=1, default=_plain))
    except _Handed:
        pass
    except Exception as exc:  # noqa: BLE001 - the solid mesh is still delivered; the reason is kept
        logger.warning("model route: no model (%s: %s)", type(exc).__name__, str(exc)[:300])
        # NOTE-spec26: the error's own text is ours (the log above, DETAIL_FILE) - the record says the plain half
        keep_raw(ws, {}, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        rec.update(made=False, why="the analysis model could not be built")
        rec["words"] = SR.words(rec)
    rec["seconds"] = round(time.time() - started, 1)
    (ws / SR.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=_plain))
    _keep_outcome(ws, rec, told, built)
    if rec.get("made") and solve and m is not None:
        # the decks checked in CalculiX where it is installed: after the files, so a stop here loses nothing
        try:
            rec["checks"] = summary(MC.check(m, built, decks, out, run=True))
            (ws / SR.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=_plain))
        except Exception as exc:  # noqa: BLE001 - the model is delivered; the check is said missing
            logger.warning("model route: the model was not checked (%s: %s)", type(exc).__name__, str(exc)[:200])
            rec["checks"] = {"why": "not checked"}
    if rec.get("made"):
        # the decks are in the workspace and the checks' numbers in the record: the builder's folder and the solver's
        # results (a few hundred MB on a 40k-element model) are not kept
        shutil.rmtree(out, ignore_errors=True)
    return rec


#: the edges of a solid element, by its corner nodes: (across its two swept faces, along the sweep). A brick and a
#: wedge are the lower face's corners then the upper face's (engines/plate_sweep.Swept)
_EDGES = {"CHEXA": (((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4)), ((0, 4), (1, 5), (2, 6), (3, 7))),
          "CPENTA": (((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3)), ((0, 3), (1, 4), (2, 5))),
          "CTETRA": (((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)), ()),
          "CPYRAM": (((0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)), ())}


def built_sizes(m) -> dict[str, dict]:
    """NOTE-spec24: the size each body's solid elements were BUILT at, measured on the mesh (mm): {"across": the
    median edge of its bricks' and wedges' swept faces - of every edge when it has no brick, "through": the median
    edge along the sweep (bricks only)}. A body with no solid element is left out. Never raises."""
    try:
        x = np.asarray(m.nodes, float)
        got: dict[str, dict[str, list]] = {}
        for bl in m.blocks:
            pairs = _EDGES.get(bl.kind)
            if pairs is None or not len(bl.conn):
                continue
            conn = np.asarray(bl.conn, int) - 1
            swept = bl.kind in ("CHEXA", "CPENTA")
            d = got.setdefault(str(bl.body), {"across": [], "through": [], "other": []})
            for key, ps in zip(("across" if swept else "other", "through"), pairs, strict=True):
                for i, j in ps:
                    d[key].append(np.linalg.norm(x[conn[:, i]] - x[conn[:, j]], axis=1))
        out: dict[str, dict] = {}
        for body, d in got.items():
            across = d["across"] or d["other"]
            if not across:
                continue
            out[body] = {"across": round(float(np.median(np.concatenate(across))), 4)}
            if d["across"] and d["through"]:
                out[body]["through"] = round(float(np.median(np.concatenate(d["through"]))), 4)
        return out
    except Exception as exc:  # noqa: BLE001 - a reading; the mesh is made
        logger.warning("model route: the built sizes were not measured (%s)", type(exc).__name__)
        return {}


#: NOTE-spec26 (dev, 11 Dec, job f7e474b9): THE MESHER'S OWN ERROR TEXT IS OURS, NEVER THE USER'S. shell_run.json goes
#: into the user's case bundle and held "the bricks-and-tetrahedra mesh could not be made (Exception: No corresponding
#: point 788 for periodic connection of surface 553 to 555 ...)"; the same text fed a body's row ("meshed with
#: tetrahedra instead: ..."). Everything the record, the rows and the lines say of a body is the plain part of the
#: sentence; the mesher's words are kept whole in DETAIL_FILE (the worker's own, in no bundle) and in the log.
RULE_PLAIN = "NOTE-spec26"
DETAIL_FILE = "model_route_detail.json"
#: the keys of a body's record that are read out to the user and may carry the mesher's words
RAW_KEYS = ("fallback", "shell_not_projected")
_RAW_TAIL = re.compile(r"\s*(?:\(|;)\s*[A-Za-z_][\w.]*:\s.*$", re.S)
NOT_THAT_WAY = "it could not be meshed that way"


def plain(text: object) -> str:
    """NOTE-spec26: a sentence of the builder without the mesher's own error text ("... could not be made (Exception:
    No corresponding point ...)" -> "... could not be made"); a sentence that was only that is NOT_THAT_WAY."""
    s = str(text or "").strip()
    cut = _RAW_TAIL.sub("", s).strip()
    if not cut or re.fullmatch(r"\w+ failed", cut):
        return NOT_THAT_WAY if s else ""
    return cut


def keep_raw(ws: Path | str, built: dict, **more) -> dict:
    """NOTE-spec26: the builder's record with each body's read-out sentences made plain (in place), the mesher's own
    words kept in DETAIL_FILE and the log. Returns {body: {key: the words as they were}}. Never raises."""
    raw: dict[str, dict] = {}
    try:
        for pid, br in (built.get("bodies") or {}).items():
            for key in RAW_KEYS:
                v = br.get(key)
                if isinstance(v, str) and v and plain(v) != v:
                    raw.setdefault(str(pid), {})[key] = v
                    br[key] = plain(v)
        if raw or more:
            logger.warning("model route: the mesher's own words (kept out of the record): %s %s", raw, more or "")
            Path(ws, DETAIL_FILE).write_text(json.dumps({"rule": RULE_PLAIN, "bodies": raw, **more}, indent=1,
                                                        default=_plain))
    except Exception as exc:  # noqa: BLE001 - the model is the result
        logger.warning("model route: the mesher's words were not set aside (%s)", type(exc).__name__)
    return raw


def raw_detail(ws: Path | str) -> dict:
    """NOTE-spec26: the mesher's own words of the run in `ws` ({} with none) - for our decision record, never shown."""
    try:
        got = json.loads(Path(ws, DETAIL_FILE).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def said_name(labels: Mapping, pid: str, count: int) -> str:
    """NOTE-spec25: how a body is named in a sentence to the user: the name the file or the model gives it, else
    "Your part" when it is the only one, else "Part N" - never the builder's own id."""
    name = str(labels.get(pid) or "").strip()
    if name and name != pid:
        return name
    if count <= 1:
        return ONE_PART
    return f"Part {pid.split('_', 1)[1]}" if pid.startswith("Part_") and pid[5:].isdigit() else pid


def no_bricks_why(br: Mapping) -> str:
    """NOTE-spec21: why a body asked as hex has no brick, in the user's words (never the mesher's error text)."""
    return NO_SWEEP if br.get("not_prismatic") or not br.get("levels_mm") else NO_FIT


def to_solid(built: Mapping | None) -> list[str]:
    """NOTE-spec21: the lines said when the whole model is handed to the STANDARD SOLID ROUTE - [] when it stays here.
    Handed over (engines/model_build.build `hand_over`) when the model builder is needed for nothing: the spec asks
    no connection, support or load, every body is a solid (hex or not), no joint was found, and no hex body got a
    single brick. The model route's own tetrahedra are sized by one number; the solid route builds what the user's
    whole plan asks (the whole size, the sizes on picked faces, the count, the wall and curve rules) and judges each
    promise on the delivered mesh - so a part that cannot be bricks is meshed exactly as if tetrahedra had been
    asked, and told why."""
    built = built or {}
    if not built.get("handed"):
        return []
    labels = dict(built.get("labels") or {})
    bodies = built.get("bodies") or {}
    return [HEX_TETS.format(name=said_name(labels, pid, len(bodies)), why=no_bricks_why(br))
            for pid, br in bodies.items() if br.get("treatment") == "solid_hex"]


def whole_size_mm(ws: Path | str) -> float | None:
    """The element size the user's notes set for the whole part (the run's kept reading, engines/mesh_requirements),
    in millimetres; None when they set none. Never raises."""
    try:
        from meshpipeline.engines import mesh_requirements as MRQ

        req = MRQ.requirements_of(MRQ.read(ws)) or {}
        v = (req.get("sizes") or {}).get("global_mm")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) > 0 else None
    except Exception:  # noqa: BLE001 - unread: the model's own sizes
        return None


def local_sizes(ws: Path | str, spec: Mapping | None) -> str:
    """Where the user set a size of its own (faces sized in the model, places sized in the notes), in their words:
    "on 2 picked faces", "at the bolt holes"; "" when nowhere."""
    from meshpipeline.contracts import model_spec as MS

    n = len(MS.face_sizes(spec))
    where = [f"on {n} picked face{'s' if n != 1 else ''}"] if n else []
    try:
        from meshpipeline.engines import shell_places as SP

        for p in (SP.read(ws) or {}).get("places") or []:
            if isinstance(p, Mapping) and (p.get("min_mm") is not None or p.get("max_mm") is not None):
                name = str(p.get("name") or "").strip()
                where.append(f"at {name}" if name else "in one place")
    except Exception:  # noqa: BLE001 - unread: none named
        pass
    return " and ".join(dict.fromkeys(where[:4]))


def local_by_body(ws: Path | str, spec: Mapping | None, bodies: list[str]) -> dict[str, float]:
    """NOTE-spec22: the finest size the user set in ONE PLACE of each body ({} with none): a face sized in the model
    ("Part_2_Face_7"), a place sized in the notes (its faces' bodies; every body when its faces name none)."""
    import re

    from meshpipeline.contracts import model_spec as MS

    out: dict[str, float] = {}

    def take(body: str, mm: float) -> None:
        if body in bodies and mm > 0:
            out[body] = min(out.get(body, mm), mm)

    def body_of(face) -> str:
        m = re.match(r"^(Part_\d+)_Face_\d+$", str(face))
        return m.group(1) if m else ""

    try:
        for face, mm in MS.face_sizes(spec).items():
            take(body_of(face) or (bodies[0] if len(bodies) == 1 else ""), float(mm))
    except Exception:  # noqa: BLE001 - unread: none
        pass
    try:
        from meshpipeline.engines import shell_places as SP

        for p in (SP.read(ws) or {}).get("places") or []:
            if not isinstance(p, Mapping) or p.get("max_mm") is None:
                continue
            mm = float(p["max_mm"])
            named = {body_of(f) for t in p.get("targets") or [] if isinstance(t, Mapping)
                     for f in t.get("faces") or []} - {""}
            for b in (named or set(bodies)):
                take(b, mm)
    except Exception:  # noqa: BLE001 - unread: none named
        pass
    return out


class _Handed(Exception):
    """The model is handed to the standard solid route (to_solid): nothing more is built here."""


def wedges_why(br: Mapping) -> str:
    """NOTE-spec32: the sentence that says why a swept body has wedges - the corner columns where two slanted faces
    meet are built of them - or "" (no wedges, or none of them from such a column)."""
    cr = (br.get("tapered_holes") or {}).get("creases") if isinstance(br.get("tapered_holes"), Mapping) else None
    if not isinstance(cr, Mapping) or not cr.get("kept"):
        return ""
    w, c, penta = int(cr.get("wedges") or 0), int(cr.get("columns") or 0), int(br.get("penta") or 0)
    if w <= 0 or c <= 0 or penta <= 0:
        return ""
    head = (f"The {penta:,} wedges are" if w >= penta else f"{w:,} of the wedges are") + (
        " in the corner column" if c == 1 else f" in the {c} corner columns")
    return HEX_WEDGES_WHY.format(head=head)


def along_words(br: Mapping) -> str:
    """NOTE-spec18: a swept body's direction as the user reads it ("" when the record holds none)."""
    v = [float(x) for x in br.get("sweep_axis") or [] if isinstance(x, (int, float))]
    if len(v) != 3:
        return ""
    k = max(range(3), key=lambda i: abs(v[i]))
    axis = "XYZ"[k] if abs(v[k]) > 0.99 else "a slanted direction"
    turned = any(str(n).startswith("Swept along") for n in br.get("prism_notes") or [])
    return (HEX_ALONG_HOLES if turned else HEX_ALONG).format(axis=axis)


def made_of(rec: Mapping | None) -> dict:
    """NOTE-spec18: what a delivered analysis model is made of, from its record's element counts: {"kind": "solid" |
    "shell" | "mixed", "engine": the engine line's words, "noun": what its count counts, "words": the elements named,
    counts}. {} for a run that is not the model route's or made nothing. The model is delivered the way a shell run
    is (module docstring), so without this every word about it said "shell" (dev, 11 Dec: a 99%-brick mesh told as
    "60,900 shell elements", engine "Tetrahedral or shell mesh")."""
    rec = rec or {}
    c = rec.get("counts") or {}
    if not rec.get("model_route") or not isinstance(c, Mapping):
        return {}
    hexa, penta, tets, pyr = (int(c.get(k) or 0) for k in ("CHEXA", "CPENTA", "CTETRA", "CPYRAM"))
    plates = int(c.get("CQUAD4") or 0) + int(c.get("CTRIA3") or 0)
    solid = hexa + penta + tets + pyr
    if not plates + solid:
        return {}
    named = [f"{n:,} {w}" for n, w in ((hexa, "hexahedra"), (penta, "wedges"), (tets, "tetrahedra"), (pyr, "pyramids"),
                                        (plates, "plate elements")) if n]
    if not plates:
        kind, noun = "solid", "elements"
        engine = ("Swept hex mesh (hexahedra)" if not tets + pyr else
                  "Hex mesh (hexahedra where the part sweeps, tetrahedra round the rest)" if hexa else "Tetrahedral mesh")
    elif not solid:
        kind, noun, engine = "shell", "shell elements", "Shell mesh"
    else:
        kind, noun, engine = "mixed", "elements", "Shell and solid mesh"
    # NOTE-spec28: the count in the mesh's own word where it has one - a mesh of bricks only is "7,775 bricks" (dev,
    # 11 Dec: "Passed - 69,504 shell elements" under a brick mesh). `noun` stays the run box's generic word
    count_noun = "hexahedra" if hexa and hexa == plates + solid else noun
    return {"kind": kind, "engine": engine, "noun": noun, "count_noun": count_noun, "words": ", ".join(named),
            "rule": RULE_WORDS, "bricks": hexa, "wedges": penta, "tetrahedra": tets, "pyramids": pyr, "plates": plates}


#: NOTE-spec18: a hex ask in the notes' own words (the last resort: the model's own record of what it applied first)
_HEX_ASK = EW.HEX_RX                                       # CHAT-N2: the one shared set of hex words
#: a quote and an applied ask are the same ask when one holds the other and is at least this share of its length
_SAME_SHARE = 0.6


def taken(spec: Mapping | None) -> list[str]:
    """The user's own words the model applied (its `said` rows with something built, its brief rows that set
    something): an ask among them was applied, whatever the notes' reader made of it."""
    out: list[str] = []
    for s in (spec or {}).get("said") or []:
        if (isinstance(s, Mapping) and s.get("status") in ("applied", "next_best")
                and str(s.get("applied_as") or "").strip()):
            out.append(str(s.get("text") or ""))
    for r in (spec or {}).get("brief") or []:
        if isinstance(r, Mapping) and r.get("status") in ("applied", "next_best") and r.get("set"):
            out.append(str(r.get("quote") or ""))
    return [t for t in out if t.strip()]


def not_taken(lines: list[str], spec: Mapping | None) -> list[str]:
    """NOTE-spec18: the notes' "Not applied: ..." lines less the asks the model applied - "make the mesh
    hexahedral" read by the model as a hex body, built as 99% bricks, was told "no mesh setting of ours matches it
    yet" on the same screen (dev, 11 Dec). An ask is the model's when its words are among `taken`, or (the last
    resort) when it asks for hex and the model has a hex body. Every other line stays (NOTE-8)."""
    from meshpipeline.contracts import model_spec as MS
    from meshpipeline.engines.mesh_requirements import _squash

    took = [t for t in (_squash(x) for x in taken(spec)) if len(t) >= 4]
    hexed = "solid_hex" in MS.treatments(spec).values()

    def mine(line: str) -> bool:
        m = re.match(r'Not applied: "(.*)"', str(line))
        if not m:
            return False
        q = _squash(m.group(1))
        if q and any(q == t or (q in t and len(q) >= _SAME_SHARE * len(t)) or (t in q and len(t) >= _SAME_SHARE * len(q))
                     for t in took):
            return True
        return hexed and bool(_HEX_ASK.search(m.group(1)))
    return [w for w in lines if not mine(w)]


def _treatments(built: Mapping) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"shell": [], "solid": [], "out": []}
    for pid, r in (built.get("bodies") or {}).items():
        mesh = str(r.get("mesh") or "")
        out["shell" if "shell" in mesh else "out" if r.get("treatment") == "leave_out" or not mesh else "solid"].append(
            pid)
    return out


def words(rec: Mapping, told: list[str]) -> str:
    c = rec.get("counts") or {}
    parts = [f"{v:,} {k}" for k, v in c.items() if k in ("CQUAD4", "CTRIA3", "CHEXA", "CPENTA", "CTETRA", "CPYRAM")]
    head = (f"Analysis model: {int(rec.get('elements') or 0):,} elements ({', '.join(parts)}), "
            f"{int(c.get('CBUSH', 0)):,} CBUSH bolts, {int(c.get('RBE2', 0) + c.get('RBE3', 0)):,} spiders. "
            "Files: Nastran .bdf (SOL 103 and SOL 101), CalculiX and Abaqus .inp, in mm-t-s.")
    return " ".join([head, *told]).strip()


def summary(checks: Mapping) -> dict:
    """The checks' numbers the result keeps."""
    out = {k: checks.get(k) for k in ("mass_kg", "mass_vs_cad", "mass_vs_cad_less_filled_holes", "connectivity",
                                      "solids_not_positive")}
    ff = checks.get("ccx_free_free") or {}
    out["free_free"] = {k: ff.get(k) for k in ("ran", "rigid_modes", "first_elastic_hz", "errors")}
    mo = checks.get("ccx_modal") or {}
    out["modal_hz"] = (mo.get("frequencies_hz") or [])[:20]
    st = checks.get("ccx_static") or {}
    out["static"] = {k: st.get(k) for k in ("reactions_n", "weight_n", "reaction_vs_weight", "errors")}
    out["nastran_missing"] = (checks.get("nastran_sol103") or checks.get("nastran_sol101") or {}).get("missing")
    return out


#: PLAN-hex21 (read on dev, 12 Dec): WHAT THE BUILDER DID TO EACH BODY IS KEPT WITH THE RESULT. A count on dev
#: differed from the lab's and nothing delivered said how the body had been built (its layers, its rings, which of
#: its steps were moved) - the record stayed on the worker. It is kept in the outcome file under its own key
#: "built", apart from "rows" (which the card, the result's text and the chat read): numbers and our own notes
#: only - no rule id in any sentence (they are listed once, under "rules"), no path, none of the mesher's words.
TRACE_KEY = "built"
TRACE_KEYS = ("treatment", "mesh", "size_mm", "size_from", "spec_size_mm", "sweep_axis", "levels_mm", "layers",
              "hexa", "penta", "tetra", "pyramids", "hex_share", "volume_mm3", "cad_volume_mm3", "mesh_volume_mm3",
              "seeded", "washer_rings", "tapered_holes", "size_fitted", "local_as_whole", "mesh_s", "fallback",
              "sweep_notes", "flat_notes", "prism_notes", "not_prismatic")
_RULE_ID = re.compile(r"\b(?:PLAN|NOTE)-[A-Za-z]*\d+\w*")
_RULE_PAREN = re.compile(r"\s*\((?:\s*(?:PLAN|NOTE)-[A-Za-z]*\d+\w*\s*,?)+\s*\)")
_NOT_OURS = re.compile(r"\b\w*(?:Error|Exception)\b|Traceback|(?:/[\w.\-]+){2,}|[A-Za-z]:\\\\")
_TRACE_MOST = 40


def trace(built: Mapping | None) -> dict:
    """PLAN-hex21: {body: what the builder did to it} for the outcome file - TRACE_KEYS only, every sentence without
    its rule ids (listed under the body's "rules"), a sentence holding a path or an error's name left out.
    Never raises; {} with nothing built."""
    out: dict = {}
    try:
        for pid, br in ((built or {}).get("bodies") or {}).items():
            rules: set[str] = set()

            def clean(v, rules=rules):
                if isinstance(v, Mapping):
                    got = {}
                    for k, x in v.items():
                        if str(k) == "rule":
                            rules.update(_RULE_ID.findall(str(x)))
                            continue
                        y = clean(x)
                        if y is not None:
                            got[str(k)] = y
                    return got
                if isinstance(v, (list, tuple, np.ndarray)):
                    return [y for y in (clean(x) for x in list(v)[:_TRACE_MOST]) if y is not None]
                if isinstance(v, str):
                    rules.update(_RULE_ID.findall(v))
                    s = plain(_RULE_ID.sub("", _RULE_PAREN.sub("", v))) if v else ""
                    s = re.sub(r"\(\s*,\s*", "(", re.sub(r"\s{2,}", " ", s)).strip()
                    return None if _NOT_OURS.search(s) or s == NOT_THAT_WAY else s[:400]
                return _plain(v) if isinstance(v, (np.integer, np.floating)) else v

            row = {k: clean(br[k]) for k in TRACE_KEYS if br.get(k) is not None}
            row = {k: v for k, v in row.items() if v is not None}
            if row:
                out[str(pid)] = {**row, "rules": sorted(rules)}
    except Exception as exc:  # noqa: BLE001 - a trace for us; the model is the result
        logger.info("model route: the builder's record was not kept (%s)", type(exc).__name__)
        return {}
    return out


def _keep_outcome(ws: Path, rec: Mapping, told: list[str], built: Mapping | None = None) -> None:
    """model_spec_outcome.json (engines/body_treatment.OUTCOME_FILE): the lines said, each ask's status, and
    (PLAN-hex21, TRACE_KEY) what the builder did to each body."""
    from meshpipeline.engines.body_treatment import OUTCOME_FILE

    try:
        kept = trace(built)
        Path(ws, OUTCOME_FILE).write_text(json.dumps({"told": told, "made": bool(rec.get("made")),
                                                      "treatments": rec.get("treatments"),
                                                      "rows": rec.get("spec_outcome") or {},
                                                      **({TRACE_KEY: kept} if kept else {})}, indent=1,
                                                     default=_plain))
        if told:
            from meshpipeline.contracts.user_notes import record_remark

            record_remark(ws, "From your model: " + " ".join(told), by="model_spec", whole=True)
    except Exception as exc:  # noqa: BLE001 - the model is the result; the lines are a courtesy
        logger.info("model route: the outcome lines were not kept (%s)", type(exc).__name__)


def _plain(v):
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    return str(v)


__all__ = ["DECKS", "FOLDER", "RULE", "RULE_WORDS", "along_words", "made_of", "not_taken", "outcome", "run", "taken", "TO_SOLID_KEY", "RULE_TO_SOLID",
           "no_bricks_why", "to_solid", "whole_size_mm", "built_sizes", "said_name", "plain", "keep_raw",
           "raw_detail", "DETAIL_FILE", "local_sizes", "local_by_body",
           "wanted", "write_msh", "trace", "TRACE_KEY", "TRACE_KEYS"]
