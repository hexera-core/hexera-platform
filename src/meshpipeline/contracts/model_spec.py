# Responsibility: THE MODEL SPEC (NOTE-spec1..4): one structured, editable description of the model the user wants -
# per body shell / solid / hex / left out with its thickness, material, element order and size, per face sizes, the
# connections, constraints, loads and analyses - built by the intake from the user's words and clicks, shown on the
# "Your model" panel, and obeyed by every route. Its shape, its checks, the user's edits on top, the plain rows the
# panel draws and the lines saying what each solver deck will carry.
# Boundaries: pure over plain data (no model, no store, no engine). A value nobody said is None: the route decides it
# as it always did (NOTE-9). Nothing here drops an ask silently: what cannot be kept lands in `said` with why.
# Collaborates with: agents/intake/model_spec_reader.py (fills it from words), application/model_spec.py (stores it,
# applies the edits, serves the panel, hands it to the run), engines/fea_driver.py, engines/shell_run.py and
# engines/body_treatment.py (obey it), the Nastran deck writer (connections, constraints, loads, analysis).
"""THE MODEL SPEC.

    {"version": 1,
     "analysis": ["modal", "static"],
     "bodies": {"Part_1": {"name": "Bottom plate", "treatment": "shell" | "solid" | "solid_hex" | "leave_out" | None,
                           "thickness_mm": None | n, "material": "aluminium" | ... | None,
                           "element_order": 1 | 2 | None, "size_mm": None | n}},
     "faces": {"Part_1_Face_3": {"size_mm": n, "role": "..."}},
     "shell_elements": "quads" | "triangles" | None,
     "connections": [{"kind": "bolt" | "bonded" | "contact", "between": ["Part_1", "Part_2"], "at": "holes" | [...],
                      "element": "CBUSH" | "RBE2" | ..., "stiffness": None | {...}}],
     "constraints": [{"kind": "spc", "at": "bolts_of:<feature>" | "<face id>" | "central_node_of:<feature>",
                      "dofs": "123456", "via": "rbe2" | None}],
     "loads": [{"kind": "grav", "g": 1.0, "axes": ["x", "y", "z"], "separate_subcases": True}],
     "options": {"modes": 20, "freq_max_hz": 2000.0},      # the ACTIONS registry's generic kinds (NOTE-spec5)
     "places": {"Feature_7": {"name": "12 holes, 6.6 mm across", "part": "Part_1", "ring": True, ...}},
     "said": [{"text": "...", "applied_as": "...", "status": "applied" | "next_best" | "not_possible", "why": "..."}],
     "question": ""}

`said` records every ask in the user's words and what became of it (NOTE-spec2): nothing is dropped unsaid.
`question` is the one short question the intake still has, in plain words ("" when none).
"""
from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

#: the rules this module is the code of (docs/RULES.md, NOTE family)
RULE_SPEC = "NOTE-spec1"        # one spec from words and clicks, shown and editable, obeyed by every route
RULE_SAID = "NOTE-spec2"        # every ask recorded with what became of it; nothing said, nothing changes
RULE_EDITS = "NOTE-spec3"       # the user's edits on the panel win over the reading, until newer words say otherwise
RULE_ROWS = "NOTE-spec5"        # requirement rows (said, set, proposed; next best or not possible, with why); ACTIONS
RULE_BRIEF = "NOTE-spec6"       # anything the user gives, read by the model into open rows quoting their words

VERSION = 1
#: the file every run's workspace gets (the deck writer reads it beside the mesh)
FILE = "model_spec.json"

TREATMENTS = ("shell", "solid", "solid_hex", "leave_out")
ANALYSES = ("modal", "static", "buckling", "frequency_response", "random", "thermal")
CONNECTION_KINDS = ("bolt", "bonded", "contact")
ELEMENTS = ("CBUSH", "RBE2", "RBE3", "CBAR", "CBEAM", "CELAS", "MPC", "CONTACT")
CONSTRAINT_KINDS = ("spc", "fixed", "pinned", "symmetry")
LOAD_KINDS = ("grav", "force", "pressure", "moment", "temperature")
SHELL_ELEMENTS = ("quads", "triangles")
STATUSES = ("applied", "next_best", "not_possible")
AXES = ("x", "y", "z")
BODY_KEYS = ("name", "treatment", "thickness_mm", "material", "element_order", "size_mm")
#: a size or thickness is believable from a micron to ten metres
MIN_MM, MAX_MM = 1e-3, 10_000.0
MAX_SAID = 60
MAX_TEXT = 400

#: the panel's plain words
TREATMENT_WORDS = {"shell": "Shell", "solid": "Solid", "solid_hex": "Solid (hex)", "leave_out": "Left out", None: "Auto"}
ANALYSIS_WORDS = {"modal": "Modal", "static": "Static", "buckling": "Buckling",
                  "frequency_response": "Frequency response", "random": "Random vibration", "thermal": "Thermal"}
MATERIAL_WORDS = {"aluminium": "Aluminium", "steel": "Steel", "stainless_steel": "Stainless steel",
                  "titanium": "Titanium", "copper": "Copper", "cfrp": "Carbon fibre", "plastic": "Plastic"}
#: what each analysis becomes in a Nastran deck (said on the panel; the deck writer writes it)
SOL = {"modal": "SOL 103", "static": "SOL 101", "buckling": "SOL 105", "frequency_response": "SOL 111",
       "random": "SOL 111 + RANDPS", "thermal": "SOL 153"}

# #
# WHAT THE SOLVER FILE REALLY CARRIES (NOTE-spec11): a piece of the model that lives only in the deck (the bolts, the
# supports, the loads, the analysis, the materials) is "applied" only when the deck writer writes it into the file the
# user downloads. Until then its row says plainly that it is not in the file, and no sentence says the file joins the
# bodies. One set below is the truth for the card, the reader and the result alike.
# #

RULE_IN_FILE = "NOTE-spec11"
#: the deck pieces a spec can ask for, as the card names them
DECK_PIECES = ("bolts", "contact", "supports", "gravity", "forces", "loads", "analysis", "materials")
#: the pieces the model route's deck writer (engines/model_route, model_deck) writes into the delivered file today -
#: for a model it builds (builds_model): forces and contact are not written yet
DECK_WRITTEN: frozenset[str] = frozenset({"bolts", "supports", "gravity", "analysis", "materials"})
#: why a written piece is not in this model's file: the model route builds only a model with bolts, supports, loads or
#: a hex body (builds_model); a plain shell or solid run delivers the mesh
NOT_BUILT_WHY = ("not in the solver file: the analysis model is written when your model has bolts, supports or a "
                 "load - the file holds the mesh only")
#: why a piece is not in the file yet, in plain words (the card's "Not possible yet" reason)
NOT_IN_FILE = {
    "bolts": "not in the solver file yet - it holds the mesh only, so these parts are not joined in it",
    "contact": "not in the solver file yet - it holds the mesh only, so these parts are not joined in it",
    "supports": "not in the solver file yet - it holds the mesh only; add the supports before you solve",
    "gravity": "not in the solver file yet - it holds the mesh only; add the load before you solve",
    "forces": "not in the solver file yet - it holds the mesh only; add the load before you solve",
    "loads": "not in the solver file yet - it holds the mesh only; add the load before you solve",
    "analysis": "not in the solver file yet - it holds the mesh only; add the solution cards before you solve",
    "materials": "not in the solver file yet - each part names a material number for you to fill in",
}
#: what each piece is called in a sentence
PIECE_WORDS = {"bolts": "the bolts", "contact": "the contact", "supports": "the supports", "gravity": "the gravity load",
               "forces": "the forces", "loads": "the loads", "analysis": "the analysis", "materials": "the materials"}


def builds_model(spec: Mapping | None) -> bool:
    """Whether the run builds the analysis model (engines/model_route.wanted): a connection, a support, a load or a hex
    body asked - only then are the deck's pieces written."""
    if not isinstance(spec, Mapping):
        return False
    return bool(spec.get("connections") or spec.get("constraints") or spec.get("loads")
                or "solid_hex" in treatments(spec).values())


def in_file(piece: str | None, spec: Mapping | None = None) -> bool:
    """Whether the delivered solver file carries this deck piece (NOTE-spec11): one the writer writes, in a model the
    run builds (`spec` given; without it, only whether the writer writes it). None (not a deck piece) is True."""
    if piece is None:
        return True
    return piece in DECK_WRITTEN and (spec is None or builds_model(spec))


def pieces_of(path: str, value: Any = None) -> list[str]:
    """The deck pieces one setting asks for ("connections" with a bolt -> bolts; "loads" with gravity -> gravity;
    "options.modes" -> analysis; "bodies.<id>.material" -> materials). A bonded join is a mesh tie, not a deck piece."""
    p = _path(path)
    if not p:
        return []
    rows = value if isinstance(value, list) else [value] if isinstance(value, Mapping) else []
    if p[0] == "connections":
        kinds = {str(r.get("kind")) for r in rows if isinstance(r, Mapping)} if len(p) == 1 else {"bolt"}
        return [x for k, x in (("bolt", "bolts"), ("contact", "contact")) if k in kinds]
    if p[0] == "constraints":
        return ["supports"] if (rows or len(p) > 1) else []
    if p[0] == "loads":
        kinds = {str(r.get("kind")) for r in rows if isinstance(r, Mapping)}
        return sorted({"gravity" if k == "grav" else "forces" if k == "force" else "loads" for k in kinds}) or (
            ["loads"] if len(p) > 1 else [])
    if p[0] == "analysis":
        return ["analysis"] if value else []
    if p[0] == "options" and len(p) == 2 and p[1] in ("modes", "freq_max_hz"):
        return ["analysis"]
    if p[0] == "bodies" and len(p) == 3 and p[2] == "material" and value not in (None, ""):
        return ["materials"]
    return []


