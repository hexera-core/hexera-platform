# Responsibility: Let Opus drive the chat and the work area (spec F2, F8): `show` opens a window on builds the way a
#   click would, `show_card` puts a build or step card in the chat with rows Opus picks and values code fills from the
#   ledger, `plot` opens the Plot window on a PlotSpec with its card; and the chat's hooks (the message's context into
#   the turn, Stop between Opus calls, every package's cards kept in the history, the question a turn ended on).
# Owns: the three tools' specs and handlers, the card rows' words and number formats, the hook bodies' wiring.
# Boundaries: never types a number: every value comes from the build ledger (application/build_ledger) and a row not
#   in the record is left out and said back to Opus; the store is application/chat_extras.py's; pushes go through
#   ws_registry.emit_view / emit_card (the seam), never a socket.
# Collaborates with: engineer/ws_registry.py (tool, prompt, hook, emit_*), application/build_ledger.py (the record),
#   application/chat_extras.py (turn state, card store, stop).
"""OPUS SHOWS THINGS (Areen, 17 Dec: 'show me the worst build' gives one card with real numbers and switches the
Viewer). Opus picks what to show and which rows; code fills every value from the record. No number on a card is typed
by Opus, and a row the record does not hold is left out, never shown as a dash or a zero."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from meshpipeline.application import chat_extras as CX
from meshpipeline.engineer import ws_registry as WR
from meshpipeline.engineer.tools import _tool

logger = logging.getLogger(__name__)

#: the windows a `show` may open (contract Show.window)
WINDOWS = ("viewer", "compare", "plot", "builds", "versions", "study", "pipeline")
PLOT_KINDS = ("scatter", "line", "histogram", "bar")
#: the most rows a card carries (spec F2: a title, 4-6 rows, "N more")
MAX_ROWS = 6

#: the record's fields as the user reads them: (label, unit). A key not here is said from its own name.
LABELS: dict[str, tuple[str, str]] = {
    "base_size_mm": ("Base size", "mm"), "growth": ("Growth", ""), "layers": ("Layers", ""),
    "first_layer_mm": ("First layer", "mm"), "cells": ("Cells", "count"), "nodes": ("Nodes", "count"),
    "worst_shape": ("Worst shape", ""), "under_floor": ("Under the floor", "count"),
    "size_min_mm": ("Smallest size", "mm"), "size_median_mm": ("Median size", "mm"),
    "size_max_mm": ("Largest size", "mm"), "layer_cover_pct": ("Layer cover", "%"),
    "y_plus_est_max": ("Highest y+ estimate", ""), "cad_gap_max_mm": ("Largest gap to the CAD", "mm"),
    "cells_across_min": ("Fewest cells across a wall", "count"),
    # the build's own fields beside its facts
    "seconds": ("Time", "s"), "engine": ("Engine", "word"), "fails": ("Failed checks", "count"),
}
#: the build's own fields a row may name (the rest are facts)
OWN = ("seconds", "engine", "fails")


# ------------------------------------------------------------------------------------------------------- words
def label(key: str) -> str:
    if key in LABELS:
        return LABELS[key][0]
    name = key.removesuffix("_mm").removesuffix("_pct").replace("_est", " estimate").replace("y_plus", "y+")
    name = name.replace("_", " ").strip()
    # (a key that starts "y+" stays lower case: "y+ estimate")
    return name if name[:2] == "y+" else name[:1].upper() + name[1:]


def _unit(key: str) -> str:
    if key in LABELS:
        return LABELS[key][1]
    return "mm" if key.endswith("_mm") else "%" if key.endswith("_pct") else ""


def _sig(v: float, digits: int = 3) -> str:
    """A number to `digits` significant figures, no trailing zeros ("4", "0.012", "38", "1.25")."""
    if v == 0:
        return "0"
    s = f"{v:.{digits}g}"
    if "e" in s:
        s = f"{v:.{max(0, digits - 1)}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def fmt(key: str, v: Any) -> str | None:
    """A record value in the chat's words ("3.4 M", "0.23", "4 mm", "97 %", "11 min"); None when it is not a value."""
    if isinstance(v, bool) or v is None:
        return None
    unit = _unit(key)
    if unit == "word":
        return str(v).strip() or None
    if not isinstance(v, (int, float)):
        return None
    x = float(v)
    if unit == "count":
        if abs(x) >= 1e6:
            return f"{_sig(x / 1e6, 2 if abs(x) < 1e7 else 3)} M"
        if abs(x) >= 1e4:
            return f"{_sig(x / 1e3, 3)} k"
        return f"{int(round(x)):,}".replace(",", " ")
    if unit == "s":
        s = int(round(x))
        if s < 90:
            return f"{s} s"
        if s < 3600:
            return f"{round(s / 60)} min"
        h, m = divmod(round(s / 60), 60)
        return f"{h} h {m} min" if m else f"{h} h"
    if unit == "%":
        return f"{_sig(x, 3)} %"
    if key == "worst_shape" or (unit == "" and 0 < abs(x) < 1 and key != "growth"):
        return f"{x:.2f}"
    return f"{_sig(x)} {unit}".strip()


