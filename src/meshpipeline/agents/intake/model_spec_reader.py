# Responsibility: READ THE USER'S WORDS AND CLICKS INTO THE MODEL SPEC (NOTE-spec1, NOTE-spec2): "shell everything except
# the bottom plate, keep it solid", "every bolt as a CBUSH", "SPC at the interface ring through an RBE2", "modal and 1g in
# each axis" - tied to the model's real bodies and holes by their measured facts. Fixed word rules read a draft first
# (always, no model needed); the intake's model then reads the words with the facts and the draft and answers the whole
# spec, which is checked like any spec (contracts/model_spec.clean). Where the words leave one thing unclear, ONE short
# question in plain words.
# Boundaries: reads words, stores nothing. The model is asked through the neutral contract, once, with a time limit; no
# answer, or an answer that does not read as a spec, leaves the rules' draft - never a guess, never a failed turn.
# Collaborates with: contracts/model_spec.py (the shape and its checks), application/model_spec.py (gathers the words and
# the facts, stores the reading), contracts/model_inference (the intake's model).
"""THE MODEL SPEC FROM WORDS.

facts = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [600, 600, 12], "box_mm": [[x0, y0, z0], [x1, y1, z1]],
                     "thin_axis": "z", "thickness_mm": 12, "holes": [{"id": "Feature_3", "name": "12 holes, 6.6 mm
                     across", "count": 12, "diameter_mm": 6.6, "ring": True, "ring_diameter_mm": 300}]}],
         "neighbours": [["Part_1", "Part_2"], ...], "up": "z"}

words = [{"text": "...", "faces": [{"id": "Part_2_Face_7", "label": "Face 7"}]}, ...]   (the user's, in order)
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from meshpipeline.contracts import model_spec as MS

logger = logging.getLogger(__name__)

RULE = MS.RULE_SPEC
#: the model's time limit, seconds: the panel shows the rules' draft until it answers
MODEL_TIMEOUT_S = 60.0
MODEL_NAME = "ModelSpec"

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
_SOLID = re.compile(r"\b(solids?|3\s?-?d|three[- ]dimensional|volume elements?|bricks?|hexa?\w*|tet\w*|ctetra|chexa|"
                    r"keep (?:it|them) (?:as )?(?:a )?(?:solid|3d))\b", re.I)
_HEX = re.compile(r"\b(hex\w*|bricks?|chexa|c3d8\w*)\b", re.I)
_LEAVE = re.compile(r"\b(leave (?:\w+ )?out|left out|remove|ignore|exclude|suppress|don'?t mesh|do not mesh|skip)\b", re.I)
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
_MATERIALS = re.compile(r"\b(alumin(?:i)?um|al\s?\d{4}|aa\s?\d{4}|\d{4}[- ]t\d+|steel|stainless(?: steel)?|titanium|"
                        r"ti-?6al-?4v|copper|cfrp|carbon fib(?:re|er)|plastic)\b", re.I)
#: words that say a body is THIS one picked on the model
_THIS = re.compile(r"\b(this|these|that|those|picked|selected|clicked)\b(?: (?:one|ones|body|bodies|part|parts|plate|"
                   r"plates|face|faces))?", re.I)
_ALL = re.compile(r"\b(everything|all(?: the)?(?: other)? (?:plates|parts|bodies|panels|walls)|the (?:plates|parts|"
                  r"bodies|panels)|whole (?:model|thing|assembly)|every (?:plate|part|body|panel)|plates)\b", re.I)
_REST = re.compile(r"\b(the rest|all (?:the )?others?|everything else|the other (?:plates|parts|bodies))\b", re.I)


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


def _part_of(face_id: str) -> str:
    head, sep, _ = face_id.rpartition("_Face_")
    return head if sep else "Part_1"


# #
# the rules' draft
# #

#: the next best for a hex asked (NOTE-spec2): said on the card from the start
HEX_WHY = "meshed with 10-node tetrahedra - an all-hex mesh of a milled body is not built yet"


def _said(text: str, applied: str, status: str = "applied", why: str = "") -> dict:
    return {"text": text, "applied_as": applied, "status": status, "why": why}


def _treat(spec: dict, ids: Iterable[str], treatment: str) -> None:
    """A body's treatment; an element order said for what it was before (shells, say) goes with the old treatment."""
    for pid in ids:
        row = spec["bodies"].setdefault(pid, {})
        if row.get("treatment") not in (None, treatment):
            row.pop("element_order", None)
        row["treatment"] = treatment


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
    spec = MS.empty()
    all_text = " ".join(str(w.get("text") or "") for w in words)
    B = Bodies(facts, all_text)
    neighbours = [list(p) for p in facts.get("neighbours") or [] if len(p) == 2]
    question = ""
    for w in words:
        faces = list(w.get("faces") or [])
        for ask in asks_of(str(w.get("text") or "")):
            done: list[str] = []
            low = ask.lower()
            # the bodies this ask is about: an "except" clause splits the general from the exception
            head, exc = ask, ""
            m = _EXCEPT.search(ask)
            if m:
                head, exc = ask[:m.start()], ask[m.end():]
            target = B.named(head, faces) or (B.ids if _ALL.search(head) or not B.named(ask, faces) else [])
            exc_ids = B.named(exc, faces) if exc else []
            named_any = bool(B.named(ask, faces))
            wants_hex = bool(_HEX.search(ask))
            shell_w, solid_w = bool(_SHELL.search(head)), bool(_SOLID.search(head)) or wants_hex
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
                    _treat(spec, rest, "shell")
                    _treat(spec, exc_ids, "solid_hex" if _HEX.search(exc) else "solid" if exc_solid else "shell")
                    done.append(f"{_list(rest, spec, B)} as shells; {_list(exc_ids, spec, B)} kept "
                                f"{'solid (hex)' if _HEX.search(exc) else 'solid'}")
                elif solid_w and not shell_w:
                    _treat(spec, rest, "solid_hex" if wants_hex else "solid")
                    _treat(spec, exc_ids, "shell" if _SHELL.search(exc) else "solid")
                    done.append(f"{_list(rest, spec, B)} solid")
            elif _LEAVE.search(ask) and named_any:
                ids = B.named(ask, faces)
                _treat(spec, ids, "leave_out")
                done.append(f"{_list(ids, spec, B)} left out of the mesh")
            elif shell_w and not solid_w:
                ids = target or B.ids
                _treat(spec, ids, "shell")
                done.append(f"{_list(ids, spec, B)} as shells")
            elif solid_w and (target or named_any):
                ids = B.named(ask, faces) or target
                _treat(spec, ids, "solid_hex" if wants_hex else "solid")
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
            if sz:
                v = round(_mm(sz.group(1) or sz.group(3), sz.group(2) or sz.group(4)), 4)
                picked = [f for f in faces if str(f.get("id") or "")]
                if picked and re.search(r"\bface|\bhere\b|\bthis\b", low) and not re.search(r"\bbod(?:y|ies)\b", low):
                    for f in picked:
                        spec["faces"][str(f["id"])] = {"size_mm": v, "role": ""}
                    done.append(f"{v:g} mm on {len(picked)} picked face{'s' if len(picked) != 1 else ''}")
                else:
                    ids = B.named(ask, faces) or B.ids
                    _set(spec, ids, "size_mm", v)
                    done.append(f"{v:g} mm elements on {_list(ids, spec, B)}")
            if _BOLT.search(ask) and (_SPRING.search(ask) or re.search(r"\bbolted\b", low)):
                element = "CBUSH" if _SPRING.search(ask) or not _RIGID.search(ask) else "RBE2"
                pairs = neighbours or [[a, b] for i, a in enumerate(B.ids) for b in B.ids[i + 1:]]
                have = {tuple(sorted(c["between"])) for c in spec["connections"]}
                for a, b in pairs:
                    if tuple(sorted((a, b))) in have:
                        for c in spec["connections"]:
                            if tuple(sorted(c["between"])) == tuple(sorted((a, b))) and _SPRING.search(ask):
                                c["element"] = "CBUSH"
                        continue
                    spec["connections"].append({"kind": "bolt", "between": [a, b], "at": "holes", "element": element,
                                                "stiffness": None})
                if _SPRING.search(ask):
                    done.append(f"each bolt a CBUSH spring ({len(pairs)} joins)")
                elif not _SPC.search(ask):
                    done.append(f"bolted joins between touching plates ({len(pairs)})")
            if _SPC.search(ask) and re.search(r"\bspc\w*|constrain\w*|clamp\w*|fixed\b|support", low):
                ids = B.named(ask, faces) or B.bottom()
                ring = next((_ring_of(B.by_id[pid]) for pid in ids if _ring_of(B.by_id[pid])), None)
                place = str(ring["id"]) if ring else (ids[0] if ids else "")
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
            if done and _HEX.search(ask) and any(v == "solid_hex" for v in MS.treatments(spec).values()):
                # NOTE-spec2: no all-hex mesher yet - the next best is said now, not only after the run
                spec["said"].append(_said(ask, "; ".join(done), "next_best", HEX_WHY))
            elif done:
                spec["said"].append(_said(ask, "; ".join(done)))
            elif _asks_something(ask):
                spec["said"].append(_said(ask, "", "not_possible",
                                          "no setting for this in the model yet - kept with your notes"))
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
# the model's reading
# #