def asked_of_file(path: str, value: Any, spec: Mapping | None) -> list[str]:
    """pieces_of, read against the model (NOTE-spec11b, 11 Dec): naming the analysis alone ("mesh this for stress") in
    a model the run does not build asks for a mesh made for that analysis, not for solver cards - so it asks nothing
    of the file and its row is applied. Only while the writer does write the analysis for a model it builds: when it
    writes none, NOTE-spec11's plain reason stands. Modes, loads, supports and bolts still ask for the file."""
    if _path(path) == ["analysis"] and "analysis" in DECK_WRITTEN and not builds_model(spec):
        return []
    return pieces_of(path, value)


def not_in_file(pieces: Iterable[str], spec: Mapping | None = None) -> str:
    """The plain reason a row is not in the file yet ("" when every piece is written)."""
    missing = [x for x in pieces if not in_file(x, spec)]
    if not missing:
        return ""
    return NOT_IN_FILE[missing[0]] if missing[0] not in DECK_WRITTEN else NOT_BUILT_WHY


def empty() -> dict:
    """A spec nobody has said anything into: every route runs exactly as before (NOTE-9)."""
    return {"version": VERSION, "analysis": [], "bodies": {}, "faces": {}, "shell_elements": None,
            "connections": [], "constraints": [], "loads": [], "options": {}, "said": [], "question": ""}


# #
# THE ACTIONS (NOTE-spec5): every kind of requirement the model knows, in one place - the words that ask for it (the
# reader's hint), the spec field it sets, what reads that field downstream, and how its row and its deck line read.
# A new kind of requirement is one entry here; an entry with a `hint` and an `options.<key>` field needs nothing else:
# the reader reads it, the spec keeps it, the card shows it, the deck writer gets it in model_spec.json.
# #

def _whole(lo: int, hi: int):
    def check(v: Any) -> int | None:
        try:
            x = int(float(v))
        except (TypeError, ValueError):
            return None
        return x if lo <= x <= hi else None
    return check


def _hz(v: Any) -> float | None:
    return _num(v, 1e-3, 1e7)


ACTIONS: dict[str, dict[str, Any]] = {
    # the built-in kinds: the reader's own branches read them (agents/intake/model_spec_reader.rules_read)
    "treatment": {"field": "bodies.<id>.treatment", "target": "body", "hint": None,
                  "hook": "engines/body_treatment.run (shell route), fea_driver.mesh_as_of (route choice)"},
    "material": {"field": "bodies.<id>.material", "target": "body", "hint": None, "hook": "deck writer: MAT1"},
    "thickness": {"field": "bodies.<id>.thickness_mm", "target": "body", "hint": None,
                  "hook": "engines/body_treatment.apply_thickness (shell wall)"},
    "element_order": {"field": "bodies.<id>.element_order", "target": "body", "hint": None,
                      "hook": "engines/body_treatment (said as the next best where not built)"},
    "size": {"field": "bodies.<id>.size_mm | faces.<id>.size_mm", "target": "body | face", "hint": None,
             "hook": "engines/fea_driver.spec_sizes (FEA part sizes)"},
    "shell_elements": {"field": "shell_elements", "target": "model", "hint": None,
                       "hook": "pipeline_run -> fea_shell_elements (shell mesher)"},
    "connections": {"field": "connections", "target": "model", "hint": None, "hook": "deck writer: CBUSH / RBE2 / MPC"},
    "constraints": {"field": "constraints", "target": "feature | body | face", "hint": None,
                    "hook": "deck writer: SPC (+ RBE2 to a centre node)"},
    "loads": {"field": "loads", "target": "model", "hint": None, "hook": "deck writer: GRAV / FORCE + subcases"},
    "analysis": {"field": "analysis", "target": "model", "hint": None, "hook": "deck writer: SOL + case control"},
    # kinds read generically from their hint (one entry each, nothing else to wire)
    "modes": {"field": "options.modes", "target": "model",
              "hint": r"\b(?:first|lowest)\s+(\d{1,4})\s+(?:eigen)?(?:modes?|frequencies)\b|\b(\d{1,4})\s+(?:eigen)?modes\b",
              "check": _whole(1, 10_000), "hook": "deck writer: EIGRL ND",
              "row": lambda v: f"First {v} modes", "deck": lambda v: f"EIGRL: the first {v} modes",
              "said": lambda v: f"first {v} modes"},
    "freq_max_hz": {"field": "options.freq_max_hz", "target": "model",
                    "hint": r"\b(?:up to|below|under|to|max(?:imum)?(?: of)?)\s*(\d+(?:\.\d+)?)\s*hz\b",
                    "check": _hz, "hook": "deck writer: EIGRL V2",
                    "row": lambda v: f"Modes up to {v:g} Hz", "deck": lambda v: f"EIGRL: modes up to {v:g} Hz",
                    "said": lambda v: f"modes up to {v:g} Hz"},
    # mesh asks (NOTE-spec6): the run's mesh requirements take them where the notes' own reading left them unset
    # (engines/mesh_requirements.with_spec, called by engines/meshing_standard.decide_and_base on every route)
    "global_size_mm": {"field": "options.global_size_mm", "target": "model",
                       "hint": r"\b(?:mesh|element)\s+size\b[^.;\d]{0,40}?(\d+(?:\.\d+)?)\s*mm\b|(\d+(?:\.\d+)?)\s*mm\b"
                               r"[^.;\d]{0,24}\b(?:elsewhere|everywhere|overall|globally)\b|\b(?:elsewhere|everywhere|"
                               r"overall|globally)\b[^.;\d]{0,24}?(\d+(?:\.\d+)?)\s*mm\b"
                               # NOTE-46: "5 mm on the whole part", "the entire model at 3 mm" (never "this whole part":
                               # with a pick, that is the picked body's size - NOTE-43)
                               r"|(\d+(?:\.\d+)?)\s*mm\b[^.;\d]{0,24}\b(?:the|all of the)\s+(?:whole|entire)\s+"
                               r"(?:part|model|mesh|assembly|thing)\b|\b(?:the|all of the)\s+(?:whole|entire)\s+"
                               r"(?:part|model|mesh|assembly|thing)\b[^.;\d]{0,24}?(\d+(?:\.\d+)?)\s*mm\b",
                       "check": lambda v: _num(v), "hook": "engines/mesh_requirements.with_spec -> sizes.global_mm",
                       "row": lambda v: f"Elements about {v:g} mm", "deck": lambda v: f"mesh: elements about {v:g} mm",
                       "said": lambda v: f"elements about {v:g} mm"},
    "wall_elements": {"field": "options.wall_elements", "target": "model",
                      "hint": r"(\d{1,2})\s+(?:\w+\s+)?elements?\s+(?:through|across)\s+(?:the\s+|each\s+|every\s+|its\s+)?"
                              r"(?:\w+\s+)?(?:walls?|thickness)\b",
                      "check": _whole(1, 20), "hook": "engines/mesh_requirements.with_spec -> control wall_elements",
                      "row": lambda v: f"At least {v} elements through the thickness",
                      "deck": lambda v: f"mesh: at least {v} elements through each wall",
                      "said": lambda v: f"at least {v} elements through the thickness"},
    "elements_across": {"field": "options.elements_across", "target": "feature",
                        "hint": r"(\d{1,2})\s+(?:\w+\s+)?elements?\s+across\s+(?:the\s+|each\s+|every\s+)?"
                                r"(?!(?:\w+\s+)?(?:walls?|thickness)\b)",
                        "check": _whole(1, 50), "hook": "model_spec.json only (no mesher lane for one feature yet)",
                        "row": lambda v: f"At least {v} elements across the named feature",
                        "deck": lambda v: f"mesh: at least {v} elements across the named feature (asked)",
                        "said": lambda v: f"at least {v} elements across (kept; no per-feature count in the mesher yet)"},
    "cells_across": {"field": "options.cells_across", "target": "model",
                     "hint": r"(\d{1,3})\s+cells?\s+across\b",
                     "check": _whole(4, 200), "hook": "engines/mesh_requirements.with_spec -> control cells_across",
                     "row": lambda v: f"{v} cells across the passage", "deck": lambda v: f"mesh: {v} cells across",
                     "said": lambda v: f"{v} cells across the passage"},
    "layers": {"field": "options.layers", "target": "model",
               "hint": r"(\d{1,2})\s+(?:boundary|prism|inflation)[- ]?layers?\b|\b(?:boundary|prism|inflation)[- ]?"
                       r"layers?\s*[:=]?\s*(\d{1,2})\b(?!\s*(?:\.\d|mm|um|µm))",
               "check": _whole(1, 60), "hook": "engines/mesh_requirements.with_spec -> layers.count",
               "row": lambda v: f"{v} boundary layers", "deck": lambda v: f"mesh: {v} boundary layers",
               "said": lambda v: f"{v} boundary layers"},
    "first_layer_mm": {"field": "options.first_layer_mm", "target": "model",
                       "hint": r"\bfirst\s+(?:cell|layer)(?:\s+(?:height|thickness))?\s*(?:of|=|:|at)?\s*(?:around|about|"
                               r"~|approx\.?|roughly)?\s*(\d+(?:\.\d+)?)\s*mm\b",
                       "check": lambda v: _num(v, 1e-5, 100.0),
                       "hook": "engines/mesh_requirements.with_spec -> layers.first_mm",
                       "row": lambda v: f"First layer {v:g} mm", "deck": lambda v: f"mesh: first layer {v:g} mm",
                       "said": lambda v: f"first layer {v:g} mm"},
}
#: the generic kinds: option key -> its action
OPTION_ACTIONS = {a["field"].split(".", 1)[1]: (k, a) for k, a in ACTIONS.items()
                  if str(a.get("field", "")).startswith("options.")}


