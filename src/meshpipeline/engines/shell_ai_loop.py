# Responsibility: AILOOP-5..7 - the AI-governed fix loop for a delivered shell mesh: worst region first, the model chooses a region tool, the tool redoes that area only, the edit is kept only if it measures AND looks better, else undone; repeat until clean, out of time or nothing improves; deliver the best mesh seen, with a record of what the AI did.
# Owns: the apply-and-judge checks (tool result, frozen edge, own on-CAD gap at element centres, validity, Nastran limits, feature lines, local and whole-mesh badness, the second look), the loop control, the per-region history handed to the next attempt, the run log in the decision-record form.
# Boundaries: never edits a mesher; reaches the region tools only through the ToolBox interface (default: engines/gmsh/shell_region_tools) and the model only through engines/shell_ai_decide (the visual reviewer route and its decision cache). Never raises for one bad region: every failure is an undo with a reason.
# Collaborates with: engines/shell_ai_find, engines/shell_ai_pictures, engines/shell_ai_decide, contracts/decision_record (the entry form and cite), engines/shell_quality (validity and Nastran limits).
"""AILOOP-5..7: THE FIX LOOP.

    result = await run(mesh, cad, geometry=<hash of the delivered files>, notes=<the user's words>,
                       settings=LoopSettings(budget_s=...), out_dir=<folder for pictures and the log>)
    result.mesh        the best mesh seen (the input when nothing was kept)
    result.log         every region, picture, decision, check, second look, keep or undo - and why

AILOOP-5 KEEP OR UNDO. An edit is kept only when all of these hold: the tool did its job; every node on the area's
edge is where it was (frozen_ok); the new elements' centres are on the mid-surface (measured here, not taken from the
tool); no element became invalid and none more is past Nastran's own limits; no feature line was laid inside the
redone area; the area's badness (the redone elements and the ring round them) went down and the whole mesh's did
too; and a second look by the vision model at before|after says it LOOKS better (measuring better while looking the
same is not kept; with no second look to be had, nothing is kept). Anything else is undone, and the next attempt on
that area is told what was tried and why it was undone.

AILOOP-6 THE LOOP. By kind: holes first, then junctions, then strips and panels, then open areas (a fixed hole
changes its neighbours); within a kind the plan's order, then worst first. After a hole or junction edit the band
round it (band_layers element layers) is looked at next, so a fixed hole does not stay inside knotty rows. The finder
runs again after every kept edit (element ids change). An area judged fine, sent back or needing a tool we lack is
not offered again (by its signature, which does not depend on element numbering; a hole by its rim centre; a
need_tool area also not as a same-kind area centred inside it). At most max_attempts tries per area; the same tool
with the same arguments is never run twice on an area (a repeat sets it aside); a final refusal (set_hole_rings:
the mesh round the hole already beats any zone) is never asked again there. It stops when nothing is flagged, when
the time budget or the cost guard (cost_usd per part) is spent, or when a full pass kept nothing; the best mesh seen
is delivered. Every kept edit lowers the whole mesh's badness, so the loop cannot cycle.

AILOOP-9 THE PLAN. Before any local decision, one look at the whole part (three labelled views and the summary): the
big problems and the order to work on the areas; each local decision is given that plan.

AILOOP-10 SET ASIDE, SAID. An area the model calls a mid-surface defect is listed for the mid-surface stage and costs
no tool call; an area that needs a tool we lack is listed with the action wanted.

AILOOP-11 FEASIBLE FIRST. Before a model call, each tool gets a cheap test on the area (junction_rows: exactly two
faces meeting inside it; strip_rows: the face is over four times as long as wide; set_hole_rings: a hole there not
refused before); the model's menu lists only the tools that passed, and is told which were left out and why. A
refusal that is the area's own (too many faces, would fold, no count fits, already cleaner) keeps that tool off the
area for the rest of the run. A junction_rows call is stopped after junction_cap_s, its own search cut short of that.

AILOOP-7 THE RECORD. One log per run: the summaries before and after, and per attempt the region, its pictures,
the decision (and whether the model, the record or the code made it), the tool's own words, every check with its
numbers, the second look, and keep or undo. The decisions are also written as decision-record entries (rule,
source ai-lever or rule, inputs, one plain sentence), and cited on the job's record when a job id is given.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from meshpipeline.engines import shell_ai_decide as D
from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_look as LK
from meshpipeline.engines import shell_ai_pictures as P
from meshpipeline.engines.shell_mesh import ShellMesh

logger = logging.getLogger(__name__)

RULE_KEEP = "AILOOP-5"
RULE_LOOP = "AILOOP-6"
RULE_RECORD = "AILOOP-7"
RULE_PLAN = "AILOOP-9"
RULE_ASIDE = "AILOOP-10"
RULE_PRODUCT = "AILOOP-11"

#: AILOOP-11: why the loop stopped early (engines/shell_ai_fix.STOP_WORDS says each in plain words)
STOP_TIME = "time budget spent"
STOP_CALLS = "model call limit reached"
STOP_OUTAGE = "the AI could not answer"
STOP_ERROR = "stopped by an error"


class _OutOfTime(BaseException):
    """The loop's own time is spent (BaseException: no `except Exception` on the way swallows it)."""


class _Outage(BaseException):
    """A model round could not be answered (down, refused, no router) while settings.stop_on_outage."""


@dataclass
class LoopSettings:
    budget_s: float = 600.0          # wall-clock seconds the loop may spend (time left under the shell limit)
    max_attempts: int = 3            # attempts per area before it is set aside
    max_edits: int = 500             # kept edits at most (a guard; the badness falls with every one)
    max_regions: int = 12            # areas the finder ranks each time (exhausted ones are added on top)
    gap_mm: float = 0.05             # new element centres may sit this far off the mid-surface ...
    gap_share: float = 0.05          # ... or this share of the median element size, whichever is larger
    feature_deg: float = F.FEATURE_DEG   # a turn between neighbours above this inside the redone area is a crease
    second_look: bool = True         # ask the vision model before|after (off: the measures alone decide)
    overview: bool = True            # AILOOP-9: one look at the whole part first, for the plan and the order
    examples: bool = True            # show the model the reference sheets (labelled good and bad examples)
    stall_s: float = 60.0            # a tool call still running after this long, plus stall_per_element_s for each
    stall_per_element_s: float = 0.5  # element of its area, has stalled (a local redo takes about a second); 0: off
    keep_pictures: bool = True       # write the pictures next to the log
    cost_usd: float = 3.0            # model spend per part (USD) at which the loop stops, keeping the best mesh; 0: off
    band_layers: int = 2             # after a hole / junction edit: element layers round it looked at again next
    junction_cap_s: float = 120.0    # a junction_rows call (or one asked to cross features) is stopped after this
    precheck: bool = True            # AILOOP-11: offer only the tools that pass their cheap test on the area
    panel_areas: bool = True         # AILOOP-12: a panel not laid as rows is one area, whole, worked on first
    max_calls: int = 0               # AILOOP-11: model calls at most (answers replayed from the record are free); 0: any
    stop_on_outage: bool = False     # AILOOP-11: a round the model could not answer stops the loop (the product);
    #                                  False: the code's own choice stands in for it (the lab)


# ------------------------------------------------------------------------------------------------ the hands
class ToolBox(Protocol):
    """What the loop needs from the region tools (engines/gmsh/shell_region_tools has exactly this)."""

    menu: dict

    def apply(self, mesh: ShellMesh, cad: Any, name: str, args: dict) -> Any: ...

    def region_from_elements(self, ids) -> Any: ...

    def region_from_box(self, mesh: ShellMesh, centre_xyz, u_dir, half_u_mm: float, half_v_mm: float) -> Any: ...


#: tool arguments the code sets and the model is not offered: `corners` (from four_sided_area); `panel_only` (the
#: loop's panel_grid sets it)
HIDDEN_ARGS = ("corners", "panel_only")

#: AILOOP-13: the whole-panel grid offered as its own menu item (set_hole_rings with one washer, panel only - no
#: zone round the hole), so a panel not laid as rows has a real tool
PANEL_GRID = "panel_grid"
PANEL_GRID_SPEC = {
    "description": "Relay a WHOLE panel as one grid: one concentric washer round each of its holes, section lines from "
                   "each washer straight to the panel's edges, every piece filled with rows of near-square quads. "
                   "Refused (with the reason) when the panel cannot be laid that way.",
    "whole_panel": True,
}

#: one line per tool and per choice-making argument: when a skilled person reaches for it (the tools' own words say
#: what it does; these say when)
USE_WHEN: dict[str, str] = {
    "remesh_rows": "a four-sided patch whose rows wander or hold triangles; opposite sides that differ by a few nodes "
                   "are fine (it lays all-quad 2:1 / 3:1 steps)",
    "strip_rows": "a narrow band between two feature lines (fillet, flange land, band round a hole) with triangles "
                  "or bent rows: the whole band as plain rows along its length, in one go",
    "junction_rows": "a junction (two faces meeting along a kept line: a bend, a rib foot, a ring round a boss) "
                     "with triangles or knots along the line or counts that differ across it: both faces redone "
                     "together, the line one mesh line with one count, rows straight through on both sides",
    "remesh_free": "an area with no four sides and no strip shape, as the last resort",
    "set_hole_rings": "a hole whose washer is broken, missing, stacked, fanned to a box or holds triangles, or whose "
                      "rings sit in knotty rows: it first lays the hole's whole panel as one grid - one concentric "
                      "washer round every hole of the panel, section lines from each washer straight to the panel's "
                      "edges, rows of near-square quads - and, where that panel grid does not fit, a zone round this "
                      "hole only. It refuses a result that would end with more knots and triangles than now",
    "panel_grid": "a whole panel not laid as rows that holds one or more holes: the panel relaid as one grid with "
                  "one concentric washer round each of its holes (name any one hole of the panel)",
    "rebuild_face": "a whole face - flat or gently curved, with or without holes - whose mesh is a patchwork: paved "
                    "cells, knots and triangles scattered through a panel that should be plain rows, rows that wander "
                    "or do not settle round the washers, washers of different kinds, a slot or two holes close "
                    "together that panel_grid refuses. The WHOLE face is laid anew in sections, its edge nodes kept, "
                    "every hole of it in one ring (name any one hole of the face; none for a face without holes). "
                    "Reach for it before patching such a face spot by spot. Look at the result: keep it only if it "
                    "reads as rows and clean rings",
    "face_rows_lattice": "a whole face that is paved - cells running every which way, knots and triangles "
                         "scattered across open area - and is NOT four-sided: a panel with windows or cut-outs, an "
                         "L or T or U outline, a plate with slots. It gives straight rows across the open area and "
                         "rows that follow each edge. Reach for it before patching such a face spot by spot, and "
                         "when panel_grid or rebuild_face refuse the face",
    "area_rows_lattice": "an open patch of paved, disordered cells inside a face whose rest is fine: box off the "
                         "messy patch with a few clean rows round it and relay just that",
    "join_triangle_pairs": "an area whose rows are fine but that holds two or more stray triangles a few cells "
                           "apart: the cheapest fix, tried before relaying anything",
    "split_region": "an area holding two things that each want their own treatment (two holes, a hole and a strip), "
                    "so each half is worked on next",
    "smooth": "the last step, once rows, rings and junctions are right: rows right in count but wobbly or skewed",
}
#: when a skilled person sets an argument; "tool.arg" for one tool's own meaning, else "arg" for every tool
ARG_USE_WHEN: dict[str, str] = {
    "may_resplit_side": "when the side counts do not match and that is what forces the triangles or knots: name the "
                        "side whose count may change (a point on it, or \"long\"); the change goes to the row(s) "
                        "beyond it",
    "junction_rows.may_resplit_side": "keep true: a far side whose count differs from the line's is re-split and "
                                      "the rows beyond relaid, so the count change sits outside the junction",
    "relay_rows": "1 for a small count change; 2-3 when the change is large, so it is spread over more rows and "
                  "the size steps stay gentle",
    "ring_width_mm": "leave it unset unless the user asked for a washer width: unset, the washer is sized to the "
                     "panel's cells",
    "o_grid": "keep true (the whole panel's grid with its washers first); false only to rebuild plain rings",
    "zone": "keep true; false skips the panel's grid and the zone round the hole",
    "set_hole_rings.rings": "1: one washer; more only when the user asked for more (a stack of rings is a defect)",
    "cross_features": "true for a spot on a junction (the area spans faces across a kept line): the tool first "
                      "redoes both faces together as junction_rows does, else face part by face part, and keeps the "
                      "line as a mesh line",
}
#: a tool's refusal that is final for the place it was asked on (the tool found nothing it could lay there that
#: beats what stands): that tool is not asked there again
FINAL_REFUSALS = ("already looks better than any zone", "already cleaner")

