# Responsibility: AILOOP-3 and AILOOP-4 - ask the vision model what to do with one flagged region (verdict, tool, arguments, box, reason), and, after an edit, whether the area looks better; validate every answer and fall back to a code choice when it is unusable.
# Owns: the decide/judge prompts' assembly (prompts/shell_ai_loop/*.txt), the function schemas built from the region tool menu, the key line that names geometry, region, tool list and prompt versions, the answer's validation and the code fallback.
# Boundaries: calls the model ONLY through the product's shell_fixer route (contracts/model_inference.call_shell_fixer), so the installed router's decision cache (contracts/decision_cache) records and replays every round; never raises - a model that is down or answers nonsense gives the fallback.
# Collaborates with: engines/shell_ai_loop (drives it), engines/shell_ai_find (the facts), engines/shell_ai_pictures (the pictures), engines/gmsh/shell_region_tools (REGION_TOOLS, the menu).
"""AILOOP-3 / AILOOP-4: THE MODEL'S CHOICE AND ITS SECOND LOOK.

decide(): one call per region. The model sees the close-up (mesh | CAD), the wider view, the finder's facts, the
tool menu (from REGION_TOOLS), the user's notes and what was already tried here, and answers by calling `decide`:
    verdict ok | fix, tool, args, box (optional rectangle to redo instead of the flagged area), reason, sure
An answer that is invalid (unknown tool, argument out of range, box that does not fit), and a model that does not
answer, give the code's own choice (an answer marked not sure is kept, and recorded as such): remesh_rows for a four-sided area, else remesh_free.

judge(): after an edit, the before/after picture and the measured figures; the model calls `judge`:
    verdict better | same | worse, reason
No usable answer counts as "worse": the edit is undone (nothing changes the mesh without a look).

REPEATABILITY: every round goes through the installed router. The product installs the decision cache over it, so
the same question - the same prompt version and tool schema (the prompt hash), the same pictures (by their bytes'
hash), the same facts, the same owner - is answered from the record with no model call. The key line in each
question names the geometry, the region, the tool list version and the prompt version explicitly; it is written in
four-character groups because the cache's run-noise rule erases long hexadecimal runs.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE_DECIDE = "AILOOP-3"
RULE_JUDGE = "AILOOP-4"
_PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "shell_ai_loop"
#: what to call when the model cannot answer
FALLBACK_FOUR_SIDED = "remesh_rows"
FALLBACK_OTHER = "remesh_free"
#: a model box may be at most this many times the flagged area's larger half-size, and centred within this many
BOX_MAX_SCALE = 4.0
BOX_MIN_MM = 0.5

Call = Callable[..., Awaitable[Any]]


def _grouped(h: str) -> str:
    """A hash the decision cache will not erase as run noise: four-character groups."""
    return "-".join(h[i:i + 4] for i in range(0, len(h), 4))


def _h(text: str, n: int = 16) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:n]


def prompt_text(name: str) -> str:
    """A prompt with THE STANDARD (standard.txt) put in where it says {standard}."""
    text = (_PROMPTS / f"{name}.txt").read_text(encoding="utf-8")
    if "{standard}" in text:
        text = text.replace("{standard}", (_PROMPTS / "standard.txt").read_text(encoding="utf-8").strip())
    return text


#: the reference sheets (labelled good and bad examples, drawn like the pictures judged): prompts/shell_ai_loop/
#: examples/sheet_*.png, built from our own test shapes and synthetic cases (never customer parts)
EXAMPLES_DIR = _PROMPTS / "examples"


#: the example themes, in the order they are shown; "core" (rows, triangles, knots, size steps, whole parts) goes
#: with every area
THEMES = ("core", "holes", "joins")


def themes_for(region) -> tuple[str, ...]:
    """The example sheets an area needs: core always; holes when it holds or touches a hole; joins when it is a
    strip or junction or spans faces. Fewer sheets per call, the same eye for the area's own kind."""
    kind = getattr(region, "kind", "")
    holes = [h for h in (getattr(region, "holes", None) or []) if str(h).startswith("H")]
    out = ["core"]
    if kind == "hole" or holes:
        out.append("holes")
    if kind in ("junction", "strip") or len(getattr(region, "faces", None) or []) > 1:
        out.append("joins")
    return tuple(out)