def read_options(ask: str) -> list[tuple[str, Any, str]]:
    """The generic kinds one ask states: (option key, value, words for its said row) each (NOTE-spec5)."""
    out = []
    low = str(ask or "").lower()
    for key, (_name, a) in OPTION_ACTIONS.items():
        m = re.search(a["hint"], low) if a.get("hint") else None
        if not m:
            continue
        raw = next((g for g in m.groups() if g is not None), None)
        v = a["check"](raw)
        if v is not None:
            out.append((key, v, a["said"](v)))
    return out


def _options(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        return {}
    out = {}
    for k, v in raw.items():
        got = OPTION_ACTIONS.get(str(k))
        if got is not None and got[1]["check"](v) is not None:
            out[str(k)] = got[1]["check"](v)
    return out


# #
# checking a spec from anywhere (a model's answer, a stored file, an edit)
# #

def _num(v: Any, lo: float = MIN_MM, hi: float = MAX_MM) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 6) if math.isfinite(x) and lo <= x <= hi else None


def _text(v: Any, n: int = MAX_TEXT) -> str:
    return " ".join(str(v or "").split())[:n]


def _pick(v: Any, allowed: Iterable[str]) -> str | None:
    t = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
    return t if t in allowed else None


_MATERIAL_ALIASES = {"aluminum": "aluminium", "al": "aluminium", "alu": "aluminium", "steel": "steel",
                     "stainless": "stainless_steel", "titanium": "titanium", "ti": "titanium", "copper": "copper",
                     "carbon_fibre": "cfrp", "carbon_fiber": "cfrp", "cfrp": "cfrp", "plastic": "plastic"}


def material_of(v: Any) -> str | None:
    """A material as the spec keeps it: one of MATERIAL_WORDS' keys, an alloy kept as its family ("Al 7075" ->
    aluminium), or the user's own short word when it is none of those; None for nothing."""
    t = _text(v, 60).lower()
    if not t:
        return None
    k = t.replace(" ", "_").replace("-", "_")
    if k in MATERIAL_WORDS:
        return k
    for word, kept in _MATERIAL_ALIASES.items():
        if re.search(rf"(?<![a-z]){re.escape(word.replace('_', ' '))}(?![a-z])", t.replace("_", " ")):
            return kept
    if re.search(r"\b(?:20|50|60|70)\d\d\b", t):          # 2024, 6061, 7075: aluminium alloys
        return "aluminium"
    return t


def _body(raw: Any) -> dict:
    r = raw if isinstance(raw, Mapping) else {}
    order = r.get("element_order")
    try:
        order = int(order) if order is not None else None
    except (TypeError, ValueError):
        order = None
    return {"name": _text(r.get("name"), 120), "treatment": _pick(r.get("treatment"), TREATMENTS),
            "thickness_mm": _num(r.get("thickness_mm")), "material": material_of(r.get("material")),
            "element_order": order if order in (1, 2) else None, "size_mm": _num(r.get("size_mm"))}


def _axes(v: Any) -> list[str]:
    if isinstance(v, str):
        v = re.findall(r"[xyz]", v.lower())
    return [a for a in AXES if a in {str(x).strip().lower() for x in (v or [])}]


def _at(v: Any) -> str | list[str]:
    if isinstance(v, (list, tuple)):
        return [_text(x, 80) for x in v if _text(x, 80)][:200]
    return _text(v, 160) or "holes"


def _connection(raw: Any, bodies: set[str] | None) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    kind = _pick(raw.get("kind"), CONNECTION_KINDS)
    between = [str(b) for b in raw.get("between") or [] if str(b)]
    if bodies is not None:
        between = [b for b in between if b in bodies]
    if not kind or len(between) < 2:
        return None
    el = str(raw.get("element") or "").strip().upper() or None
    stiff = raw.get("stiffness")
    return {"kind": kind, "between": between[:2], "at": _at(raw.get("at")),
            "element": el if el in ELEMENTS else ("CBUSH" if kind == "bolt" else None),
            "stiffness": dict(stiff) if isinstance(stiff, Mapping) and stiff else None}


def _dofs(v: Any) -> str:
    d = "".join(sorted({c for c in str(v if v is not None else "123456") if c in "123456"}))
    return d or "123456"


def _constraint(raw: Any) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    kind = _pick(raw.get("kind"), CONSTRAINT_KINDS) or "spc"
    at = _text(raw.get("at"), 200)
    if not at:
        return None
    via = _pick(raw.get("via"), ("rbe2", "rbe3"))
    return {"kind": kind, "at": at, "dofs": _dofs(raw.get("dofs")), "via": via}


def _load(raw: Any) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    kind = _pick(raw.get("kind"), LOAD_KINDS)
    if not kind:
        return None
    out: dict[str, Any] = {"kind": kind}
    if kind == "grav":
        out.update(g=_num(raw.get("g", 1.0), 1e-6, 1e4) or 1.0, axes=_axes(raw.get("axes")) or list(AXES),
                   separate_subcases=bool(raw.get("separate_subcases", True)))
    else:
        for k in ("value", "at", "direction", "unit"):
            if raw.get(k) not in (None, ""):
                out[k] = raw[k] if not isinstance(raw[k], str) else _text(raw[k], 120)
    return out


def _said(raw: Any) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    text = _text(raw.get("text"))
    if not text:
        return None
    status = _pick(raw.get("status"), STATUSES) or "applied"
    return {"text": text, "applied_as": _text(raw.get("applied_as")), "status": status, "why": _text(raw.get("why"))}


def clean(raw: Any, *, bodies: Iterable[str] | None = None, faces: Iterable[str] | None = None) -> dict:
    """A spec checked field by field: unknown keys and values outside their lists go; a size is a believable length;
    `bodies` / `faces` (the ids the geometry has, when known) keep only rows about real bodies and faces - each one
    dropped for that reason is told in `said` (NOTE-spec2), never silently. Never raises."""
    r = raw if isinstance(raw, Mapping) else {}
    known_b = set(bodies) if bodies is not None else None
    known_f = set(faces) if faces is not None else None
    out = empty()
    dropped: list[str] = []
    out["analysis"] = [a for a in ANALYSES if a in {_pick(x, ANALYSES) for x in r.get("analysis") or []}]
    for bid, b in (r.get("bodies") or {}).items() if isinstance(r.get("bodies"), Mapping) else ():
        if known_b is not None and str(bid) not in known_b:
            dropped.append(str(bid))
            continue
        out["bodies"][str(bid)] = _body(b)
    for fid, f in (r.get("faces") or {}).items() if isinstance(r.get("faces"), Mapping) else ():
        if known_f is not None and str(fid) not in known_f:
            dropped.append(str(fid))
            continue
        size = _num((f or {}).get("size_mm")) if isinstance(f, Mapping) else None
        role = _text((f or {}).get("role"), 80) if isinstance(f, Mapping) else ""
        if size is not None or role:
            out["faces"][str(fid)] = {"size_mm": size, "role": role}
    out["shell_elements"] = _pick(r.get("shell_elements"), SHELL_ELEMENTS)
    out["connections"] = [c for c in (_connection(x, known_b) for x in r.get("connections") or []) if c][:500]
    out["constraints"] = [c for c in (_constraint(x) for x in r.get("constraints") or []) if c][:50]
    out["loads"] = [c for c in (_load(x) for x in r.get("loads") or []) if c][:50]
    out["options"] = _options(r.get("options"))
    out["said"] = [s for s in (_said(x) for x in r.get("said") or []) if s][:MAX_SAID]
    if dropped:
        out["said"].append({"text": ", ".join(dropped[:8]), "applied_as": "", "status": "not_possible",
                            "why": "not a body or face of this model"})
    out["question"] = _text(r.get("question"), 240)
    brief = brief_rows(r.get("brief"))
    if brief:
        out["brief"] = brief
    places = _places(r.get("places"))
    if places:
        out["places"] = places
    if r.get("by") in ("rules", "model"):
        out["by"] = r["by"]
    why = _text(r.get("by_why"))
    if why:
        out["by_why"] = why             # why the model's reading did not come through (in full), in plain words
    return out


