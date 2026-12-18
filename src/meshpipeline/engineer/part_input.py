# Responsibility: THE ENGINEER READS THE PART THE CHECK READ (17 Dec, Areen: "it needs to work for every file... if something can't be read, sure, but that doesn't mean the whole chat should stop working"): the upload in the check's own canonical form (cad/ingest.canonicalise: the format from the content, any accepted format), in the unit the check's facts are in, and - when the engineer's gmsh cannot read that - the next best reading, down to the check's own measured facts, so a chat turn never dies on a file.
# Owns: PartInput (what a route's gmsh child imports, in what unit, how it was read, and the check's box to compare with), the unit factor from the check's facts, the reading ladder (the canonical file -> a CAD part's own triangle surface -> the check's stored skin -> the check's facts alone) and the plain line that says which reading was used.
# Boundaries: reads and converts only through cad/ingest and cad/scout (no second converter); decides nothing about the mesh. ensure_scene never raises; every step down the ladder is logged with its reason.
# Collaborates with: engineer/gmsh_facts.load (imports PartInput.path), engineer/routes/gmsh_fea.py (the scene child), application/engineer_part.py (the talk), engines/fea_engineer.py (the run).
from __future__ import annotations

import json
import logging
import math
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: how the part was read, as the scene's facts say it (loaded.read_as)
CAD, SURFACE, SKIN, CHECK_SKIN, FACTS = "cad", "surface", "skin", "check_skin", "facts"
#: the line Opus reads (and says, in its own words) for every reading but the exact CAD one
READINGS = {
    SURFACE: ("This part came as triangles (a mesh file), so its faces were found from the triangle surface. Sizes "
              "are measured on that surface, but there are no exact CAD faces: no exact fillet radii or hole "
              "diameters, only what the triangles show."),
    SKIN: ("I couldn't open the exact surfaces of this file, so I read its triangle surface instead (the same "
           "reader the geometry check uses). Sizes are measured on that surface; fillet radii and hole diameters "
           "are approximate."),
    CHECK_SKIN: ("I couldn't open this file myself, so I read the geometry check's own surface of the part. Sizes "
                 "are measured on that surface; fillet radii and hole diameters are approximate."),
    FACTS: ("I couldn't open this file's geometry, so these sizes come from the geometry check's measurements; I "
            "can't look at single faces or edges of it."),
}
#: A PART STILL BEING READ (18 Dec, Areen: "until its read, the agent answers whatever it can"): the reading line of a
#: scene made of the facts there are so far (facts_scene), and what Opus is told of it at each turn
#: (engineer/session._reading_said): while it runs, once it could not be read, and when it has landed since they spoke
STILL_READING = ("This part is still being read in the background. Only what is written here is known so far: its faces, "
                 "edges, holes, fillets and wall thicknesses are not known yet.")
READING_SAID = {
    "running": ("\nTHE PART IS STILL BEING READ, in the background. Known so far: {known}. Answer now, from that and from "
                "what the user said; never wait for it and never guess a face, hole, fillet, wall or size that is not "
                "there. If their message is about the part, end your reply with one short plain line saying the part is "
                "still being read. A plan that needs the part's own faces waits: you are given the part by yourself the "
                "moment it is read, with no new message from them, and make or update the plan then."),
    "failed": ("\nTHE PART COULD NOT BE READ ({why}). Say so once, in plain words with no error text, and go on from "
               "what is known: {known}."),
    "landed": "\nTHE PART HAS BEEN READ since you last spoke; this replaces what you were told of it. The part: {known}.",
}
#: the check's box and the engineer's must agree within this (per cent of the box's largest side)
AGREE_PCT = 0.5
#: the CAD part's own triangle surface: OpenCascade's chords at this share of the part's real diagonal
SKIN_FRACTION = 1.0 / 2500.0
SKIN_ANGLE = 0.2