def reference_sheets(themes: tuple[str, ...] | None = None) -> list[bytes]:
    """The sheets for `themes` (all when None) from examples.json; an older set (sheet_*.png only) whole."""
    # (a lab may point at its own set - e.g. with real reference meshes that never go in the repo)
    ex = Path(os.environ.get("SHELL_AI_EXAMPLES_DIR") or EXAMPLES_DIR)
    try:
        meta = json.loads((ex / "examples.json").read_text(encoding="utf-8"))
        sheets = meta.get("sheets") if isinstance(meta, dict) else None
        if sheets:
            want = [t for t in THEMES if t in sheets and (themes is None or t in themes)]
            return [(ex / sheets[t]).read_bytes() for t in want]
        return [p.read_bytes() for p in sorted(ex.glob("sheet_*.png"))]
    except (OSError, ValueError):
        return []


def _reference_content(on, themes: tuple[str, ...] | None = None) -> list[dict]:
    """on: False (none), True (the sheets for `themes`, all when None)."""
    sheets = reference_sheets(themes) if on else []
    if not sheets:
        return []
    return [{"type": "text", "text": "Reference sheets (labelled examples of good and bad meshes, not of this part; "
                                     "green label = good, red label = bad, each with its reason)"
                                     + (f" - the {', '.join(themes)} sheets, for the kind of area here:" if themes
                                        else ":")},
            *[_image(b) for b in sheets]]


# ------------------------------------------------------------------------------------------------ the menu
def _arg_line(name: str, spec: dict) -> str:
    bits = [str(spec.get("type", ""))]
    if "range" in spec:
        bits.append(f"range {spec['range']}")
    if "default" in spec:
        bits.append(f"default {spec['default']}")
    line = f"    - {name} ({', '.join(b for b in bits if b)}): {spec.get('about', '')}"
    return line + (f" WHEN: {spec['use_when']}" if spec.get("use_when") else "")


def menu_text(menu: dict) -> str:
    """REGION_TOOLS as the prompt shows it, with each tool's and argument's `use_when` line (when a skilled person
    reaches for it). The area is chosen by the box (or the flagged area), and a hole by its label, so neither
    appears as a raw argument."""
    lines = []
    for name in sorted(menu):
        spec = menu[name]
        lines.append(f"- {name}: {spec.get('description', '')}")
        if spec.get("use_when"):
            lines.append(f"    WHEN: {spec['use_when']}")
        for arg, a in (spec.get("args") or {}).items():
            if arg == "region":
                lines.append("    - the area: the flagged area, or your box")
            elif arg == "hole":
                lines.append("    - hole (str): the hole's label from the facts, e.g. H2")
            else:
                lines.append(_arg_line(arg, a))
    return "\n".join(lines)


def tools_version(menu: dict) -> str:
    return _h(menu_text(menu), 12)


def _json_type(t: str) -> dict:
    t = str(t)
    if t.startswith("int"):
        return {"type": "integer"}
    if t.startswith("float"):
        return {"type": "number"}
    if "[x, y, z]" in t:
        return {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
    return {"type": "string"}


_VEC3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}


