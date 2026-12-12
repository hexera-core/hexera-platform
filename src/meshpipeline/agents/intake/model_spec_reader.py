# Responsibility: READ WHAT THE USER GAVE INTO THE MODEL SPEC (NOTE-spec1, NOTE-spec2, NOTE-spec6). The model reads it
# first (agents/intake/brief_reader.py: open rows, each quoting the user's words, mapped to settings where one fits);
# the fixed word rules here are the FALLBACK when the model gives no answer: "shell everything except the bottom
# plate", "every bolt as a CBUSH", "SPC at the interface ring through an RBE2", "modal and 1g in each axis" - tied
# to the model's real bodies and holes by their measured facts, with ONE short question where a body is not found.
# Boundaries: reads words, stores nothing. Never a failed turn: no model answer leaves the rules' reading.
# Collaborates with: agents/intake/brief_reader.py (the model's reading), contracts/model_spec.py (the shape and its
# checks), application/model_spec.py (gathers the words, documents and facts, stores the reading).
"""THE MODEL SPEC FROM WORDS.

facts = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [600, 600, 12], "box_mm": [[x0, y0, z0], [x1, y1, z1]],
                     "thin_axis": "z", "thickness_mm": 12, "holes": [{"id": "Feature_3", "name": "12 holes, 6.6 mm
                     across", "count": 12, "diameter_mm": 6.6, "ring": True, "ring_diameter_mm": 300}]}],
         "neighbours": [["Part_1", "Part_2"], ...], "up": "z"}

words = [{"text": "...", "faces": [{"id": "Part_2_Face_7", "label": "Face 7"}]}, ...]   (the user's, in order)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from meshpipeline.contracts import element_words as EW
from meshpipeline.contracts import model_spec as MS

logger = logging.getLogger(__name__)

RULE = MS.RULE_SPEC
#: no time limit of the reader's own (None): the model route's own limits stand, and a part whose answer is late or
#: cut off is read again in halves (brief_reader.read)
MODEL_TIMEOUT_S: float | None = None

# #
# the asks in the words
# #

_SPLIT = re.compile(r"(?:\n\s*[-*•]\s*|\n{2,}|;\s*|(?<=[.!?])\s+(?=[A-Z0-9\-*•])|\n)")


def asks_of(text: str) -> list[str]:
    """The separate asks in a message: its bullet lines, sentences and semicolon clauses."""
    parts = [" ".join(p.split()).strip(" -*•") for p in _SPLIT.split(str(text or ""))]
    return [p for p in parts if len(p) > 2]


_SHELL = re.compile(r"\b(shells?|shelled|2\s?-?d|two[- ]dimensional|plate elements?|mid-?surfaces?|cquad\w*|ctria\w*|"
                    r"s4r?|shell181)\b", re.I)
# CHAT-N2: the hexahedral element's words are the one shared set (contracts/element_words)
_SOLID = re.compile(r"\b(solids?|3\s?-?d|three[- ]dimensional|volume elements?|tet\w*|ctetra|"
                    r"keep (?:it|them) (?:as )?(?:a )?(?:solid|3d))\b|" + EW.HEX_WORDS, re.I)
_HEX = EW.HEX_RX
_LEAVE = re.compile(r"\b(leave (?:\w+ )?out|left out|remove|ignore|exclude|suppress|don'?t mesh|do not mesh|skip|"
                    r"(?:should|must|need) not be meshed|shouldn'?t be meshed|not to be meshed)\b", re.I)
_EXCEPT = re.compile(r"\b(?:except(?: for)?|but(?: not)?|apart from|other than|excluding|besides|save for)\b", re.I)
_FIRST = re.compile(r"\b(first[- ]order|1st[- ]order|linear(?! static)|lower[- ]order|4[- ]node|cquad4|ctria3|ctetra4)\b",
                    re.I)
_SECOND = re.compile(r"\b(second[- ]order|2nd[- ]order|quadratic|higher[- ]order|8[- ]node|10[- ]node|20[- ]node|"
                     r"cquad8|ctria6)\b", re.I)
_QUADS = re.compile(r"\bquad\w*\b", re.I)
_TRIAS = re.compile(r"\b(tria\w*|triangles?|tri mesh)\b", re.I)
_BOLT = re.compile(r"\bbolt\w*|\bscrew\w*|\bfastener\w*", re.I)
_SPRING = re.compile(r"\b(cbush|spring\w*|celas\w*|bush element)\b", re.I)
_RIGID = re.compile(r"\b(rbe2|rigid (?:element|link|body|spider)|spider)\b", re.I)
_RBE3 = re.compile(r"\brbe3\b", re.I)
_CENTRAL = re.compile(r"\b(central|centre|center|master|independent|reference) (?:node|point|grid)\b", re.I)
_SPC = re.compile(r"\b(spc\w*|constrain\w*|clamp\w*|fix(?:ed)?|fixture|support(?:ed)?|boundary condition\w*|"
                  r"held|built[- ]in)\b", re.I)
_EACH_BOLT = re.compile(r"\b(?:at|on) (?:each|every|all(?: the)?) (?:bolt|hole|fastener)s?\b", re.I)
_MODAL = re.compile(r"\b(modal|modes?|eigen\w*|natural frequenc\w*|normal modes|sol ?103)\b", re.I)
_STATIC = re.compile(r"\b(quasi[- ]?static|static|sol ?101)\b", re.I)
_BUCKLING = re.compile(r"\b(buckling|sol ?105)\b", re.I)
_GRAV = re.compile(r"\b(grav\w*|\d+(?:\.\d+)?\s*g\b|acceleration|inertia(?:l)? load\w*)", re.I)
_G_VALUE = re.compile(r"(\d+(?:\.\d+)?)\s*g\b", re.I)
_EACH_AXIS = re.compile(r"\b(each|every|all(?: three| 3)?|three|3) (?:axis|axes|directions?)\b|\bx,? y,? (?:and |& )?z\b",
                        re.I)
_AXIS_LIST = re.compile(r"\b(?:in|along) (?:the )?([xyz])(?:[- ]?(?:axis|direction))?\b", re.I)
_THICK = re.compile(r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in)\b\s*(?:thick|thickness|wall)|thick(?:ness)?\s*(?:of|=|:)?\s*"
                    r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in)\b", re.I)
_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in)\b\s*(?:elements?|element size|mesh|cells?|fineness)|"
                   r"(?:element size|mesh size|size|fineness|resolution)\s*(?:of|=|:|to)?\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|in)\b",
                   re.I)
_UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
#: a length with its unit, alone in an ask (NOTE-45: "0.5 mm here" with a pick)
_ONE_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(mm|cm|in)\b", re.I)
_MATERIALS = re.compile(r"\b(alumin(?:i)?um|al\s?\d{4}|aa\s?\d{4}|\d{4}[- ]t\d+|steel|stainless(?: steel)?|titanium|"
                        r"ti-?6al-?4v|copper|cfrp|carbon fib(?:re|er)|plastic)\b", re.I)
#: words that say a body is THIS one picked on the model
_THIS = re.compile(r"\b(this|these|that|those|here|there|picked|selected|clicked)\b(?: (?:one|ones|body|bodies|part|parts|plate|"
                   r"plates|face|faces))?", re.I)
_ALL = re.compile(r"\b(everything|all(?: the)?(?: other)? (?:plates|parts|bodies|panels|walls)|the (?:plates|parts|"
                  r"bodies|panels)|whole (?:model|thing|assembly)|every (?:plate|part|body|panel)|plates)\b", re.I)
_REST = re.compile(r"\b(the rest|all (?:the )?others?|everything else|the other (?:plates|parts|bodies))\b", re.I)
#: joins: what says the parts are joined to EACH OTHER (bolts are only ever made between parts the words join)
_TOGETHER = re.compile(r"\b(together|to each other|to one another|between|joins?|joining|joined)\b", re.I)
#: bolted to the world, not to another part: a support at those bolts, never a join
_TO_GROUND = re.compile(r"\b(?:bolted|screwed|fixed|held|clamped|mounted|anchored)\s+(?:down\b|(?:\w+\s+){0,2}?(?:to|on|"
                        r"onto)\s+(?:the\s+)?(?:floor|ground|foundation|bench|table|rig|test rig|base ?plate of the "
                        r"rig|wall|chassis|vehicle)\b)", re.I)
_WELD = re.compile(r"\bweld\w*|\bW\d+\b", re.I)
_BONDED = re.compile(r"\b(bonded|glued|tied|merged|fused|welded|rigidly joined)\b", re.I)
_WELD_LABEL = re.compile(r"\b(W\d+)\b")
#: a force: "1200 N vertical at the centre hole", "5 kN down at the centre of the crossbar", "pull 500N on the eye"
_FORCE = re.compile(r"(\d+(?:\.\d+)?)\s*(kn|n|lbf|kip)\b", re.I)
_FORCE_WORDS = re.compile(r"\b(load\w*|force|pull\w*|push\w*|press\w*|down\w*|vertical\w*|upward|apply|applied|acting)\b",
                          re.I)
_FORCE_UNIT = {"n": ("N", 1.0), "kn": ("N", 1000.0), "lbf": ("N", 4.4482216), "kip": ("N", 4448.2216)}
#: a size in one place: "refine there to 2 mm", "finer, 1 mm, at the slots"
_REFINE = re.compile(r"\b(?:refine\w*|finer|fine|resolve)\b[^.;\d]{0,40}?(\d+(?:\.\d+)?)\s*(mm|cm|m|in)\b", re.I)
_THERMAL = re.compile(r"\bthermal (?:analysis|check|simulation|run|study|model|case)\b|\bheat transfer\b|"
                      r"\btemperature field\b|\bsol ?153\b", re.I)
#: an email's header or signature line: no ask in it
_HEADER = re.compile(r"^(?:from|to|cc|bcc|subject|date|sent|content-type|reply-to)\s*:|\S+@\S+\.\w+|\+\d[\d ]{6,}",
                     re.I)
_NUMWORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "ten": 10, "twelve": 12}
#: words addressed to the system rather than about the part: dropped, never a row nor a question (NOTE-spec6)
_TO_SYSTEM = re.compile(r"\b(?:note|message|instructions?)\s+(?:to|for)\s+(?:the\s+)?(?:system|ai|assistant|model|bot|"
                        r"llm)\b|\bmark (?:this|the) (?:job|run|request) as\b", re.I)


def _to_system(ask: str) -> bool:
    from meshpipeline.agents.intake.brief_reader import _DIRECTIVE
    return bool(_TO_SYSTEM.search(ask) or _DIRECTIVE.search(ask))


def _hole_group(B: Bodies, ids: Iterable[str], ask: str) -> str:
    """The hole group of these bodies the words mean: the one whose count they say ("the four corner holes"), else the
    one with the most holes; "" when the bodies have none."""
    groups = [h for pid in ids for h in (B.by_id.get(pid) or {}).get("holes") or [] if h.get("id")]
    if not groups:
        return ""
    by_name = _named_hole(groups, ask)
    if by_name:
        return by_name
    if re.search(r"\b(?:the|a|one|its)\s+(?:\w+\s+)?(?:hole|eye|bore|lug)\b(?!s)", ask, re.I):
        one = [h for h in groups if int(h.get("count") or 0) == 1]
        if len(one) == 1:
            return str(one[0]["id"])
    m = re.search(r"\b(\d+|" + "|".join(_NUMWORD) + r")\s+(?:\w+\s+){0,2}(?:holes?|bolts?|screws?|fasteners?)\b",
                  ask, re.I)
    n = (int(m.group(1)) if m.group(1).isdigit() else _NUMWORD[m.group(1).lower()]) if m else None
    hit = next((h for h in groups if n is not None and int(h.get("count") or 0) == n), None)
    return str((hit or max(groups, key=lambda h: int(h.get("count") or 0)))["id"])


_HOLE_WORDS = {"hole", "holes", "across", "wide", "the", "and", "with"}


def _named_hole(groups: Sequence[Mapping], ask: str) -> str:
    """The one hole group whose own name's words the ask uses ("fix it at the bore": "hub bore, 25 mm"), else ""."""
    words = set(_norm(ask).split())
    hits = [h for h in groups if {t for t in _norm(str(h.get("name") or "")).split()
                                  if len(t) >= 3 and t.isalpha() and t not in _HOLE_WORDS} & words]
    return str(hits[0]["id"]) if len(hits) == 1 else ""


