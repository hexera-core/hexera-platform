# Responsibility: AILOOP-3 and AILOOP-4 - ask the vision model what to do with one flagged region (verdict, tool, arguments, box, reason), and, after an edit, whether the area looks better; validate every answer and fall back to a code choice when it is unusable.
# Owns: the decide/judge prompts' assembly (prompts/shell_ai_loop/*.txt), the function schemas built from the region tool menu, the key line that names geometry, region, tool list and prompt versions, the answer's validation and the code fallback.
# Boundaries: calls the model ONLY through the product's visual reviewer route (contracts/model_inference.call_reviewer_with_tools), so the installed router's decision cache (contracts/decision_cache) records and replays every round; never raises - a model that is down or answers nonsense gives the fallback.
# Collaborates with: engines/shell_ai_loop (drives it), engines/shell_ai_find (the facts), engines/shell_ai_pictures (the pictures), engines/gmsh/shell_region_tools (REGION_TOOLS, the menu).
"""AILOOP-3 / AILOOP-4: THE MODEL'S CHOICE AND ITS SECOND LOOK.

decide(): one call per region. The model sees the close-up (mesh | CAD), the wider view, the finder's facts, the
tool menu (from REGION_TOOLS), the user's notes and what was already tried here, and answers by calling `decide`:
    verdict ok | fix, tool, args, box (optional rectangle to redo instead of the flagged area), reason, sure
An answer that is invalid (unknown tool, argument out of range, box that does not fit) or not sure, and a model
that does not answer, give the code's own choice: remesh_rows for a four-sided area, else remesh_free.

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
    return (_PROMPTS / f"{name}.txt").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ the menu
def _arg_line(name: str, spec: dict) -> str:
    bits = [str(spec.get("type", ""))]
    if "range" in spec:
        bits.append(f"range {spec['range']}")
    if "default" in spec:
        bits.append(f"default {spec['default']}")
    return f"    - {name} ({', '.join(b for b in bits if b)}): {spec.get('about', '')}"


def menu_text(menu: dict) -> str:
    """REGION_TOOLS as the prompt shows it. The area is chosen by the box (or the flagged area), and a hole by its
    label, so neither appears as a raw argument."""
    lines = []
    for name in sorted(menu):
        spec = menu[name]
        lines.append(f"- {name}: {spec.get('description', '')}")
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
            else:
                props.setdefault(arg, {**_json_type(a.get("type", "")), "description": str(a.get("about", ""))})
    return {"type": "function", "function": {
        "name": "decide",
        "description": "Your decision for this area: leave it (ok) or redo it with one tool.",
        "parameters": {"type": "object", "properties": {
            "verdict": {"type": "string", "enum": ["ok", "fix"]},
            "tool": {"type": "string", "enum": sorted(menu)},
            "args": {"type": "object", "properties": props,
                     "description": "the tool's own arguments (leave out any you want at its default)"},
            "box": {"type": "object", "description": "optional: the rectangle on the surface to redo instead of "
                                                     "the flagged area",
                    "properties": {"centre_xyz": _VEC3, "u_dir": _VEC3,
                                   "half_u_mm": {"type": "number"}, "half_v_mm": {"type": "number"}}},
            "reason": {"type": "string", "description": "one plain sentence"},
            "sure": {"type": "boolean"}},
            "required": ["verdict", "reason", "sure"]}}}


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

    def add(self, r: Any) -> str:
        """Count one round; returns its source: model | record | failed."""
        if r is None or not getattr(r, "ok", False):
            self.failed += 1
            return "failed"
        prov = getattr(r, "provider", None)
        if prov is not None and int(getattr(prov, "attempts", 0) or 0) == 0 and not (r.input_tokens or r.output_tokens):
            self.replayed += 1
            return "record"
        self.asked += 1
        self.input_tokens += int(r.input_tokens or 0)
        self.cached_input_tokens += int(r.cached_input_tokens or 0)
        self.output_tokens += int(r.output_tokens or 0)
        return "model"

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Decision:
    verdict: str                     # ok | fix
    tool: str
    args: dict
    box: dict | None
    reason: str
    source: str                      # model | record | fallback
    sure: bool = True
    problems: list[str] = field(default_factory=list)
    raw: str = ""

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "tool": self.tool, "args": self.args, "box": self.box,
                "reason": self.reason, "source": self.source, "sure": self.sure, "problems": self.problems,
                "raw": self.raw[:2000]}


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


def validate(raw: dict, menu: dict, region, hole_labels: set[str]) -> tuple[dict, list[str]]:
    """The answer cleaned: {verdict, tool, args, box, reason, sure}, and every problem found (empty: usable)."""
    problems: list[str] = []
    verdict = str(raw.get("verdict", "")).strip().lower()
    if verdict not in ("ok", "fix"):
        problems.append(f"verdict {verdict!r} is not ok or fix")
    reason = " ".join(str(raw.get("reason", "")).split())[:400]
    sure = raw.get("sure")
    sure = bool(sure) if isinstance(sure, bool) else True
    out = {"verdict": verdict, "tool": "", "args": {}, "box": None, "reason": reason, "sure": sure}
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
                    close_png: bytes, context_png: bytes, menu: dict, geometry: str) -> list[dict]:
    system = prompt_text("decide").replace("{tools}", menu_text(menu))
    lines = [key_line(geometry=geometry, region_sig=region.signature, menu=menu, prompt="decide"),
             f"The whole mesh: {summary_words}",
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
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def _default_call() -> Call:
    from meshpipeline.contracts import model_inference as llm_router
    return llm_router.call_reviewer_with_tools


async def decide(*, region, summary_words: str, holes: list, notes: str, history: list[dict], close_png: bytes,
                 context_png: bytes, menu: dict, geometry: str, usage: Usage, job_id: str = "", user_id: str = "",
                 call: Call | None = None) -> Decision:
    """AILOOP-3: the model's decision for one region, validated; the code fallback when it is not usable."""
    messages = decide_messages(region=region, summary_words=summary_words, holes=holes, notes=notes,
                               history=history, close_png=close_png, context_png=context_png, menu=menu,
                               geometry=geometry)
    try:
        r = await (call or _default_call())(messages=messages, tools=[decide_schema(menu)], job_id=job_id,
                                            user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - the model being down is never fatal
        logger.warning("shell AI loop: the decide call failed: %s", exc)
        r = None
    source = usage.add(r)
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
    if not clean["sure"]:
        d = fallback(region, "the model was not sure (" + clean["reason"] + ")")
        d.raw = text
        return d
    return Decision(verdict=clean["verdict"], tool=clean["tool"], args=clean["args"], box=clean["box"],
                    reason=clean["reason"], source=source, sure=True, raw=text)


async def judge(*, before_after_png: bytes, figures_before: dict, figures_after: dict, notes: str, region_sig: str,
                geometry: str, menu: dict, usage: Usage, tool: str, job_id: str = "", user_id: str = "",
                call: Call | None = None) -> Judgement:
    """AILOOP-4: the second look. No usable answer is "worse" (the edit is undone)."""
    text = "\n".join([
        key_line(geometry=geometry, region_sig=region_sig, menu=menu, prompt="judge"),
        f"The tool used: {tool}.",
        "Measured in the redone area and the ring round it, before -> after: "
        + "; ".join(f"{k} {figures_before.get(k)} -> {figures_after.get(k)}" for k in sorted(figures_before)),
        "The user's notes about the mesh: " + (notes.strip() if notes and notes.strip() else "(none)")])
    content: list[dict] = [{"type": "text", "text": text}]
    if before_after_png:
        content.append(_image(before_after_png))
    messages = [{"role": "system", "content": prompt_text("judge")}, {"role": "user", "content": content}]
    try:
        r = await (call or _default_call())(messages=messages, tools=[JUDGE_SCHEMA], job_id=job_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the judge call failed: %s", exc)
        r = None
    source = usage.add(r)
    raw, _text = _answer(r, "judge")
    v = str((raw or {}).get("verdict", "")).strip().lower()
    if v not in ("better", "same", "worse"):
        return Judgement("worse", "no usable second look, so the edit is not kept", "failed")
    return Judgement(v, " ".join(str((raw or {}).get("reason", "")).split())[:400], source)