def decide_schema(menu: dict) -> dict:
    """The `decide` function, its argument fields built from the menu (every tool's own arguments, by name)."""
    props: dict[str, dict] = {}
    for spec in menu.values():
        for arg, a in (spec.get("args") or {}).items():
            if arg == "region":
                continue
            if arg == "hole":
                props[arg] = {"type": "string", "description": "the hole's label, e.g. H2"}
            elif arg not in props:
                props[arg] = {**_json_type(a.get("type", "")), "description": str(a.get("about", ""))}
            elif _json_type(a.get("type", "")) != {k: v for k, v in props[arg].items() if k != "description"}:
                # (an argument two tools give different types, e.g. may_resplit_side: a side on remesh_rows, true or
                # false on junction_rows - any type here; each tool's own validation checks it)
                props[arg] = {"description": props[arg]["description"] + " / " + str(a.get("about", ""))}
    return {"type": "function", "function": {
        "name": "decide",
        "description": "Your decision for this area: leave it (ok) or redo it with one tool.",
        "parameters": {"type": "object", "properties": {
            "verdict": {"type": "string", "enum": list(VERDICTS)},
            # (an empty menu - a whole panel with no panel tool yet: no enum, any fix is not run)
            "tool": {"type": "string", "enum": sorted(menu)} if menu else
                    {"type": "string", "description": "no tool is offered here"},
            "args": {"type": "object", "properties": props,
                     "description": "the tool's own arguments (leave out any you want at its default)"},
            "box": {"type": "object", "description": "optional: the rectangle on the surface to redo instead of "
                                                     "the flagged area",
                    "properties": {"centre_xyz": _VEC3, "u_dir": _VEC3,
                                   "half_u_mm": {"type": "number"}, "half_v_mm": {"type": "number"}}},
            "defect": {"type": "string", "description": "model_defect only: what is wrong with the mid-surface and "
                                                        "where, one line"},
            "wanted": {"type": "string", "description": "need_tool only: the action you would want, one line"},
            "reason": {"type": "string", "description": "one plain sentence"},
            "sure": {"type": "boolean"}},
            "required": ["verdict", "reason", "sure"]}}}


#: the four verdicts of a decision
VERDICTS = ("fix", "ok", "model_defect", "need_tool")

PLAN_SCHEMA = {"type": "function", "function": {
    "name": "plan",
    "description": "Your plan for the whole part: the big problems and the order to work on the areas.",
    "parameters": {"type": "object", "properties": {
        "problems": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["model_defect", "narrow_strip", "hole", "junction", "panel",
                                                "other"]},
            "labels": {"type": "array", "items": {"type": "string"}},
            "what": {"type": "string"}}, "required": ["kind", "labels", "what"]}},
        "order": {"type": "array", "items": {"type": "string"}, "description": "area labels (R1, R2, ...) in "
                                                                               "the order to work on them"},
        "summary": {"type": "string", "description": "two plain sentences"}},
        "required": ["problems", "order", "summary"]}}}


JUDGE_SCHEMA = {"type": "function", "function": {
    "name": "judge",
    "description": "Your look at the area before and after the edit.",
    "parameters": {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["better", "same", "worse"]},
        "reason": {"type": "string", "description": "one plain sentence"}},
        "required": ["verdict", "reason"]}}}


# ------------------------------------------------------------------------------------------------ answers
@dataclass
class Usage:
    asked: int = 0              # rounds that went to the model
    replayed: int = 0           # rounds answered from the decision record
    failed: int = 0             # rounds with no usable answer
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0       # the model spend, from the product's price table (replayed rounds cost nothing)
    #: the spend the cost guard counts: every answered round (asked or replayed) priced from what is SENT and the
    #: answer's own words, never from the provider's token counts - so a replay stops at the same point as the run
    #: it replays (a replayed round carries no usage)
    guard_usd: float = 0.0

    def add(self, r: Any, messages: list | None = None) -> str:
        """Count one round; returns its source: model | record | failed."""
        if r is None or not getattr(r, "ok", False):
            self.failed += 1
            return "failed"
        self.guard_usd += round_estimate_usd(messages or [], r)
        prov = getattr(r, "provider", None)
        if prov is not None and int(getattr(prov, "attempts", 0) or 0) == 0 and not (r.input_tokens or r.output_tokens):
            self.replayed += 1
            return "record"
        self.asked += 1
        self.input_tokens += int(r.input_tokens or 0)
        self.cached_input_tokens += int(r.cached_input_tokens or 0)
        self.output_tokens += int(r.output_tokens or 0)
        self.cost_usd += _cost(r)
        return "model"

    def as_dict(self) -> dict:
        return {**self.__dict__, "cost_usd": round(self.cost_usd, 4), "guard_usd": round(self.guard_usd, 4)}