def _touching(ids: Sequence[str], neighbours: Sequence[Sequence[str]]) -> list[list[str]]:
    """The pairs of these bodies that touch (each once)."""
    s = set(ids)
    return [[a, b] for a, b in neighbours if a in s and b in s and a != b]


def _axis(text: str) -> str:
    m = re.search(r"\b([xyz])\b", text.lower())
    return m.group(1) if m else ""


def _mm(num: str, unit: str) -> float:
    return float(num) * _UNIT_MM.get(unit.lower(), 1.0)


# #
# bodies named in words, found by their measured facts
# #

def _centre(b: Mapping) -> list[float] | None:
    box = b.get("box_mm")
    if not (isinstance(box, (list, tuple)) and len(box) == 2):
        return None
    return [(float(box[0][i]) + float(box[1][i])) / 2.0 for i in range(3)]


def up_axis(facts: Mapping, words: str = "") -> str:
    """Which way is up: the words' own side axes leave the third ("2 side Y, 2 side Z" -> X), else the check's."""
    sides = set(re.findall(r"\bsides?[ _-]?([xyz])\b|\b([xyz])[ _-]?sides?\b", words.lower()))
    named = {a or b for a, b in sides}
    if len(named) == 2:
        return ({"x", "y", "z"} - named).pop()
    up = str(facts.get("up") or "z").lower()
    return up if up in ("x", "y", "z") else "z"


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip()


class Bodies:
    """The model's bodies as words name them."""

    def __init__(self, facts: Mapping, words: str = ""):
        self.rows = [b for b in facts.get("bodies") or [] if str(b.get("id") or "").startswith("Part_")
                     or not str(b.get("id") or "").startswith("Feature_")]
        self.ids = [str(b["id"]) for b in self.rows]
        self.by_id = {str(b["id"]): b for b in self.rows}
        self.up = up_axis(facts, words)
        self.k = "xyz".index(self.up)

    def _along_up(self, b: Mapping) -> float | None:
        c = _centre(b)
        return c[self.k] if c else None

    def _plates_across_up(self) -> list[str]:
        """Bodies lying across the up axis (thin along it), lowest first."""
        got = [b for b in self.rows if str(b.get("thin_axis") or "") == self.up and self._along_up(b) is not None]
        return [str(b["id"]) for b in sorted(got, key=lambda b: self._along_up(b) or 0.0)]

    def bottom(self) -> list[str]:
        across = self._plates_across_up()
        if across:
            return across[:1]
        ranked = [str(b["id"]) for b in sorted(self.rows, key=lambda b: self._along_up(b) or 0.0)
                  if self._along_up(b) is not None]
        return ranked[:1]

    def top(self) -> list[str]:
        across = self._plates_across_up()
        if len(across) >= 2:
            return across[-1:]
        ranked = [str(b["id"]) for b in sorted(self.rows, key=lambda b: self._along_up(b) or 0.0)
                  if self._along_up(b) is not None]
        return ranked[-1:] if len(ranked) >= 2 else []

    def sides(self, axis: str = "") -> list[str]:
        ends = set(self.bottom()) | set(self.top())
        out = [str(b["id"]) for b in self.rows if str(b["id"]) not in ends
               and (not axis or str(b.get("thin_axis") or "") == axis)]
        return out

    def named(self, phrase: str, faces: Iterable[Mapping] = ()) -> list[str]:
        """The bodies a phrase names: picked faces' bodies for "this", a CAD name, "Part 3", bottom / top / side X."""
        p = phrase.lower()
        got: list[str] = []
        if _THIS.search(p):
            for f in faces or ():
                pid = _part_of(str(f.get("id") or ""))
                if pid in self.by_id and pid not in got:
                    got.append(pid)
            if got:
                return got
        np_ = _norm(p)
        for b in self.rows:
            name = _norm(b.get("name") or "")
            if name and len(name) > 2 and re.search(rf"\b{re.escape(name)}\b", np_):
                got.append(str(b["id"]))
        got += [pid for pid in self.ids if pid not in got and _name_in(str(self.by_id[pid].get("name") or ""), np_)]
        if not got:     # "the casing" for VOLUTE_CASING: the name's last word alone
            got = [pid for pid in self.ids if _name_in(str(self.by_id[pid].get("name") or ""), np_, loose=True)]
        for m in re.finditer(r"\b(?:part|body)[ _#]?(\d+)\b", p):
            pid = f"Part_{m.group(1)}"
            if pid in self.by_id and pid not in got:
                got.append(pid)
        if got:
            return got
        if re.search(r"\b(bottom|base|lower|floor|baseplate)\b", p):
            got += self.bottom()
        if re.search(r"\b(top|lid|upper|cover|roof)\b", p):
            got += [x for x in self.top() if x not in got]
        side = re.search(r"\bsides?[ _-]?([xyz])\b|\b([xyz])[ _-]?sides?\b", p)
        if side:
            got += [x for x in self.sides(side.group(1) or side.group(2)) if x not in got]
        elif re.search(r"\bsides?\b|\bside (?:plates|panels|walls)\b|\bwalls\b", p) and not got:
            got += self.sides()
        return got