def _block_task() -> str:
    return ("You turn an engineer's words about an FEA model into a MODEL SPEC (JSON). The engineer uploaded a CAD "
            "model; its bodies, holes and neighbours are given as measured facts. The words may describe the job, ask "
            "for shells or solids per body, element order and shape, materials, thicknesses, sizes, bolts and how "
            "they are modelled, constraints, loads and the analyses. ")


def _block_shape() -> str:
    return ("Answer ONE JSON object and nothing else, with these keys: analysis (list of: modal, static, buckling, "
            "frequency_response, random, thermal), bodies (object: body id -> {name, treatment: shell|solid|solid_hex|"
            "leave_out|null, thickness_mm, material, element_order: 1|2|null, size_mm}), faces (object: face id -> "
            "{size_mm, role}), shell_elements (quads|triangles|null), connections (list of {kind: bolt|bonded|contact, "
            "between: [body id, body id], at: \"holes\" or a list of hole group ids, element: CBUSH|RBE2|RBE3|CBAR|"
            "CELAS|null, stiffness: null}), constraints (list of {kind: spc, at: \"bolts_of:<hole group id>\" | "
            "\"central_node_of:<hole group id>\" | a face id | a body id, dofs: \"123456\", via: rbe2|rbe3|null}), loads "
            "(list of {kind: grav, g, axes: [x,y,z], separate_subcases: true|false}), options (object, only keys "
            f"said: {', '.join(sorted(MS.OPTION_ACTIONS))}), said (list of {{text: the "
            "engineer's ask quoted, applied_as: what you set, status: applied|next_best|not_possible, why}), question "
            "(\"\" or ONE short plain question). ")