#: the guard's estimate: text tokens per character; output tokens allowed per round for the model's thinking (on
#: top of its answer's own words); a picture is scaled to this long edge, then one token per IMAGE_PX_PER_TOKEN
TEXT_TOKENS_PER_CHAR = 0.25
THINK_TOKENS = 600
IMAGE_LONG_EDGE = 1568
IMAGE_PX_PER_TOKEN = 750.0


def _png_size(url: str) -> tuple[int, int]:
    try:
        head = base64.b64decode(url.split(",", 1)[1][:44])
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    except (ValueError, IndexError):
        return 0, 0


def _image_tokens(w: int, h: int) -> float:
    if w <= 0 or h <= 0:
        return 0.0
    k = min(1.0, IMAGE_LONG_EDGE / max(w, h))
    return (w * k) * (h * k) / IMAGE_PX_PER_TOKEN


def round_estimate_usd(messages: list, r: Any) -> float:
    """One answered round priced from the request (text and pictures) and the answer's words: the same for a live
    round and its replay."""
    tin = 0.0
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else None
        for part in ([{"type": "text", "text": c}] if isinstance(c, str) else (c or [])):
            if part.get("type") == "text":
                tin += len(part.get("text") or "") * TEXT_TOKENS_PER_CHAR
            elif part.get("type") == "image_url":
                tin += _image_tokens(*_png_size(str((part.get("image_url") or {}).get("url", ""))))
    said = sum(len(getattr(c, "arguments", "") or "") for c in (getattr(r, "tool_calls", ()) or ()))
    said += len(getattr(r, "assistant_text", "") or "")
    tout = said * TEXT_TOKENS_PER_CHAR + THINK_TOKENS
    try:
        from meshpipeline.adapters.inference_telemetry.pricing import price_for
        prov = getattr(r, "provider", None)
        p_in, p_out, _p_cached = price_for(str(getattr(prov, "provider", "") or ""),
                                           str(getattr(prov, "model", "") or ""))
    except Exception:  # noqa: BLE001
        return 0.0
    return (tin * p_in + tout * p_out) / 1e6


def _cost(r: Any) -> float:
    """One round's USD cost by the product's price table; 0 when its model is not priced (logged there)."""
    try:
        from meshpipeline.adapters.inference_telemetry.pricing import estimate_cost
        prov = getattr(r, "provider", None)
        return float(estimate_cost(str(getattr(prov, "provider", "") or ""), str(getattr(prov, "model", "") or ""),
                                   input_tokens=int(r.input_tokens or 0), output_tokens=int(r.output_tokens or 0),
                                   cached_input_tokens=int(r.cached_input_tokens or 0),
                                   cache_write_tokens=int(getattr(r, "cache_write_tokens", 0) or 0),
                                   cache_write_30m_tokens=int(getattr(r, "cache_write_30m_tokens", 0) or 0)))
    except Exception:  # noqa: BLE001 - a missing price never stops the loop
        logger.warning("shell AI loop: a round could not be priced", exc_info=True)
        return 0.0


@dataclass
class Decision:
    verdict: str                     # fix | ok | model_defect | need_tool
    tool: str
    args: dict
    box: dict | None
    reason: str
    source: str                      # model | record | fallback
    sure: bool = True
    problems: list[str] = field(default_factory=list)
    raw: str = ""
    defect: str = ""                 # model_defect: what and where, sent back to the mid-surface stage
    wanted: str = ""                 # need_tool: the action the model would want

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "tool": self.tool, "args": self.args, "box": self.box,
                "reason": self.reason, "source": self.source, "sure": self.sure, "problems": self.problems,
                "defect": self.defect, "wanted": self.wanted, "raw": self.raw[:2000]}


@dataclass
class Plan:
    problems: list[dict]
    order: list[str]
    summary: str
    source: str                      # model | record | failed

    def words(self) -> str:
        if not (self.problems or self.summary):
            return ""
        lines = [f"The plan for the whole part: {self.summary}"]
        for p in self.problems:
            lines.append(f"- {p.get('kind')}: {', '.join(p.get('labels') or [])}: {p.get('what')}")
        if self.order:
            lines.append("Order: " + ", ".join(self.order))
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {"problems": self.problems, "order": self.order, "summary": self.summary, "source": self.source}