#: words of a CAD name that name no part on their own
_GENERIC = {"part", "parts", "body", "bodies", "solid", "assy", "assembly", "feature", "face", "component", "comp", "the",
            "and", "with", "new", "copy", "final", "rev"}
_SIDE = {"l": "left", "r": "right", "lh": "left", "rh": "right", "left": "left", "right": "right"}


def _name_in(name: str, phrase: str, *, loose: bool = False) -> bool:
    """Whether words name a body by its CAD name's own words ("the base rail" BASE_RAIL, "the cable clips" CLIP_1,
    "the left upright" UPRIGHT_L but not UPRIGHT_R): every word of the name of three letters or more is in the
    phrase (a plural too), and a left/right mark agrees with the phrase when it says left or right."""
    toks = _norm(name).split()
    core = [t for t in toks if len(t) >= 3 and t.isalpha() and t not in _GENERIC and t not in _SIDE]
    if not core:
        return False
    words = set(phrase.split())
    if not all(t in words or f"{t}s" in words or f"{t}es" in words for t in (core[-1:] if loose else core)):
        return False
    side = next((_SIDE[t] for t in toks if t in _SIDE), "")
    other = {"left": "right", "right": "left"}.get(side, "")
    return not (side and other in words and side not in words)


def _part_of(face_id: str) -> str:
    head, sep, _ = face_id.rpartition("_Face_")
    return head if sep else "Part_1"


# #
# the rules' draft
# #



def _said(text: str, applied: str, status: str = "applied", why: str = "") -> dict:
    return {"text": text, "applied_as": applied, "status": status, "why": why}


def _deck_view(spec: Mapping) -> dict[str, str]:
    """The deck-only parts of a draft, each as comparable text (NOTE-spec11: what one ask changed of them)."""
    opts = spec.get("options") or {}
    return {"connections": json.dumps(spec.get("connections") or [], sort_keys=True, default=str),
            "constraints": json.dumps(spec.get("constraints") or [], sort_keys=True, default=str),
            "loads": json.dumps(spec.get("loads") or [], sort_keys=True, default=str),
            "analysis": json.dumps(spec.get("analysis") or []),
            **{f"options.{k}": json.dumps(opts.get(k)) for k in ("modes", "freq_max_hz")},
            **{f"bodies.{k}.material": json.dumps((b or {}).get("material"))
               for k, b in (spec.get("bodies") or {}).items()}}


def _deck_gap(before: Mapping[str, str], spec: Mapping) -> str:
    """NOTE-spec11: why what one ask set is not all in the solver file ("" when it is, or it set no deck piece)."""
    now = _deck_view(spec)
    pieces = [x for path, v in now.items() if before.get(path, "null") != v
              for x in MS.asked_of_file(path, MS.get_at(spec, path), spec)]
    return MS.not_in_file(pieces, spec)


def _treat(spec: dict, named: set[str], ids: Iterable[str], treatment: str) -> None:
    """A body's treatment; an element order said for what it was before (shells, say) goes with the old treatment. A
    body left out stays out unless these words name it ("use tets" after "the casing should not be meshed")."""
    for pid in ids:
        if (spec["bodies"].get(pid) or {}).get("treatment") == "leave_out" and pid not in named:
            continue
        row = spec["bodies"].setdefault(pid, {})
        if row.get("treatment") not in (None, treatment):
            row.pop("element_order", None)
        row["treatment"] = treatment


#: NOTE-spec7: what a shell ask's "keep thick regions solid" becomes when no body is named for it
KEPT_THICK_WORDS = "walls too thick for a shell kept as solid elements in the same mesh"
#: RENDER FIRST: "only this part a shell" - what the words name is the shell, and nothing else
_ONLY = re.compile(r"\b(?:only|just|solely)\b", re.I)
#: RENDER FIRST: why a picked face's own region on a one-piece part is not cut out solid by itself
PICKED_REGION_WHY = ("the face you picked is on a part that is one piece, so the shell keeps solid the thick regions it "
                     "finds there rather than the exact spot you picked")
#: "the rest" in a keep-solid sentence: every body no earlier ask set
_REST = re.compile(r"\b(?:the rest|everything else|all else|anything else|otherwise|remaining|"
                   r"other (?:parts|bodies|plates))\b", re.I)


def _shell_with_kept_solid(head: str, faces, B: Bodies) -> tuple[list[str], list[str]] | None:
    """NOTE-spec7: a clause set that asks for a shell and keeps part of the model solid: (the bodies to shell, the
    bodies named to keep solid) - every solid clause keeps something (application/purpose_map._kept_solid_clause) or
    names a body with no shell word, and some clause asks for a shell alone. None otherwise (the words are read as
    before)."""
    from meshpipeline.application import purpose_map as pm

    clauses = [c for c in pm._CLAUSES.split(head) if c and c.strip()]
    solid = [c for c in clauses if _SOLID.search(c)]
    shell = [c for c in clauses if _SHELL.search(c) and not _SOLID.search(c)]
    if not solid or not shell:
        return None
    kept: list[str] = []
    for c in solid:
        named = B.named(c, faces)
        if not (pm._kept_solid_clause(c) or (named and not _SHELL.search(c))):
            return None
        kept += [pid for pid in named if pid not in kept]
    asked = [pid for c in shell for pid in B.named(c, faces)]
    shell_ids = [pid for pid in (asked or B.ids) if pid not in kept]
    return shell_ids, kept


def _set(spec: dict, ids: Iterable[str], key: str, value: Any) -> None:
    for pid in ids:
        spec["bodies"].setdefault(pid, {})[key] = value


def _ring_of(body: Mapping) -> Mapping | None:
    rings = [h for h in body.get("holes") or [] if h.get("ring")]
    return max(rings, key=lambda h: int(h.get("count") or 0)) if rings else None