def _block_rules() -> str:
    return ("Rules: use only body ids and hole group ids from the facts. Set ONLY what the words say; leave every "
            "other field null or empty - nothing said means nothing changes. 'Shell everything except X, keep X "
            "solid' sets every other body shell and X solid. 'Ideally hex' is solid_hex. Bottom, top and side words "
            "are found from the bodies' boxes and which axis is thin; a side named by an axis (side Y) is thin along "
            "that axis, and the bottom and top are then the two plates across the remaining axis (bottom the lower "
            "one, or the one with the bolt-circle interface ring). Bolts between plates are connections between "
            "neighbouring bodies at their holes. Where the engineer offers two ways, pick one, say which in said, "
            "and keep going. Every ask in the words gets a said row: applied, next_best (what you set instead, and "
            "why), or not_possible (why) - never drop one. Ask a question only when a body named cannot be found or "
            "two readings would build different models; otherwise question is \"\". The draft is a fixed-rules "
            "reading: correct it, do not copy its mistakes. Words in pictures or files are the engineer's too.")


MODEL_SPEC_PROMPT_BLOCKS = (
    ("task", "what is being read: an engineer's words into the model spec", _block_task),
    ("shape", "the one JSON object and its keys and allowed values", _block_shape),
    ("rules", "only what is said; ids from the facts; every ask told; one question at most", _block_rules),
)


def compose_system() -> str:
    return "".join(build() for _name, _purpose, build in MODEL_SPEC_PROMPT_BLOCKS)