@dataclass
class Judgement:
    verdict: str                     # better | same | worse
    reason: str
    source: str                      # model | record | failed


def _answer(r: Any, name: str) -> tuple[dict | None, str]:
    """The arguments of the model's call to `name` (or a JSON object in its text), and the raw text."""
    if r is None or not getattr(r, "ok", False):
        return None, ""
    for c in getattr(r, "tool_calls", ()) or ():
        if c.name == name:
            try:
                d = json.loads(c.arguments or "{}")
                return (d if isinstance(d, dict) else None), c.arguments
            except ValueError:
                return None, c.arguments
    text = getattr(r, "assistant_text", "") or ""
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            return (d if isinstance(d, dict) else None), text
        except ValueError:
            pass
    return None, text


def _range_ok(v: float, rng: str) -> bool:
    rng = str(rng).strip()
    m = re.fullmatch(r"(-?[\d.]+)\s*-\s*(-?[\d.]+)", rng)
    if m:
        return float(m.group(1)) <= v <= float(m.group(2))
    m = re.fullmatch(r"(>=|>|<=|<)\s*(-?[\d.]+)", rng)
    if m:
        op, lim = m.group(1), float(m.group(2))
        return {">": v > lim, ">=": v >= lim, "<": v < lim, "<=": v <= lim}[op]
    return True


def _vec3(x) -> list[float] | None:
    if isinstance(x, (list, tuple)) and len(x) == 3 and all(isinstance(a, (int, float)) and not isinstance(a, bool)
                                                            for a in x):
        return [float(a) for a in x]
    return None


def _placeholder(v) -> bool:
    """A value a model fills an optional field with when it means "nothing": 0, "", [], [0, 0, 0]."""
    if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0) or v in ("", [], {}):
        return True
    return isinstance(v, (list, tuple)) and all(isinstance(x, (int, float)) and x == 0 for x in v)


def _side(v) -> tuple[object, str]:
    """may_resplit_side cleaned: a side 0-3, a point, "any" or "long" (None: the tool's default)."""
    if v is None or v == "" or (isinstance(v, str) and v.strip().lower() in ("none", "null")):
        return None, ""
    if isinstance(v, str) and v.strip().lower() in ("any", "long"):
        return v.strip().lower(), ""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) == int(v) and 0 <= int(v) <= 3:
        return int(v), ""
    p = _vec3(v)
    if p is not None and not _placeholder(p):
        return p, ""
    return None, "may_resplit_side must be a side 0-3, a point [x, y, z], \"any\" or \"long\""