@dataclass
class PartInput:
    """What a route's gmsh child imports (`path`: a STEP, IGES or BREP solid, or an STL surface), the millimetres per
    unit of it (`unit_to_mm`), how it was read, and the check's measured box in mm to compare the reading with."""

    path: str
    read_as: str = CAD
    unit_to_mm: float = 1.0
    source_format: str = ""
    check_box_mm: list[float] | None = None
    notes: list[str] = field(default_factory=list)
    #: what MESH-1 found on a file of loose faces (faces_to_solid): {"solid_from_faces": n} or {"faces_open": words}
    solid: dict[str, Any] = field(default_factory=dict)
    #: the check's reading of the unit of a file that states none (unit_reading), or {}
    unit: dict[str, Any] = field(default_factory=dict)
    #: metres per file unit the part was read in (the check's, or the user's once set: in_unit); None = not known
    scale_to_m: float | None = None

    @property
    def reading(self) -> str:
        return READINGS.get(self.read_as, "")

    def job(self) -> dict[str, Any]:
        """What the scene child writes into the scene's `loaded` facts (and compares)."""
        out: dict[str, Any] = {"read_as": self.read_as, "source_format": self.source_format}
        if self.reading:
            out["reading"] = self.reading
        if self.check_box_mm:
            out["check_box_mm"] = [float(v) for v in self.check_box_mm]
        if self.notes:
            out["notes"] = list(self.notes)
        out.update(self.solid)
        if self.unit:
            out["unit"] = dict(self.unit)
        if self.scale_to_m:
            out["scale_to_m"] = float(self.scale_to_m)
        return out


# ------------------------------------------------------------------------------------------------------- units
def check_box_mm(facts: Mapping | None) -> list[float] | None:
    """The check's measured box, mm (its facts keep it in metres), or None."""
    f = facts or {}
    lo, hi = f.get("bbox_min_m"), f.get("bbox_max_m")
    try:
        box = [float(v) * 1000.0 for v in [*(lo or ()), *(hi or ())]]
    except (TypeError, ValueError):
        return None
    return box if len(box) == 6 and all(math.isfinite(v) for v in box) else None


def cad_unit_to_mm(path: str | Path, facts: Mapping | None) -> float:
    """Millimetres per unit of OpenCascade's reading of a CAD file, by the check's own rule
    (contracts/coordinate_state.PreparedCoordinates.to_metres): OpenCascade turns the unit the file declares into
    millimetres, so this is 1 unless the unit the check's facts are in (`scale_to_m`, the confirmed or assumed unit)
    differs from the one OpenCascade applied."""
    scale = (facts or {}).get("scale_to_m")
    if not scale:
        return 1.0
    try:
        from meshpipeline.cad.unit_evidence import parser_applied_unit
        from meshpipeline.contracts.geometry_units import scale_to_metres
        k = float(scale) / scale_to_metres(parser_applied_unit(Path(path)))
    except Exception:      # noqa: BLE001 - OpenCascade's own millimetres stand
        logger.info("engineer part: the CAD unit was not read from the check's facts; OpenCascade's mm stand",
                    exc_info=True)
        return 1.0
    return k if k > 0 and math.isfinite(k) else 1.0


def surface_unit_to_mm(facts: Mapping | None) -> float:
    """Millimetres per unit of a triangle file's own numbers: the check's unit (`scale_to_m`), else millimetres (the
    check's own assumption for a file that says none)."""
    scale = (facts or {}).get("scale_to_m")
    try:
        k = float(scale) * 1000.0 if scale else 1.0
    except (TypeError, ValueError):
        return 1.0
    return k if k > 0 and math.isfinite(k) else 1.0


def agreement(box_mm: list[float] | None, check_mm: list[float] | None) -> dict[str, Any] | None:
    """Whether the engineer's box of the part and the check's agree: each side's length, and the largest difference
    as a share of the part's largest side. None when either box is missing."""
    if not box_mm or not check_mm or len(box_mm) != 6 or len(check_mm) != 6:
        return None
    a = [float(box_mm[i + 3]) - float(box_mm[i]) for i in range(3)]
    b = [float(check_mm[i + 3]) - float(check_mm[i]) for i in range(3)]
    big = max(max(a), max(b))
    if big <= 0:
        return None
    worst = max(abs(x - y) for x, y in zip(a, b, strict=True)) / big * 100.0
    out = {"agrees": worst <= AGREE_PCT, "worst_pct": round(worst, 3), "sizes_mm": [round(v, 4) for v in a],
           "check_sizes_mm": [round(v, 4) for v in b], "tolerance_pct": AGREE_PCT}
    if not out["agrees"]:
        out["says"] = (f"My reading of the part's size ({' x '.join(f'{v:.4g}' for v in a)} mm) differs from the "
                       f"geometry check's ({' x '.join(f'{v:.4g}' for v in b)} mm) by {worst:.2g}% of its largest "
                       "side: say so if a size matters.")
    return out