# #
# THE BRIEF (NOTE-spec6): what the user told us about their part, as open rows the model picked out - never forced into
# the typed fields. A row MAY carry settings (`set`, each a path the panel may set); the typed fields the routes act on
# are folded from those, the stressed rows last so they win. A row with no setting is still a row: noted (a fact that
# changes no mesh setting but matters to the user) or not possible yet (with why).
# #

BRIEF_KINDS = ("model", "part", "feature", "face", "general")
WEIGHTS = ("stressed", "stated", "passing")
BRIEF_STATUSES = ("applied", "next_best", "not_possible", "noted")
MAX_BRIEF = 80
#: the typed fields a brief folds into (everything else in a spec is kept as it is)
FOLDED = ("analysis", "bodies", "faces", "shell_elements", "connections", "constraints", "loads", "options")
NO_SETTING_WHY = "no setting for this in the model yet - kept with your notes"
EDITABLE_BODY = {"treatment": TREATMENTS, "material": None, "thickness_mm": float, "element_order": (1, 2),
                 "size_mm": float}


def edit_ok(path: str, value: Any) -> bool:
    """Whether one setting is one the panel (and a brief row) may set: its path names a field and its value is one
    that field takes. Pure."""
    p = _path(path)
    if not p:
        return False
    if p[0] == "bodies" and len(p) == 3 and p[2] in EDITABLE_BODY:
        allowed = EDITABLE_BODY[p[2]]
        if value is None:
            return True
        if allowed is float:
            return _num(value) is not None
        if allowed is None:
            return bool(str(value).strip())
        return isinstance(allowed, tuple) and value in allowed
    if p[0] == "faces" and len(p) in (2, 3):
        return True
    if p[0] in ("analysis", "loads", "connections", "constraints") and len(p) <= 3:
        return True
    if p[0] == "options" and len(p) == 2 and p[1] in OPTION_ACTIONS:
        return value is None or OPTION_ACTIONS[p[1]][1]["check"](value) is not None
    if p[0] == "brief" and len(p) == 2:
        return value is None
    return p[0] == "shell_elements" and len(p) == 1 and value in (None, *SHELL_ELEMENTS)


#: NOTE-37: why a row only part of whose settings were kept is the next best, never "applied"
PART_SET_WHY = "only part of it is a setting the model takes - the rest is kept with your notes"


def _brief_row(raw: Any, k: int) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    point, quote = _text(raw.get("point"), 200), _text(raw.get("quote"), MAX_TEXT)
    if not point or not quote:
        return None                 # a row says what and where it came from, or it is no row
    about: Mapping = raw["about"] if isinstance(raw.get("about"), Mapping) else {}
    kind = _pick(about.get("kind"), BRIEF_KINDS) or "model"
    ids = [str(i) for i in about.get("ids") or [] if str(i).strip()][:40] if kind in ("part", "feature", "face") else []
    sets = [{"path": str(s["path"]), "value": copy.deepcopy(s.get("value"))}
            for s in raw.get("set") or [] if isinstance(s, Mapping) and s.get("path")
            and edit_ok(str(s["path"]), s.get("value")) and not str(s["path"]).startswith("brief")][:20]
    status = _pick(raw.get("status"), BRIEF_STATUSES) or "noted"
    why = _text(raw.get("why"))
    asked = [s for s in raw.get("set") or [] if isinstance(s, Mapping) and s.get("path")]
    if status == "applied" and sets and len(sets) < len(asked):
        # NOTE-37: a row some of whose settings are not ones the model takes is never said as applied whole
        status, why = "next_best", why or PART_SET_WHY
    return {"id": _text(raw.get("id"), 12) or f"B{k + 1}", "about": {"kind": kind, "ids": ids,
                                                                     "name": _text(about.get("name"), 120)},
            "point": point, "weight": _pick(raw.get("weight"), WEIGHTS) or "stated", "quote": quote,
            "source": _text(raw.get("source"), 120), "status": status, "why": why,
            "set": sets if status in ("applied", "next_best") else [],
            # NOTE-54: a place's finer or size ask the notes reading carries out on the run (cad/part_words, the
            # owner of sizes at areas) - applied with no setting of the spec's own
            **({"carried": CARRIED_BY_NOTES} if raw.get("carried") == CARRIED_BY_NOTES and kind == "feature" and ids
               else {})}


#: NOTE-54: a brief row whose ask the notes reading carries out on the run
CARRIED_BY_NOTES = "notes"


def brief_rows(raw: Any) -> list[dict]:
    """The brief's rows checked: each says what (point) and where it came from (quote) or it goes; settings only of
    paths the panel may set; ids kept unique."""
    out: list[dict] = []
    seen: set[str] = set()
    for k, r in enumerate(raw or [] if isinstance(raw, (list, tuple)) else []):
        row = _brief_row(r, k)
        if row is None:
            continue
        while row["id"] in seen:
            row["id"] = f"B{len(seen) + k + 1}"
        seen.add(row["id"])
        out.append(row)
        if len(out) >= MAX_BRIEF:
            break
    return out


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


#: NOTE-56: a whole-mesh size said AFTER a body's size replaces it - latest said is applied
RULE_LATEST_SIZE = "NOTE-56"
_ELSE_WORDS = re.compile(r"\b(?:else|elsewhere|rest|others?|remaining|everything\s+but)\b", re.I)
LATER_WHOLE_WHY = "replaced by the size you gave the whole mesh later ({mm} mm)"


def latest_whole_size(rows: list[dict]) -> list[dict]:
    """NOTE-56: THE LATER SENTENCE WINS. A body's size from one sentence ("3 mm on the bracket") and a whole-mesh
    size from a LATER one ("use 2 mm on the whole part") were both kept, and the body's stood on both routes (the run
    holds a body's own size before the whole mesh's): the user's later words did nothing on that body. A row that sets
    the whole mesh's size (options.global_size_mm, words not "everything else") takes the body sizes of the rows before
    it off them; a row left with no setting says why ("noted", replaced). A body size said after the whole size, or
    words for "the rest", stand. Rows in the order the user said them; in place, returns them."""
    for j, later in enumerate(rows):
        whole = next((s.get("value") for s in later.get("set") or [] if isinstance(s, Mapping)
                      and s.get("path") == "options.global_size_mm" and _num(s.get("value")) is not None), None)
        if whole is None or _ELSE_WORDS.search(str(later.get("quote") or "")):
            continue
        for r in rows[:j]:
            sets = [s for s in r.get("set") or [] if isinstance(s, Mapping)]
            kept = [s for s in sets if not (_path(str(s.get("path") or ""))[:1] == ["bodies"]
                                            and _path(str(s.get("path") or ""))[2:] == ["size_mm"])]
            if len(kept) == len(sets):
                continue
            r["set"] = kept
            if not kept:
                r["status"], r["why"] = "noted", LATER_WHOLE_WHY.format(mm=f"{float(whole):g}")
                r["rule"] = RULE_LATEST_SIZE
    return rows


def fold(rows: Iterable[Mapping], *, bodies: Iterable[str] | None = None) -> dict:
    """NOTE-spec6: the typed fields the brief's settings make - lists joined (an analysis, a load, a connection, a
    constraint each once), a single field set by the row that weighs most (stressed over stated over passing; the later
    of two equal ones)."""
    spec = empty()
    rank = {w: i for i, w in enumerate(reversed(WEIGHTS))}       # passing 0, stated 1, stressed 2
    for r in sorted((r for r in rows if isinstance(r, Mapping)), key=lambda r: rank.get(str(r.get("weight")), 1)):
        for s in r.get("set") or []:
            p, v = _path(str(s.get("path") or "")), copy.deepcopy(s.get("value"))
            if p and p[0] in ("analysis", "connections", "constraints", "loads") and len(p) == 1:
                for x in v if isinstance(v, list) else [v]:
                    if x is not None and not any(_same(x, y) for y in spec[p[0]]):
                        spec[p[0]].append(x)
                continue
            set_at(spec, str(s["path"]), v)
    return clean(spec, bodies=bodies)


#: what a place (a hole group the constraints and connections point at) keeps, for the deck writer
PLACE_KEYS = ("name", "part", "count", "diameter_mm", "ring", "ring_diameter_mm", "centre_mm", "centres_mm", "faces")


def _places(raw: Any) -> dict:
    """`places`: hole group id -> its plain name, the body it is in, how many, their diameter, whether they stand on
    a circle (and its diameter), their centres (mm) and CAD faces - so a deck writer finds the bolts without the check."""
    if not isinstance(raw, Mapping):
        return {}
    out = {}
    for k, v in list(raw.items())[:200]:
        if isinstance(v, Mapping):
            out[str(k)] = {key: copy.deepcopy(v[key]) for key in PLACE_KEYS if key in v}
    return out


# #
# what it asks of a run
# #