def validate(raw: dict, menu: dict, region, hole_labels: set[str]) -> tuple[dict, list[str]]:
    """The answer cleaned: {verdict, tool, args, box, reason, sure}, and every problem found (empty: usable)."""
    problems: list[str] = []
    verdict = str(raw.get("verdict", "")).strip().lower()
    if verdict not in VERDICTS:
        problems.append(f"verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
    reason = " ".join(str(raw.get("reason", "")).split())[:400]
    sure = raw.get("sure")
    sure = bool(sure) if isinstance(sure, bool) else True
    out = {"verdict": verdict, "tool": "", "args": {}, "box": None, "reason": reason, "sure": sure,
           "defect": "", "wanted": ""}
    if verdict == "model_defect":
        out["defect"] = " ".join(str(raw.get("defect") or reason).split())[:300]
    if verdict == "need_tool":
        out["wanted"] = " ".join(str(raw.get("wanted") or "").split())[:300]
        if not out["wanted"]:
            problems.append("need_tool needs the wanted action")
    if verdict != "fix":
        return out, problems
    tool = str(raw.get("tool", "")).strip()
    if tool not in menu:
        problems.append(f"no tool named {tool!r}")
        return out, problems
    out["tool"] = tool
    spec = menu[tool].get("args") or {}
    args_in = raw.get("args") if isinstance(raw.get("args"), dict) else {}
    args: dict = {}
    for name, a in spec.items():
        if name == "region":
            continue
        v = args_in.get(name)
        t = str(a.get("type", ""))
        if name == "may_resplit_side" and not t.startswith("bool"):
            side, why = _side(v)
            if why:
                problems.append(why)
            elif side is not None:
                args[name] = side
            continue
        if t.startswith("bool"):
            if v is None:
                continue
            if isinstance(v, str) and v.strip().lower() in ("true", "false"):
                v = v.strip().lower() == "true"
            if not isinstance(v, bool):
                problems.append(f"{name} must be true or false")
                continue
            args[name] = v
            continue
        if _placeholder(v) and ("None" in t or "default" in a):
            v = None                          # a zero or empty filled in for an optional field: its default
        if v is None:
            if "None" in t or "default" in a:
                continue
            problems.append(f"{tool} needs {name}")
            continue
        if name == "hole":
            lab = str(v).strip().upper()
            if lab not in hole_labels:
                problems.append(f"hole {v!r} is not one of {sorted(hole_labels)}")
            else:
                args[name] = lab
            continue
        if t.startswith("int"):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) != int(v):
                problems.append(f"{name} must be a whole number")
                continue
            v = int(v)
        elif t.startswith("float"):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                problems.append(f"{name} must be a number")
                continue
            v = float(v)
        elif "[x, y, z]" in t:
            v = _vec3(v)
            if v is None:
                problems.append(f"{name} must be three numbers (mm)")
                continue
        if isinstance(v, (int, float)) and "range" in a and not _range_ok(float(v), a["range"]):
            problems.append(f"{name}={v} is outside {a['range']}")
            continue
        args[name] = v
    out["args"] = args
    box = raw.get("box")
    if isinstance(box, dict) and all(_placeholder(v) for v in box.values()):
        box = None                            # an all-zero box is no box
    if isinstance(box, dict) and box:
        c, u = _vec3(box.get("centre_xyz")), _vec3(box.get("u_dir"))
        hu, hv = box.get("half_u_mm"), box.get("half_v_mm")
        big = BOX_MAX_SCALE * max(region.half_u_mm, region.half_v_mm, 5.0)
        if c is None or u is None or not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                             for x in (hu, hv)):
            problems.append("the box needs centre_xyz, u_dir, half_u_mm and half_v_mm")
        elif not (BOX_MIN_MM <= float(hu) <= big and BOX_MIN_MM <= float(hv) <= big):
            problems.append(f"the box's half sizes must be {BOX_MIN_MM}-{big:.0f} mm")
        elif sum((a - b) ** 2 for a, b in zip(c, region.centre, strict=True)) ** 0.5 > big:
            problems.append("the box is too far from the flagged area")
        elif sum(a * a for a in u) < 1e-12:
            problems.append("the box's u_dir is zero")
        else:
            out["box"] = {"centre_xyz": c, "u_dir": u, "half_u_mm": float(hu), "half_v_mm": float(hv)}
    return out, problems


def fallback(region, why: str) -> Decision:
    if getattr(region, "kind", "") == "slit":
        return Decision(verdict="model_defect", tool="", args={}, box=None, source="fallback", sure=True,
                        reason=f"code choice (a slit: no region tool closes a tear): {why}",
                        defect=f"slit {', '.join(region.holes)} near {[round(x, 1) for x in region.centre]}"
                               " mm: free edges inside the part, the mesh is not joined there")
    tool = FALLBACK_FOUR_SIDED if region.four_sided else FALLBACK_OTHER
    return Decision(verdict="fix", tool=tool, args={}, box=None, source="fallback", sure=True,
                    reason=f"code choice ({'four-sided area' if region.four_sided else 'area not four-sided'}): {why}")