#: AILOOP-11 FEASIBLE FIRST. Before the model is asked about an area, each tool is checked against it with a cheap
#: test of its own (junction_rows: exactly two faces meeting inside the area; strip_rows: the face there is long and
#: narrow; set_hole_rings: a hole in the area not refused before), and the menu shown lists only the tools that
#: passed. A tool refused for a reason that is the area's own (the words below, per tool) is not offered there again
#: (set_hole_rings: at that hole; junction_rows: on that pair of faces; else that area).
AREA_REFUSALS: dict[str, tuple[str, ...]] = {
    "junction_rows": ("mid-surface face", "not one path", "not one closed loop", "runs along the region's edge",
                      "lies on the line between", "no count along the line", "no count round the closed line",
                      "would fold", "folds across a feature line"),
    "strip_rows": ("would fold", "too uneven", "that is no strip", "folds across a feature line", "off the mid-surface"),
    "set_hole_rings": (*FINAL_REFUSALS, "laid flat crosses itself"),
    "panel_grid": ("the panel's grid was refused",),
    "rebuild_face": ("the face keeps its cells",),
    "smooth": ("would fold an element", "no node inside"),
}
#: strip_rows is offered where the face is longer than this many times its width
STRIP_RATIO = 4.0
#: ... and holds at most this many elements (strip_rows' own limit: a bigger face is no strip, it refuses it)
STRIP_MAX_ELEMENTS = 600


def strip_ratio(area_mm2: float, perimeter_mm: float) -> float:
    """A face's length over its width, as the rectangle with its area and perimeter (a closed band: its mean
    circumference over its width); 1 when no rectangle fits (a round or square face)."""
    s = perimeter_mm / 2.0
    disc = s * s - 4.0 * area_mm2
    if area_mm2 <= 0 or disc <= 0:
        return 1.0
    w = (s - math.sqrt(disc)) / 2.0
    return (s - w) / max(w, 1e-300)


class FaceMap:
    """Which face each element lies on, as the tools see it: the mid-surface's own faces when there is one (the tools
    split areas by them), else the finder's labels; and a mid-surface face's area and perimeter. Memoised: one per
    mesh."""

    def __init__(self, mesh: ShellMesh, f: F.Findings, cad=None) -> None:
        self.mesh, self.f = mesh, f
        self.cad = cad if (cad is not None and hasattr(cad, "faces_at") and getattr(cad, "faces", None)) else None
        self._face: dict[int, Any] = {}
        self._shape: dict[Any, tuple[float, float] | None] = {}
        self._conn: list | None = None

    def conn(self) -> list:
        if self._conn is None:
            self._conn = F.conn_of(self.mesh)
        return self._conn

    def of(self, elements) -> dict[int, Any]:
        els = [int(e) for e in elements]
        miss = sorted({e for e in els if e not in self._face})
        if miss:
            got = None
            if self.cad is not None:
                X = np.asarray(self.mesh.xyz, dtype=float)
                conn = self.conn()
                C = np.asarray([X[conn[e]].mean(axis=0) for e in miss])
                try:
                    got = [int(x) for x in np.asarray(self.cad.faces_at(C)).tolist()]
                except Exception:  # noqa: BLE001 - without the mid-surface's faces, the finder's labels
                    got = None
            if got is None:
                labs = self.f.labels
                got = [labs[e] if labs is not None and e < len(labs) else "all" for e in miss]
            self._face.update(zip(miss, got, strict=True))
        return {e: self._face[e] for e in els}

    def names(self, elements) -> list:
        return sorted(set(self.of(elements).values()), key=str)

    def meet(self, elements) -> bool:
        """Two faces meet inside the area: an element edge inside it with elements of both faces on it."""
        fa = self.of(elements)
        conn = self.conn()
        inside = set(fa)
        for es in F._edges([conn[e] if e in inside else [] for e in range(len(conn))]).values():
            if len({fa[e] for e in es}) > 1:
                return True
        return False

    def shape(self, face) -> tuple[float, float] | None:
        """A mid-surface face's (area mm2, perimeter mm); None without the mid-surface."""
        if self.cad is None or not isinstance(face, int):
            return None
        if face not in self._shape:
            got = None
            gmsh = getattr(self.cad, "_gmsh", None)
            model = getattr(self.cad, "model", None)
            if gmsh is not None and model:
                prev = gmsh.model.getCurrent() if gmsh.model.list() else None
                try:
                    gmsh.model.setCurrent(model)
                    area = float(gmsh.model.occ.getMass(2, face))
                    per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                              for _d, c in gmsh.model.getBoundary([(2, face)], oriented=False))
                    got = (area, per)
                except Exception:  # noqa: BLE001 - an unknown shape is no reason to leave a tool out
                    got = None
                finally:
                    if prev:
                        gmsh.model.setCurrent(prev)
            self._shape[face] = got
        return self._shape[face]


def block_key(tool: str, region: F.Region, f: F.Findings, place: str, hole: str = "",
              fm: FaceMap | None = None) -> str:
    """Where a tool's area-own refusal holds (AILOOP-11)."""
    if tool in ("set_hole_rings", PANEL_GRID):
        return f"{tool}|{hole_key(f.holes, hole) or place}"
    if tool == "junction_rows" and fm is not None:
        fs = fm.names(region.elements)
        if len(fs) == 2 and "all" not in fs:
            return f"{tool}|faces:{fs[0]}|{fs[1]}"
    return f"{tool}|{place}"


def _real_holes(region, f: F.Findings) -> list[str]:
    """The labels of the area's holes that are holes (not slits)."""
    kinds = {h.label: getattr(h, "kind", "hole") for h in f.holes}
    return [lab for lab in (getattr(region, "holes", None) or []) if kinds.get(lab) == "hole"]


def precheck(tool: str, region: F.Region, f: F.Findings, mesh: ShellMesh, blocked: dict[str, str], place: str,
             fm: FaceMap | None = None, toolbox_menu: dict | None = None) -> str:
    """AILOOP-11: why `tool` is not offered on `region` ("" when it is)."""
    fm = fm or FaceMap(mesh, f)
    if getattr(region, "kind", "") == "panel_rows":
        # AILOOP-12: a whole panel is relaid only by a tool that lays it as a grid with a concentric washer round each hole
        spec = toolbox_menu.get(tool, {}) if toolbox_menu else {}
        holes = _real_holes(region, f)
        if tool == "remesh_rows" and not holes:
            # (AILOOP-13: a panel with no hole is laid as rows by remesh_rows, when it is four-sided)
            return blocked.get(block_key(tool, region, f, place, fm=fm), "")
        if not panel_tool(tool, spec):
            return "a whole panel is relaid only as a grid with a concentric washer round each hole, not patched spot by spot"
        if tool == "rebuild_face":
            # (PLATE-9: any panel - flat or gently curved, with or without holes; the tool says when it cannot)
            return blocked.get(block_key(tool, region, f, place, fm=fm), "")
        if tool == PANEL_GRID:
            if not holes:
                return "no hole in this panel (a panel with no hole is laid as rows by remesh_rows)"
            whys = [blocked.get(block_key(tool, region, f, place, lab)) for lab in holes]
            return ("refused on this panel before: " + str(whys[0])[:120]) if all(whys) else ""
        return blocked.get(block_key(tool, region, f, place, fm=fm), "")
    if tool == "rebuild_face" and getattr(region, "kind", "") == "hole" and _real_holes(region, f):
        # (a hole on a face: the whole face built again is offered beside the hole's own ring tool)
        return blocked.get(block_key(tool, region, f, place, fm=fm), "")
    if panel_tool(tool, (toolbox_menu or {}).get(tool, {})):
        return "it relays whole panels; this area is not one"
    if tool == "remesh_free" and getattr(region, "kind", "") == "hole":
        return "it paves; a hole area wants one concentric washer ring"
    if tool == "junction_rows":
        fs = fm.names(region.elements)
        if len(fs) != 2:
            return (f"the area lies on {len(fs)} face{'s' if len(fs) != 1 else ''}; it takes exactly two "
                    "meeting along one kept line")
        if not fm.meet(region.elements):
            return "the area's two faces do not meet inside it"
    elif tool == "strip_rows":
        # (the strip may be any face the area or the elements touching it lie on - the model points at one, and a
        # hole's area stops at its own face: offered when one of them is over STRIP_RATIO times as long as wide)
        ring = _ring(mesh, region.elements)
        shapes = [fm.shape(x) for x in fm.names(ring)]
        if shapes and all(s is not None for s in shapes):
            if not any(strip_ratio(*s) > STRIP_RATIO for s in shapes):
                return f"no face here is a strip (over {STRIP_RATIO:g} times as long as wide)"
        elif f.patch is not None and f.shape is not None and fm.cad is None:
            # (no mid-surface: the finder's patches - at most STRIP_MAX_ELEMENTS elements and long and narrow)
            pa = np.asarray(f.patch)
            sizes = np.bincount(pa[pa >= 0]) if (pa >= 0).any() else np.zeros(0, dtype=int)
            ps = sorted({int(pa[e]) for e in ring if int(pa[e]) >= 0})
            fits = [p for p in ps if p < len(sizes) and sizes[p] <= STRIP_MAX_ELEMENTS and p in f.shape
                    and strip_ratio(*f.shape[p]) > STRIP_RATIO]
            if ps and not fits:
                return (f"no face part here is a strip (at most {STRIP_MAX_ELEMENTS} elements and over "
                        f"{STRIP_RATIO:g} times as long as wide)")
    elif tool == "set_hole_rings":
        holes = _real_holes(region, f)
        if not holes:
            return "no hole in the area"
        whys = [blocked.get(block_key(tool, region, f, place, lab)) for lab in holes]
        if all(whys):
            return "refused at every hole here before: " + str(whys[0])[:120]
        return ""
    return blocked.get(block_key(tool, region, f, place, fm=fm), "")