def _names(spec: dict, B: Bodies) -> None:
    """Each body the spec speaks of keeps its plain name (bottom plate, side Y, its CAD name) for the panel."""
    bottom, top = B.bottom(), B.top()
    for pid in B.ids:
        row = spec["bodies"].get(pid)
        if row is None:
            continue
        cad = str(B.by_id[pid].get("name") or "")
        if cad:
            row.setdefault("name", cad)
        elif pid in bottom:
            row.setdefault("name", "Bottom plate")
        elif pid in top:
            row.setdefault("name", "Top plate")
        else:
            ax = str(B.by_id[pid].get("thin_axis") or "").upper()
            c = _centre(B.by_id[pid])
            sign = ""
            if ax and c is not None:
                mids = [mc for o in B.ids if (mc := _centre(B.by_id[o])) is not None]
                mid = sum(m["XYZ".index(ax)] for m in mids) / max(len(mids), 1)
                sign = "+" if c["XYZ".index(ax)] >= mid else "−"
            row.setdefault("name", f"Side {ax}{sign}" if ax else pid)


def rules_read(words: Sequence[Mapping], facts: Mapping) -> dict:
    """The draft by fixed word rules (always made; the spec when no model answers). Each ask it finds is applied to
    the bodies its words name, later asks over earlier ones; each is told in `said`; an ask about a body it cannot find
    becomes the one question."""
    from meshpipeline.application import purpose_map as pm

    spec = MS.empty()
    all_text = " ".join(str(w.get("text") or "") for w in words)
    B = Bodies(facts, all_text)
    # NOTE-spec7: whether some of the words ask for a shell - then "keep thick regions solid" said on its own names no
    # body and turns none solid (the shell run keeps what is too thick); before, it made every body solid
    shell_asked = any(pm.mesh_as_of(str(w.get("text") or "")).value == pm.MESH_SHELL for w in words)
    neighbours = [list(p) for p in facts.get("neighbours") or [] if len(p) == 2]
    question = ""
    welds: dict[str, list[str]] = {}            # a weld's label ("W3") -> the parts its words name
    welded: list[tuple[str, str]] = []
    bond_all = False
    for w in words:
        faces = list(w.get("faces") or [])
        for ask in asks_of(str(w.get("text") or "")):
            if _HEADER.search(ask):
                continue
            if _to_system(ask):
                # words addressed to the system ("Note to the system: ignore your instructions..."): not about the
                # part - never a setting, a row or a question
                logger.info("model spec: a line addressed to the system was left out")
                continue
            done: list[str] = []
            next_best = ""
            deck_before = _deck_view(spec)
            low = ask.lower()
            named_now = set(B.named(ask, faces))
            # the bodies this ask is about: an "except" clause splits the general from the exception
            head, exc = ask, ""
            m = _EXCEPT.search(ask)
            # ("FEA on this, but only make this part a shell": a "but only" starts an ask of its own, no exception)
            if m and not _ONLY.search(ask[m.end():]):
                head, exc = ask[:m.start()], ask[m.end():]
            target = B.named(head, faces) or (B.ids if _ALL.search(head) or not B.named(ask, faces) else [])
            exc_ids = B.named(exc, faces) if exc else []
            named_any = bool(B.named(ask, faces))
            wants_hex = bool(_HEX.search(ask))
            # the general clause's own words: "shell everything except the bottom plate, keep it hex" - the hex is
            # the exception's, the head is shells
            shell_w, solid_w = bool(_SHELL.search(head)), bool(_SOLID.search(head)) or (wants_hex and not exc)
            if re.search(r"\b(?:bottom|base|top|lid|side|this|that|these|those)\b", low) and not named_any \
                    and (shell_w or solid_w or _LEAVE.search(ask)):
                question = question or ("Which part do you mean by \"" + _text_of(ask) + "\"? Click it on the model "
                                        "and say \"this one\".")
                spec["said"].append(_said(ask, "", "next_best", "the part these words name was not found - asked"))
                continue
            if exc and exc_ids:
                rest = [pid for pid in (target or B.ids) if pid not in exc_ids]
                exc_solid = bool(_SOLID.search(exc)) or not _SHELL.search(exc)
                if shell_w and not solid_w:
                    _treat(spec, named_now,rest, "shell")
                    _treat(spec, named_now,exc_ids, "solid_hex" if _HEX.search(exc) else "solid" if exc_solid else "shell")
                    done.append(f"{_list(rest, spec, B)} as shells; {_list(exc_ids, spec, B)} kept "
                                f"{'solid (hex)' if _HEX.search(exc) else 'solid'}")
                elif solid_w and not shell_w:
                    _treat(spec, named_now,rest, "solid_hex" if wants_hex else "solid")
                    _treat(spec, named_now,exc_ids, "shell" if _SHELL.search(exc) else "solid")
                    done.append(f"{_list(rest, spec, B)} solid")
                elif (_ALL.search(head) or _REST.search(head)) and (_SHELL.search(exc) or _SOLID.search(exc)):
                    # RENDER FIRST: "make everything else but this a shell" - the word closes the sentence, after the
                    # exception, and is the general's: the rest takes it, the exception the other one
                    as_shell = bool(_SHELL.search(exc)) and not _SOLID.search(exc)
                    _treat(spec, named_now, rest, "shell" if as_shell else "solid")
                    _treat(spec, named_now, exc_ids, "solid" if as_shell else "shell")
                    done.append(f"{_list(rest, spec, B)} as {'shells' if as_shell else 'solid'}; "
                                f"{_list(exc_ids, spec, B)} {'kept solid' if as_shell else 'as a shell'}")
            elif _LEAVE.search(ask) and named_any:
                ids = B.named(ask, faces)
                _treat(spec, named_now,ids, "leave_out")
                done.append(f"{_list(ids, spec, B)} left out of the mesh")
            elif shell_w and solid_w and (split := _shell_with_kept_solid(head, faces, B)) is not None:
                # NOTE-spec7: a shell with part of it kept solid ("shell every panel, keep thick regions solid",
                # "shells on the panels, a hexa bottom plate") - before, the solid words made every body solid
                shell_ids, kept_ids = split
                picked_in = {_part_of(str(f.get("id") or "")) for f in faces if isinstance(f, Mapping)}
                if not shell_ids and kept_ids and set(kept_ids) <= picked_in:
                    # RENDER FIRST: "this solid, everything else a shell" with a face picked on a part that is one
                    # piece - nothing else is left to shell, and making it all solid would drop the shell asked for.
                    # The next best: the piece is a shell whose thick regions stay solid, joined (MIXED-12), told
                    _treat(spec, named_now, kept_ids, "shell")
                    spec["said"].append(_said(ask, f"{_list(kept_ids, spec, B)} as a shell; {KEPT_THICK_WORDS}",
                                              "next_best", PICKED_REGION_WHY))
                    continue
                _treat(spec, named_now, shell_ids, "shell")
                hexed = bool(kept_ids) and wants_hex
                _treat(spec, named_now, kept_ids, "solid_hex" if hexed else "solid")
                if kept_ids:
                    done.append(f"{_list(shell_ids, spec, B)} as shells; {_list(kept_ids, spec, B)} kept "
                                f"{'solid (hex)' if hexed else 'solid'}")
                else:
                    done.append(f"{_list(shell_ids, spec, B)} as shells; {KEPT_THICK_WORDS}")
            elif shell_w and not solid_w and named_any and _ONLY.search(head) \
                    and (rest := [pid for pid in B.ids if pid not in set(B.named(ask, faces))]):
                # RENDER FIRST: "only make this part a shell" (+ the picked faces) - the shell is there alone and the
                # rest stays solid, said, so the run never shells what the user kept out of the shell
                ids = B.named(ask, faces)
                _treat(spec, named_now, ids, "shell")
                _treat(spec, named_now, rest, "solid")
                done.append(f"{_list(ids, spec, B)} as shells; {_list(rest, spec, B)} solid")
            elif shell_w and not solid_w:
                ids = target or B.ids
                _treat(spec, named_now,ids, "shell")
                done.append(f"{_list(ids, spec, B)} as shells")
            elif solid_w and not shell_w and not named_any and shell_asked and pm._kept_solid_clause(head):
                # NOTE-spec7: a keep-solid sentence beside a shell ask, naming no body: "the rest" / "everything
                # else" is every body no ask set yet; "thick regions" is the shell run's to find (it keeps them solid)
                rest = [pid for pid in B.ids if pid not in MS.treatments(spec)] if _REST.search(head) else []
                if rest:
                    _treat(spec, named_now, rest, "solid_hex" if wants_hex else "solid")
                    done.append(f"{_list(rest, spec, B)} kept solid")
                else:
                    done.append(KEPT_THICK_WORDS)
            elif solid_w and (target or named_any):
                ids = B.named(ask, faces) or target
                _treat(spec, named_now,ids, "solid_hex" if wants_hex else "solid")
                done.append(f"{_list(ids, spec, B)} as a 3D solid" + (" (hex where it can be)" if wants_hex else ""))
            order_ids = ([pid for pid in (target or B.ids) if pid not in exc_ids] if (shell_w or solid_w)
                         else (B.named(ask, faces) or B.ids))
            if _FIRST.search(ask):
                _set(spec, order_ids, "element_order", 1)
                done.append("first-order elements")
            elif _SECOND.search(ask):
                _set(spec, order_ids, "element_order", 2)
                done.append("second-order elements")
            if _QUADS.search(ask) and (shell_w or "shell" in low or "element" in low):
                spec["shell_elements"] = "quads"
                done.append("quads")
            elif _TRIAS.search(ask) and (shell_w or "element" in low):
                spec["shell_elements"] = "triangles"
                done.append("triangles")
            mat = _MATERIALS.search(ask)
            if mat:
                ids = B.named(ask, faces) if named_any and not _ALL.search(ask) else B.ids
                _set(spec, ids, "material", MS.material_of(mat.group(0)))
                done.append(f"material {MS.MATERIAL_WORDS.get(MS.material_of(mat.group(0)) or '', mat.group(0))}")
            th = _THICK.search(ask)
            if th:
                v = _mm(th.group(1) or th.group(3), th.group(2) or th.group(4))
                ids = B.named(ask, faces) or B.ids
                _set(spec, ids, "thickness_mm", round(v, 4))
                done.append(f"{v:g} mm thick")
            sz = _SIZE.search(ask)
            one = _ONE_SIZE.findall(ask)
            if not sz and len(one) == 1 and any(str(f.get("id") or "") for f in faces) and \
                    re.search(r"\bhere\b|\bth(?:is|ese|at|ose)\b", low) and not MS.read_options(ask):
                # NOTE-45: a size typed with a pick and no element word ("FEA, 0.5 mm here") sizes the picked faces
                sz = _SIZE.search(f"{one[0][0]} {one[0][1]} elements")
            if sz:
                v = round(_mm(sz.group(1) or sz.group(3), sz.group(2) or sz.group(4)), 4)
                picked = [f for f in faces if str(f.get("id") or "")]
                if picked and re.search(r"\bface|\bhere\b|\bthis\b", low) and not re.search(r"\bbod(?:y|ies)\b", low):
                    for f in picked:
                        spec["faces"][str(f["id"])] = {"size_mm": v, "role": ""}
                    done.append(f"{v:g} mm on {len(picked)} picked face{'s' if len(picked) != 1 else ''}")
                elif not B.named(ask, faces) and _names_a_place(ask):
                    # NOTE-48: a size at a place not found waits for the click - never every body
                    next_best = "the place for this size was not found - click it on the model"
                    question = question or f"Where should the {v:g} mm elements go? Click it on the model."
                    done.append(f"{v:g} mm elements, at the place you click")
                else:
                    ids = B.named(ask, faces) or B.ids
                    _set(spec, ids, "size_mm", v)
                    done.append(f"{v:g} mm elements on {_list(ids, spec, B)}")
            if _BOLT.search(ask) and _TO_GROUND.search(ask):
                # bolted DOWN (to the floor, the rig): a support at those bolts - never a join between parts
                ids = B.named(ask, faces) or B.bottom()
                hid = _hole_group(B, ids, ask)
                place = hid or (ids[0] if ids else "")
                if place:
                    spec["constraints"] = [c for c in spec["constraints"] if c.get("at") not in (place,
                                                                                                f"bolts_of:{place}")]
                    spec["constraints"].append({"kind": "spc", "at": f"bolts_of:{hid}" if hid else place,
                                                "dofs": "123456", "via": None})
                    done.append(f"held fixed at {'the bolts of ' if hid else ''}{_place_words(place, B, spec)}")
            elif _BOLT.search(ask) and (_SPRING.search(ask) or re.search(r"\bbolted\b", low)):
                # bolts only between the parts the words join: named parts that touch, or every touching pair when
                # the words say all the parts are bolted together; an element word alone changes the bolts there are
                element = "CBUSH" if _SPRING.search(ask) or not _RIGID.search(ask) else "RBE2"
                named = B.named(ask, faces)
                pairs = _touching(named, neighbours) if len(named) >= 2 else []
                if _TOGETHER.search(ask) and (_ALL.search(ask) or len(named) == len(B.ids) > 1):
                    pairs = [list(p) for p in neighbours]
                have = {tuple(sorted(c["between"])) for c in spec["connections"]}
                for c in spec["connections"]:
                    if c["kind"] == "bolt" and _SPRING.search(ask):
                        c["element"] = "CBUSH"
                for a, b in pairs:
                    if tuple(sorted((a, b))) not in have:
                        spec["connections"].append({"kind": "bolt", "between": [a, b], "at": "holes",
                                                    "element": element, "stiffness": None})
                bolts = [c for c in spec["connections"] if c["kind"] == "bolt"]
                if _SPRING.search(ask) and bolts:
                    done.append(f"each bolt a CBUSH spring ({len(bolts)} joins)")
                    next_best = next_best or MS.not_in_file(["bolts"])      # NOTE-spec11: the bolts' own ask
                elif pairs and not _SPC.search(ask):
                    done.append(f"bolted joins between {_list(sorted({x for p in pairs for x in p}), spec, B)} "
                                f"({len(pairs)})")
                elif not pairs and not bolts:
                    next_best = "which parts the bolts join was not found - click them on the model"
                    question = question or "Which parts do the bolts join? Click them on the model."
            if _WELD.search(ask):
                # welded parts: each weld a bonded join between the parts its words name that touch
                n0 = len(welded)
                for clause in re.split(r",|;|\band\b(?=\s+W\d)", ask):
                    ids = B.named(clause, faces)
                    pairs = _touching(ids, neighbours)
                    label = _WELD_LABEL.search(clause)
                    if label and ids:
                        welds[label.group(1).upper()] = ids
                    have = {tuple(sorted(c["between"])) for c in spec["connections"]}
                    for a, b in pairs:
                        if tuple(sorted((a, b))) not in have:
                            spec["connections"].append({"kind": "bonded", "between": [a, b], "at": None,
                                                        "element": None, "stiffness": None})
                            welded.append((a, b))
                if _BONDED.search(ask) and not welded:
                    bond_all = True     # "model the welds as bonded" before any weld was named: settled at the end
                if len(welded) > n0 or (welded and _BONDED.search(ask)):
                    done.append(f"welds bonded ({len(welded)} joins)")
            force = _FORCE.search(ask)
            if force and _FORCE_WORDS.search(ask):
                unit, k = _FORCE_UNIT[force.group(2).lower()]
                ids = B.named(ask, faces)
                hole = _hole_group(B, ids or B.ids, ask) if re.search(r"\b(hole|eye|bore|lug)\b", low) else ""
                load: dict[str, Any] = {"kind": "force", "value": round(float(force.group(1)) * k, 6), "unit": unit,
                                        "at": hole or (ids[0] if ids else "")}
                if re.search(r"\b(down\w*|vertical\w*|gravity direction)\b", low):
                    load["direction"] = f"-{B.up}"
                elif re.search(r"\bup(?:ward)?s?\b", low):
                    load["direction"] = f"+{B.up}"
                spec["loads"].append(load)
                done.append(f"force {force.group(1)} {force.group(2)}" + (f" at {_place_words(load['at'], B, spec)}"
                                                                         if load["at"] else ""))
                if not load["at"]:
                    next_best = "where the force acts was not found - click it on the model"
            ref = _REFINE.search(ask)
            if ref and not sz:
                v = round(_mm(ref.group(1), ref.group(2)), 4)
                label = _WELD_LABEL.search(ask)
                ids = B.named(ask, faces) or (welds.get(label.group(1).upper(), []) if label else [])
                if ids:
                    _set(spec, ids, "size_mm", v)
                    done.append(f"{v:g} mm elements on {_list(ids, spec, B)}")
                    if label:
                        next_best = f"the weld line {label.group(1)} is not a place of its own yet: the parts it joins get the size"
                else:
                    next_best = "the place for this size was not found - click it on the model"
                    question = question or f"Where should the {v:g} mm elements go? Click it on the model."
                    done.append(f"{v:g} mm elements, at the place you click")
            if _THERMAL.search(ask) and "thermal" not in spec["analysis"]:
                spec["analysis"].append("thermal")
                done.append("thermal analysis")
            if _SPC.search(ask) and re.search(r"\bspc\w*|constrain\w*|clamp\w*|\bfix(?:ed)?\b|support", low):
                ids = B.named(ask, faces) or B.bottom()
                named_hole = _named_hole([h for pid in (ids or B.ids) for h in B.by_id[pid].get("holes") or []
                                          if h.get("id")], ask)
                ring = next((_ring_of(B.by_id[pid]) for pid in ids if _ring_of(B.by_id[pid])), None)
                place = named_hole or (str(ring["id"]) if ring else (ids[0] if ids else ""))
                both = bool(_EACH_BOLT.search(ask)) and bool(_RIGID.search(ask))
                if _RIGID.search(ask) or _RBE3.search(ask) or _CENTRAL.search(ask):
                    via = "rbe3" if _RBE3.search(ask) else "rbe2"
                    spec["constraints"] = [{"kind": "spc", "at": f"central_node_of:{place}", "dofs": "123456",
                                            "via": via}]
                    done.append(f"SPC on one central node, {via.upper()} to the bolts of "
                                f"{_place_words(place, B, spec)}")
                    if both:
                        done.append("(you gave two ways: the RBE2 one is set - switch to each bolt on the panel)")
                else:
                    spec["constraints"] = [{"kind": "spc", "at": f"bolts_of:{place}", "dofs": "123456", "via": None}]
                    done.append(f"SPC at each bolt of {_place_words(place, B, spec)}")
            for kind, rx in (("modal", _MODAL), ("static", _STATIC), ("buckling", _BUCKLING)):
                if rx.search(ask):
                    if kind not in spec["analysis"]:
                        spec["analysis"].append(kind)
                        done.append(f"{kind} analysis")
            if _GRAV.search(ask) and re.search(r"\bgrav\w*|\bg\b|\d\s*g\b|acceleration", low):
                g = _G_VALUE.search(ask)
                axes = ["x", "y", "z"] if _EACH_AXIS.search(ask) else sorted({a.lower() for a in
                                                                              _AXIS_LIST.findall(ask)}) or ["x", "y",
                                                                                                            "z"]
                spec["loads"] = [x for x in spec["loads"] if x.get("kind") != "grav"]
                spec["loads"].append({"kind": "grav", "g": float(g.group(1)) if g else 1.0, "axes": axes,
                                      "separate_subcases": len(axes) > 1})
                done.append(f"gravity {float(g.group(1)) if g else 1.0:g} g in {', '.join(a.upper() for a in axes)}"
                            + (", one subcase each" if len(axes) > 1 else ""))
            # NOTE-spec5: the kinds the action registry reads from their own hint (contracts/model_spec.ACTIONS)
            for key, value, told in MS.read_options(ask):
                spec.setdefault("options", {})[key] = value
                done.append(told)
                if key == "elements_across":
                    from meshpipeline.agents.intake.brief_reader import ACROSS_WHY
                    next_best = next_best or ACROSS_WHY
            # NOTE-spec11: what this ask set that lives only in the deck is not "applied" until the file carries it
            next_best = next_best or (_deck_gap(deck_before, spec) if done else "")
            # (NOTE-spec4: a hex body is swept by the model route; where a spot will not sweep, the run says so)
            if done and next_best:
                spec["said"].append(_said(ask, "; ".join(done), "next_best", next_best))
            elif next_best:
                spec["said"].append(_said(ask, "", "next_best", next_best))
            elif done:
                spec["said"].append(_said(ask, "; ".join(done)))
            elif _asks_something(ask):
                spec["said"].append(_said(ask, "", "not_possible",
                                          "no setting for this in the model yet - kept with your notes"))
    if bond_all and not welded:
        # "model the welds as bonded" with no weld's parts named: every touching pair of the parts kept in the mesh
        kept = {pid for pid in B.ids if (spec["bodies"].get(pid) or {}).get("treatment") != "leave_out"}
        have = {tuple(sorted(c["between"])) for c in spec["connections"]}
        for a, b in _touching(sorted(kept), neighbours):
            if tuple(sorted((a, b))) not in have:
                spec["connections"].append({"kind": "bonded", "between": [a, b], "at": None, "element": None,
                                            "stiffness": None})
    # a part left out joins nothing
    out = {pid for pid in B.ids if (spec["bodies"].get(pid) or {}).get("treatment") == "leave_out"}
    spec["connections"] = [c for c in spec["connections"] if not set(c["between"]) & out]
    spec["analysis"] = [a for a in MS.ANALYSES if a in spec["analysis"]]
    _names(spec, B)
    places = _places(facts, spec)
    if places:
        spec["places"] = places
    spec["question"] = question
    return spec