# ------------------------------------------------------------------------------------------------ loose faces
#: what Opus reads when a file's faces do not close into a solid (MESH-1 made none)
FACES_OPEN = ("The file's faces do not close into a solid (it is loose faces with gaps), so a solid FEA mesh cannot "
              "fill it as it is: say so, and that a closed solid (a STEP from the CAD tool) or a shell mesh would work.")


def faces_to_solid(ws: Path) -> dict[str, Any]:
    """MESH-1, AS THE FEA RUN READS IT (engines/fea_driver.solids_from_shells: the clean check's tight sewing, then
    the mid-surface extraction's reading of loose faces): the solid staged in `ws` (geometry.brep / geometry.step), if
    it is loose faces, is made the solid its faces close and written as ws/geometry.brep. Returns the facts for the
    scene: {"solid_from_faces": n}, {"faces_open": words}, or {} for a file that already holds solids. Never raises."""
    from meshpipeline.engines import fea_driver as FD

    seen: dict[str, Any] = {}
    try:
        made = FD.solids_from_shells(Path(ws), seen)
    except Exception:      # noqa: BLE001 - the file as it is
        logger.warning("engineer part: the loose faces were not sewn (MESH-1)", exc_info=True)
        return {}
    if made:
        logger.info("engineer part: %d solid(s) made from the file's loose faces (MESH-1)", made)
        return {"solid_from_faces": int(made)}
    if seen.get("partial"):
        share = float(seen["partial"].get("area_share") or 0.0)
        logger.warning("engineer part: only %.0f%% of the faces close into a solid (MESH-1b)", share * 100)
        return {"faces_open": FACES_OPEN + f" (only {share:.0%} of its face area closes)"}
    if seen.get("open"):
        logger.warning("engineer part: the file's faces do not close into a solid (MESH-1)")
        return {"faces_open": FACES_OPEN}
    return {}


def sewn(part: PartInput, work: Path) -> PartInput:
    """A CAD part of loose faces read as the solid its faces close (faces_to_solid), in the same millimetres (the
    product's CAD reader is the one gmsh's IGES import and the check use); a part with solids comes back as it is."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.cad.scout import read_cad

    try:
        shape = read_cad(Path(part.path))
        if TopExp_Explorer(shape, TopAbs_SOLID).More() or not TopExp_Explorer(shape, TopAbs_FACE).More():
            return part
        ws = Path(work) / "solid"
        shutil.rmtree(ws, ignore_errors=True)
        ws.mkdir(parents=True)
        if not BRepTools.Write_s(shape, str(ws / "geometry.brep")):
            return part
    except Exception:      # noqa: BLE001 - the file as it is (gmsh sews what it can: gmsh_facts.close_faces)
        logger.warning("engineer part: the CAD part was not checked for loose faces", exc_info=True)
        return part
    found = faces_to_solid(ws)
    if found.get("solid_from_faces"):
        return replace(part, path=str(ws / "geometry.brep"), solid=found)
    return replace(part, solid=found)


# ----------------------------------------------------------------------------------------------------- readings
def from_upload(upload: str | Path, work: Path, facts: Mapping | None = None) -> PartInput:
    """The upload in the check's canonical form (cad/ingest.canonicalise: the format sniffed from the content, never
    the file name), in the check's unit. Raises when the file cannot be made canonical."""
    from meshpipeline.cad.ingest.canonical import canonicalise, surface_stl
    from meshpipeline.contracts.intake_formats import GeometryKind

    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    canonical = canonicalise(Path(upload), work, stem="part")
    box = check_box_mm(facts)
    unit = unit_reading(facts)
    scale = _scale(facts)
    if canonical.kind is GeometryKind.cad:
        return sewn(PartInput(str(canonical.path), CAD, cad_unit_to_mm(canonical.path, facts),
                              canonical.source_format, box, list(canonical.notes), unit=unit, scale_to_m=scale),
                    work)
    return PartInput(str(surface_stl(canonical, work)), SURFACE, surface_unit_to_mm(facts),
                     canonical.source_format, box, list(canonical.notes), unit=unit, scale_to_m=scale)


