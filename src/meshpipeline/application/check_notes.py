# Responsibility: NOTE-shown - which of the check's notes the user's screen shows, in plain words: the inside-space
#       reading's own working (mouths, flat ends, skin gaps, odd flat faces) stays out, and a rule id never shows.
# Boundaries: pure; the stored proposal keeps every note (the model and the chat read them there) - only what is
#       served to the screen is filtered (api/v1/geometry).
# Collaborates with: application/geometry_check.py (writes the notes), cad/scout.py (the shape's reading).
"""THE CHECK'S NOTES ON THE SCREEN (dev, 11 Dec, the yacht as external CFD): the stage listed "(INS-22)", "(INS-15)",
"4 odd flat faces against 5 mouth-like ones, so it reads as a machined body in a flow, not a fluid passage", "its
inside-space map found 4 mouth(s)" and "4 gap(s) in the drawn skin of this solid are where its tessellation left a
face bare" - the openings finder's working, on a body the flow goes around with no opening at all. The openings table
already shows what that working concluded; its reasons are ours, not the user's."""
from __future__ import annotations

import re

RULE = "NOTE-shown"
#: notes of the inside-space reading's own working: tagged with its rules (INS-n), or these untagged ones
_WORKING = re.compile(r"\(INS-\d+[a-z]?\)|inside-space map|mouth-like|odd flat faces|drawn skin|"
                      r"\bmouth\(s\)|tessellation", re.I)
#: a rule id in brackets ("(UNIT-7)", "(INS-13, INS-15)")
_RULE_ID = re.compile(r"\s*\((?:[A-Z][A-Z0-9]*-[A-Za-z0-9]+[a-z]?)(?:\s*[,/]\s*[A-Z][A-Z0-9]*-[A-Za-z0-9]+)*\)")


def shown(notes) -> list[str]:
    """The notes the screen shows: the working ones left out, rule ids cut, nothing empty or repeated. Pure."""
    out: list[str] = []
    for n in notes or ():
        text = str(n or "")
        if not text.strip() or _WORKING.search(text):
            continue
        text = _RULE_ID.sub("", text).strip()
        if text and text not in out:
            out.append(text)
    return out


__all__ = ["RULE", "shown"]