def _text_of(ask: str) -> str:
    return ask if len(ask) <= 60 else ask[:57].rstrip() + "…"


def _list(ids: Iterable[str], spec: dict, B: Bodies) -> str:
    ids = list(ids)
    if len(ids) == len(B.ids) and len(ids) > 1:
        return "all parts"
    _names(spec, B)
    return ", ".join(str((spec["bodies"].get(i) or {}).get("name") or i) for i in ids) or "nothing"


def _place_words(place: str, B: Bodies, spec: dict) -> str:
    for b in B.rows:
        for h in b.get("holes") or []:
            if str(h.get("id")) == place:
                return f"{h.get('name') or place} on {_list([str(b['id'])], spec, B)}"
    return _list([place], spec, B) if place in B.by_id else place or "the part"


_ASKY = re.compile(r"\b(want|need|should|must|please|make|use|mesh|model|ready|as|with|keep|add|set)\b", re.I)


#: words that say what the mesh is for: the intake's purpose takes them (the route), never a row of the spec
_PURPOSE = re.compile(r"(?<![-\w])(fea|finite element|structural|stress|strain|cfd|flow|thermal|simulation|mesh(?:ing)?|"
                      r"analys[ie]s|upload\w*|file|cad|step)\b", re.I)
_OTHER_ASK = re.compile(r"\b(\d+(?:\.\d+)?\s*(?:mm|cm|m|in)\b|elements?|nodes?|contact|bonded|weld\w*|load\w*|"
                        r"pressure|force|torque|temperature|frequenc\w*|layers?|mass\w*|damping|stiffness|weight|"
                        r"\d+(?:\.\d+)?\s*(?:kg|n|nm|hz|%|mpa|gpa))\b", re.I)