def _scale(facts: Mapping | None, key: str = "scale_to_m") -> float | None:
    try:
        v = float((facts or {}).get(key) or 0.0)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and math.isfinite(v) else None


def in_unit(facts: Mapping | None, bound: Mapping | None) -> dict[str, Any]:
    """THE UNIT IN FORCE NOW (17 Dec, the unit box leaves the panel: a wrong unit is put right in the chat): the
    check's facts read in the unit bound to the session (the user's once they set it - application/unit_change; the
    run is staged in the same one) when it is not the one the check measured in: `scale_to_m` the bound one, the
    check's box scaled with it, the check's own kept as `check_scale_to_m` (its stored skin is in it). A unit the user
    set is marked `unit_by_user`, so it is never asked again. `bound`: {unit, scale_to_metres, basis} or None."""
    f = dict(facts or {})
    new = _scale(bound, "scale_to_metres")
    if new is None:
        return f
    old = _scale(f)
    if old is not None and abs(new / old - 1.0) > 1e-9:
        k = new / old
        for key in ("bbox_min_m", "bbox_max_m"):
            try:
                f[key] = [float(v) * k for v in f[key]]
            except (KeyError, TypeError, ValueError):
                pass
        f["check_scale_to_m"] = old
    if old is None or abs(new / old - 1.0) > 1e-9:
        f["scale_to_m"] = new
    if str((bound or {}).get("basis") or "") == "user_confirmed":
        f["unit_by_user"] = str((bound or {}).get("unit") or "")
    return f


def _unit_changed(scene: Path, facts: Mapping | None) -> bool:
    """Whether the kept scene was read in another unit than the one in force now (both known)."""
    try:
        loaded = json.loads(scene.read_text(encoding="utf-8")).get("loaded") or {}
    except (OSError, ValueError):
        return False
    then, now = _scale(loaded), _scale(facts)
    return bool(then and now and abs(now / then - 1.0) > 1e-9)


def unit_reading(facts: Mapping | None) -> dict[str, Any]:
    """THE UNIT OF A FILE THAT STATES NONE (17 Dec: an STL, OBJ, PLY or glTF has no unit): the geometry check's guess
    (contracts/unit_plausibility.infer_unit, kept as facts["unit_inference"]) - the unit, how sure, the part's longest
    side in it, the other reading and its length - and the unit the sizes are read in now (`in_effect`: the check's
    scale, the user's unit once they set it). `say`: the line Opus says in its first reply, unless the user has given
    the unit in the conversation already. {} for a file that states its unit."""
    f = dict(facts or {})
    guess = f.get("unit_inference")
    if not f.get("unit_assumed") or not isinstance(guess, Mapping) or not guess.get("unit"):
        return {}
    from meshpipeline.contracts.geometry_units import SCALE_TO_METRES, LengthUnit
    from meshpipeline.contracts.unit_plausibility import UNIT_WORDS

    try:
        unit = LengthUnit(str(guess["unit"]))
        longest_mm = float(guess.get("longest_m") or 0.0) * 1000.0
    except (TypeError, ValueError):
        return {}
    out: dict[str, Any] = {"guess": unit.value, "confidence": str(guess.get("confidence") or ""),
                           "longest_mm": round(longest_mm, 4)}
    alt = guess.get("alternative")
    if alt and guess.get("alternative_longest_m") is not None:
        out["alternative"] = str(alt)
        out["alternative_longest_mm"] = round(float(guess["alternative_longest_m"]) * 1000.0, 4)
    in_effect = unit
    try:
        scale = float(f.get("scale_to_m") or 0.0)
        if scale > 0:
            in_effect = min(SCALE_TO_METRES, key=lambda u: abs(SCALE_TO_METRES[u] / scale - 1.0))
    except (TypeError, ValueError):
        pass
    out["in_effect"] = in_effect.value
    box = check_box_mm(f)
    now_mm = max(box[i + 3] - box[i] for i in range(3)) if box else None
    if now_mm is not None:
        out["longest_now_mm"] = round(now_mm, 4)
    if f.get("unit_by_user"):
        # (the user gave the unit: it is the one in force, said as theirs and never asked again)
        out["set_by_user"] = True
        return out
    if out["confidence"] != "high" or in_effect != unit:
        other = ""
        if out.get("alternative"):
            try:
                other = (f"; in {UNIT_WORDS[LengthUnit(out['alternative'])]} it would be "
                         f"{out['alternative_longest_mm']:g} mm long")
            except ValueError:
                other = ""
        now = (f"Its sizes are read in {UNIT_WORDS[in_effect]} now" + (f", {now_mm:g} mm long" if now_mm else "")
               + "; the geometry check's" if in_effect != unit else "The geometry check's")
        out["say"] = (f"The file states no unit. {now} guess is {UNIT_WORDS[unit]}, {longest_mm:g} mm long "
                      f"({out['confidence']} confidence{other}). Unless the user has said the unit already, say this "
                      "in your first reply in one plain sentence and ask them to tell you the unit.")
    return out