def area_refusal(tool: str, why: str) -> bool:
    """A refusal that is the area's own (AILOOP-11): the tool is not offered there again."""
    w = why.lower()
    return any(p.lower() in w for p in AREA_REFUSALS.get(tool, ()))


def menu_of(tools: dict) -> dict:
    """The model's menu from REGION_TOOLS: no runner, no code-set argument, and a line on when each is used."""
    out = {}
    for k, v in tools.items():
        spec = {kk: vv for kk, vv in v.items() if kk != "run"}
        if k in USE_WHEN:
            spec["use_when"] = USE_WHEN[k]
        if isinstance(spec.get("args"), dict):
            def _when(a: str, x, tool: str = k):
                w = ARG_USE_WHEN.get(f"{tool}.{a}", ARG_USE_WHEN.get(a))
                return {**x, "use_when": w} if w and isinstance(x, dict) else x
            spec["args"] = {a: _when(a, x) for a, x in spec["args"].items() if a not in HIDDEN_ARGS}
        out[k] = spec
    return out


def with_panel_grid(menu: dict) -> dict:
    """AILOOP-13: the menu with panel_grid added when the tools' set_hole_rings can lay a panel only (panel_only):
    its hole, washer layers and rim count, the rest set by the code."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    own = (RT.REGION_TOOLS.get("set_hole_rings") or {}).get("args") or {}
    spec = menu.get("set_hole_rings")
    if not isinstance(spec, dict) or "panel_only" not in own or PANEL_GRID in menu:
        return menu
    args = {k: v for k, v in (spec.get("args") or {}).items() if k in ("hole", "washer_layers", "rim_count")}
    if "hole" not in args:
        return menu
    return {**menu, PANEL_GRID: {**PANEL_GRID_SPEC, "args": args, "use_when": USE_WHEN[PANEL_GRID]}}


def panel_grid_args(args: dict) -> dict:
    """panel_grid's call: set_hole_rings with one washer, the whole panel only."""
    return {**args, "rings": 1, "panel_only": True, "o_grid": True, "zone": True}


class RegionToolBox:
    """The real hands: engines/gmsh/shell_region_tools."""

    def __init__(self) -> None:
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        self._rt = RT
        self.menu = with_panel_grid(menu_of(RT.REGION_TOOLS))

    def four_sided(self, mesh, cad, ids):
        """(region, corners, note) of the clean four-sided area the tools helper finds round `ids`; (None, None,
        reason) when there is none."""
        fn = getattr(self._rt, "four_sided_area", None)
        if fn is None:
            return None, None, "no four-sided-area helper"
        try:
            got = fn(mesh, cad, pick=self._rt.region_from_elements(ids))
        except Exception as exc:  # noqa: BLE001
            return None, None, f"the four-sided-area helper raised {type(exc).__name__}"
        if isinstance(got, str):
            return None, None, got
        region, corners = got
        return region, list(corners), str(getattr(got, "left_out", "") or "")

    def apply(self, mesh, cad, name, args):
        if name == PANEL_GRID:
            return self._rt.apply_tool(mesh, cad, "set_hole_rings", panel_grid_args(args))
        return self._rt.apply_tool(mesh, cad, name, args)

    def own_seconds(self, name: str, args: dict) -> float:
        """The time a tool gives itself on purpose (junction_rows tries line counts for up to its own budget; a
        tool asked to cross features tries junction_rows first): the stall guard waits that long on top."""
        if name == "junction_rows" or args.get("cross_features"):
            return float(getattr(self._rt, "JUNCTION_SECONDS_MAX", 0.0) or 0.0)
        return 0.0

    def cap_own(self, seconds: float) -> None:
        """The tool's own search time cut to `seconds` (called in the forked child only, so the cut ends with it)."""
        for name in ("JUNCTION_SECONDS", "JUNCTION_SECONDS_MAX"):
            v = getattr(self._rt, name, None)
            if isinstance(v, (int, float)):
                setattr(self._rt, name, min(float(v), float(seconds)))

    def region_from_elements(self, ids):
        return self._rt.region_from_elements(ids)

    def region_from_box(self, mesh, centre_xyz, u_dir, half_u_mm, half_v_mm):
        return self._rt.region_from_box(mesh, centre_xyz, u_dir, half_u_mm, half_v_mm)


@dataclass
class Stalled:
    seconds: float


def _child(conn, tb, mesh, cad, name, args, own_cap_s: float = 0.0) -> None:
    import os
    try:
        os.setpgid(0, 0)            # its own process group: a stop takes the tool's own children (gmsh) with it
    except OSError:
        pass
    try:
        if own_cap_s > 0 and hasattr(tb, "cap_own"):
            tb.cap_own(own_cap_s)

        conn.send(tb.apply(mesh, cad, name, args))
    except BaseException as exc:  # noqa: BLE001 - whatever happens, the parent hears of it
        try:
            conn.send(exc)
        except Exception:  # noqa: BLE001
            pass
    finally:
        conn.close()


def guarded_apply(tb, mesh, cad, name: str, args: dict, limit_s: float, own_cap_s: float = 0.0):
    """The tool call, in a forked child when `limit_s` > 0: its result, or Stalled when it gives no answer within
    `limit_s` (the child and anything it started are stopped). One stalled tool never stalls the loop. Without fork,
    a plain call. The child is not a daemon: the tools run their own timed children. `own_cap_s` > 0: the tool's own
    search time is cut to it in the child, so it answers with its best before the stop."""
    import multiprocessing as mp
    import os
    if limit_s <= 0 or not hasattr(os, "fork"):
        return tb.apply(mesh, cad, name, args)
    ctx = mp.get_context("fork")
    rx, tx = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(tx, tb, mesh, cad, name, args, own_cap_s), daemon=False)
    proc.start()
    tx.close()
    stalled = False
    try:
        if not rx.poll(limit_s):
            stalled = True
            return Stalled(limit_s)
        got = rx.recv()
    except EOFError:
        got = RuntimeError("the tool's process ended with no answer")
    finally:
        if not stalled:
            proc.join(timeout=5)
        if proc.is_alive():
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.join(timeout=5)
        rx.close()
    if isinstance(got, BaseException):
        raise got
    return got


def _ids(region) -> list[int]:
    els = getattr(region, "elements", region)
    return sorted(int(e) for e in els)


# ------------------------------------------------------------------------------------------------ measures
def _ring(mesh: ShellMesh, elements) -> list[int]:
    conn = F.conn_of(mesh)
    node_el = F._node_elems(conn, len(mesh.xyz))
    got = {int(e) for e in elements}
    return sorted(got | {f for e in got for v in conn[e] for f in node_el[v]})


def _gap(cad, mesh: ShellMesh, elements) -> float | None:
    """Largest distance of the elements' centres to the mid-surface (mm); None without a mid-surface."""
    if cad is None or not hasattr(cad, "project") or not len(elements):
        return None
    conn = F.conn_of(mesh)
    X = np.asarray(mesh.xyz, dtype=float)
    C = np.asarray([X[conn[e]].mean(axis=0) for e in elements])
    try:
        return float(np.max(np.linalg.norm(np.asarray(cad.project(C)) - C, axis=1)))
    except Exception:  # noqa: BLE001
        logger.warning("shell AI loop: the on-CAD gap could not be measured", exc_info=True)
        return None


def _crease(mesh: ShellMesh, elements) -> float:
    """The sharpest turn (degrees) between two neighbouring elements both inside `elements`."""
    conn = F.conn_of(mesh)
    _C, N, _A = F.element_geometry(mesh, conn)
    inside = {int(e) for e in elements}
    worst = 0.0
    for es in F._edges([conn[e] if e in inside else [] for e in range(len(conn))]).values():
        if len(es) == 2:
            c = float(np.clip(abs(float(N[es[0]] @ N[es[1]])), 0.0, 1.0))
            worst = max(worst, math.degrees(math.acos(c)))
    return worst


def _replaced(old: ShellMesh, new: ShellMesh) -> list[int]:
    """AILOOP-15: the old mesh's elements that the new mesh no longer has (told by where their nodes are)."""
    def keys(mesh: ShellMesh) -> list[frozenset]:
        X = np.asarray(mesh.xyz, dtype=float)
        if not len(X):
            return []
        scale = max(float(np.ptp(X, axis=0).max()), 1e-30) * 1e-7
        K = np.round(X / scale).astype(np.int64)
        return [frozenset(map(tuple, K[c])) for c in F.conn_of(mesh)]

    have = set(keys(new))
    return [e for e, k in enumerate(keys(old)) if k not in have]


def _validity(mesh: ShellMesh) -> tuple[int, int]:
    """(invalid elements, elements past Nastran's own limits) - shell_quality's own counts."""
    from meshpipeline.engines import shell_quality as SQ
    m = SQ.measure(mesh)
    return int(m.get("invalid", 0)), int(sum((m.get("nastran_past") or {}).values()))


def free_edges(mesh: ShellMesh) -> int:
    """Edges of one element only: the part's open edges (outer edges and holes' rims) - and any tear."""
    conn = F.conn_of(mesh)
    return int(sum(1 for es in F._edges(conn).values() if len(es) == 1))


def free_loops(mesh: ShellMesh) -> int:
    """The part's open edge LOOPS (each hole's rim, each outer edge): the open edges joined node to node, counted.
    A hole closed is one fewer; a tear inside the mesh is one more; a rim laid again with another count is the same."""
    conn = F.conn_of(mesh)
    root: dict[int, int] = {}

    def top(v: int) -> int:
        while root.setdefault(v, v) != v:
            root[v] = root[root[v]]
            v = root[v]
        return v

    for (a, b), es in F._edges(conn).items():
        if len(es) == 1:
            root[top(int(a))] = top(int(b))
    return len({top(v) for v in list(root)})


def hard_checks(mesh: ShellMesh) -> tuple[int, int, int]:
    """AILOOP-11: what the shell route holds every delivered mesh to - (invalid elements, elements past Nastran's own
    limits, open edge loops)."""
    inv, past = _validity(mesh)
    return inv, past, free_loops(mesh)


def _figures(f: F.Findings, mesh: ShellMesh, elements) -> dict:
    els = list(elements)
    nq = len(mesh.quads)
    conn = F.conn_of(mesh)
    nodes = {v for e in els for v in conn[e]}
    return {"elements": len(els), "triangles": sum(1 for e in els if e >= nq),
            "knot_nodes": int(sum(1 for v in nodes if f.irregular[v])),
            "badness": round(float(f.badness[els].sum()), 4)}


@dataclass
class Checks:
    ok: bool
    why: str
    numbers: dict = field(default_factory=dict)


#: AILOOP-12: a panel's regular-node share may not drop by more than this in an edit
REGULAR_SLACK = 0.005
#: AILOOP-16: tools that refuse an area (nothing changed) before the area's attempts start to count
FREE_REFUSALS = 3