# ------------------------------------------------------------------------------------------------ the calls
def _image(png: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def key_line(*, geometry: str, region_sig: str, menu: dict, prompt: str) -> str:
    return (f"Key: geometry {_grouped(geometry)}; region {_grouped(region_sig)}; tools {_grouped(tools_version(menu))}"
            f"; prompt {_grouped(_h(prompt_text(prompt), 12))}.")


def _box_words(region) -> str:
    c = ", ".join(f"{x:.2f}" for x in region.centre)
    u = ", ".join(f"{x:.4f}" for x in region.u_dir)
    n = ", ".join(f"{x:.4f}" for x in region.normal)
    return (f"The flagged area's rectangle: centre_xyz [{c}] mm, u_dir [{u}], half_u_mm {region.half_u_mm:.1f}, "
            f"half_v_mm {region.half_v_mm:.1f}; the camera looks along its normal [{n}], u to the right.")


def decide_messages(*, region, summary_words: str, holes: list, notes: str, history: list[dict],
                    close_png: bytes, context_png: bytes, menu: dict, geometry: str, plan: str = "",
                    examples: bool = False) -> list[dict]:
    system = prompt_text("decide").replace("{tools}", menu_text(menu))
    lines = [key_line(geometry=geometry, region_sig=region.signature, menu=menu, prompt="decide"),
             f"The whole mesh: {summary_words}",
             *([plan] if plan else []),
             f"Area {region.label}:", *[f"- {f}" for f in region.facts], _box_words(region)]
    near = [h for h in holes if h.label in set(region.holes)]
    for h in near:
        what = "Slit (not a hole: set_hole_rings does not apply)" if getattr(h, "kind", "hole") == "slit" else "Hole"
        lines.append(f"{what} {h.label}: {len(h.nodes)} nodes round its rim, {h.across_mm:.1f} mm across, centre "
                     + "[" + ", ".join(f"{x:.1f}" for x in h.centre) + "]")
    lines.append("The user's notes about the mesh: " + (notes.strip() if notes and notes.strip() else "(none)"))
    if history:
        lines.append("Already tried on this area (all undone):")
        for i, h in enumerate(history, 1):
            lines.append(f"  {i}. {h.get('tool')} {json.dumps(h.get('args') or {}, sort_keys=True)}"
                         + (f" box {json.dumps(h.get('box'), sort_keys=True)}" if h.get("box") else "")
                         + f" - undone: {h.get('why')}")
    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}]
    if close_png:
        content.append(_image(close_png))
    if context_png:
        content.append(_image(context_png))
    content.extend(_reference_content(examples, themes_for(region) if examples else None))
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def _default_call() -> Call:
    # AILOOP-11: the loop's own route (ROUTE_MATRIX "shell_fixer"), through the installed router and its decision
    # cache
    from meshpipeline.contracts import model_inference as llm_router
    return llm_router.call_shell_fixer