def said_anything(spec: Mapping | None) -> bool:
    """Whether the spec asks anything of the mesh or the deck (NOTE-9: nothing said, nothing changes)."""
    if not isinstance(spec, Mapping):
        return False
    bodies = spec.get("bodies") or {}
    return bool(spec.get("analysis") or spec.get("faces") or spec.get("connections") or spec.get("constraints")
                or spec.get("loads") or spec.get("shell_elements") or spec.get("options")
                or any(any(v not in (None, "") for k, v in (b or {}).items() if k != "name") for b in bodies.values()))


def treatments(spec: Mapping | None) -> dict[str, str]:
    """Body id -> the treatment said for it (bodies with none said are left out: the route's own)."""
    return {str(k): str(v["treatment"]) for k, v in ((spec or {}).get("bodies") or {}).items()
            if isinstance(v, Mapping) and v.get("treatment") in TREATMENTS}


def mesh_as(spec: Mapping | None) -> str:
    """What kind of FEA mesh the spec asks: "shell" when any body is to be a shell (the shell route keeps the others
    solid in the same model), "solid" when bodies are said and none is a shell, "" when it says nothing of it."""
    t = set(treatments(spec).values())
    if "shell" in t:
        return "shell"
    if t & {"solid", "solid_hex"}:
        return "solid"
    return ""


def kept_solid(spec: Mapping | None) -> dict[str, str]:
    """Bodies the shell route keeps 3D (solid or solid_hex) - by id."""
    return {k: v for k, v in treatments(spec).items() if v in ("solid", "solid_hex")}


def left_out(spec: Mapping | None) -> list[str]:
    return sorted((k for k, v in treatments(spec).items() if v == "leave_out"), key=_order)


def per_body(spec: Mapping | None, key: str) -> dict[str, Any]:
    """Body id -> one field said for it (size_mm, thickness_mm, material, element_order)."""
    return {str(k): v[key] for k, v in ((spec or {}).get("bodies") or {}).items()
            if isinstance(v, Mapping) and v.get(key) not in (None, "")}


def face_sizes(spec: Mapping | None) -> dict[str, float]:
    return {str(k): float(v["size_mm"]) for k, v in ((spec or {}).get("faces") or {}).items()
            if isinstance(v, Mapping) and v.get("size_mm") is not None}


def _order(pid: str) -> tuple[int, str]:
    m = re.match(r"^Part_(\d+)$", str(pid))
    return (int(m.group(1)), "") if m else (10**9, str(pid))


# #
# the user's edits on the panel (NOTE-spec3)
# #

def _path(path: str) -> list[str]:
    return [p for p in str(path or "").split(".") if p != ""]


def set_at(spec: dict, path: str, value: Any) -> bool:
    """Set one field by its dotted path ("bodies.Part_2.treatment", "analysis", "connections.0.element",
    "faces.Part_1_Face_3.size_mm", "loads", "shell_elements"). A None value on a list row removes the row; on a body or
    face field it clears it (Auto). False when the path names nothing settable."""
    p = _path(path)
    if not p:
        return False
    top = p[0]
    if top in ("analysis", "connections", "constraints", "loads") and len(p) == 1:
        spec[top] = list(value) if isinstance(value, (list, tuple)) else []
        return True
    if top == "shell_elements" and len(p) == 1:
        spec[top] = value
        return True
    if top == "options" and len(p) == 2 and p[1] in OPTION_ACTIONS:
        opts = spec.setdefault("options", {})
        if value is None:
            opts.pop(p[1], None)
        else:
            opts[p[1]] = value
        return True
    if top in ("bodies", "faces") and len(p) in (2, 3):
        rows = spec.setdefault(top, {})
        if len(p) == 2:
            if value is None:
                return rows.pop(p[1], None) is not None
            rows[p[1]] = dict(value) if isinstance(value, Mapping) else {}
            return True
        row = rows.setdefault(p[1], {})
        row[p[2]] = value
        return True
    if top in ("connections", "constraints", "loads") and len(p) in (2, 3) and p[1].isdigit():
        rows = spec.setdefault(top, [])
        i = int(p[1])
        if i >= len(rows):
            return False
        if len(p) == 2:
            if value is None:
                rows.pop(i)
            else:
                rows[i] = dict(value) if isinstance(value, Mapping) else rows[i]
            return True
        rows[i][p[2]] = value
        return True
    return False


def get_at(spec: Mapping, path: str) -> Any:
    cur: Any = spec
    for k in _path(path):
        if isinstance(cur, Mapping):
            cur = cur.get(k)
        elif isinstance(cur, list) and k.isdigit() and int(k) < len(cur):
            cur = cur[int(k)]
        else:
            return None
    return cur


def with_edits(read: Mapping | None, edits: Iterable[Mapping], *, bodies: Iterable[str] | None = None,
               faces: Iterable[str] | None = None) -> dict:
    """NOTE-spec3: the spec the user sees - the reading of their words with each of their panel edits on top, in the
    order made, checked again as a whole. An edit that names nothing settable is skipped. A brief's row removed
    ("brief.<id>": None) takes its settings with it: the typed fields are folded again from the rows left (NOTE-spec6)."""
    spec = copy.deepcopy(dict(read or empty()))
    edits = [e for e in edits or () if isinstance(e, Mapping) and e.get("path")]
    gone = {_path(str(e["path"]))[1] for e in edits if _path(str(e["path"]))[:1] == ["brief"]
            and len(_path(str(e["path"]))) == 2 and e.get("value") is None}
    if gone and spec.get("brief"):
        spec["brief"] = [r for r in spec["brief"] if not (isinstance(r, Mapping) and r.get("id") in gone)]
        spec.update({k: v for k, v in fold(spec["brief"], bodies=bodies).items() if k in FOLDED})
    for e in edits:
        if _path(str(e["path"]))[:1] != ["brief"]:
            set_at(spec, str(e["path"]), copy.deepcopy(e.get("value")))
    return clean(spec, bodies=bodies, faces=faces)


def edits_overtaken(edits: Iterable[Mapping], before: Mapping | None, after: Mapping | None) -> list[dict]:
    """NOTE-spec3: newer words win over an older edit of the same field - the edits whose field the new reading of the
    words changed (from `before` to `after`) are dropped; the rest stand."""
    kept = []
    for e in edits or ():
        if not isinstance(e, Mapping) or not e.get("path"):
            continue
        p = str(e["path"])
        if before is not None and get_at(before, p) != get_at(after or {}, p):
            continue
        kept.append(dict(e))
    return kept


# #
# plain words: the panel's rows, and what each deck will carry
# #

def _mm(v: Any) -> str:
    x = float(v)
    return f"{x:g} mm"


def body_line(bid: str, b: Mapping) -> str:
    """'Shell · 10 mm · Aluminium · 1st order' - what one body becomes, the parts said only."""
    bits = [TREATMENT_WORDS.get(b.get("treatment"), "Auto")]
    if b.get("thickness_mm") is not None:
        bits.append(_mm(b["thickness_mm"]))
    if b.get("material"):
        bits.append(MATERIAL_WORDS.get(str(b["material"]), str(b["material"]).capitalize()))
    if b.get("element_order") in (1, 2):
        bits.append("1st order" if b["element_order"] == 1 else "2nd order")
    if b.get("size_mm") is not None:
        bits.append(f"{_mm(b['size_mm'])} elements")
    return " · ".join(bits)


def name_of(bid: str, spec: Mapping, names: Mapping[str, str] | None = None) -> str:
    """A body by its spec name, else its file name, else "part k" as the Parts list says it (NOTE-52)."""
    from meshpipeline.contracts import body_names as BN
    b = BN.name_in(bid, spec.get("bodies") or {}) or {}      # keyed "6" or "Part_6"
    own = str(b.get("name") or "") if isinstance(b, Mapping) else ""
    return own if own and not BN.is_id_said(own) else BN.said(bid, names)


def _where(at: Any, spec: Mapping, names: Mapping[str, str] | None) -> str:
    if isinstance(at, list):
        return f"{len(at)} place{'s' if len(at) != 1 else ''}"
    t = str(at or "")
    for lead, words in (("bolts_of:", "the bolts of "), ("central_node_of:", "a central node of "),
                        ("holes_of:", "the holes of ")):
        if t.startswith(lead):
            rest = t[len(lead):]
            return words + _named(rest, spec, names)
    return "the bolt holes" if t == "holes" else _named(t, spec, names)


def _named(text: str, spec: Mapping, names: Mapping[str, str] | None) -> str:
    """Body ids in a place's words read as the bodies' names."""
    return re.sub(r"\bPart_\d+\b", lambda m: name_of(m.group(0), spec, names), text)


def connection_line(c: Mapping, spec: Mapping, names: Mapping[str, str] | None = None) -> str:
    a, b = (name_of(x, spec, names) for x in (c.get("between") or ["?", "?"])[:2])
    kind = {"bolt": "Bolted", "bonded": "Bonded", "contact": "Contact"}.get(str(c.get("kind")), "Joined")
    el = f" · {c['element']}" if c.get("element") else ""
    return f"{kind}: {a} – {b} at {_where(c.get('at'), spec, names)}{el}"


def constraint_line(c: Mapping, spec: Mapping, names: Mapping[str, str] | None = None) -> str:
    via = " through one RBE2" if c.get("via") == "rbe2" else " through one RBE3" if c.get("via") == "rbe3" else ""
    dofs = "all 6 DOF" if c.get("dofs") == "123456" else f"DOF {c.get('dofs')}"
    return f"SPC {dofs} at {_where(c.get('at'), spec, names)}{via}"