def _washer_transitions(f: F.Findings) -> dict[str, int]:
    """each washer's 2:1 transition cells, by its hole's label in this finding"""
    out: dict[str, int] = {}
    for h in f.holes:
        w = (getattr(f, "washers", None) or {}).get(h.label)
        if w is not None:
            out[h.label] = len(getattr(w, "transition", ()) or ())
    return out


def _old_hole_of(f_old: F.Findings):
    """new hole -> the old hole it is, or None. A hole is known by its place: the rim's centre. A rim that an edit
    divided anew (a squashed hole built round again) moves its centre a little, so the nearest old centre within a
    quarter of the hole's own width is the same hole."""
    olds = list(f_old.holes)
    C = np.asarray([h.centre for h in olds], dtype=float).reshape(-1, 3)

    def of(h):
        if not olds:
            return None
        d = np.linalg.norm(C - np.asarray(h.centre, dtype=float), axis=1)
        i = int(np.argmin(d))
        return olds[i] if float(d[i]) <= max(0.011, 0.25 * float(getattr(h, "across_mm", 0.0) or 0.0)) else None

    return of


def spoilt_washers(f_old: F.Findings, f_new: F.Findings) -> list:
    """AILOOP-16: the OLD holes whose washer an edit spoilt - a hole that had a whole ring and now has none, is
    newly fanned to a box or not concentric, has a ring more, or has more 2:1 cells beside it. They are named to the
    second look when a whole-face relay is judged as a whole; a hole that had no whole ring before was no washer and
    is never named."""
    so, sn = f_old.summary, f_new.summary
    of = _old_hole_of(f_old)
    w_old, w_new = _washer_transitions(f_old), _washer_transitions(f_new)
    out: dict[str, Any] = {}
    for h in f_new.holes:
        o = of(h)
        if o is None or getattr(o, "state", "") != "full":
            continue
        worse = getattr(h, "state", "full") != "full" or int(getattr(h, "rings", 0)) > int(getattr(o, "rings", 0))
        for key in ("holes_fanned_box", "holes_not_concentric"):
            worse = worse or (h.label in (sn.get(key) or []) and o.label not in (so.get(key) or []))
        worse = worse or w_new.get(h.label, 0) > w_old.get(o.label, 0)
        if worse:
            out[o.label] = o
    return list(out.values())


def look_refusal(f_old: F.Findings, f_new: F.Findings) -> str:
    """AILOOP-12, the founder's eye in the keep step: its washer half, then its panel half."""
    return washer_refusal(f_old, f_new) or panel_refusal(f_old, f_new)


def panel_refusal(f_old: F.Findings, f_new: F.Findings) -> str:
    """AILOOP-12: an edit that lowers a panel's share of regular nodes is never kept."""
    po, pn = f_old.summary.get("panel_regular") or {}, f_new.summary.get("panel_regular") or {}
    worse = sorted(k for k in po if k in pn and pn[k] < po[k] - REGULAR_SLACK)
    if worse:
        k = worse[0]
        return f"it lowers the share of regular nodes on panel {k} ({100 * po[k]:.0f}% -> {100 * pn[k]:.0f}%)"
    return ""


def washer_refusal(f_old: F.Findings, f_new: F.Findings) -> str:
    """AILOOP-12, the founder's eye in the keep step: an edit that adds a ring nobody asked for (one ring is the
    default; two EVEN layers only where one ring could not be near square; uneven or 3+ stacked rings never), fans a ring out to a square box, leaves a washer not
    concentric, adds 2:1 cells next to a washer, or lowers a panel's regular-node share is never kept.

    AILOOP-15: a hole that had NO full ring before is not a washer the edit spoilt - an edit that leaves it with a
    ring that is fanned or not yet concentric is not refused for that hole (the washer tool can then be used on it;
    the measured half and the second look still judge the edit)."""
    so, sn = f_old.summary, f_new.summary
    bare = set(so.get("holes_without_rings") or [])
    of = _old_hole_of(f_old)
    rings_old = so.get("ring_counts") or {}
    extra = {"@" + ",".join(f"{c:.2f}" for c in h.centre) for h in f_new.holes if "extra_rings" in h.look}
    added = [k for k, n in (sn.get("ring_counts") or {}).items() if n > rings_old.get(k, 0) and k in extra]
    if added:
        return (f"it adds a ring round {len(added)} hole{'s' if len(added) != 1 else ''} (one ring is the standard; two "
                "even layers only where one ring could not be near square)")
    for key, words in (("holes_fanned_box", "fans a ring out to a square box"),
                       ("holes_not_concentric", "leaves a washer that is not concentric")):
        was = set(so.get(key) or []) | bare
        new_bad = [h for h in f_new.holes if h.label in (sn.get(key) or [])
                   and getattr(of(h), "label", None) not in was]
        if new_bad:
            return f"it {words} ({', '.join(h.label for h in new_bad[:3])})"
    w_old, w_new = _washer_transitions(f_old), _washer_transitions(f_new)
    if w_old or w_new:
        # AILOOP-16, like for like: the 2:1 cells are counted washer by washer. A washer the edit MADE (its hole had
        # no full ring before) brings its own count with it and is not charged to the edit - only a washer that was
        # there before and now has more of them is.
        more = []
        for h in f_new.holes:
            o = of(h)
            if (o is not None and o.label not in bare and h.label in w_new and o.label in w_old
                    and w_new[h.label] > w_old[o.label]):
                more.append((w_old[o.label] - w_new[h.label], h.label, w_old[o.label], w_new[h.label]))
        if more:
            _d, lab, n_old, n_new = sorted(more)[0]
            return (f"it adds 2:1 transition cells next to a washer that was there before ({lab}: "
                    f"{n_old} -> {n_new})")
    else:
        t_old, t_new = so.get("washer_transition_cells", 0), sn.get("washer_transition_cells", 0)
        if t_new > t_old:
            return f"it adds 2:1 transition cells next to a washer ({t_old} -> {t_new})"
    return ""


def check_edit(*, old: ShellMesh, new: ShellMesh, cad, res, f_old: F.Findings, f_new: F.Findings,
               area_old: list[int], settings: LoopSettings, median_size: float,
               validity_old: tuple[int, int], washer_veto: bool = True) -> Checks:
    """AILOOP-5, the measured half: everything but the second look.

    AILOOP-15, like for like: a tool that relays a whole face redoes more than the area the model marked. 'Before'
    is measured on the old elements the edit really replaced (never fewer than the area marked) plus the same one
    ring of neighbours that 'after' is measured with - so an edit is not charged with the bend at its face's own
    edge, nor with the badness of elements the 'before' never counted.

    AILOOP-16, a whole face judged as a whole: `washer_veto` False (the loop passes it for a tool that redoes a whole
    face, while a second look is on) - a washer that came out worse does not refuse the edit on its own; it is noted
    in the numbers (`washers_worse`) for the second look, and every other check stands."""
    if not getattr(res, "ok", False):
        return Checks(False, "the tool did not act: " + str(getattr(res, "note", "")))
    if not getattr(res, "frozen_ok", True):
        return Checks(False, "the tool moved a node on the area's edge")
    touched = sorted(int(e) for e in (getattr(res, "touched", None) or []))
    if not touched:
        return Checks(False, "the tool reported no element made or moved")
    ring_new = _ring(new, touched)
    gone = _replaced(old, new)
    if len(gone) > len(area_old):
        area_old = sorted(set(gone) | {int(e) for e in area_old})
    ring_old = _ring(old, area_old)
    nums: dict = {}
    limit = max(settings.gap_mm, settings.gap_share * median_size)
    g_old = _gap(cad, old, area_old)
    g_new = _gap(cad, new, touched)
    nums.update(gap_before_mm=None if g_old is None else round(g_old, 4),
                gap_after_mm=None if g_new is None else round(g_new, 4), gap_limit_mm=round(limit, 4))
    if g_new is not None and g_new > max(limit, 1.25 * (g_old or 0.0)):
        return Checks(False, f"new elements sit {g_new:.3f} mm off the mid-surface (limit "
                             f"{max(limit, 1.25 * (g_old or 0.0)):.3f} mm)", nums)
    inv_old, past_old = validity_old
    inv_new, past_new = _validity(new)
    nums.update(invalid_before=inv_old, invalid_after=inv_new, nastran_past_before=past_old,
                nastran_past_after=past_new)
    if inv_new > inv_old:
        return Checks(False, f"{inv_new - inv_old} elements became invalid", nums)
    if past_new > past_old:
        return Checks(False, f"{past_new - past_old} more elements past Nastran's own limits", nums)
    look = washer_refusal(f_old, f_new)
    if look and not washer_veto:
        worse = spoilt_washers(f_old, f_new)
        nums["washers_worse"] = {"first": look, "holes": [h.label for h in worse]}
        look = ""
    look = look or panel_refusal(f_old, f_new)
    if look:
        return Checks(False, look, nums)
    # AILOOP-11: the part's open edge loops (its holes' rims, its outer edges) are the same in number: an edit never
    # closes a hole or tears the mesh (a rim or an outer edge laid again with another count is still one loop)
    fe_old, fe_new = free_loops(old), free_loops(new)
    nums.update(free_loops_before=fe_old, free_loops_after=fe_new)
    if fe_new != fe_old:
        return Checks(False, f"the open edge loops changed ({fe_old} -> {fe_new}): a hole closed or the mesh tore", nums)
    cr_old, cr_new = _crease(old, ring_old), _crease(new, ring_new)
    nums.update(crease_before_deg=round(cr_old, 2), crease_after_deg=round(cr_new, 2))
    if cr_new > max(settings.feature_deg, cr_old + 5.0):
        return Checks(False, f"the redone area folds across a feature line ({cr_new:.0f} degrees between "
                             "neighbours)", nums)
    before = _figures(f_old, old, ring_old)
    after = _figures(f_new, new, ring_new)
    nums.update(area_before=before, area_after=after,
                whole_before=f_old.summary["badness_total"], whole_after=f_new.summary["badness_total"])
    if not after["badness"] < before["badness"] - 1e-6:
        return Checks(False, f"the area did not measure better (badness {before['badness']} -> "
                             f"{after['badness']})", nums)
    if not f_new.summary["badness_total"] < f_old.summary["badness_total"] - 1e-6:
        return Checks(False, f"the whole mesh did not measure better (badness {f_old.summary['badness_total']} "
                             f"-> {f_new.summary['badness_total']})", nums)
    return Checks(True, "measures better", nums)


# ------------------------------------------------------------------------------------------------ the run
@dataclass
class LoopResult:
    mesh: ShellMesh
    log: dict
    kept: int
    stop: str
    usage: D.Usage


def _write(path: Path | None, data: bytes) -> str:
    if path is None or not data:
        return ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _entry(*, rule: str, decided: str, value: Any, inputs: dict, source: str, words: str) -> dict:
    from meshpipeline.contracts import decision_record as DR
    return DR.Entry(stage="shell_ai_loop", decided=decided, value=value, rule=rule, inputs=inputs,
                    source=source, words=words).as_dict()