async def decide(*, region, summary_words: str, holes: list, notes: str, history: list[dict], close_png: bytes,
                 context_png: bytes, menu: dict, geometry: str, usage: Usage, job_id: str = "", user_id: str = "",
                 call: Call | None = None, plan: str = "", examples: bool = False) -> Decision:
    """AILOOP-3: the model's decision for one region, validated; the code fallback when it is not usable."""
    messages = decide_messages(region=region, summary_words=summary_words, holes=holes, notes=notes,
                               history=history, close_png=close_png, context_png=context_png, menu=menu,
                               geometry=geometry, plan=plan, examples=examples)
    try:
        r = await (call or _default_call())(messages=messages, tools=[decide_schema(menu)], job_id=job_id,
                                            user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - the model being down is never fatal
        logger.warning("shell AI loop: the decide call failed: %s", exc)
        r = None
    source = usage.add(r, messages)
    raw, text = _answer(r, "decide")
    if raw is None:
        why = "the model did not answer" if source == "failed" else "the model's answer could not be read"
        d = fallback(region, why)
        d.raw = text
        return d
    clean, problems = validate(raw, menu, region, {h.label for h in holes if getattr(h, "kind", "hole") == "hole"})
    if problems:
        d = fallback(region, "the model's answer was not usable (" + "; ".join(problems) + ")")
        d.problems, d.raw = problems, text
        return d
    # "not sure" is recorded, never swapped for the code's guess: a set-aside costs nothing, and an unsure fix is
    # still measured and looked at before it is kept
    return Decision(verdict=clean["verdict"], tool=clean["tool"], args=clean["args"], box=clean["box"],
                    reason=clean["reason"], source=source, sure=bool(clean["sure"]), raw=text,
                    defect=clean["defect"], wanted=clean["wanted"])


async def judge(*, before_after_png: bytes, figures_before: dict, figures_after: dict, notes: str, region_sig: str,
                geometry: str, menu: dict, usage: Usage, tool: str, job_id: str = "", user_id: str = "",
                call: Call | None = None, examples: bool = False, themes: tuple[str, ...] | None = None,
                whole_face: str = "") -> Judgement:
    """AILOOP-4: the second look. No usable answer is "worse" (the edit is undone).

    AILOOP-16: `whole_face` - said when the tool redid a whole face (which washers that were there came out worse,
    or that none did): the judge then weighs the face as a whole, as its prompt says."""
    text = "\n".join([
        key_line(geometry=geometry, region_sig=region_sig, menu=menu, prompt="judge"),
        f"The tool used: {tool}." + (f" {whole_face}" if whole_face else ""),
        "Measured in the redone area and the ring round it, before -> after: "
        + "; ".join(f"{k} {figures_before.get(k)} -> {figures_after.get(k)}" for k in sorted(figures_before)),
        "The user's notes about the mesh: " + (notes.strip() if notes and notes.strip() else "(none)")])
    content: list[dict] = [{"type": "text", "text": text}]
    if before_after_png:
        content.append(_image(before_after_png))
    content.extend(_reference_content(examples, themes))
    messages = [{"role": "system", "content": prompt_text("judge")}, {"role": "user", "content": content}]
    try:
        r = await (call or _default_call())(messages=messages, tools=[JUDGE_SCHEMA], job_id=job_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the judge call failed: %s", exc)
        r = None
    source = usage.add(r, messages)
    raw, _text = _answer(r, "judge")
    v = str((raw or {}).get("verdict", "")).strip().lower()
    if v not in ("better", "same", "worse"):
        return Judgement("worse", "no usable second look, so the edit is not kept", "failed")
    return Judgement(v, " ".join(str((raw or {}).get("reason", "")).split())[:400], source)


async def plan(*, views: list[bytes], summary_words: str, regions: list, holes: list, notes: str, geometry: str,
               menu: dict, usage: Usage, job_id: str = "", user_id: str = "", call: Call | None = None) -> Plan:
    """AILOOP-9: the overview pass. One call: the whole part from several directions with every area, hole and
    slit labelled, and the finder's summary; the model names the big problems and the order to work on the areas.
    No usable answer is an empty plan (the areas are then worked on worst first)."""
    lines = [key_line(geometry=geometry, region_sig="overview", menu=menu, prompt="overview"),
             f"The whole mesh: {summary_words}", "The labelled areas:"]
    for r in regions:
        lines.append(f"- {r.label} ({r.kind}): {r.facts[0] if r.facts else ''}")
    for h in holes:
        what = "slit" if getattr(h, "kind", "hole") == "slit" else "hole"
        lines.append(f"- {h.label} ({what}): {h.across_mm:.1f} mm across, rings {h.state}, {h.trias_near} triangles "
                     "near it")
    lines.append("The user's notes about the mesh: " + (notes.strip() if notes and notes.strip() else "(none)"))
    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}, *[_image(v) for v in views if v]]
    messages = [{"role": "system", "content": prompt_text("overview")}, {"role": "user", "content": content}]
    try:
        r = await (call or _default_call())(messages=messages, tools=[PLAN_SCHEMA], job_id=job_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the overview call failed: %s", exc)
        r = None
    source = usage.add(r, messages)
    raw, _text = _answer(r, "plan")
    if not isinstance(raw, dict):
        return Plan([], [], "", "failed")
    known = {x.label for x in regions} | {h.label for h in holes}
    probs = []
    for p in raw.get("problems") or []:
        if isinstance(p, dict):
            probs.append({"kind": str(p.get("kind", "other")),
                          "labels": [str(x) for x in (p.get("labels") or []) if str(x) in known],
                          "what": " ".join(str(p.get("what", "")).split())[:300]})
    order = [str(x) for x in (raw.get("order") or []) if str(x) in {x.label for x in regions}]
    order = list(dict.fromkeys(order))
    return Plan(probs, order, " ".join(str(raw.get("summary", "")).split())[:600], source)