def load_line(load: Mapping) -> str:
    if load.get("kind") == "grav":
        axes = [a.upper() for a in load.get("axes") or []]
        each = ", ".join(axes)
        sub = f", {len(axes)} subcases" if load.get("separate_subcases") and len(axes) > 1 else ""
        return f"Gravity {float(load.get('g') or 1.0):g} g in {each}{sub}"
    return f"{str(load.get('kind')).capitalize()} {load.get('value', '')}".strip()


def analysis_line(spec: Mapping) -> str:
    return " + ".join(ANALYSIS_WORDS.get(a, a) for a in spec.get("analysis") or []) or ""


NOT_IN_FILE_LINE = " - not in the file yet"


def deck_lines(spec: Mapping, names: Mapping[str, str] | None = None) -> list[str]:
    """What the Nastran file carries beyond the mesh, one plain line each (the panel's "The solver file"); a line the
    writer does not write yet ends "- not in the file yet" (NOTE-spec11), never listed as written."""
    out: list[str] = []

    def line(text: str, pieces: Iterable[str]) -> None:
        out.append(text + ("" if not not_in_file(pieces, spec) else NOT_IN_FILE_LINE))

    bolts = [c for c in spec.get("connections") or [] if c.get("element") == "CBUSH"]
    if bolts:
        line(f"CBUSH spring at each bolt hole on {len(bolts)} join{'s' if len(bolts) != 1 else ''} "
             "(forces and moments read per bolt)", ["bolts"])
    for c in spec.get("constraints") or []:
        line(("RBE2 from the bolt holes to one central node, SPC " + str(c.get("dofs")) + " there")
             if c.get("via") == "rbe2" else f"SPC {c.get('dofs')} at {_where(c.get('at'), spec, names)}", ["supports"])
    for load in spec.get("loads") or []:
        if load.get("kind") == "grav":
            axes = load.get("axes") or []
            line(f"GRAV {float(load.get('g') or 1.0):g} g along {', '.join(a.upper() for a in axes)}"
                 + (" - one subcase each" if load.get("separate_subcases") and len(axes) > 1 else ""), ["gravity"])
    for a in spec.get("analysis") or []:
        line(f"{SOL.get(a, a)} ({ANALYSIS_WORDS.get(a, a).lower()})", ["analysis"])
    for key, v in (spec.get("options") or {}).items():
        if key in OPTION_ACTIONS:
            line(OPTION_ACTIONS[key][1]["deck"](v), pieces_of(f"options.{key}", v))
    mats = sorted({str(b.get("material")) for b in (spec.get("bodies") or {}).values() if b.get("material")})
    if mats:
        line("MAT1 " + ", ".join(MATERIAL_WORDS.get(m, m) for m in mats), ["materials"])
    return out


def _deck_status(pieces: Iterable[str], spec: Mapping | None) -> dict:
    """NOTE-spec11: a row whose pieces are not all in the solver file is "not possible yet", saying so."""
    why = not_in_file(pieces, spec)
    return {"status": "not_possible", "why": why} if why else {}


#: a count across one feature: kept and shown, no mesher lane places it yet
ACROSS_FEATURE_WHY = ("kept in your model's settings; the mesher has no count for one feature yet, so the size there "
                      "comes from your other sizes")
HEX_NEXT_BEST = "meshed with 10-node tetrahedra - an all-hex mesh of a milled body is not built yet"
#: NOTE-spec4: a hex body is swept by the model route (engines/model_route) - bricks, first order
HEX_ORDER_NEXT_BEST = "swept as 8-node hexahedra (CHEXA) - the hex mesh is first order"
SHELL_ORDER_NEXT_BEST = "written as first-order shells (CQUAD4 / CTRIA3) - second-order shells are not written yet"
SOLID_ORDER_NEXT_BEST = "meshed with 10-node tetrahedra - 4-node ones are too stiff to trust"
LEAVE_OUT_ON_SOLID = "a solid mesh keeps every body - it is meshed with the rest"


def _without(rows: list, drop: Iterable[int]) -> list:
    gone = set(drop)
    return [copy.deepcopy(r) for i, r in enumerate(rows) if i not in gone]