def _tool_args(dec: D.Decision, toolbox: ToolBox, region_obj, holes: list) -> dict:
    spec = (toolbox.menu.get(dec.tool) or {}).get("args") or {}
    args = {k: v for k, v in dec.args.items() if k != "hole"}
    if "region" in spec:
        args["region"] = region_obj
    if "hole" in spec:
        lab = dec.args.get("hole")
        h = next((x for x in holes if x.label == lab), None)
        if h is not None:
            args["hole"] = list(h.nodes)
    if dec.tool == "split_region" and ("p0_xyz" not in args or "p1_xyz" not in args):
        args.pop("p0_xyz", None)
        args.pop("p1_xyz", None)
    return args


def hole_key(holes: list, label: str) -> str:
    """A hole's own name that survives edits (labels are renumbered when the finder runs again; the rim never
    moves): its rim centre, to 0.01 mm. Empty for an unknown label."""
    h = next((x for x in holes if x.label == label), None)
    return "" if h is None else "hole@" + ",".join(f"{c:.2f}" for c in h.centre)


#: tools that work across a kept line on purpose: a model box is not trimmed to the area's own face for them
SPAN_TOOLS = ("junction_rows",)
#: the order areas are worked in, by kind: slits (sent back, no tool), holes, junctions, strips and panels, open
#: areas (where smoothing ends up) - a fixed hole changes its neighbours, so neighbours wait for it
KIND_ORDER = {"slit": 0, "panel_rows": 1, "hole": 2, "junction": 3, "strip": 4, "panel": 4, "box": 5}
#: AILOOP-12: the tools that relay a WHOLE panel as a grid with a concentric washer round each hole (offered on a panel_rows area);
#: a tool may also say so itself with "whole_panel": true in its menu entry or a "whole_panel" argument
PANEL_TOOLS = ("panel_grid", "grid_panel", "panel_rows", "section_panel")
#: what a panel_rows area asks for while no such tool is on the menu
PANEL_WANTED = ("relay this whole panel as a grid: section it into rectangles (each hole with ONE concentric "
                "washer ring, section lines from it straight to the panel's edges, four-sided pieces) and fill every piece "
                "with straight rows of near-square quads")
PANEL_NO_TOOL = ("No tool on the menu can relay this whole panel here. If this panel should be sectioned into rectangles "
                 "and laid as rows, answer need_tool and say so in `wanted` (one line). Do not ask for rings or "
                 "spot fixes on it.")


def panel_tool(name: str, spec: dict) -> bool:
    """AILOOP-12: does this tool relay a whole panel (grid, a concentric washer round each hole)?"""
    args = spec.get("args") if isinstance(spec, dict) else None
    return name in PANEL_TOOLS or bool(isinstance(spec, dict) and spec.get("whole_panel")) or \
        bool(isinstance(args, dict) and "whole_panel" in args)


#: how the model chooses the washer's layers - the founder's decision (2026-12-10): ONE ring per hole is the
#: default; two even layers only where one ring cannot give near-square cells at the panel's cell size; the user's
#: own words win
WASHER_LAYERS_ABOUT = ("1 - one ring - by default. 2 (two EVEN concentric layers) only where one ring cannot give "
                       "near-square cells at the panel's cell size: the washer must reach out to about the panel's "
                       "cell size, and the hole's cells round the rim are much narrower than that, so one ring that "
                       "deep would be stretched past about 1.6:1. If the user's notes ask for layers, do as they say. "
                       "Applies to every hole the call lays. Say why in one short reason.")


def one_ring_menu(menu: dict, asked: int | None) -> dict:
    """AILOOP-12: set_hole_rings is offered for ONE ring (the washer) - more only when the user asked for more.
    AILOOP-13: washer_layers (on set_hole_rings and panel_grid) carries the founder's rule - one ring by default,
    two only where one ring cannot be near square - as one number for every hole the call lays."""
    out = dict(menu)
    for name in ("set_hole_rings", PANEL_GRID):
        spec = out.get(name)
        if not isinstance(spec, dict) or not isinstance(spec.get("args"), dict):
            continue
        args = dict(spec["args"])
        if name == "set_hole_rings":
            if "rings" not in args:
                continue
            top = max(1, int(asked or 1))
            a = dict(args["rings"])
            a.update(range=f"1-{top}", default=1,
                     about="rings round the hole: 1, the washer (its layers: washer_layers)"
                     + (f" (the user asked for {top})" if top > 1 else " - a stack of rings is a defect"))
            a.pop("use_when", None)
            args["rings"] = a
        # (a tool that does not know the argument yet ignores it)
        args["washer_layers"] = {"type": "int", "range": "1-2", "default": 1, "about": WASHER_LAYERS_ABOUT}
        out[name] = {**spec, "args": args}
    return out
#: edits after which the band round the redone area is looked at next
BAND_TOOLS = ("set_hole_rings", "junction_rows")
#: areas the finder ranks on top of the usual ones when it looks for the band round a just-fixed hole or junction
WIDE_EXTRA = 60


def _pos(mesh: ShellMesh, v: int) -> tuple:
    """A node by its position (to 1e-6 mm): node numbers change with every edit, untouched nodes never move."""
    return tuple(round(float(x), 6) for x in mesh.xyz[v])


def _area(mesh: ShellMesh, f: F.Findings, region: F.Region, dec: D.Decision, toolbox: ToolBox
          ) -> tuple[list[int], str]:
    """The elements to redo: the flagged area, or the model's box kept on the area's own patch (both faces, for a
    tool that spans a kept line or one asked to cross features)."""
    if not dec.box:
        return list(region.elements), ""
    try:
        b = dec.box
        got = _ids(toolbox.region_from_box(mesh, b["centre_xyz"], b["u_dir"], b["half_u_mm"], b["half_v_mm"]))
    except Exception:  # noqa: BLE001
        return list(region.elements), "the box could not be laid on the surface; the flagged area was used"
    spans = dec.tool in SPAN_TOOLS or bool(dec.args.get("cross_features"))
    if f.patch is not None and region.patch >= 0 and not spans:
        on = [e for e in got if int(f.patch[e]) == region.patch]
        if len(on) < len(got):
            note = f"the box was trimmed to the area's own face ({len(got) - len(on)} elements across a face edge)"
            got = on
        else:
            note = ""
    else:
        note = ""
    if not got:
        return list(region.elements), "the box held no element on the area's face; the flagged area was used"
    return got, note