def skin_of(part: PartInput, work: Path) -> PartInput:
    """The next best reading of a CAD part: its own triangle surface, read by the product's CAD reader (the check's,
    cad/scout.read_cad) and written in the same millimetres - for when gmsh cannot read the exact faces."""
    from OCP.StlAPI import StlAPI_Writer

    from meshpipeline.cad.occ_box import mesh_to_size
    from meshpipeline.cad.scout import read_cad

    shape = read_cad(Path(part.path))
    mesh_to_size(shape, SKIN_FRACTION, SKIN_ANGLE)
    out = Path(work) / "part_skin.stl"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not StlAPI_Writer().Write(shape, str(out)) or not out.exists() or out.stat().st_size <= 84:
        raise RuntimeError("the CAD part's triangle surface could not be written")
    return replace(part, path=str(out), read_as=SKIN)


def facts_scene(here: Path, facts: Mapping | None, why: str, *, understanding: Mapping | None = None,
                file: Mapping | None = None, still_reading: bool = False) -> Path:
    """THE LAST READING: a scene of no faces made from the check's own facts - its measured box and what it found -
    so the conversation goes on and Opus answers from the check's numbers, saying it could not look closer. The same
    while the part is `still_reading`, with what the upload itself says of the `file` (its name, size, unit)."""
    f = dict(facts or {})
    sdir = Path(here) / "scene"
    shutil.rmtree(sdir, ignore_errors=True)
    sdir.mkdir(parents=True, exist_ok=True)
    box = check_box_mm(f)
    diag = float(np.linalg.norm(np.subtract(box[3:], box[:3]))) if box else 0.0
    loaded: dict[str, Any] = {"volumes": 0, "bonded": False, "unit_to_mm": 1.0, "read_as": FACTS,
                              "reading": READINGS[FACTS],
                              "why": str(why)[:300], "check_facts": check_digest(f, understanding)}
    if file:
        loaded["file"] = dict(file)
    if still_reading:
        loaded["reading"] = STILL_READING
    if box is None:
        loaded["size_known"] = False       # (the box below is a stand-in to draw with: Scene.summary never says it)
        loaded["reading"] += " The check has no measured size for it yet either."
    scene = {"unit_to_mm": 1.0, "box_mm": [round(v, 4) for v in box] if box else [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
             "diag_mm": round(diag, 4) if diag else 1.0, "parts": [], "faces": [], "edges": [], "loaded": loaded}
    (sdir / "scene.json").write_text(json.dumps(scene, indent=1, default=str), encoding="utf-8")
    np.savez_compressed(sdir / "scene.npz", X=np.zeros((0, 3)), T=np.zeros((0, 3), dtype=np.int64),
                        F=np.zeros(0, dtype=np.int64), L=np.zeros((0, 3)), Lc=np.zeros(0, dtype=np.int64))
    return sdir / "scene.json"


#: the check's facts a reading that is not the exact one carries for Opus (plain numbers, no pictures)
_DIGEST_KEYS = ("solids", "input_kind", "flow", "source_format_label", "part_name", "read_as", "unit_assumed",
                "watertight", "faces_count", "volume_m3", "surface_area_m2")


def check_digest(facts: Mapping | None, understanding: Mapping | None = None) -> dict[str, Any]:
    """What the geometry check measured, for a reading that cannot measure for itself: its box in mm, what it found
    (solids, openings, the thinnest wall where it measured one) and its notes; plus what the part looks like, from
    the check's pictures (application/part_seen), when that is known."""
    f = dict(facts or {})
    out: dict[str, Any] = {k: f[k] for k in _DIGEST_KEYS if f.get(k) not in (None, "", [])}
    box = check_box_mm(f)
    if box:
        out["box_mm"] = [round(v, 4) for v in box]
        out["size_mm"] = [round(box[i + 3] - box[i], 4) for i in range(3)]
    openings = [o for o in f.get("openings") or [] if isinstance(o, Mapping)]
    if openings:
        out["openings"] = len(openings)
    fea = f.get("fea_measurements") or f.get("fea_measure") or {}
    if isinstance(fea, Mapping):
        for key in ("thinnest_wall_mm", "thinnest_mm", "min_wall_mm"):
            if fea.get(key) is not None:
                out["thinnest_wall_mm"] = fea[key]
                break
    notes = [str(n) for n in f.get("notes") or [] if n]
    if notes:
        out["notes"] = notes[:8]
    if understanding and understanding.get("summary"):
        out["looks_like"] = {k: understanding[k] for k in ("summary", "features", "likely_use") if k in understanding}
        out["looks_like"]["how"] = "seen in the geometry check's pictures of the part, not read from the CAD"
    return out


def with_check(scene: Path, facts: Mapping | None) -> None:
    """What the geometry check knows, put on a reading made before the check had finished (the two run side by side from
    the upload): its box and whether the two sizes agree, its guess of the unit of a file that states none, and the
    unit in force. What the reading carries already stays. Never raises."""
    try:
        data = json.loads(Path(scene).read_text(encoding="utf-8"))
        loaded = data.setdefault("loaded", {})
        box = check_box_mm(facts)
        unit = unit_reading(facts)
        new: dict[str, Any] = {}
        if box and not loaded.get("check_box_mm"):
            new["check_box_mm"] = box
            agree = agreement(data.get("box_mm"), box)
            if agree:
                new["check"] = agree
        if unit and not loaded.get("unit"):
            new["unit"] = unit
        if _scale(facts) and not loaded.get("scale_to_m"):
            new["scale_to_m"] = _scale(facts)
        if new:
            loaded.update(new)
            Path(scene).write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    except Exception:      # noqa: BLE001 - the reading as it is
        logger.info("engineer part: the check's facts were not put on the reading", exc_info=True)


def ensure_scene(here: Path, upload: str | Path | None, facts: Mapping | None,
                 make_route: Callable[[PartInput], Any], *,
                 check_skin: Callable[[Path], Path | None] | None = None,
                 understanding: Mapping | None = None) -> tuple[Any, PartInput]:
    """THE PART READ FOR A CHAT TURN, NEVER FATAL: the route (made by `make_route` from a PartInput) with the part's
    scene in `here`/scene - read the best way that works: the check's canonical file; for a CAD part its own triangle
    surface; the check's stored skin (`check_skin(folder)` writes it as an STL in metres); and at last the check's
    facts alone. Every step down is logged with its reason, and the scene says which reading it is. Never raises."""
    here = Path(here)
    work = here / "part_in"
    scene = here / "scene" / "scene.json"
    if scene.exists() and _unit_changed(scene, facts):
        # THE UNIT CHANGED SINCE THE PART WAS READ (a scene kept in the record, or read when the check finished): the
        # part is read again in the unit in force, so what Opus looks at and builds is the size the run stages
        logger.info("engineer part: the file's unit changed since the part was read - reading it again")
        shutil.rmtree(here / "scene", ignore_errors=True)
    if scene.exists():
        return _again(here, upload, facts, make_route), _loaded_part(scene)
    why: list[str] = []
    part: PartInput | None = None
    if upload:
        try:
            part = from_upload(upload, work, facts)
            return _scene(here, make_route, part), part
        except Exception as exc:      # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the next best reading
            why.append(f"{part.read_as if part else 'canonical'}: {type(exc).__name__}: {str(exc)[-300:]}")
            logger.warning("engineer part: the part was not read as %s (%s) - trying the next reading",
                           part.read_as if part else "its canonical form", why[-1])
    if part is not None and part.read_as == CAD:
        try:
            skin = skin_of(part, work)
            return _scene(here, make_route, skin), skin
        except Exception as exc:      # noqa: BLE001
            why.append(f"skin: {type(exc).__name__}: {str(exc)[-300:]}")
            logger.warning("engineer part: the CAD part's own surface was not read either (%s)", why[-1])
    if check_skin is not None:
        try:
            work.mkdir(parents=True, exist_ok=True)
            stl = check_skin(work)
            if stl is not None:
                # (the check's skin is in metres at the check's unit: scaled to the unit in force)
                skin_k = (_scale(facts) or 1.0) / (_scale(facts, "check_scale_to_m") or _scale(facts) or 1.0)
                got = PartInput(str(stl), CHECK_SKIN, 1000.0 * skin_k, (part.source_format if part else ""),
                                check_box_mm(facts), scale_to_m=_scale(facts))
                return _scene(here, make_route, got), got
            why.append("check skin: none stored")
        except Exception as exc:      # noqa: BLE001
            why.append(f"check skin: {type(exc).__name__}: {str(exc)[-300:]}")
            logger.warning("engineer part: the check's own surface was not read either (%s)", why[-1])
    if not upload:
        why.insert(0, "no upload file reached the engineer")
    logger.warning("engineer part: answering from the check's facts alone - %s", "; ".join(why))
    facts_scene(here, facts, "; ".join(why), understanding=understanding)
    got = PartInput(str(upload or ""), FACTS, 1.0, check_box_mm=check_box_mm(facts))
    return make_route(got), got


def _scene(here: Path, make_route: Callable[[PartInput], Any], part: PartInput) -> Any:
    shutil.rmtree(here / "scene", ignore_errors=True)
    route = make_route(part)
    route.scene(here)
    return route


def _loaded_part(scene: Path) -> PartInput:
    try:
        loaded = json.loads(scene.read_text(encoding="utf-8")).get("loaded") or {}
    except (OSError, ValueError):
        loaded = {}
    return PartInput(str(loaded.get("path") or ""), str(loaded.get("read_as") or CAD),
                     float(loaded.get("unit_to_mm") or 1.0), str(loaded.get("source_format") or ""),
                     loaded.get("check_box_mm"))


def _again(here: Path, upload: str | Path | None, facts: Mapping | None,
           make_route: Callable[[PartInput], Any]) -> Any:
    """A later turn: the scene is the record's, read before (its numbers stay the same). The route gives the same
    reading again to whatever opens the part (a build), so that opens what the scene was read from; a reading that
    cannot be made again is the upload as it is. MADE WHEN IT IS FIRST ASKED FOR (18 Dec: a talk turn opens no part,
    and this reading was 9 to 13 s of every message on a 255-face IGES)."""
    kept = _loaded_part(here / "scene" / "scene.json")
    route = make_route(replace(kept, path=str(upload or "")))
    if upload and kept.read_as in (CAD, SURFACE, SKIN):
        def opened() -> str:
            try:
                part = from_upload(upload, here / "part_in", facts)
                if kept.read_as == SKIN and part.read_as == CAD:
                    part = skin_of(part, here / "part_in")
                return part.path
            except Exception:      # noqa: BLE001 - the upload as it is, as before
                logger.info("engineer part: the reading was not made again for this turn", exc_info=True)
                return str(upload)
        route.open_part = opened
    return route


__all__ = ["AGREE_PCT", "CAD", "CHECK_SKIN", "FACTS", "READINGS", "READING_SAID", "SKIN", "STILL_READING", "SURFACE",
           "PartInput", "agreement", "with_check",
           "cad_unit_to_mm", "check_box_mm", "check_digest", "ensure_scene", "facts_scene", "from_upload", "in_unit",
           "skin_of", "surface_unit_to_mm"]