def _as_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    for name in ("model_dump", "dict"):
        f = getattr(obj, name, None)
        if callable(f):
            try:
                return f(by_alias=True)
            except TypeError:
                return f()
    return dict(getattr(obj, "__dict__", {}) or {})


def _ledger():
    from meshpipeline.application import build_ledger as BL
    return BL


def _build(session, n: Any) -> dict[str, Any] | None:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    try:
        got = _ledger().get_build(str(session.session_id), n)
    except Exception:  # noqa: BLE001 - the ledger cannot be read: said back to Opus
        logger.info("chat screen: build %s not read", n, exc_info=True)
        return None
    return _as_dict(got) or None


def _numbers(session) -> list[dict[str, Any]]:
    try:
        return [_as_dict(b) for b in _ledger().list_builds(str(session.session_id)) or []]
    except Exception:  # noqa: BLE001
        logger.info("chat screen: builds not listed", exc_info=True)
        return []


# ------------------------------------------------------------------------------------------------------- rows
def row_for(build: dict[str, Any], key: str) -> list[str] | None:
    """One card row for `key`, its value from the record (a check on that field adds its limit, and the word failed
    when it failed); None when the record does not hold it."""
    facts = build.get("facts") or {}
    v = build.get(key) if key in OWN else facts.get(key)
    if key == "engine" and not v:
        return None
    if key == "fails" and "fails" not in build:
        return None
    shown = fmt(key, v)
    if shown is None:
        return None
    row = [label(key), shown]
    for c in build.get("checks") or []:
        c = _as_dict(c)
        if c.get("field") == key and c.get("limit") is not None and c.get("result") != "not_measured":
            lim = fmt(key, c["limit"])
            if lim:
                row[1] = f"{shown} (limit {lim})"
            if c.get("result") == "failed":
                row.append("failed")
            break
    return row


def build_card(build: dict[str, Any], rows: list[str]) -> tuple[dict[str, Any], list[str]]:
    """The build card (8.7) with the rows Opus picked, in its order; and the rows the record does not hold."""
    shown: list[list[str]] = []
    missing: list[str] = []
    used: set[str] = set()
    for key in rows:
        key = str(key or "").strip()
        if not key or key in used:
            continue
        used.add(key)
        r = row_for(build, key)
        if r is None:
            missing.append(key)
        elif len(shown) < MAX_ROWS:
            shown.append(r)
    measured = [k for k in (build.get("facts") or {}) if fmt(k, build["facts"][k]) is not None]
    status = str(build.get("status") or "")
    words = str(build.get("status_words") or status.replace("_", " ").capitalize())
    card = {"kind": "build", "ref": int(build["number"]), "title": f"Build #{build['number']} · {words}",
            "rows": shown, "more": len([k for k in measured if k not in used]),
            "buttons": (["open_outputs", "show_in_viewer"] if status in ("passed", "notes")
                        else ["show_in_viewer"] if status in ("not_delivered", "stopped") and build.get("job_id")
                        else [])}
    return card, missing


def _has_mesh(build: Mapping[str, Any]) -> bool:
    """The build has a mesh the Viewer can show: a job's, or a family or study build's (application/build_mesh)."""
    from meshpipeline.application.build_mesh import mesh_of
    return mesh_of(build) is not None


def step_card(build: dict[str, Any], step: str, rows: list[str]) -> tuple[dict[str, Any] | None, list[str]]:
    """The step card: one step of a build, its time from the record, then the rows Opus picked."""
    want = " ".join(str(step or "").split()).lower()
    found = next((_as_dict(s) for s in build.get("steps") or [] if str(_as_dict(s).get("name") or "").lower() == want),
                 None)
    if found is None:
        return None, []
    card, missing = build_card(build, rows)
    lead: list[list[str]] = []
    t = fmt("seconds", found.get("seconds"))
    if t:
        lead.append(["Time", t + (" (reused)" if found.get("reused") else "")])
    elif found.get("reused"):
        lead.append(["Time", "reused"])
    card.update(kind="step", title=f"Build #{build['number']} · {found['name']}",
                rows=(lead + card["rows"])[:MAX_ROWS], buttons=["show_in_viewer"] if _has_mesh(build) else [])
    return card, missing