async def run(mesh: ShellMesh, cad, *, geometry: str, notes: str = "", settings: LoopSettings | None = None,
              toolbox: ToolBox | None = None, call: D.Call | None = None, job_id: str = "", user_id: str = "",
              out_dir: str | Path | None = None, cad_display: P.CadDisplay | None = None,
              clock: Callable[[], float] = time.monotonic, labels_of: Callable[[ShellMesh], list[str]] | None = None,
              tell: Callable[[str], None] | None = None) -> LoopResult:
    """AILOOP-6: the loop. Never raises for a region; returns the best mesh seen and the record. AILOOP-11: inside
    its time (settings.budget_s, every model round and tool call bounded by what is left) and its model calls
    (settings.max_calls); with settings.stop_on_outage a round the model could not answer stops it; any error stops
    it - each time with the mesh as it stood after the last kept edit. `tell`: the run's live line, one plain line
    per area ("Area 4 of 12: rings round a hole")."""
    s = settings or LoopSettings()
    tb = toolbox or RegionToolBox()
    out = Path(out_dir) if out_dir else None
    usage = D.Usage()
    t0 = clock()

    done: dict[str, str] = {}                 # signature -> why it is not offered again
    places_done: dict[str, str] = {}          # place (a hole's key) -> why it is not offered again
    # need_tool areas: (kind, centre, radius mm, its faces), not revisited
    aside: list[tuple[str, np.ndarray, float, frozenset]] = []
    blocked: dict[str, str] = {}              # AILOOP-11: block_key -> the area-own refusal (never offered again)
    tried: dict[str, dict[str, str]] = {}     # place -> the tries (tool, args, box) undone or refused there -> why
    undone_any: dict[str, str] = {}           # a try (tool, args, box) near a spot (2 mm) undone there -> why
    follow: set[str] = set()                  # areas (signatures) in the band round the last hole / junction edit
    follow_from = ""                          # ... and the edit that made it, in words
    asked_rings = LK.rings_asked(notes)       # AILOOP-12: rings the user asked for (else one: the washer)
    # AILOOP-16: whole panels set aside (face, centre, radius): no tool bettered the panel as a whole, so the areas
    # folded into it (round its holes, its knots) are offered one by one from then on
    given_up: list[tuple[str, tuple[float, float, float], float]] = []
    refind = False

    def find(m: ShellMesh, wide: bool = False) -> F.Findings:
        # areas set aside are ranked too, so they never hide the next ones; wide: every area (for the band round a
        # just-fixed hole or junction, which may rank low)
        n = s.max_regions + len(done) + len(places_done) + len(aside)
        return F.find(m, cad=cad, max_regions=n + (WIDE_EXTRA if wide else 0),
                      labels=labels_of(m) if labels_of else None, asked_rings=asked_rings,
                      panel_areas=s.panel_areas, panels_given_up=given_up)

    def place(r: F.Region, fd: F.Findings) -> str:
        # a hole's area is the same place however its elements change round it; any other area is its signature
        return (hole_key(fd.holes, r.hole) if r.kind == "hole" and r.hole else "") or r.signature

    def is_open(r: F.Region, fd: F.Findings) -> bool:
        if r.signature in done or place(r, fd) in places_done:
            return False
        c = np.asarray(r.centre, dtype=float)
        # (the same kind, centred inside it AND on one of its faces: two coaxial panels share a centre, not a face)
        fs = frozenset(r.faces or ())
        return not any(r.kind == k and float(np.linalg.norm(c - c0)) <= rad and (not fs or not fs0 or fs & fs0)
                       for k, c0, rad, fs0 in aside)

    def in_band(r: F.Region, m: ShellMesh) -> bool:
        return r.signature in follow

    def rank(r: F.Region, m: ShellMesh):
        # the band round the hole or junction just fixed first, then by kind (holes, junctions, strips and panels,
        # open areas: a fixed hole changes its neighbours), then the plan's order, then worst first
        return (0 if in_band(r, m) else 1, KIND_ORDER.get(r.kind, len(KIND_ORDER)),
                order.get(r.signature, len(order)), -r.score)

    disp = cad_display if cad_display is not None else P.cad_display(cad)
    f = find(mesh)
    first_summary = dict(f.summary)
    validity = _validity(mesh)
    best = (f.summary["badness_total"], mesh)
    history: dict[str, list[dict]] = {}
    events: list[dict] = []
    entries: list[dict] = []
    kept = 0
    stop = ""
    n_attempt = 0
    n_tried = 0                               # tool runs (edits tried)
    send_back: list[dict] = []                # AILOOP-10: model defects, for the mid-surface stage
    wanted: list[dict] = []                   # AILOOP-10: actions the model wanted and no tool can do
    plan = D.Plan([], [], "", "off")
    order: dict[str, int] = {}

    def _extra() -> dict:
        return {"plan": plan.as_dict(), "send_back": send_back, "wanted_tools": wanted, "tried": n_tried,
                "final_refusals": dict(blocked)}

    # AILOOP-11: the budgets, and a word on the run's live line
    def time_left() -> float:
        return s.budget_s - (clock() - t0)

    def calls_left() -> float:
        return math.inf if s.max_calls <= 0 else s.max_calls - (usage.asked + usage.failed)

    async def asked(coro):
        """A model round inside the time left; past it the loop stops (the round is cancelled)."""
        left = time_left()
        if left <= 0:
            coro.close()
            raise _OutOfTime
        failed = usage.failed
        try:
            got = await asyncio.wait_for(coro, timeout=left)
        except TimeoutError:
            raise _OutOfTime from None
        if s.stop_on_outage and usage.failed > failed:
            raise _Outage
        return got

    def say(words: str) -> None:
        if tell is not None:
            try:
                tell(words)
            except Exception:  # noqa: BLE001 - a line not said
                pass

    seen: list[str] = []                      # the areas looked at, in order (for "Area k of n")
    say(f"Looking at {len(f.regions)} area{'' if len(f.regions) == 1 else 's'}" if f.regions
        else "Nothing needs tidying")
    try:
        if s.overview and f.regions and calls_left() >= 1:
            views = P.overview_pictures(mesh, f)
            for k, v in enumerate(views):
                _write(out / f"overview_{k + 1}.png" if (out and s.keep_pictures) else None, v)
            plan = await asked(D.plan(views=views, summary_words=F.summary_words(f.summary), regions=f.regions,
                                      holes=f.holes, notes=notes, geometry=geometry, menu=tb.menu, usage=usage,
                                      job_id=job_id, user_id=user_id, call=call))
            by_label = {r.label: r.signature for r in f.regions}
            order = {by_label[lab]: i for i, lab in enumerate(plan.order) if lab in by_label}
            entries.append(_entry(rule=RULE_PLAN, decided="plan", value=plan.order, source=_src_of(plan.source),
                                  inputs={"problems": plan.problems}, words=f"The plan for the part: {plan.summary}"))
        plan_words = plan.words()

        while True:
            if time_left() <= 0:
                stop = STOP_TIME
                break
            if s.cost_usd > 0 and usage.guard_usd >= s.cost_usd:
                # (the guard counts every answered round, asked or replayed, priced from what was sent: a replay of
                # this run stops at the same point)
                stop = f"cost guard: about ${usage.guard_usd:.2f} of ${s.cost_usd:.2f} (billed ${usage.cost_usd:.2f})"
                break
            if kept >= s.max_edits:
                stop = f"{s.max_edits} edits kept (the guard)"
                break
            if refind:
                # (a whole panel was just set aside: the areas on it are found again, one by one)
                f, refind = find(mesh), False
            if not f.regions:
                stop = "nothing is flagged"
                break
            cands = [r for r in f.regions if is_open(r, f)]
            if not cands:
                stop = "every flagged area was tried; nothing more could be kept"
                break
            if calls_left() < (2 if s.second_look else 1):
                # (an area needs its decision and, with the second look, its judging: never started for half)
                stop = STOP_CALLS
                break
            region = min(cands, key=lambda r: rank(r, mesh))
            sig = region.signature
            pk = place(region, f)
            hist = history.setdefault(pk, [])
            tried_here = tried.setdefault(pk, {})

            def set_aside(why: str, region=region, sig=sig, pk=pk, give_back: bool = True, m=mesh) -> None:
                nonlocal refind
                done[sig] = why
                if pk != sig:
                    places_done[pk] = why
                if region.kind == "panel_rows" and give_back:
                    # (not for a mid-surface defect or a panel that needs a tool we lack: spot tools do not patch those)
                    els = list(region.elements)
                    c = F.element_geometry(m, F.conn_of(m))[0][els].mean(axis=0)
                    given_up.append(((region.faces or [""])[0], (float(c[0]), float(c[1]), float(c[2])),
                                     max(0.25 * min(region.half_u_mm, region.half_v_mm), 1e-6)))
                    refind = True
            if in_band(region, mesh):
                region = replace(region, facts=[*region.facts, f"This area is in the band round {follow_from}, just "
                                                               "redone: its rows must now meet the new rings or line "
                                                               "cleanly, with no knots or triangles."])
            median = float(np.median(np.sqrt(np.maximum(F.element_geometry(mesh, F.conn_of(mesh))[2], 1e-300))))
            pics = P.region_pictures(mesh, region, cad=disp, knots=np.flatnonzero(f.irregular), label=region.label)
            rdir = out / "regions" / f"{len(events):03d}_{region.label}_{sig[:8]}" if (out and s.keep_pictures) else None
            ev: dict = {"n": len(events) + 1, "region": region.label, "signature": sig, "score": region.score,
                        "facts": region.facts, "attempt": len(hist) + 1,
                        "pictures": {"close": _write(rdir / "close.png" if rdir else None, pics.close),
                                     "where": _write(rdir / "where.png" if rdir else None, pics.context)}}
            n_attempt += 1
            # AILOOP-11: the menu here holds only the tools that pass their cheap test on this area
            menu_here, not_here = dict(tb.menu), []
            fm = FaceMap(mesh, f, cad)
            if s.precheck:
                menu_here = {}
                for name, spec in tb.menu.items():
                    why_not = precheck(name, region, f, mesh, blocked, pk, fm, tb.menu)
                    if why_not:
                        not_here.append(f"{name} ({why_not})")
                    else:
                        menu_here[name] = spec
            menu_here = one_ring_menu(menu_here, asked_rings)
            if region.kind == "panel_rows":
                bare = not _real_holes(region, f)
                menu_here = {k: v for k, v in menu_here.items()
                             if (panel_tool(k, v) and not (k == PANEL_GRID and bare)) or (k == "remesh_rows" and bare)}
            if not_here:
                region = replace(region, facts=[*region.facts, "Not offered here: " + "; ".join(not_here) + "."])
                ev["not_offered"] = not_here
            panel_ask = region.kind == "panel_rows" and not menu_here
            if panel_ask:
                # (AILOOP-12: no tool relays a whole panel yet - the model is still asked, so the area is recorded as
                # needing that tool, in its words, rather than patched spot by spot)
                region = replace(region, facts=[*region.facts, PANEL_NO_TOOL])
            if not menu_here and not panel_ask:
                # (no tool can work here: the area is set aside with no model call)
                why = "no tool passes its test here: " + "; ".join(not_here)
                set_aside(why[:200])
                ev.update(outcome="no tool offered", why=why)
                events.append(ev)
                entries.append(_entry(rule=RULE_ASIDE, decided="region", value="no tool offered", source="rule",
                                      inputs={"region": sig, "facts": region.facts}, words=f"Area {region.label}: {why}"))
                continue
            t_dec = clock()
            dec = await asked(D.decide(region=region, summary_words=F.summary_words(f.summary), holes=f.holes, notes=notes,
                                 history=hist, close_png=pics.close, context_png=pics.context, menu=menu_here,
                                 geometry=geometry, usage=usage, job_id=job_id, user_id=user_id, call=call,
                                 plan=plan_words, examples=s.examples))
            ev["secs"] = {"decide": round(clock() - t_dec, 1)}
            if region.kind == "panel_rows" and dec.verdict == "fix" and dec.tool not in menu_here:
                # (a fix with no panel tool on the menu - the code's fallback - would pave the whole panel: recorded as
                # the tool it needs instead)
                dec = replace(dec, verdict="need_tool", wanted=dec.wanted or PANEL_WANTED)
            ev["decision"] = dec.as_dict()
            if pk not in seen:
                seen.append(pk)
            if dec.verdict == "fix":
                from meshpipeline.engines.shell_ai_fix import progress_area
                n_all = len(set(seen) | {place(r, f) for r in f.regions if is_open(r, f)})
                say(progress_area(seen.index(pk) + 1, n_all, dec.tool, len(hist) + 1, s.max_attempts,
                                  hist[-1]["why"] if hist else ""))
            src = D.RULE_DECIDE
            if dec.verdict in ("model_defect", "need_tool"):
                item = {"region": region.label, "signature": sig, "kind": region.kind, "faces": region.faces,
                        "centre_mm": [round(x, 2) for x in region.centre], "reason": dec.reason, "source": dec.source}
                if dec.verdict == "model_defect":
                    send_back.append({**item, "defect": dec.defect})
                    set_aside("a mid-surface defect, sent back", give_back=False)
                    ev.update(outcome="sent back to the mid-surface stage", why=dec.defect or dec.reason)
                    words = f"Area {region.label} is a mid-surface defect, sent back: {dec.defect or dec.reason}"
                else:
                    wanted.append({**item, "wanted": dec.wanted})
                    set_aside("needs a tool we lack", give_back=False)
                    # (not revisited: neither this area nor one of its kind centred inside it after other edits)
                    aside.append((region.kind, np.asarray(region.centre, dtype=float),
                                  max(min(region.half_u_mm, region.half_v_mm), median), frozenset(region.faces or ())))
                    ev.update(outcome="needs a tool we lack", why=dec.wanted)
                    words = f"Area {region.label} needs a tool we lack: {dec.wanted}"
                events.append(ev)
                entries.append(_entry(rule=RULE_ASIDE, decided="region", value=dec.verdict, source=_src(dec),
                                      inputs={"region": sig, "facts": region.facts}, words=words))
                continue
            if dec.verdict == "ok":
                done[sig] = "judged fine as it is"
                ev.update(outcome="left as it is", why=dec.reason)
                events.append(ev)
                entries.append(_entry(rule=src, decided="region", value="ok", source=_src(dec),
                                      inputs={"region": sig, "facts": region.facts},
                                      words=f"Area {region.label} was left as it is: {dec.reason}"))
                continue
            bkey = block_key(dec.tool, region, f, pk, str(dec.args.get("hole", "")), fm)
            tkey = json.dumps({"tool": dec.tool, "args": dec.args, "box": dec.box}, sort_keys=True, default=str)
            # (the same try near the same spot, whatever the area is called now - areas are renamed as edits change
            # their neighbours: an undone try is never run again there)
            gkey = tkey + "|" + ",".join(f"{round(c / 2.0) * 2:.0f}" for c in region.centre)
            why = ""
            if bkey in blocked:
                why = f"not run: {dec.tool} was refused here before for the area's own reason ({blocked[bkey]})"
            elif tkey in tried_here or gkey in undone_any:
                why = ("not run: the same tool with the same arguments was already undone here "
                       f"({tried_here.get(tkey) or undone_any[gkey]})")
            if why:
                # (a repeat of a refused try costs no tool call, and the area is set aside: the model had the reason
                # and no other idea)
                hist.append({"tool": dec.tool, "args": dec.args, "box": dec.box, "why": why})
                ev.update(outcome="not run", why=why)
                set_aside("a refused try was asked again")
                events.append(ev)
                entries.append(_entry(rule=RULE_KEEP, decided="region_edit", value="not run", source=_src(dec),
                                      inputs={"region": sig, "tool": dec.tool, "args": dec.args},
                                      words=f"Area {region.label}: {dec.tool} not run - {why}"))
                continue
            area, area_note = _area(mesh, f, region, dec, tb)
            if area_note:
                ev["area_note"] = area_note
            if s.precheck and dec.tool == "junction_rows" and dec.box:
                # (the model's box is checked as the area was: exactly two faces meeting inside it, else no tool call)
                fs = fm.names(area)
                if len(fs) != 2 or not fm.meet(area):
                    why = (f"not run: the box lies on {len(fs)} face(s); junction_rows takes exactly two meeting "
                           "inside it")
                    hist.append({"tool": dec.tool, "args": dec.args, "box": dec.box, "why": why})
                    tried_here[tkey] = why
                    ev.update(outcome="not run", why=why)
                    if len(hist) >= s.max_attempts:
                        set_aside(f"{s.max_attempts} attempts undone")
                    events.append(ev)
                    entries.append(_entry(rule=RULE_KEEP, decided="region_edit", value="not run", source=_src(dec),
                                          inputs={"region": sig, "tool": dec.tool, "args": dec.args},
                                          words=f"Area {region.label}: {dec.tool} not run - {why}"))
                    continue
            region_obj = tb.region_from_elements(area)
            extra_args: dict = {}
            if dec.tool == "remesh_rows" and hasattr(tb, "four_sided") and not dec.args.get("cross_features"):
                # rows need a clean four-sided area: the tools helper finds it round the chosen one, with its corners
                fs_region, corners, fs_note = tb.four_sided(mesh, cad, area)
                if fs_region is not None:
                    region_obj, extra_args = fs_region, {"corners": corners}
                    area = _ids(fs_region)
                    ev["four_sided"] = {"elements": len(area), "note": fs_note}
                else:
                    ev["four_sided"] = {"none": fs_note}
            n_tried += 1
            t_tool = clock()
            try:
                own = tb.own_seconds(dec.tool, dec.args) if hasattr(tb, "own_seconds") else 0.0
                # (a tool still inside its own time budget is working, never stalled: that budget is waited on top)
                limit = (s.stall_s + s.stall_per_element_s * len(area) + own) if s.stall_s > 0 else 0.0
                own_cap = 0.0
                if limit > 0 and s.junction_cap_s > 0 and (dec.tool == "junction_rows" or dec.args.get("cross_features")):
                    # (a junction search is cut to the cap; the tool's own search ends first, so it answers its best)
                    limit = min(limit, s.junction_cap_s)
                    own_cap = max(10.0, s.junction_cap_s - 25.0)
                if limit > 0:
                    # AILOOP-11: a tool call never runs past the loop's own time
                    if time_left() <= 1.0:
                        raise _OutOfTime
                    if time_left() < limit:
                        limit = time_left()
                        own_cap = min(own_cap, max(1.0, limit - 25.0)) if own_cap else max(1.0, limit - 25.0)
                res = guarded_apply(tb, mesh, cad, dec.tool, {**_tool_args(dec, tb, region_obj, f.holes), **extra_args},
                                    limit, own_cap)
                if isinstance(res, Stalled):
                    ev["stalled"] = {"seconds": round(limit, 1), "elements": area}
                    logger.warning("shell AI loop: %s stalled on area %s (%d elements, over %.0f s)", dec.tool,
                                   region.label, len(area), limit)
                    res = type("R", (), {"ok": False, "note": f"the tool stalled (no answer after {limit:.0f} s on "
                                                              f"{len(area)} elements) and was stopped"})()
            except Exception as exc:  # noqa: BLE001 - the hands never raise by contract; a broken one is an undo
                res = None
                ev["tool"] = {"ok": False, "note": f"the tool raised {type(exc).__name__}"}
            ev["secs"]["tool"] = round(clock() - t_tool, 1)
            if res is not None:
                ev["tool"] = {"name": dec.tool, "ok": bool(getattr(res, "ok", False)), "note": str(getattr(res, "note", "")),
                              "frozen_ok": bool(getattr(res, "frozen_ok", True)),
                              "on_cad_gap_mm": getattr(res, "on_cad_gap_mm", None),
                              "before": getattr(res, "before", {}), "after": getattr(res, "after", {})}
            # split_region changes nothing: its halves are worked on next, as areas of their own
            if res is not None and dec.tool == "split_region" and getattr(res, "ok", False):
                halves = [h for h in (getattr(res, "regions", None) or []) if _ids(h)]
                done[sig] = "split in two"
                ev.update(outcome="split", why=dec.reason, halves=[len(_ids(h)) for h in halves])
                events.append(ev)
                entries.append(_entry(rule=src, decided="region", value="split", source=_src(dec),
                                      inputs={"region": sig}, words=f"Area {region.label} was split in two: {dec.reason}"))
                f = _with_halves(mesh, f, region, halves)
                continue
            new = getattr(res, "mesh", mesh) if res is not None else mesh
            f_new = find(new) if (res is not None and getattr(res, "ok", False)) else f
            spec_now = tb.menu.get(dec.tool) or {}
            whole = bool(s.second_look and isinstance(spec_now, dict) and spec_now.get("judged_whole"))
            checks = (check_edit(old=mesh, new=new, cad=cad, res=res, f_old=f, f_new=f_new, area_old=area,
                                 settings=s, median_size=median, validity_old=validity, washer_veto=not whole)
                      if res is not None else Checks(False, ev["tool"]["note"]))
            ev["checks"] = {"ok": checks.ok, "why": checks.why, **checks.numbers}
            verdict = None
            if checks.ok and s.second_look:
                touched = sorted(int(e) for e in res.touched)
                ba = P.before_after(mesh, new, pics.camera, before_tint=area, after_tint=touched, cad=disp,
                                    knots_before=np.flatnonzero(f.irregular), knots_after=np.flatnonzero(f_new.irregular))
                ev["pictures"]["before_after"] = _write(rdir / f"a{len(hist) + 1}_before_after.png" if rdir else None, ba)
                said = ""
                if whole:
                    # (the whole face was redone: the judge is told so, and which washers that were there came out worse)
                    ww = checks.numbers.get("washers_worse") or {}
                    said = "It redid a WHOLE FACE. " + (
                        f"Washers that were there before and came out worse: {', '.join(ww.get('holes') or []) or 'one'} "
                        f"(the first: {ww.get('first')}); each is redone next by the hole tools." if ww else
                        "No washer that was there before came out worse.")
                verdict = await asked(D.judge(before_after_png=ba, figures_before=checks.numbers.get("area_before", {}),
                                        figures_after=checks.numbers.get("area_after", {}), notes=notes, whole_face=said,
                                        region_sig=sig, geometry=geometry, menu=tb.menu, usage=usage, tool=dec.tool,
                                        job_id=job_id, user_id=user_id, call=call, examples=s.examples,
                                        themes=D.themes_for(region) if s.examples else None))
                ev["second_look"] = {"verdict": verdict.verdict, "reason": verdict.reason, "source": verdict.source}
            # only "looks better" keeps an edit: measuring better while looking the same is not kept (the founder judges
            # by eye), and an edit nobody could look at (the model is down) is not kept either
            keep = checks.ok and (verdict is None or (verdict.verdict == "better" and verdict.source != "failed"))
            if keep:
                touched_new = sorted(int(e) for e in (getattr(res, "touched", None) or []))
                mesh, f = new, f_new
                validity = _validity(mesh)
                kept += 1
                look = "" if verdict is None else f"; looks {verdict.verdict}: {verdict.reason}"
                ev.update(outcome="kept", why=checks.why + look)
                if f.summary["badness_total"] < best[0]:
                    best = (f.summary["badness_total"], mesh)
                # a kept edit makes a new mesh: areas set aside stay aside (same signature), the rest is offered again.
                # After a hole or junction edit, the band round it is looked at again next (a fixed hole must not stay
                # inside knotty rows): the finder runs over every area, and those touching the band go first
                if dec.tool in BAND_TOOLS or region.kind in ("hole", "junction"):
                    band = touched_new
                    for _ in range(s.band_layers):
                        band = _ring(mesh, band)
                    conn_m = F.conn_of(mesh)
                    band_pos = {_pos(mesh, v) for e in band for v in conn_m[e]}
                    follow_from = (f"hole {dec.args.get('hole')}" if dec.tool == "set_hole_rings" and dec.args.get("hole")
                                   else f"the {region.kind} at area {region.label}")
                    f = find(mesh, wide=True)
                    # (the areas in the band NOW are the ones followed up; once each is worked on or set aside, the
                    # usual order resumes - the band does not stay first for the rest of the run)
                    follow = {r.signature for r in f.regions
                              if any(_pos(mesh, v) in band_pos for e in r.elements for v in conn_m[e])}
                    ev["band"] = {"elements": len(band), "areas_in_band": [r.label for r in f.regions
                                                                           if r.signature in follow]}
            else:
                if checks.ok and verdict is not None:
                    why = ("no second look could be had, so it is not kept" if verdict.source == "failed"
                           else f"it measured better but looked {verdict.verdict}: {verdict.reason}")
                else:
                    why = checks.why
                acted = bool(res is not None and not isinstance(res, Stalled) and getattr(res, "ok", False))
                hist.append({"tool": dec.tool, "args": dec.args, "box": dec.box, "why": why,
                             **({} if acted else {"no_act": True})})
                tried_here[tkey] = undone_any[gkey] = why[:200]
                if not isinstance(res, Stalled) and area_refusal(dec.tool, why):
                    # AILOOP-11: a refusal that is the area's own: the tool is not offered there again
                    blocked[bkey] = why[:200]
                    ev["blocked"] = bkey
                ev.update(outcome="undone", why=why)
                # AILOOP-16: a tool that refused (it changed nothing and said why) has not used up one of the area's
                # attempts - the next tool is still to be tried there - for up to FREE_REFUSALS refusals
                n_acted = sum(1 for h in hist if not h.get("no_act"))
                if n_acted >= s.max_attempts or len(hist) >= s.max_attempts + FREE_REFUSALS:
                    set_aside(f"{n_acted} attempts undone" + (f", {len(hist) - n_acted} tools refused"
                                                              if len(hist) > n_acted else ""))
            events.append(ev)
            entries.append(_entry(rule=RULE_KEEP, decided="region_edit", value=ev["outcome"], source=_src(dec),
                                  inputs={"region": sig, "tool": dec.tool, "args": dec.args, "box": dec.box,
                                          "checks": ev.get("checks"), "second_look": ev.get("second_look")},
                                  words=f"Area {region.label}: {dec.tool} {ev['outcome']} - {ev['why']}"))
            if out is not None:
                _save_log(out, _log(first_summary, f, events, entries, usage, kept, "running", s, clock() - t0,
                                    _extra()))

    except _OutOfTime:
        stop = STOP_TIME
    except _Outage:
        stop = STOP_OUTAGE
    except Exception as exc:  # noqa: BLE001 - AILOOP-11: the mesh as it stands, never a lost run
        logger.warning("shell AI loop: stopped by an error (%s: %s)", type(exc).__name__, str(exc)[:300])
        stop = STOP_ERROR

    final_mesh = best[1]
    try:
        f_final = f if final_mesh is mesh else find(final_mesh)
    except Exception:  # noqa: BLE001 - the record then shows the last findings made
        f_final = f
    log = _log(first_summary, f_final, events, entries, usage, kept, stop, s, clock() - t0, _extra())
    entries.append(_entry(rule=RULE_LOOP, decided="loop_end", value=stop, source="rule",
                          inputs={"kept": kept, "attempts": n_attempt, "before": first_summary,
                                  "after": f_final.summary},
                          words=f"The AI fix loop kept {kept} edits in {n_attempt} attempts and stopped: {stop}."))
    log["decisions"] = entries
    if job_id:
        _cite(job_id, entries)
    if out is not None:
        _save_log(out, log)
    return LoopResult(mesh=final_mesh, log=log, kept=kept, stop=stop, usage=usage)