def requirements(spec: Mapping, *, parts: Iterable[Mapping] = (), names: Mapping[str, str] | None = None,
                 edited: Iterable[str] = (), centres: Mapping[str, list] | None = None,
                 boxes: Mapping[str, list] | None = None, outcome: Mapping | None = None) -> list[dict]:
    """NOTE-spec5: the card's REQUIREMENT ROWS - every setting the spec holds, each as {target: {kind: model | body |
    bodies | face | feature, ids, name}, what (plain words), status (applied | next_best | not_possible) and why,
    source (said | clicked | proposed), key (the action), edit (how the card changes it), remove (the field without it),
    at_mm (where it is on the part), key_row (shown first; proposed rows go under More)}. A body setting shared by
    several bodies is one row. An ask the spec has no field for is a row too, "not possible yet", with its reason -
    never hidden. `edited`: the paths the user set on the card; `centres`: target id -> a point on it (mm); `boxes`:
    target id -> its box [lo, hi] (mm), outlined on the part while the row is pointed at. `outcome`: what a run made
    of the asks (model_spec_outcome.json "rows": {"bodies": {id: {"treatment", "status", "why"}}}) - a body's row
    then says what was made, not what was planned."""
    if spec.get("brief"):
        return _brief_requirements(spec, parts=parts, names=names, edited=edited, centres=centres, boxes=boxes)
    made = dict((outcome or {}).get("bodies") or {})
    bodies_spec = spec.get("bodies") or {}
    order = [str(p.get("id")) for p in parts if p.get("id") and not str(p.get("id")).startswith("Feature_")]
    order += sorted((k for k in bodies_spec if k not in order), key=_order)
    nm = {pid: name_of(pid, spec, names) for pid in order}
    nm.update({k: v for k, v in (names or {}).items() if k not in nm})
    edits = {str(p) for p in edited}
    tops = {p.split(".", 1)[0] for p in edits}
    at = dict(centres or {})
    box = dict(boxes or {})
    rows: list[dict] = []

    def add(kind, ids, what, key, *, status="applied", why="", source="said", edit=None, remove=None, name=None):
        ids = list(ids)
        label = name or ("Whole model" if kind == "model" else nm.get(ids[0], ids[0]) if len(ids) == 1
                         else "All parts" if order and set(ids) == set(order)
                         else ", ".join(nm.get(i, i) for i in ids[:3]) + (f" and {len(ids) - 3} more"
                                                                           if len(ids) > 3 else ""))
        if remove is not None:
            # how the card takes the row away: the edits to send
            remove = {"edits": [{"path": p, "value": None} for p in remove["paths"]] if "paths" in remove
                      else [{"path": remove["path"], "value": remove["value"]}]}
        rows.append({"target": {"kind": kind if len(ids) <= 1 or kind != "body" else "bodies", "ids": ids,
                                "name": label},
                     "what": what, "status": status, "why": why, "source": source, "key": key, "edit": edit,
                     "remove": remove, "at_mm": next((at[i] for i in ids if i in at), None),
                     "boxes_mm": [box[i] for i in ids if i in box],
                     "key_row": source != "proposed" or status != "applied"})

    def src(top: str) -> str:
        return "clicked" if top in tops else "said"

    # the whole model
    an = list(spec.get("analysis") or [])
    for a in an:
        add("model", [], f"{ANALYSIS_WORDS.get(a, a)} analysis ({SOL.get(a, a)})", "analysis", source=src("analysis"),
            **_deck_status(asked_of_file("analysis", an, spec), spec), remove={"path": "analysis", "value": [x for x in an if x != a]})
    for key, v in (spec.get("options") or {}).items():
        if key in OPTION_ACTIONS:
            name, a = OPTION_ACTIONS[key]
            add("model", [], a["row"](v), name, source="clicked" if f"options.{key}" in edits else "said",
                **(_deck_status(pieces_of(f"options.{key}", v), spec) if key != "elements_across"
                   else {"status": "next_best", "why": ACROSS_FEATURE_WHY}),
                remove={"path": f"options.{key}", "value": None})
    loads = list(spec.get("loads") or [])
    for i, load in enumerate(loads):
        add("model", [], load_line(load), "loads", source=src("loads"), **_deck_status(pieces_of("loads", [load]), spec),
            remove={"path": "loads", "value": _without(loads, [i])})
    if spec.get("shell_elements"):
        add("model", [], "Quad shells" if spec["shell_elements"] == "quads" else "Triangle shells", "shell_elements",
            source=src("shell_elements"), edit={"kind": "shell_elements", "paths": ["shell_elements"],
                                                "value": spec["shell_elements"]})
    conns = list(spec.get("connections") or [])
    groups: dict[tuple, list[int]] = {}
    for i, c in enumerate(conns):
        groups.setdefault((c.get("kind"), c.get("element")), []).append(i)
    for (kind, element), idx in groups.items():
        n = len(idx)
        word = {"bolt": "Bolted", "bonded": "Bonded", "contact": "Contact"}.get(str(kind), "Joined")
        how = {"CBUSH": ", each bolt a CBUSH spring", "RBE2": ", each joint an RBE2",
               "MPC": ", tied"}.get(str(element), f", {element}" if element else "")
        add("model", [], f"{word} joins between touching parts: {n}{how}", "connections", source=src("connections"),
            **_deck_status(pieces_of("connections", [conns[i] for i in idx]), spec),
            remove={"path": "connections", "value": _without(conns, idx)})
    cons = list(spec.get("constraints") or [])
    places = spec.get("places") or {}
    for i, c in enumerate(cons):
        where = str(c.get("at") or "")
        m = re.match(r"^(central_node_of|bolts_of|holes_of):(.+)$", where)
        place = m.group(2) if m else where
        kind = "feature" if place.startswith("Feature_") else "face" if "_Face_" in place or place.startswith("Face_") \
            else "body"
        pl = places.get(place) or {}
        pname = (f"{pl.get('name')} on {nm.get(str(pl.get('part')), pl.get('part'))}" if pl.get("name") and pl.get("part")
                 else None) if kind == "feature" else None
        if kind == "feature" and pl.get("ring"):
            pname = f"Bolt circle on {nm.get(str(pl.get('part')), pl.get('part'))}" if pl.get("part") else "Bolt circle"
        ways = None
        if m and m.group(1) in ("central_node_of", "bolts_of"):
            centre = _without(cons, []); centre[i].update(at=f"central_node_of:{place}", via="rbe2")  # noqa: E702
            each = _without(cons, []); each[i].update(at=f"bolts_of:{place}", via=None)  # noqa: E702
            ways = {"kind": "ways", "paths": ["constraints"], "now": "centre" if m.group(1) == "central_node_of"
                    else "bolts", "centre": centre, "bolts": each}
        dofs = "all 6 DOF" if c.get("dofs") == "123456" else f"DOF {c.get('dofs')}"
        what = (f"Held ({dofs}) at one centre node, RBE2 to the bolts" if c.get("via") == "rbe2" and m
                else f"Held ({dofs}) at each bolt" if m and m.group(1) == "bolts_of" else constraint_line(c, spec, nm))
        add(kind, [place], what, "constraints", source=src("constraints"), edit=ways, name=pname,
            **_deck_status(["supports"], spec), remove={"path": "constraints", "value": _without(cons, [i])})
    # each body: one row per setting, shared settings once
    route = mesh_as(spec)
    shared: dict[tuple, dict] = {}

    def body(pid, key, what, value, *, status="applied", why="", source="said", edit=None):
        k = (key, json.dumps(value, sort_keys=True, default=str), what, status, source)
        if k not in shared:
            shared[k] = {"ids": [], "what": what, "key": key, "status": status, "why": why, "source": source,
                         "edit": edit, "value": value}
        shared[k]["ids"].append(pid)

    for pid in order:
        b = bodies_spec.get(pid) or {}
        t = b.get("treatment")
        def own(f: str, pid: str = pid) -> str:
            return "clicked" if f"bodies.{pid}.{f}" in edits else "said"
        if t:
            # NOTE-spec4: hex is swept by the model route; a run that could not sweep says so in its outcome
            status, why = (("next_best", LEAVE_OUT_ON_SOLID) if t == "leave_out" and route == "solid"
                           else ("applied", ""))
            got = made.get(pid) or {}
            if got.get("status") in STATUSES and got.get("treatment") == t:
                status, why = str(got["status"]), str(got.get("why") or "")
            what = {"shell": "Shell (mid-surface)", "solid": "3D solid", "solid_hex": "3D solid, hex (swept hexahedra)",
                    "leave_out": "Left out of the mesh"}[t]
            body(pid, "treatment", what, t, status=status, why=why, source=own("treatment"),
                 edit={"kind": "treatment"})
        elif route:
            body(pid, "treatment", "Shell (mid-surface)" if route == "shell" else "3D solid", route,
                 source="proposed", edit={"kind": "treatment"})
        eff = t or route
        if b.get("material"):
            body(pid, "material", MATERIAL_WORDS.get(str(b["material"]), str(b["material"]).capitalize()),
                 b["material"], source=own("material"), edit={"kind": "material"},
                 **_deck_status(pieces_of(f"bodies.{pid}.material", b["material"]), spec))
        if b.get("thickness_mm") is not None:
            body(pid, "thickness", f"Wall {_mm(b['thickness_mm'])}", b["thickness_mm"], source=own("thickness_mm"),
                 edit={"kind": "thickness"})
        o = b.get("element_order")
        if o in (1, 2):
            status, why = (("next_best", SHELL_ORDER_NEXT_BEST) if eff == "shell" and o == 2 else
                           ("next_best", HEX_ORDER_NEXT_BEST) if eff == "solid_hex" and o == 2 else
                           ("next_best", SOLID_ORDER_NEXT_BEST) if eff == "solid" and o == 1 else
                           ("applied", ""))
            body(pid, "element_order", "1st-order elements" if o == 1 else "2nd-order elements", o, status=status,
                 why=why, source=own("element_order"), edit={"kind": "order"})
        elif eff == "shell":
            body(pid, "element_order", "1st-order shells (CQUAD4 / CTRIA3)", 1, source="proposed",
                 edit={"kind": "order"})
        elif eff == "solid_hex":
            body(pid, "element_order", "8-node hexahedra (CHEXA)", 1, source="proposed", edit={"kind": "order"})
        elif eff == "solid":
            body(pid, "element_order", "10-node tetrahedra", 2, source="proposed", edit={"kind": "order"})
        if b.get("size_mm") is not None:
            body(pid, "size", f"Elements {_mm(b['size_mm'])}", b["size_mm"], source=own("size_mm"),
                 edit={"kind": "size"})
    field = {"treatment": "treatment", "material": "material", "thickness": "thickness_mm",
             "element_order": "element_order", "size": "size_mm"}
    for r in shared.values():
        ed = dict(r["edit"] or {})
        ed.update(paths=[f"bodies.{pid}.{field[r['key']]}" for pid in r["ids"]], value=r["value"])
        add("body", r["ids"], r["what"], r["key"], status=r["status"], why=r["why"], source=r["source"], edit=ed,
            remove={"paths": ed["paths"]} if r["source"] != "proposed" else None)
    # faces (picked on the part)
    for fid, f in (spec.get("faces") or {}).items():
        if f.get("size_mm") is not None:
            part = fid.rsplit("_Face_", 1)[0] if "_Face_" in fid else (order[0] if order else "")
            rows.append({"target": {"kind": "face", "ids": [fid], "name": f"{fid.replace('_', ' ')}"},
                         "what": f"Elements {_mm(f['size_mm'])}", "status": "applied", "why": "", "source": "clicked",
                         "key": "size", "edit": {"kind": "size", "paths": [f"faces.{fid}.size_mm"],
                                                 "value": f["size_mm"]},
                         "remove": {"edits": [{"path": f"faces.{fid}", "value": None}]}, "at_mm": at.get(part),
                         "key_row": True})
    # asks with no field: shown, never hidden, never faked
    for s in spec.get("said") or []:
        if s.get("status") == "not_possible" or (s.get("status") == "next_best" and not s.get("applied_as")):
            add("model", [], str(s.get("text") or ""), None, status=s["status"], source="said",
                why=str(s.get("why") or "not a setting the model knows yet"))
    rank = {"model": 0, "feature": 1, "body": 2, "bodies": 2, "face": 3}
    first = {pid: i for i, pid in enumerate(order)}
    rows.sort(key=lambda r: (rank.get(r["target"]["kind"], 9),
                             min((first.get(i, 10**6) for i in r["target"]["ids"]), default=0)
                             - (1000 if r["target"]["kind"] == "bodies" and len(r["target"]["ids"]) == len(order)
                                else 0)))
    for k, r in enumerate(rows):
        r["id"] = f"R{k + 1}"
    return rows


_EDIT_KIND = {"treatment": "treatment", "material": "material", "thickness_mm": "thickness",
              "element_order": "order", "size_mm": "size"}


def _gap(spec: Mapping, sets: list[Mapping]) -> str:
    """What the platform cannot do yet of a row's settings, in plain words ("" when it does all of them)."""
    route = mesh_as(spec)
    for s in sets:
        p, v = _path(str(s.get("path") or "")), s.get("value")
        if p[:1] == ["bodies"] and len(p) == 3:
            t = (spec.get("bodies") or {}).get(p[1], {}).get("treatment") or route
            if p[2] == "treatment" and v == "leave_out" and route == "solid":
                return LEAVE_OUT_ON_SOLID
            if p[2] == "element_order" and v == 2 and t == "shell":
                return SHELL_ORDER_NEXT_BEST
            if p[2] == "element_order" and v == 1 and t == "solid":
                return SOLID_ORDER_NEXT_BEST
            if p[2] == "element_order" and v == 2 and t == "solid_hex":
                return HEX_ORDER_NEXT_BEST
    return not_in_file((x for s in sets for x in asked_of_file(str(s.get("path") or ""), s.get("value"), spec)), spec)