# ------------------------------------------------------------------------------------------------------- tools
SHOW_CARD = _tool(
    "show_card",
    "Put a card in the chat for one build (kind 'build') or one step of a build (kind 'step', with `step` its name "
    "as the build's steps list it). You pick the rows: field keys from the build's facts (cells, worst_shape, "
    "layer_cover_pct, ...) or seconds, engine, fails. Code fills every value from the record; a row the record does "
    "not hold is left out and said back to you. 4-6 rows that answer the user's question.",
    {"kind": {"type": "string", "enum": ["build", "step"]}, "ref": {"type": "integer", "description": "build number"},
     "step": {"type": "string"}, "rows": {"type": "array", "items": {"type": "string"}}},
    ["kind", "ref", "rows"])

SHOW = _tool(
    "show",
    "Drive the work area as if the user clicked: open a window (viewer, compare, plot, builds, versions, study, "
    "pipeline) on builds, coloured by a measure, over a range, on some parts only, from a camera, at a step. Say in "
    "your reply what you are showing.",
    {"window": {"type": "string", "enum": list(WINDOWS)}, "builds": {"type": "array", "items": {"type": "integer"}},
     "colour_by": {"type": "string"}, "range": {"type": "array", "items": {"type": "number"}},
     "parts": {"type": "array", "items": {"type": "string"}}, "camera": {"type": "string"},
     "step": {"type": "string"}},
    ["window"])

PLOT = _tool(
    "plot",
    "Open the Plot window. From one finished mesh: kind histogram, how its elements are spread over one measure "
    "(how many elements at each value, the limit, how many are past it); name up to 4 builds to lay them over each "
    "other, none for the newest. measure: scaled_jacobian (element shape), size (mm), size_step (growth between "
    "neighbours), max_dihedral or max_angle (largest angle), non_ortho, skewness, aspect_ratio, first_layer_mm, "
    "layer_stack_mm (wall layer thickness), layer_step (growth along the wall layers), layers, y_plus_est; left out: "
    "the mesh's main shape measure. A measure the mesh does not have is refused with the ones it has. Builds against "
    "each other: kind scatter, line or bar; x and y are field keys from the builds' facts, colour_by and lines_by too; "
    "builds empty means every build; checks draws the limits. To change a plot, call it again with what the user "
    "wants now. A card with the plot lands in the chat.",
    {"kind": {"type": "string", "enum": list(PLOT_KINDS)}, "x": {"type": "string"}, "y": {"type": "string"},
     "measure": {"type": "string"}, "colour_by": {"type": "string"}, "lines_by": {"type": "string"},
     "builds": {"type": "array", "items": {"type": "integer"}}, "checks": {"type": "boolean"}},
    ["kind"])


def _ints(v: Any) -> list[int]:
    out = []
    for x in v or []:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in out:
            out.append(n)
    return out