def _src(dec: D.Decision) -> str:
    return _src_of(dec.source)


def _src_of(source: str) -> str:
    return "ai-lever" if source in ("model", "record") else "rule"


def _with_halves(mesh: ShellMesh, f: F.Findings, region: F.Region, halves: list) -> F.Findings:
    """The findings with `region` replaced by its halves (each framed and signed like any region), first."""
    X = np.asarray(mesh.xyz, dtype=float)
    conn = F.conn_of(mesh)
    C, N, A = F.element_geometry(mesh, conn)
    new = []
    for k, h in enumerate(halves):
        els = _ids(h)
        nodes = {v for e in els for v in conn[e]}
        centre, n, u, hu, hv = F.frame(X, C, N, A, els, nodes)
        four, sides = F._region_edge(mesh, els)
        new.append(F.Region(label=f"{region.label}{'ab'[k] if k < 2 else k}", elements=tuple(els),
                            core=tuple(e for e in region.core if e in set(els)) or tuple(els),
                            score=round(float(f.badness[els].sum()), 6), centre=tuple(map(float, centre)),
                            normal=tuple(map(float, n)), u_dir=tuple(map(float, u)), half_u_mm=float(hu),
                            half_v_mm=float(hv), measures=dict(region.measures),
                            facts=[f"One half of area {region.label}, split by the model.", *region.facts[1:]],
                            holes=list(region.holes), four_sided=four, sides=sides,
                            signature=F.signature(X, conn, els), patch=region.patch))
    rest = [r for r in f.regions if r.signature != region.signature]
    return F.Findings(regions=new + rest, holes=f.holes, bends=f.bends, summary=f.summary, badness=f.badness,
                      irregular=f.irregular, patch=f.patch)


