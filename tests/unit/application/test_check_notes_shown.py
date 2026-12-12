# Responsibility: Verify NOTE-shown - the check screen shows its notes in plain words: the openings finder's own
# working (mouths, flat ends, skin gaps, odd flat faces) and rule ids never reach it (dev, 11 Dec, the yacht as
# external CFD); the stored proposal keeps them all.
from __future__ import annotations

from meshpipeline.application.check_notes import shown

#: the yacht's notes, as its check stored them
YACHT = [
    "4 odd flat faces against 5 mouth-like ones, so it reads as a machined body in a flow, not a fluid passage",
    "4 gap(s) in the drawn skin of this solid are where its tessellation left a face bare, not holes in the part, "
    "and are not proposed as openings (INS-22)",
    "5 flat end(s) of solid material are proposed as not openings: no space inside the part reaches them, so the "
    "fluid inside it could never get there; the space inside it opens where its inside-space map finds mouths "
    "(INS-15)",
    "the part's faces gave 0 opening(s); its inside-space map found 4 mouth(s) of its passages, proposed as the "
    "openings (measured on the drawn skin: close, not exact)",
    "39 of 143 objects could not be read as exact surfaces (DMY32  SD Dach and 35 more); they are meshed from the "
    "triangles Rhino saved",
    "The CAD check found 149 problems: hole or open surface (149). Repair + mesh fixes them first.",
    "This is a yacht body for external CFD, so the marked locations are hull/deck surface features rather than "
    "fluid openings.",
    "The flow is proposed along -x: the nose in the pictures, along the shape's own axis.",
]


def test_the_working_and_the_rule_ids_stay_off_the_screen():
    got = shown(YACHT)
    assert got == YACHT[4:]
    joined = " ".join(got)
    for word in ("INS-", "mouth", "tessellation", "odd flat", "inside-space"):
        assert word not in joined


def test_a_plain_note_keeps_its_words_and_loses_only_its_rule_id():
    assert shown(["The unit is read as millimetres (UNIT-7).", "Up is +Z (UP-2, UP-3): as drawn."]) == [
        "The unit is read as millimetres.", "Up is +Z: as drawn."]
    # counts in brackets are words, not rule ids
    assert shown(["hole or open surface (149)"]) == ["hole or open surface (149)"]
    assert shown(["", None, "same", "same"]) == ["same"]