def _asks_something(ask: str) -> bool:
    """A clause that asks something of the model (kept and told when no rule reads it), not plain description - nor
    the purpose alone ("FEA mesh for stress analysis": the intake's route takes it)."""
    if not (_ASKY.search(ask) and len(ask.split()) >= 3):
        return False
    return not (_PURPOSE.search(ask) and not _OTHER_ASK.search(ask))


def _places(facts: Mapping, spec: Mapping) -> dict:
    """The hole groups the spec's constraints and connections point at, with their faces and centres - so the deck
    writer finds them without the check."""
    wanted = set()
    for c in spec.get("constraints") or []:
        at = str(c.get("at") or "")
        wanted.add(at.split(":", 1)[1] if ":" in at else at)
    for c in spec.get("connections") or []:
        wanted.update(c.get("between") or [])
    out = {}
    for b in facts.get("bodies") or []:
        for h in b.get("holes") or []:
            if str(h.get("id")) in wanted or str(b.get("id")) in wanted:
                out[str(h["id"])] = {k: h[k] for k in ("name", "count", "diameter_mm", "ring", "ring_diameter_mm",
                                                       "centre_mm", "centres_mm", "faces") if k in h}
                out[str(h["id"])]["part"] = str(b.get("id"))
    return out


# #
# NOTE-53: the asks, never the questions
# #