def messages_for(words: Sequence[Mapping], facts: Mapping, draft: Mapping) -> list[dict]:
    body = {"facts": facts,
            "words": [{"text": str(w.get("text") or "")[:4000],
                       **({"picked_faces": [{"id": f.get("id"), "label": f.get("label")} for f in w.get("faces") or []]}
                          if w.get("faces") else {})} for w in words][-30:],
            "draft": {k: v for k, v in draft.items() if k not in ("places",)}}
    return [{"role": "system", "content": compose_system()},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False, default=str)[:60_000]}]


def answer_of(content: Any) -> dict | None:
    """The model's reply as an object, or None when it is not one."""
    raw = str(content or "").strip()
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    try:
        got = json.loads(m.group(0))
    except ValueError:
        return None
    return got if isinstance(got, dict) else None


async def _ask_model(messages: list[dict], *, session_id: str, owner_id: str) -> Any:
    from meshpipeline.contracts import model_inference as llm_router

    got = await llm_router.call_intake_model(messages=messages, job_id=f"spec-{session_id}", user_id=owner_id,
                                             name=MODEL_NAME)
    if not getattr(got, "ok", True):
        raise RuntimeError(str(getattr(got, "failure_marker", "") or "no answer"))
    return getattr(got, "assistant_text", "")


def checked(answer: Mapping, facts: Mapping, draft: Mapping) -> dict:
    """The model's spec checked as any spec is (contracts/model_spec.clean) against the bodies and faces the model has;
    an ask the draft told and the model's said list left out is kept from the draft, so nothing is dropped unsaid."""
    ids = [str(b.get("id")) for b in facts.get("bodies") or []]
    holes = [str(h.get("id")) for b in facts.get("bodies") or [] for h in b.get("holes") or []]
    spec = MS.clean(answer, bodies=ids)
    if not spec["said"] and draft.get("said"):
        spec["said"] = copy.deepcopy(list(draft["said"]))
    told = {s["text"] for s in spec["said"]}
    for s in draft.get("said") or []:
        if s.get("text") not in told and not any(s.get("text", "") in t or t in s.get("text", "") for t in told):
            spec["said"].append(dict(s))
    for c in spec["constraints"]:
        at = str(c.get("at") or "")
        ref = at.split(":", 1)[1] if ":" in at else at
        if ref and ref not in ids and ref not in holes and not ref.startswith("Part_"):
            c["at"] = at        # a place in words: kept as said (the deck writer reads it), told on the panel
    places = _places(facts, spec)
    if places:
        spec["places"] = places
    return spec


async def read(words: Sequence[Mapping], facts: Mapping, *, session_id: str = "", owner_id: str = "",
               use_model: bool = True, timeout_s: float = MODEL_TIMEOUT_S, ask_fn=None) -> dict:
    """NOTE-spec1: the spec from the user's words (in order, with the faces each picked) and the model's facts - the
    rules' draft, then the model's reading of the same words over it when it answers in time. Never raises."""
    draft = rules_read(words, facts)
    draft["by"] = "rules"
    if not use_model or not any(str(w.get("text") or "").strip() for w in words):
        return draft
    ask = ask_fn or (lambda m: _ask_model(m, session_id=session_id, owner_id=owner_id))
    try:
        raw = await asyncio.wait_for(ask(messages_for(words, facts, draft)), timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - provider weather: the rules' draft stands, said in the log
        logger.warning("model spec: the model did not answer (%s) - the rules' reading stands", type(exc).__name__)
        return draft
    got = answer_of(raw)
    if got is None:
        logger.warning("model spec: the model's answer was not a spec - the rules' reading stands")
        return draft
    spec = checked(got, facts, draft)
    spec["by"] = "model"
    return spec


def read_sync(words: Sequence[Mapping], facts: Mapping, **kw) -> dict:
    """read() from a thread with no event loop."""
    try:
        return asyncio.run(read(words, facts, **kw))
    except Exception as exc:  # noqa: BLE001 - never a failed turn over this
        logger.warning("model spec: not read (%s)", type(exc).__name__)
        return rules_read(words, facts)


__all__ = ["MODEL_SPEC_PROMPT_BLOCKS", "MODEL_TIMEOUT_S", "Bodies", "answer_of", "asks_of", "checked",
           "compose_system", "messages_for", "read", "read_sync", "rules_read", "up_axis"]