@WR.tool(SHOW_CARD, lists=("look", "talk", "running"), roles=("lead",))
def show_card(session, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind") or "build")
    rows = [str(r) for r in args.get("rows") or [] if str(r).strip()]
    if kind not in ("build", "step"):
        return {"refused": "kind is 'build' or 'step' (other cards come from their own tools)"}
    if not rows:
        return {"refused": "pick the rows: field keys from the build's facts, or seconds, engine, fails"}
    build = _build(session, args.get("ref"))
    if build is None:
        have = [b.get("number") for b in _numbers(session)]
        return {"refused": f"no build #{args.get('ref')} in this part's record", "builds": have}
    if build.get("status") == "building":
        return {"refused": f"build #{build['number']} is still building: nothing measured to show yet"}
    if kind == "step":
        card, missing = step_card(build, str(args.get("step") or ""), rows)
        if card is None:
            return {"refused": "no such step in this build", "steps": [_as_dict(s).get("name")
                                                                        for s in build.get("steps") or []]}
    else:
        card, missing = build_card(build, rows)
    if not card["rows"]:
        return {"refused": "none of those rows is in this build's record",
                "measured": sorted((build.get("facts") or {}).keys())}
    WR.emit_card(str(session.session_id), card)
    out: dict[str, Any] = {"shown": card}
    if missing:
        out["not_in_record"] = missing
    return out


@WR.tool(SHOW, lists=("look", "talk", "running"), roles=("lead",))
def show(session, args: dict[str, Any]) -> dict[str, Any]:
    window = str(args.get("window") or "viewer")
    if window not in WINDOWS:
        return {"refused": f"window is one of {', '.join(WINDOWS)}"}
    builds = _ints(args.get("builds"))
    if builds:
        have = {b.get("number") for b in _numbers(session)}
        unknown = [n for n in builds if n not in have]
        if unknown:
            return {"refused": f"no build {', '.join('#' + str(n) for n in unknown)} in this part's record",
                    "builds": sorted(n for n in have if isinstance(n, int))}
    if window == "compare" and len(builds) < 2:
        return {"refused": "compare takes two builds or more"}
    rng = args.get("range")
    if rng is not None:
        if (not isinstance(rng, list) or len(rng) != 2
                or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in rng) or rng[0] >= rng[1]):
            return {"refused": "range is [low, high], low below high"}
    show_ = {"window": window, "builds": builds,
             "colour_by": str(args["colour_by"]) if args.get("colour_by") else None,
             "range": [float(rng[0]), float(rng[1])] if rng else None,
             "parts": [str(p) for p in args.get("parts") or [] if str(p).strip()] or None,
             "camera": str(args["camera"]) if args.get("camera") else None,
             "step": str(args["step"]) if args.get("step") else None}
    WR.emit_view(str(session.session_id), show_)
    return {"shown": show_}


#: the builds a spread is drawn of at most, and how many of the newest when none is named (the Plot window's own rule)
SPREAD_MAX, SPREAD_NEWEST = 4, 2


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


async def _spread(session, args: dict[str, Any], have: dict, builds: list[int]) -> dict[str, Any]:
    """A histogram: one measure's spread over the elements of one build, or of a few laid over each other."""
    from meshpipeline.application.build_spreads import WITH_MESH, spreads_for
    if len(builds) > SPREAD_MAX:
        return {"refused": f"a histogram lays at most {SPREAD_MAX} builds over each other: name the ones that matter"}
    ns = builds or sorted((n for n, b in have.items() if b.get("status") in WITH_MESH), reverse=True)[:SPREAD_NEWEST]
    if not ns:
        return {"refused": "no finished mesh to plot yet"}
    ns = sorted(ns)
    try:
        got = list(await asyncio.gather(*(spreads_for(have[n]) for n in ns)))
    except Exception:  # noqa: BLE001 - the store is a dependency: said, and the turn goes on
        logger.warning("plot: spreads unreadable - session=%s", session.session_id, exc_info=True)
        return {"refused": "the meshes' numbers are not reachable right now; try again in a moment"}
    with_any = [g for g in got if g["measures"]]
    if not with_any:
        return {"refused": " ".join(g["note"] for g in got)}
    # (older callers named the measure as x)
    key = str(args.get("measure") or args.get("x") or "") or with_any[0]["default"]
    rows_of = {g["build"]: next((m for m in g["measures"] if m["measure"] == key), None) for g in got}
    drawn = [(n, m) for n, m in rows_of.items() if m]
    if not drawn:
        out = {"refused": f"{key} was not measured on {_and([f'#{n}' for n in ns])}",
               "measures": {m["measure"]: m["label"] for g in with_any for m in g["measures"]}}
        notes = sorted({g["note"] for g in got if g["note"]})
        return {**out, "note": " ".join(notes)} if notes else out
    spec = {"kind": "histogram", "x": None, "y": None, "colour_by": None, "lines_by": None, "builds": builds,
            "checks": bool(args.get("checks", True)), "measure": key}
    WR.emit_view(str(session.session_id), {"window": "plot", "builds": builds, "colour_by": None, "range": None,
                                           "parts": None, "camera": None, "step": None, "plot": spec})
    rows = []
    for n, m in drawn:
        said = f"{m['n']:,} {m['noun']}{'' if m['n'] == 1 else 's'}"
        if m["limit"] is not None:
            said += f", {m['past']:,} past limit {fmt('', m['limit'])}" if m["past"] else f", none past limit {fmt('', m['limit'])}"
        rows.append([f"#{n}", said])
    card = {"kind": "plot", "ref": [n for n, _m in drawn],
            "title": f"{drawn[0][1]['label']} · build{'' if len(drawn) == 1 else 's'} {_and([f'#{n}' for n, _m in drawn])}",
            "rows": rows, "more": 0, "buttons": []}
    WR.emit_card(str(session.session_id), card)
    out = {"shown": spec, "card": card, "measures": {m["measure"]: m["label"] for g in with_any for m in g["measures"]}}
    left = [f"#{n}" for n, m in rows_of.items() if not m]
    return {**out, "not_measured_on": left} if left else out