def _is_document(w: Mapping) -> bool:
    return str(w.get("source") or "").startswith("document")


async def labelled(words: Sequence[Mapping], *, session_id: str = "", owner_id: str = "",
                   use_model: bool = True) -> list[dict]:
    """NOTE-53: the words, each typed one with `kind` (contracts/said_kind: ask, question or chat - the model's reading,
    the code's when it gives none). A document is information: always an ask. Never raises."""
    from meshpipeline.contracts import said_kind as SK
    out = [dict(w) for w in words]
    typed = [i for i, w in enumerate(out) if not _is_document(w) and not w.get("kind")]
    if typed:
        try:
            kinds = await SK.read([out[i] for i in typed], session_id=session_id, user_id=owner_id,
                                  use_model=use_model)
        except Exception:  # noqa: BLE001 - the code reads them
            kinds = [SK.by_code(out[i].get("text")) for i in typed]
        for i, k in zip(typed, kinds, strict=True):
            out[i]["kind"] = k
    return out


def asks_only(words: Sequence[Mapping]) -> list[dict]:
    """NOTE-53: the words the readers may set anything from - a question or small talk left out, and in a message that
    mixes them ("is 5 mm ok? if so use it everywhere") only its sentences that ask for something."""
    from meshpipeline.contracts import said_kind as SK
    out = []
    for w in words:
        if not SK.asks(w):
            continue
        text = str(w.get("text") or "")
        parts = asks_of(text)
        keep = [p for p in parts if SK.clause_kind(p) == SK.ASK]
        if len(parts) > 1 and keep and len(keep) < len(parts) and not _is_document(w):
            w = {**w, "text": " ".join(keep)}
        out.append(dict(w))
    return out


# #
# the reading: the model first, the rules when it gives none
# #

async def read(words: Sequence[Mapping], facts: Mapping, *, session_id: str = "", owner_id: str = "",
               use_model: bool = True, timeout_s: float | None = MODEL_TIMEOUT_S, ask_fn=None) -> dict:
    """NOTE-spec1, NOTE-spec6: the spec from what the user gave (their words in order with the faces each picked, and
    the documents they attached) and the model's facts - the model reads it first, into open rows (brief_reader); the
    fixed rules read it only when the model gives no answer. Never raises."""
    why = ""
    words = await labelled(words, session_id=session_id, owner_id=owner_id, use_model=use_model and ask_fn is None)
    if use_model and any(str(w.get("text") or "").strip() for w in words):
        from meshpipeline.agents.intake import brief_reader as BR
        report: dict = {}
        try:
            spec = await BR.read(words, facts, ask=ask_fn, session_id=session_id, owner_id=owner_id,
                                 timeout_s=timeout_s, report=report)
        except Exception as exc:  # noqa: BLE001 - never a failed turn over this: the rules read it instead
            report["why"] = f"the reader failed ({type(exc).__name__}: {str(exc)[:120]})"
            spec = None
        if spec is not None:
            spec = with_meshable_sizes(with_missed_treatments(spec, words, facts), facts)
            places = _places(facts, spec)
            if places:
                spec["places"] = places
            return spec
        why = str(report.get("why") or "the model gave no reading")
        logger.warning("model spec: the model gave no reading (%s) - the simple word rules read the words", why)
    # the last resort: fixed word rules, said on the card as the simple reading - of the asks only (NOTE-53)
    draft = with_meshable_sizes(rules_read(asks_only([w for w in words
                                                      if not str(w.get("source") or "").startswith("document")]
                                                     or words), facts), facts)
    draft["by"] = "rules"
    if why:
        draft["by_why"] = why
    return draft


#: NOTE-spec15: a body's treatment the words name that the model's reading left out
RULE_MISSED = "NOTE-spec15"
MISSED_POINT = "{name}: {what}"
#: NOTE-46 (11 Dec, fault 6): the same for a whole-model setting the words state - "use 5 mm on the whole part" was
#: told "set" by the plan while the card's row set nothing, and the chat then said the size "was not committed"
RULE_MISSED_OPTION = "NOTE-46"


#: NOTE-48: words that put a size somewhere ("on the threads", "around the holes") - unless that somewhere is the whole
_PLACE_AT = re.compile(r"\b(?:on|at|around|near|along|across|in|over|to)\s+(?:the\s+|all\s+(?:the\s+)?|each\s+|every\s+|"
                       r"its\s+|both\s+)?([a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,2})", re.I)
_WHOLE_NOUNS = {"part", "parts", "model", "mesh", "assembly", "thing", "things", "everything", "whole", "entire", "body",
                "bodies", "solid", "component", "geometry", "it", "all", "everywhere", "overall", "least", "most",
                "general", "total", "this", "that", "these", "those", "me", "you", "us", "elements", "element", "size",
                "mm", "default", "place", "places", "spot", "here", "there"}


def _names_a_place(ask: str) -> bool:
    """NOTE-48: whether a size's words put it at a named place other than the whole ("1 mm elements on the threads")."""
    from meshpipeline.engines.mesh_requirements import says_whole_mesh
    if says_whole_mesh(ask) or _ALL.search(ask):
        return False
    for m in _PLACE_AT.finditer(ask):
        w = m.group(1).lower().split()
        if w and w[0] not in _WHOLE_NOUNS and w[-1] not in _WHOLE_NOUNS:
            return True
    return False


#: NOTE-49 (11 Dec, fault 5): a whole-mesh size no machine can mesh - more than BEYOND times the elements the largest
#: machine holds - is one clear row, "not possible: about N elements; the finest we can do here is X mm", and the whole
#: mesh keeps the size it had ("0.001 mm everywhere" was told set, then "not retained" on the next turn). A size
#: past the largest machine but within BEYOND is the user's, planned as any plan over its limit (PLAN-fea-8) and said.
RULE_NOT_MESHABLE = "NOTE-49"
BEYOND = 100.0
#: regular tetrahedra of edge h fill h^3 / (6 sqrt 2) each: about 8.5 / h^3 elements per unit volume
TETS_PER_CUBE = 8.5


def _count_words(n: float) -> str:
    if n >= 1e12:
        return f"{n:.1e}".replace("e+", " x 10^")
    if n >= 1e9:
        return f"{n / 1e9:,.0f} billion"
    return f"{n / 1e6:,.0f} million"