def _log(first: dict, f: F.Findings, events: list, entries: list, usage: D.Usage, kept: int, stop: str,
         s: LoopSettings, secs: float, extra: dict) -> dict:
    return {"rule": RULE_RECORD, "before": first, "after": f.summary,
            "before_words": F.summary_words(first), "after_words": F.summary_words(f.summary),
            "kept": kept, "stop": stop, "seconds": round(secs, 1), "settings": dict(s.__dict__),
            "model": usage.as_dict(), **extra, "events": events, "decisions": list(entries)}


def _save_log(out: Path, log: dict) -> None:
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / "ai_loop_log.json").write_text(json.dumps(log, indent=1, default=str))
    except OSError:
        logger.warning("shell AI loop: the log could not be written", exc_info=True)


def _cite(job_id: str, entries: list[dict]) -> None:
    from meshpipeline.contracts import decision_record as DR
    for e in entries:
        DR.cite(job_id, stage=e["stage"], decided=e["decided"], value=e["value"], rule=e["rule"],
                inputs=e["inputs"], source=e["source"], words=e["words"])


# ------------------------------------------------------------------------------------------------ the hook
#: AILOOP-8 / AILOOP-11: THE HOOK POINT. engines/shell_run.run calls after_mesh() on the finished shell, before any
#: file is written. On only with SHELL_AI_FIX=on (engines/shell_ai_settings); off, it returns the mesh untouched and
#: does nothing else. HOOK_ON: a test's override (None: the setting decides).
HOOK_ON: bool | None = None
RULE_HOOK = "AILOOP-8"
#: what the user reads when the loop could not run at all
NOT_RUN_WORDS = {
    "reach": "The mesh was not tidied: the AI could not be reached, so it is as first made.",
    "time": "The mesh was not tidied: no time was left for it, so it is as first made.",
    "error": "The mesh was not tidied: something went wrong, so it is as first made.",
}
UNDONE_WORDS = "Its changes were not kept: the tidied mesh did not pass every check, so the mesh is as first made."


def hook_on() -> bool:
    if HOOK_ON is not None:
        return bool(HOOK_ON)
    from meshpipeline.engines import shell_ai_settings as S
    return S.enabled()


def model_ready() -> str:
    """"" when a round of the loop's model route can be asked from this process, else why not (for the record)."""
    from meshpipeline.engines import shell_ai_fix as SAF
    if SAF.NOT_INSTALLED[0]:
        return SAF.NOT_INSTALLED[0]
    from meshpipeline.contracts import model_inference as mi
    if not mi.router_installed():
        return "no model router in this process"
    import meshpipeline.settings.providers as provcfg
    from meshpipeline.engines import shell_ai_settings as S
    prov = S.SHELL_FIXER_ROUTE.primary.provider
    env = provcfg.LLM_PROVIDER_KEY_ENV.get(prov)
    if env and not getattr(provcfg, env, ""):
        return f"no key for the {prov} provider"
    return ""


def refresh_quality(applied: dict | None, mesh: ShellMesh, requirements: dict | None) -> None:
    """AILOOP-11: the run's quality record measured again on the tidied mesh (its figures, validity, per-face rows and
    the user's asks), so the result never reads the mesh before the tidy. Never raises."""
    if not isinstance(applied, dict):
        return
    from meshpipeline.engines import shell_quality as SQ
    from meshpipeline.engines import shell_requirements as SR
    q = applied.setdefault("quality", {})
    lim = None
    try:
        lim = SR.limits_in_force(requirements)
        q.update(SQ.measure(mesh, aims=bool(lim.aims)))
        q["ai_tidied"] = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the quality record was not measured again (%s)", type(exc).__name__)
    try:
        if "per_face" in q:
            sizing = applied.get("sizing") or {}
            q["per_face"] = SQ.per_face(mesh, sizing.get("low_mm"), sizing.get("high_mm"),
                                        aims=lim.aims if lim is not None else ())
        q.pop("face_trias", None)          # (by sewn face; the tidied elements carry no sewn face)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the per-face rows were not measured again (%s)", type(exc).__name__)
    try:
        asked = SR.report(mesh, requirements, applied.get("sizing"), places=applied.get("places"))
        if asked is not None:
            applied["requirements"] = asked
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the asks were not checked again (%s)", type(exc).__name__)


def after_mesh(mesh: ShellMesh, out: Path, requirements: dict | None, rec: dict, *, owner: str = "",
               job_id: str = "", notes: str = "", applied: dict | None = None) -> ShellMesh:
    """AILOOP-8 / AILOOP-11: the AI fix loop on a finished shell mesh, when SHELL_AI_FIX is on. Never raises and never
    costs the run: with no model, no time, or on any failure the mesh comes back as it stood after the last kept edit
    (as made when none was), and the run record says so under "ai_loop" (its "words": one or two plain lines for the
    result). The tidied mesh must pass the route's hard checks (hard_checks: no more invalid elements, none more past
    Nastran's own limits, the same open edges) or it is not delivered. The job and its owner come from the worker's
    hand-over (engines/shell_ai_fix) when not given, so the decision cache keeps and replays every round."""
    if not hook_on():
        return mesh
    from meshpipeline.engines import shell_ai_fix as SAF
    from meshpipeline.engines import shell_ai_settings as S
    from meshpipeline.engines import shell_progress as PROG
    ws = Path(out).parent
    trias_before = int(len(mesh.trias))
    if not SAF.ENTERED[0]:
        # a shell made inside a run not started for the loop (the mixed route, the bodies): left as made, unsaid
        rec["ai_loop"] = {"ran": False, "why": "this run was not started for the AI fix"}
        return mesh
    try:
        why = model_ready()
        if why:
            logger.warning("shell AI loop: not run (%s)", why)
            rec["ai_loop"] = {"ran": False, "why": why, "words": [NOT_RUN_WORDS["reach"]]}
            return mesh
        hand = SAF.read(ws)
        owner = owner or str(hand.get("owner") or "")
        job_id = job_id or str(hand.get("job_id") or "")
        budget = SAF.budget_s(ws)
        if budget <= 0:
            rec["ai_loop"] = {"ran": False, "why": "no time left before the run's end",
                              "words": [NOT_RUN_WORDS["time"]]}
            return mesh
        # the run's outer stop follows the loop (its own time, counted apart from the shell mesh's)
        SAF.keep_run_open(out, budget + SAF.WRITE_S)
        PROG.step("shell_tidy")
        import hashlib
        brep = Path(out) / "midsurface.brep"
        cad = None
        h = hashlib.sha256(np.ascontiguousarray(mesh.xyz).tobytes() + np.ascontiguousarray(mesh.quads).tobytes()
                           + np.ascontiguousarray(mesh.trias).tobytes())
        if brep.exists():
            from meshpipeline.engines.gmsh.shell_region_tools import MidSurface
            cad = MidSurface(brep)
            h.update(brep.read_bytes())
        settings = LoopSettings(budget_s=budget, max_calls=S.max_calls(), stop_on_outage=True)
        res = asyncio.run(run(mesh, cad, geometry=h.hexdigest()[:24], notes=notes, settings=settings,
                              job_id=job_id, user_id=owner, out_dir=Path(out) / "ai_loop",
                              tell=lambda words: PROG.step("shell_tidy", words)))
        final, undone = res.mesh, ""
        checks: dict = {}
        if final is not mesh:
            before, after = hard_checks(mesh), hard_checks(final)
            checks = {"before": list(before), "after": list(after)}
            if after[0] > before[0] or after[1] > before[1] or after[2] != before[2]:
                logger.warning("shell AI loop: the tidied mesh failed the hard checks %s -> %s; not delivered",
                               before, after)
                final, undone = mesh, UNDONE_WORDS
        if final is not mesh:
            refresh_quality(applied, final, requirements)
        words = SAF.result_lines(res.log, trias_before, int(len(final.trias)), undone_all=undone)
        rec["ai_loop"] = {"ran": True, "kept": res.kept if final is not mesh else 0, "stop": res.stop,
                          "before": res.log.get("before_words"), "after": res.log.get("after_words"),
                          "model": res.usage.as_dict(), "seconds": res.log.get("seconds"),
                          "hard_checks": checks, "words": words, "tried": res.log.get("tried"),
                          "kept_edits": ([{"area": ev.get("region"), "tool": (ev.get("tool") or {}).get("name"),
                                           "why": str(ev.get("why") or "")[:300]}
                                          for ev in res.log.get("events", []) if ev.get("outcome") == "kept"]
                                         if final is not mesh else []),
                          "wanted_tools": [w.get("wanted") for w in res.log.get("wanted_tools", [])][:12]}
        return final
    except Exception as exc:  # noqa: BLE001 - the loop never costs the delivered shell
        logger.warning("shell AI loop: the hook did not run (%s: %s)", type(exc).__name__, str(exc)[:300])
        rec["ai_loop"] = {"ran": False, "why": f"{type(exc).__name__}", "words": [NOT_RUN_WORDS["error"]]}
        return mesh
