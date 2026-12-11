# Responsibility: Say a body (an assembly part, Part_k) to the user by the name the Parts list shows - the file's own name
# when it has a real one, else "part k" - so the chat, the plan card and the result all name it alike.
# Boundaries: pure; no imports above contracts. Callers hand in the names they hold (the facts' table, the spec's bodies,
# the plan's part sizes).
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

#: NOTE-52 (11 Dec, H02): ONE NAME FOR A BODY EVERYWHERE. The result said "Mesh part 6 as a solid", "Part_6 tied to the
#: shells" and "You asked for 3 mm elements on Part_2, Part_6", and the chat "recorded for part 6", on a file whose
#: bodies are named Block, Bottom_Plate and Y_Panel - the names its Parts list showed.
RULE = "NOTE-52"

#: an exporter's generic names: say nothing, never shown ("Body1", "Solid_12", "p5 (3)")
_JUNK_NAME = re.compile(r"^(?:p|pt|part|body|solid|shape|component|comp|feature|brep|item|mesh|object|obj|unnamed|"
                        r"default|copy|instance|occurrence|occ)?[\s_\-.#:]*\d*(?:\s*[(\[<]\d+[)\]>])?$", re.I)
#: a body's id: "Part_6" (the plan's) or "6" (the facts' and the model spec's own)
_PART_ID = re.compile(r"^(?:Part_)?(\d+)$")
#: a name that is only an id said back ("Part_6", "part 6"): no name
_ID_SAID = re.compile(r"^part[\s_]*\d+$", re.I)


def readable(name: object) -> str:
    """A CAD part name shown to the user only when it reads as a name ("Bolt M8", "Rail"); "p5 (3)", "Body1",
    "Solid_12" and the like say nothing and are left out ("")."""
    n = " ".join(str(name or "").split())
    letters = re.sub(r"[^A-Za-z]", "", n)
    if len(letters) < 3 or _JUNK_NAME.match(n) or re.fullmatch(r"[A-Za-z]{0,2}[\d\W_]+", n):
        return ""
    return n[:40]


def number(bid: str) -> str:
    """The body's number as the Parts list shows it ("6" for Part_6 or 6), or "" for an id of another kind."""
    m = _PART_ID.match(str(bid or ""))
    return m.group(1) if m else ""


def name_in(bid: str, names: Mapping[str, object] | None) -> object:
    """The name `names` holds for a body under any of its ids: "Part_6", or "6" as the facts and the model spec key it
    (H02, 11 Dec: the spec's "Block" under "6" was missed for Part_6, and the result said "Mesh part 6 as a solid")."""
    names = names or {}
    k = number(str(bid))
    for key in (str(bid), k, f"Part_{k}" if k else ""):
        if key and names.get(key):
            return names[key]
    return None


def said(bid: str, names: Mapping[str, object] | None = None, *, one: bool = False) -> str:
    """The body as the user knows it: its file name when that reads as one, else "your part" on a one-body model
    (`one`), else "part k". An id of another kind is returned as it is."""
    own = readable(name_in(bid, names))
    if own:
        return own
    if one:
        return "your part"
    k = number(str(bid))
    return f"part {k}" if k else str(bid)


def listed(ids: Iterable[str], names: Mapping[str, object] | None = None, *, one: bool = False) -> str:
    """Several bodies in one phrase: "Block", "Block and Y_Panel", "Block, Y_Panel and part 3"."""
    got = [said(i, names, one=one) for i in ids]
    if not got:
        return ""
    return got[0] if len(got) == 1 else ", ".join(got[:-1]) + " and " + got[-1]


def is_id_said(name: object) -> bool:
    """True for a "name" that only says an id back ("Part_6", "part 6") or is empty."""
    n = " ".join(str(name or "").split())
    return not n or bool(_ID_SAID.match(n))


def of_spec(spec: Mapping | None) -> dict[str, str]:
    """The names a model spec's bodies carry (id -> name; a body with none is left out)."""
    bodies = (spec or {}).get("bodies") if isinstance(spec, Mapping) else None
    return {str(k): str(v.get("name")) for k, v in (bodies or {}).items()
            if isinstance(v, Mapping) and v.get("name") and not is_id_said(v.get("name"))}


def of_rows(rows: Iterable[object] | None) -> dict[str, str]:
    """The names a list of {"id", "name"} rows carries (the facts' bodies, the plan's part sizes, the Parts list)."""
    return {str(r["id"]): str(r.get("name") or "") for r in rows or []
            if isinstance(r, Mapping) and r.get("id") and r.get("name")}


__all__ = ["RULE", "is_id_said", "listed", "name_in", "number", "of_rows", "of_spec", "readable", "said"]