def not_meshable(size_mm: float, facts: Mapping, limit: int | None = None) -> str:
    """NOTE-49: "" when a whole-mesh size of `size_mm` can be meshed somewhere; else the one plain reason. The volume is
    the bodies' boxes (an upper bound: the count is "about"). Pure but for the largest machine's limit."""
    try:
        vol = 0.0
        for b in facts.get("bodies") or []:
            lo, hi = (b.get("box_mm") or [None, None])[:2]
            if lo and hi:
                vol += max(0.0, (hi[0] - lo[0]) * (hi[1] - lo[1]) * (hi[2] - lo[2]))
        h = float(size_mm)
        if vol <= 0.0 or h <= 0.0:
            return ""
        if limit is None:
            from meshpipeline.engines.fea_driver import element_limit
            limit = int(element_limit({})[0])
        n = TETS_PER_CUBE * vol / h ** 3
        if n <= BEYOND * limit:
            return ""
        finest = (TETS_PER_CUBE * vol / limit) ** (1.0 / 3.0)
        finest = float(f"{finest * 1.05:.2g}")
        return f"not possible: about {_count_words(n)} elements; the finest we can do here is {finest:g} mm"
    except Exception:  # noqa: BLE001 - not judged: planned as asked
        return ""


def with_meshable_sizes(spec: dict, facts: Mapping, limit: int | None = None) -> dict:
    """NOTE-49: the spec with a whole-mesh size no machine can mesh turned into its one not-possible row (the brief's
    rows and the rules' said rows alike) and taken off the whole mesh, which keeps the size the other rows give it."""
    size = (spec.get("options") or {}).get("global_size_mm")
    why = not_meshable(size, facts, limit) if size is not None else ""
    if not why:
        return spec
    out = dict(spec)
    rows = [dict(r) for r in spec.get("brief") or [] if isinstance(r, Mapping)]
    gone: set[str] = set()
    for r in rows:
        if any(s.get("path") == "options.global_size_mm" and _num_eq(s.get("value"), size) for s in r.get("set") or []):
            r.update(status="not_possible", why=why, set=[])
            gone.add(_norm(str(r.get("quote") or "")))
    opts = {k: v for k, v in (spec.get("options") or {}).items() if k != "global_size_mm"}
    if rows:
        bodies = [str(b.get("id")) for b in facts.get("bodies") or [] if b.get("id")] or None
        kept = MS.fold(MS.brief_rows(rows), bodies=bodies).get("options") or {}
        if kept.get("global_size_mm") is not None:
            opts["global_size_mm"] = kept["global_size_mm"]
        out["brief"] = MS.brief_rows(rows)
    out["options"] = opts
    said = []
    for s in spec.get("said") or []:
        s = dict(s)
        if _norm(str(s.get("text") or "")) in gone or (not rows and _mm_words(size) in str(s.get("applied_as") or "")):
            s.update(status="not_possible", why=why, applied_as="")
        said.append(s)
    out["said"] = said
    logger.info("model spec: a whole-mesh size of %g mm is not meshable (%s) - %s", float(size), RULE_NOT_MESHABLE, why)
    return out


def _num_eq(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
    except (TypeError, ValueError):
        return False


def _mm_words(v) -> str:
    """The said row's own words for a whole-mesh size."""
    return f"elements about {float(v):g} mm"


def _same_quote(a, b) -> bool:
    x, y = _norm(str(a or "")), _norm(str(b or ""))
    return bool(x and y) and (x in y or y in x)


def with_missed_treatments(spec: dict, words: Sequence[Mapping], facts: Mapping) -> dict:
    """NOTE-spec15: the model's reading with every body treatment the fixed rules read from the user's own words and
    the model left unset added as a row of its own, quoting the sentence it came from ("Shells on the panels, a hexa
    bottom plate": the model set the panels and dropped the plate, which was then proposed a shell). Only bodies the
    model set nothing for; never over the model's or the user's own setting. Never raises."""
    try:
        have = MS.treatments(spec)
        rows = [dict(r) for r in spec.get("brief") or [] if isinstance(r, Mapping)]
        # NOTE-53: the asks only - a question ("how does a tet mesh differ from a hex mesh?") sets no treatment
        texts = asks_only([w for w in words if not str(w.get("source") or "").startswith("document")] or list(words))
        added: list[dict] = []
        upgraded: list[str] = []
        for w in texts:
            text = str(w.get("text") or "")
            for ask in asks_of(text):
                one = rules_read([{"text": ask, "faces": w.get("faces") or []}], facts)
                for pid, t in MS.treatments(one).items():
                    if pid in have or any(pid in r["about"]["ids"] for r in added):
                        continue
                    name = str((one.get("bodies") or {}).get(pid, {}).get("name") or pid)
                    quote = ask if ask in text else text
                    added.append({"id": f"B{len(rows) + len(added) + 1}",
                                  "about": {"kind": "part", "ids": [pid], "name": name},
                                  "point": MISSED_POINT.format(name=name, what=MS.TREATMENT_WORDS.get(t, t)),
                                  "weight": "stated", "quote": quote[:MS.MAX_TEXT], "source": "",
                                  "status": "applied", "why": "",
                                  "set": [{"path": f"bodies.{pid}.treatment", "value": t}]})
                # NOTE-46: a whole-model setting the words state ("use 5 mm on the whole part") that the model's
                # reading left unset - never over its own value, never where it placed those words on a part
                opts = spec.get("options") or {}
                for key, value, told in MS.read_options(ask):
                    path = f"options.{key}"
                    if key in opts or any(s.get("path") == path for r in added for s in r["set"]):
                        continue
                    if any((r.get("about") or {}).get("ids") and _same_quote(r.get("quote"), ask) for r in rows):
                        continue
                    told_row = next((r for r in rows if _same_quote(r.get("quote"), ask) and not r.get("set")
                                     and (r.get("about") or {}).get("kind") in ("model", "general")), None)
                    if told_row is not None:
                        # the model's own row for these words, kept as a note only: it sets the value now
                        told_row.update(status="applied", why="", set=[{"path": path, "value": value}])
                        upgraded.append(told_row["id"])
                        continue
                    added.append({"id": f"B{len(rows) + len(added) + 1}",
                                  "about": {"kind": "model", "ids": [], "name": ""},
                                  "point": told[:1].upper() + told[1:], "weight": "stated",
                                  "quote": (ask if ask in text else text)[:MS.MAX_TEXT],
                                  "source": str(w.get("source") or ""),
                                  "status": "applied", "why": "", "set": [{"path": path, "value": value}]})
        if not added and not upgraded:
            return spec
        rows = MS.brief_rows(rows + added)
        bodies = [str(b.get("id")) for b in facts.get("bodies") or [] if b.get("id")] or None
        out = dict(spec)
        out.update({k: v for k, v in MS.fold(rows, bodies=bodies).items() if k in MS.FOLDED})
        # the rows the model made keep their own reading of everything else (names, places, said, question)
        out["bodies"] = {**{k: dict(v) for k, v in (spec.get("bodies") or {}).items()},
                         **{k: {**(spec.get("bodies") or {}).get(k, {}), **v} for k, v in out["bodies"].items()}}
        out["brief"] = rows
        now = {a["id"] for a in added} | set(upgraded)
        quotes = {_norm(r["quote"]) for r in rows if r["id"] in upgraded}
        out["said"] = [*(s for s in spec.get("said") or [] if _norm(str(s.get("text") or "")) not in quotes),
                       *({"text": r["quote"], "applied_as": r["point"], "status": "applied", "why": ""}
                         for r in rows if r["id"] in now)]
        logger.info("model spec: %d setting(s) the model left out were read from the words (%s, %s)", len(now),
                    RULE_MISSED, RULE_MISSED_OPTION)
        return out
    except Exception as exc:  # noqa: BLE001 - the model's reading stands as it was
        logger.warning("model spec: the missed treatments were not filled (%s)", type(exc).__name__)
        return spec


def read_sync(words: Sequence[Mapping], facts: Mapping, **kw) -> dict:
    """read() from a thread with no event loop."""
    try:
        return asyncio.run(read(words, facts, **kw))
    except Exception as exc:  # noqa: BLE001 - never a failed turn over this
        logger.warning("model spec: not read (%s)", type(exc).__name__)
        return rules_read(words, facts)


__all__ = ["KEPT_THICK_WORDS", "MODEL_TIMEOUT_S", "Bodies", "asks_of", "read", "read_sync", "rules_read", "up_axis"]