def _brief_edit(spec: Mapping, sets: list[Mapping]) -> dict | None:
    """The control a brief row gets on the card: one per row, when its settings are one field of one or more bodies,
    or the shell element shape."""
    paths = [str(s.get("path") or "") for s in sets]
    ps = [_path(p) for p in paths]
    if ps and all(p[:1] == ["bodies"] and len(p) == 3 for p in ps) and len({p[2] for p in ps}) == 1 \
            and ps[0][2] in _EDIT_KIND:
        return {"kind": _EDIT_KIND[ps[0][2]], "paths": paths, "value": get_at(spec, paths[0])}
    if paths == ["shell_elements"]:
        return {"kind": "shell_elements", "paths": paths, "value": spec.get("shell_elements")}
    return None


def _brief_requirements(spec: Mapping, *, parts: Iterable[Mapping], names: Mapping[str, str] | None,
                        edited: Iterable[str], centres: Mapping[str, list] | None,
                        boxes: Mapping[str, list] | None) -> list[dict]:
    """NOTE-spec6: the card's rows when the model read a brief - each of its rows (what it is about, the point, how much
    the user weighed it, the words it came from, what became of it), then the user's own settings on the card and our
    proposed defaults (the typed-field rows of NOTE-spec5 that are not the brief's)."""
    parts = list(parts)
    plain = {k: v for k, v in spec.items() if k not in ("brief", "said")}
    edited = list(edited)
    typed = requirements(plain, parts=parts, names=names, edited=edited, centres=centres, boxes=boxes)
    brief = [r for r in spec.get("brief") or [] if isinstance(r, Mapping)]
    from_brief = {str(s.get("path")) for r in brief for s in r.get("set") or []}
    order = [str(p.get("id")) for p in parts if p.get("id")]
    nm = {pid: name_of(pid, spec, names) for pid in order}
    for pk, pv in (spec.get("places") or {}).items():
        on = nm.get(str(pv.get("part") or ""), "")
        nm[pk] = f"{pv.get('name') or pk}" + (f" on {on}" if on else "")
    nm.update(names or {})
    at, box = dict(centres or {}), dict(boxes or {})
    rows: list[dict] = []
    for r in brief:
        about = r.get("about") or {}
        kind, ids = str(about.get("kind") or "model"), [str(i) for i in about.get("ids") or []]
        if kind == "part":
            tkind = "body" if len(ids) == 1 else "bodies" if ids else "unplaced"
        else:
            tkind = {"model": "model", "general": "general", "feature": "feature", "face": "face"}.get(kind, "model")
            if kind in ("feature", "face") and not ids:
                tkind = "unplaced"
        if tkind == "model":
            name = "Whole model"
        elif tkind == "general":
            name = "General"
        elif tkind == "unplaced":
            name = f"Not found yet: {about.get('name') or 'a part you named'}"
        elif order and tkind == "bodies" and set(ids) == set(order):
            name = "All parts"
        elif tkind == "face" and str(about.get("name") or "").endswith("you picked"):
            name = str(about["name"])                   # NOTE-38: the group of a row the pick placed
        elif tkind == "feature" and r.get("carried") == CARRIED_BY_NOTES and about.get("name"):
            name = str(about["name"])                   # NOTE-54: the holes or flanges bound, by their sizes
        else:
            name = ", ".join(nm.get(i, i.replace("_", " ")) for i in ids[:3]) + (
                f" and {len(ids) - 3} more" if len(ids) > 3 else "")
        status, why = str(r.get("status") or "noted"), str(r.get("why") or "")
        sets = list(r.get("set") or [])
        gap = _gap(spec, sets) if status == "applied" else ""
        if gap:
            status, why = ("not_possible" if gap in (*NOT_IN_FILE.values(), NOT_BUILT_WHY) else "next_best"), gap
        if status == "applied" and not sets and r.get("carried") != CARRIED_BY_NOTES:
            status, why = "not_possible", NO_SETTING_WHY        # said to be done, but nothing does it: never faked
        if status in ("next_best", "not_possible") and not why:
            why = NO_SETTING_WHY
        rows.append({"target": {"kind": tkind, "ids": ids, "name": name}, "what": str(r.get("point") or ""),
                     "status": status, "why": why, "source": "said", "weight": r.get("weight") or "stated",
                     "quote": str(r.get("quote") or ""), "from": str(r.get("source") or ""),
                     "key": (_path(str(sets[0]["path"]))[0] if sets else None), "edit": _brief_edit(spec, sets),
                     "remove": {"edits": [{"path": f"brief.{r.get('id')}", "value": None}]},
                     "at_mm": next((at[i] for i in ids if i in at), None), "boxes_mm": [box[i] for i in ids if i in box],
                     "key_row": r.get("weight") != "passing", "brief": str(r.get("id") or "")})
    # the user's own settings on the card (not a brief row's), and our proposed defaults
    for t in typed:
        paths = set((t.get("edit") or {}).get("paths") or [])
        if t["source"] == "proposed" or (t["source"] == "clicked" and not paths & from_brief):
            rows.append(t)
    rank = {"model": 0, "general": 1, "feature": 2, "body": 3, "bodies": 3, "face": 4, "unplaced": 5}
    weigh = {"stressed": 0, "stated": 1, "passing": 2}
    first = {pid: i for i, pid in enumerate(order)}
    rows.sort(key=lambda r: (rank.get(r["target"]["kind"], 9),
                             min((first.get(i, 10**6) for i in r["target"]["ids"]), default=0),
                             weigh.get(r.get("weight") or "stated", 1), r["source"] == "proposed"))
    for k, r in enumerate(rows):
        r["id"] = f"R{k + 1}"
    return rows


def view(spec: Mapping, *, parts: Iterable[Mapping] = (), names: Mapping[str, str] | None = None,
         edited: Iterable[str] = (), centres: Mapping[str, list] | None = None,
         boxes: Mapping[str, list] | None = None, outcome: Mapping | None = None) -> dict:
    """The panel's rows. `parts`: the model's bodies in order ({"id", "name"}) - every body is listed, said or not, so
    the user sees what each will be."""
    bodies = spec.get("bodies") or {}
    rows = []
    seen = set()
    for p in parts:
        pid = str(p.get("id") or "")
        if not pid or pid.startswith("Feature_"):
            continue
        seen.add(pid)
        b = {**dict.fromkeys(BODY_KEYS), **(bodies.get(pid) or {})}
        rows.append({"id": pid, "name": str(b.get("name") or p.get("name") or pid), **{k: b.get(k) for k in BODY_KEYS
                                                                                       if k != "name"},
                     "line": body_line(pid, b)})
    for pid in sorted((k for k in bodies if k not in seen), key=_order):
        b = {**dict.fromkeys(BODY_KEYS), **bodies[pid]}
        rows.append({"id": pid, "name": str(b.get("name") or pid), **{k: b.get(k) for k in BODY_KEYS if k != "name"},
                     "line": body_line(pid, b)})
    nm: dict[str, str] = {str(r["id"]): str(r["name"]) for r in rows}
    nm.update(names or {})
    return {"rows": requirements(spec, parts=parts, names=names, edited=edited, centres=centres, boxes=boxes,
                                 outcome=outcome),
            "bodies": rows,
            "faces": [{"id": k, **v} for k, v in (spec.get("faces") or {}).items()],
            "shell_elements": spec.get("shell_elements"),
            "connections": [{**c, "line": connection_line(c, spec, nm)} for c in spec.get("connections") or []],
            "constraints": [{**c, "line": constraint_line(c, spec, nm)} for c in spec.get("constraints") or []],
            "loads": [{**load, "line": load_line(load)} for load in spec.get("loads") or []],
            "analysis": list(spec.get("analysis") or []), "analysis_line": analysis_line(spec),
            "deck": deck_lines(spec, nm), "said": list(spec.get("said") or []),
            "question": str(spec.get("question") or "")}


# #
# the workspace's copy
# #

def write(workspace: Any, spec: Mapping | None) -> bool:
    """The spec in the run's workspace (FILE) when it asks anything; nothing written when it says nothing (NOTE-9)."""
    if not said_anything(spec):
        return False
    Path(workspace, FILE).write_text(json.dumps(spec, indent=1, sort_keys=True))
    return True


def read(workspace: Any) -> dict | None:
    """The spec a run's workspace holds, checked; None when there is none."""
    try:
        got = json.loads(Path(workspace, FILE).read_text())
    except (OSError, ValueError):
        return None
    return clean(got) if isinstance(got, Mapping) else None


__all__ = ["ACTIONS", "DECK_PIECES", "builds_model", "DECK_WRITTEN", "NOT_IN_FILE", "OPTION_ACTIONS", "in_file", "not_in_file", "asked_of_file", "pieces_of", "read_options", "requirements", "ANALYSES", "FILE", "RULE_EDITS", "RULE_SAID", "RULE_SPEC", "TREATMENTS", "analysis_line", "body_line",
           "clean", "connection_line", "constraint_line", "deck_lines", "edits_overtaken", "empty", "face_sizes",
           "get_at", "kept_solid", "left_out", "load_line", "mesh_as", "per_body", "read", "said_anything", "set_at",
           "treatments", "view", "with_edits", "write"]