@WR.tool(PLOT, lists=("look", "talk", "running"), roles=("lead",))
async def plot(session, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind") or "scatter")
    if kind not in PLOT_KINDS:
        return {"refused": f"kind is one of {', '.join(PLOT_KINDS)}"}
    all_builds = _numbers(session)
    if not all_builds:
        return {"refused": "this part has no builds to plot yet"}
    have = {b.get("number"): b for b in all_builds}
    builds = _ints(args.get("builds"))
    unknown = [n for n in builds if n not in have]
    if unknown:
        return {"refused": f"no build {', '.join('#' + str(n) for n in unknown)} in this part's record",
                "builds": sorted(n for n in have if isinstance(n, int))}
    if kind == "histogram":
        return await _spread(session, args, have, builds)
    keys: set[str] = set()
    for b in (have[n] for n in builds) if builds else all_builds:
        keys |= set((b.get("facts") or {}).keys())
    keys |= {"seconds"}
    spec = {"kind": kind, "x": str(args.get("x") or "") or None, "y": str(args.get("y") or "") or None,
            "colour_by": str(args.get("colour_by") or "") or None, "lines_by": str(args.get("lines_by") or "") or None,
            "builds": builds, "checks": bool(args.get("checks", True))}
    named = [f for f in ("y", "colour_by", "lines_by") if spec[f]] + (["x"] if spec["x"] else [])
    if not spec["y"] or (kind != "bar" and not spec["x"]):
        return {"refused": f"a {kind} plot needs {'y' if kind == 'bar' else 'x and y'}"}
    off = [spec[f] for f in named if spec[f] not in keys]
    if off:
        return {"refused": f"not measured on these builds: {', '.join(off)}", "fields": sorted(keys)}
    WR.emit_view(str(session.session_id), {"window": "plot", "builds": builds, "colour_by": None, "range": None,
                                           "parts": None, "camera": None, "step": None, "plot": spec})
    n = len(builds) or len(all_builds)
    title = f"{label(spec['y'])} against {label(spec['x'])}" if spec["x"] else label(spec["y"])
    rows = [["Builds", str(n)]]
    if spec["colour_by"]:
        rows.append(["Colour", label(spec["colour_by"])])
    if spec["lines_by"]:
        rows.append(["Lines", label(spec["lines_by"])])
    card = {"kind": "plot", "ref": builds or None, "title": title, "rows": rows, "more": 0, "buttons": []}
    WR.emit_card(str(session.session_id), card)
    return {"shown": spec, "card": card}


# ------------------------------------------------------------------------------------------------------- hooks
@WR.hook("turn_context")
def _turn_context(session) -> str | None:
    # (the engineer session keeps the message's context as t["context"]; this process's turn has it too)
    held = (getattr(session, "t", None) or {}).get("context")
    t = CX.current(getattr(session, "session_id", None))
    return CX.context_text(held or (t.context if t is not None else None))


@WR.hook("between_calls")
def _between_calls(session) -> bool:
    return CX.stop_asked(getattr(session, "session_id", None))


@WR.hook("card_emitted")
def _card_emitted(session_id: str, card: dict[str, Any]) -> None:
    CX.keep_card(str(session_id), card)


@WR.hook("view_emitted")
def _view_emitted(session_id: str, show: dict[str, Any]) -> None:
    CX.keep_view(str(session_id), show)


@WR.hook("turn_end")
def _turn_end(session, outcome) -> None:
    t = getattr(session, "t", None) or {}
    if t.get("question"):
        CX.set_asked(getattr(session, "session_id", None), str(t["question"]), t.get("readings") or [])


WR.prompt(
    "SHOWING THINGS. When the user asks to see a build, a step or a comparison, show it: show_card puts a build or "
    "step card in the chat (you pick the rows, code fills the values from the record), show opens a window the way "
    "their click would, plot opens a plot: of how one mesh's elements are spread, or of the builds against each other. Then say in one or two lines what it shows and what you "
    "make of it; say doubt plainly ('promising, not confirmed'). Never write a number that is not on a card or in "
    "the record.", roles=("lead",))


__all__ = ["LABELS", "build_card", "fmt", "label", "plot", "row_for", "show", "show_card", "step_card"]
