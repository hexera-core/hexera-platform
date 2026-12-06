# Responsibility: Settle the external-flow set-up the geometry check proposes - which way the air
# flows and whether the part stands on the ground - from, in this order, the user's own words
# (application/setup_words), the measured shape by rule, and only then the pictures' nose; say how
# sure each is and where it came from, ask one short question where it is unsure, and write the
# two plain lines the card shows (SETUP-1..SETUP-5).
# Boundaries: pure. It reads the scout's facts and the proposal as geometry_check drew it, and
# returns the fields to lay over it. No model, no file, no store.
from __future__ import annotations

from meshpipeline.application.setup_words import SetupWords
from meshpipeline.contracts.geometry_fields import (
    AXES,
    DEFAULT_UP,
    length_along,
    long_up_axis,
    up_or_default,
    up_settled_of,
)

#: Rule ids (docs/RULES.md, the SETUP family: placeholders until the rulebook numbers them).
WORDS_RULE, LENGTH_RULE, PICTURES_RULE, GROUND_RULE, ASK_RULE = (
    "SETUP-1", "SETUP-2", "SETUP-3", "SETUP-4", "SETUP-5")
#: Below this the direction is a guess: the card marks it "please check" and asks one question.
DIRECTION_SURE = 0.6
#: A body this much longer than it is wide is SLENDER: its flow runs along its length (a car, a
#: hull, a fuselage, a rocket). A squarer body says nothing by its plan alone.
SLENDER = 1.3
#: How sure the length rule is on its own (no other reading agrees): a guess the card asks about.
LENGTH_CONFIDENCE = 0.5
#: ...and when the body stands on supports or lies flat on its underside (a vehicle, a bluff body
#: on the ground): the common case, said, not asked.
LENGTH_ON_GROUND_CONFIDENCE = 0.7
#: SETUP-tmp6: A HALF BODY MADE WHOLE ON ITS SYMMETRY PLANE (cad/air_region, AIR-tmp5) flows in that plane, never through
#: it: of the two axes left once up is set aside, the one the plane does not cut. Measured, so said, not asked.
SYMMETRY_CONFIDENCE = 0.7
#: SETUP-tmp7: A THIN FLAT BODY MUCH LONGER THAN IT IS WIDE - no taller than FLAT of its width, at least SPAN_RATIO times
#: as long as wide (a wing, a fin, a blade, a hydrofoil) - flows across its length, along its width: a wing's span is its
#: length and the air meets it along the chord. A board ridden along its length (a ski, a surfboard) is as flat and as
#: long, so this stays a guess the card asks about (LENGTH_CONFIDENCE).
FLAT = 0.25
SPAN_RATIO = 3.0
#: The flow-direction sources, in the words the card shows.
BY_WORDS, BY_SHAPE, BY_PICTURES, BY_CHOICE = "words", "shape", "pictures", "guess"


def _letter_index(axis: str) -> int:
    return "xyz".index(axis[-1])


def horizontal(size, up_axis: str, up_settled: bool = True) -> tuple[str, str]:
    """The part's two horizontal axes, longer first (ties: the first): its LENGTH and its WIDTH. SETUP-tmp8
    (geometry_fields.long_up_axis): a long or flat body drawn along an up axis nothing settled (`up_settled` False)
    has its LENGTH along that axis, its WIDTH the longer of the other two."""
    along_up = long_up_axis(size, up_axis, up_settled)
    if along_up:
        rest = sorted((i for i in range(3) if "xyz"[i] != along_up), key=lambda i: -float(size[i]))
        return along_up, "xyz"[rest[0]]
    up = _letter_index(up_or_default(up_axis))
    flat = sorted((i for i in range(3) if i != up), key=lambda i: -float(size[i]))
    return "xyz"[flat[0]], "xyz"[flat[1]]


def slender(size, up_axis: str, up_settled: bool = True) -> bool:
    length, width = horizontal(size, up_axis, up_settled)
    w = float(size[_letter_index(width)])
    return w > 0 and float(size[_letter_index(length)]) >= SLENDER * w


def wing_like(size, up_axis: str, up_settled: bool = True) -> bool:
    """SETUP-tmp7: thin along up, and much longer than wide in plan (never a body whose length is its up axis)."""
    if long_up_axis(size, up_axis, up_settled):
        return False
    length, width = horizontal(size, up_axis)
    w = float(size[_letter_index(width)])
    tall = float(size[_letter_index(up_or_default(up_axis))])
    return w > 0 and tall <= FLAT * w and float(size[_letter_index(length)]) >= SPAN_RATIO * w


def symmetry_axis(facts: dict) -> str | None:
    """SETUP-tmp6: the axis square to the symmetry plane a half body was mirrored on (cad/air_region), or None."""
    got = facts.get("air_region")
    air: dict = got if isinstance(got, dict) else {}
    if not air.get("found") or not air.get("mirrored"):
        return None
    for sheet in air.get("sheets") or ():
        normal = sheet.get("normal") if isinstance(sheet, dict) and sheet.get("role") == "symmetry" else None
        if normal and len(normal) == 3:
            n = [abs(float(v)) for v in normal]
            i = max(range(3), key=lambda k: n[k])
            if n[i] >= 0.97:                       # square to an axis: a plane at a slant names none
                return "xyz"[i]
    return None


def _vehicle_nose(facts: dict) -> str | None:
    """The nose a body on wheels shows by its ends (cad/flow_reading.on_wheels), when it says."""
    nose = (((facts.get("reading") or {}).get("vehicle") or {}).get("nose"))
    return nose if nose in AXES else None


def _length_words(size, axis: str, scale_to_m: float) -> str:
    from meshpipeline.contracts.unit_plausibility import length_words

    return length_words(length_along(size, axis) * 0.001 * (float(scale_to_m or 0.001) / 0.001))


def _flip(axis: str) -> str:
    return ("-" if axis[0] == "+" else "+") + axis[1]


def settle(proposal: dict, facts: dict, said: SetupWords) -> dict:
    """The set-up fields to lay over the proposal (external flow; harmless on any other)."""
    size = proposal.get("size_mm") or facts.get("size_mm") or [0.0, 0.0, 0.0]
    up = up_or_default(proposal.get("up_axis"))
    out: dict = {}
    ground = _ground(proposal, facts, said)
    out.update(ground)
    # SETUP-tmp8: whether anything settled which way is up (a part on the ground has an up)
    settled = up_settled_of({**proposal, "grounded": ground["grounded"]})
    out.update(_direction(proposal, facts, said, size, up, grounded=ground["grounded"], up_settled=settled))
    out["reference_length_mm"] = round(length_along(size, out["flow_axis"]), 2)
    if said.yaw_deg is not None:
        out["yaw_deg"] = said.yaw_deg
    asks = [q for q in (out.get("flow_axis_question"),) if q]
    if said.conflicts:
        out["setup_conflicts"] = list(said.conflicts)
        asks.insert(0, "Your words disagree: " + "; ".join(said.conflicts) + ". Which is it? Set it below.")
    out["setup_question"] = asks[0] if asks else ""
    out["setup_lines"] = setup_lines({**proposal, **out}, facts)
    return out


# ------------------------------------------------------------------------------- the ground ----
def _ground(proposal: dict, facts: dict, said: SetupWords) -> dict:
    """ON THE GROUND OR IN FREE AIR (SETUP-4): the user's words decide; else what was measured (a
    flat underside, wheels or supports at the lowest side of an upright part); else free air."""
    if said.grounded is not None:
        return {"grounded": said.grounded, "grounded_by": BY_WORDS, "grounded_said": said.ground_said,
                "grounded_from": f"you said \"{said.ground_said}\""}
    if proposal.get("grounded"):
        why = str(facts.get("grounded_from") or "it lies flat on its lowest side")
        return {"grounded": True, "grounded_by": BY_SHAPE, "grounded_from": why}
    return {"grounded": False, "grounded_by": BY_SHAPE if facts.get("grounded") is False else "",
            "grounded_from": "nothing says it stands on the ground"}


# ---------------------------------------------------------------------------- the direction ----
def _direction(proposal: dict, facts: dict, said: SetupWords, size, up: str, *, grounded: bool,
               up_settled: bool = True) -> dict:
    length, width = horizontal(size, up, up_settled)
    axis = str(proposal.get("flow_axis") or "")
    axis = axis if axis in AXES else "+" + length
    sure = float(proposal.get("flow_axis_confidence") or 0.0)
    why = str(proposal.get("flow_axis_from") or "")
    nose = _vehicle_nose(facts)
    front_to_back = False

    def along(letter: str) -> str:
        """`letter` with the best sign known: the words' nose, the vehicle's ends, the proposal's."""
        if said.nose_axis and said.nose_axis[1] == letter:
            return _flip(said.nose_axis)
        if nose and nose[1] == letter:
            return _flip(nose)
        return axis if axis[1] == letter else "+" + letter

    # 1. THE USER'S WORDS (SETUP-1): a stated direction is applied as said, never overridden
    if said.flow_axis and not said.conflicts:
        front_to_back = bool(said.nose_axis)
        return _said_dir(said.flow_axis, f"you said \"{said.flow_said}\"", front_to_back, up, grounded)
    if said.flow_line and not said.conflicts:
        a = along(said.flow_line)
        signed = bool(said.nose_axis) or (nose and nose[1] == said.flow_line)
        words = f"you said \"{said.flow_said}\"" + ("" if signed else "; which end the air meets is the proposal's")
        return _said_dir(a, words, bool(signed), up, grounded)
    if said.along_length and not said.conflicts:
        a = along(length)
        return _said_dir(a, f"you said \"{said.flow_said}\": along its length", True, up, grounded)
    if said.across and not said.conflicts:
        return _said_dir("+" + width, f"you said \"{said.flow_said}\": across its length", False, up, grounded)

    # 2. THE MEASURED SHAPE BY RULE (SETUP-2), 3. the pictures only give the sign (SETUP-3)
    by = BY_SHAPE
    thin = slender(size, up, up_settled)
    length_sure = LENGTH_ON_GROUND_CONFIDENCE if grounded else LENGTH_CONFIDENCE
    from_pictures = "picture" in why and "shape's own axis" not in why
    sym = symmetry_axis(facts)
    left = [a for a in "xyz" if a not in (sym, up[1])] if sym else []
    if len(left) == 1:
        # SETUP-tmp6: the plane a half body was cut on holds the flow - the one axis neither it nor up takes
        axis, sure = along(left[0]), SYMMETRY_CONFIDENCE
        why = "the part was cut in half on a flat face, and the air flows along that face, never through it"
    elif wing_like(size, up, up_settled) and not grounded:
        # SETUP-tmp7: a wing's length is its span; the air meets it across that, along its width
        axis, sure = along(width), LENGTH_CONFIDENCE
        why = "a thin flat part much longer than it is wide (a wing, a fin, a blade) meets the air along its width"
    elif from_pictures and thin:
        # THE PICTURES' NOSE ONLY GIVES THE SIGN along a slender body's length (SETUP-3). Across it,
        # it is set aside: the pictures cannot tell which way the part faces (no axis marker reads
        # reliably; the Windsor body's nose was read across its length), and a body flows along it
        across_it = axis[1] != length
        axis = along(length)
        sure = length_sure
        why = ("a body longer than it is wide flows along its length"
               + ("; the pictures' nose, across it, is set aside" if across_it else
                  "; which end leads is the pictures' guess"))
    elif from_pictures:
        # a squat body: the pictures' nose alone picks the axis - a guess, never said as a fact
        by, sure = BY_PICTURES, min(sure, DIRECTION_SURE - 0.1)
    elif "longest side" in why and thin:
        # nothing in the shape said more than its plan: a slender body flows along its length (SETUP-2)
        axis, sure = along(length), length_sure
        why = "a body longer than it is wide flows along its length"
    if grounded and axis[1] == up[1]:
        # a flow into the ground is no set-up: along the ground instead, and asked
        axis, sure = along(length), min(sure, LENGTH_CONFIDENCE)
        why = "the flow cannot run into the ground; proposed along its length"
    if nose and axis[1] == nose[1]:
        front_to_back = axis == _flip(nose)
    check = sure < DIRECTION_SURE
    out = {"flow_axis": axis, "flow_axis_confidence": round(sure, 2), "flow_axis_from": why,
           "flow_axis_by": by, "flow_axis_check": check, "flow_axis_front_to_back": front_to_back,
           "flow_axis_guessed": bool(proposal.get("flow_axis_guessed")) or check or by == BY_PICTURES}
    if check:
        out["flow_axis_question"] = direction_question(
            size, up, axis, float(proposal.get("scale_to_m") or facts.get("scale_to_m") or 0.001), up_settled)
        out["flow_axis_choices"] = direction_choices(size, up, axis, up_settled)
    return out


def _said_dir(axis: str, why: str, front_to_back: bool, up: str, grounded: bool) -> dict:
    out = {"flow_axis": axis, "flow_axis_confidence": 1.0, "flow_axis_from": why, "flow_axis_by": BY_WORDS,
           "flow_axis_said": why.split("\"")[1] if why.count("\"") >= 2 else "",
           "flow_axis_check": False, "flow_axis_guessed": False, "flow_axis_front_to_back": front_to_back}
    if grounded and axis[1] == up[1]:
        out.update(flow_axis_check=True, flow_axis_question=(
            f"You asked for the flow along {axis}, but up is {up} and the part is on the ground: the flow would run "
            "into the ground. Which way along the ground does it go?"))
    return out


def direction_choices(size, up: str, axis: str, up_settled: bool = True) -> list[str]:
    """The one-click answers to the direction question: along the length and across it."""
    length, width = horizontal(size, up, up_settled)
    first = axis if axis[1] == length else "+" + length
    second = axis if axis[1] == width else "+" + width
    return [first, second]


def direction_question(size, up: str, axis: str, scale_to_m: float = 0.001, up_settled: bool = True) -> str:
    """ONE SHORT QUESTION (SETUP-5) when the direction is a guess."""
    length, width = horizontal(size, up, up_settled)
    return (f"Which way does the air flow: along the {_length_words(size, length, scale_to_m)} length ({length}) "
            f"or across it, along the {_length_words(size, width, scale_to_m)} width ({width})?")


# ------------------------------------------------------------------------------ the card ----
def direction_line(p: dict, scale_to_m: float = 0.001) -> str:
    """"Air flows front to back, along the 1.05 m length (+x)" - one plain line."""
    size = p.get("size_mm") or [0.0, 0.0, 0.0]
    axis = str(p.get("flow_axis") or "")
    if axis not in AXES:
        return "Which way the air flows is not settled - set it below."
    up = up_or_default(p.get("up_axis"))
    length, width = horizontal(size, up, up_settled_of(p))
    span = _length_words(size, axis, scale_to_m)
    if axis[1] == length:
        lead = "Air flows front to back, along the" if p.get("flow_axis_front_to_back") else "Air flows along the"
        text = f"{lead} {span} length ({axis})"
    elif axis[1] == width:
        text = f"Air flows across the part, along its {span} width ({axis})"
    else:
        text = f"Air flows along {axis}, the {span} {'height' if axis[1] == up[1] else 'side'}"
    return text


def far_field_words(ext: dict, grounded: bool) -> str:
    """"Far field: 5 lengths ahead, 10 behind, 5 to each side and above" - the margins in plain words."""
    def n(k: str) -> str:
        try:
            return f"{float(ext.get(k)):g}"
        except (TypeError, ValueError):
            return "?"
    return (f"Far field: {n('upstream')} lengths ahead, {n('downstream')} behind, {n('lateral')} to each side, "
            f"{n('vertical')} {'above' if grounded else 'above and below'}")


def ground_line(p: dict) -> str:
    return "On the ground" if p.get("grounded") else "In free air"


def _source(by: str, why: str, check: bool) -> str:
    if by == BY_WORDS:
        return "from your words"
    if check:
        return "a guess - please check"
    return f"measured: {why}" if why else "measured"


def setup_lines(p: dict, facts: dict | None = None) -> list[dict]:
    """The two lines the card shows over the set-up fields, each with where it came from and
    whether the user should check it: [{key, text, source, check}]."""
    scale = float(p.get("scale_to_m") or (facts or {}).get("scale_to_m") or 0.001)
    lines = [{"key": "flow_axis", "text": direction_line(p, scale),
              "source": _source(str(p.get("flow_axis_by") or ""), str(p.get("flow_axis_from") or ""),
                                bool(p.get("flow_axis_check"))),
              "check": bool(p.get("flow_axis_check"))},
             {"key": "grounded", "text": ground_line(p),
              "source": "from your words" if p.get("grounded_by") == BY_WORDS
              else (f"measured: {p.get('grounded_from')}" if p.get("grounded") else "nothing says it stands on the ground"),
              "check": False}]
    ext = p.get("extents") if isinstance(p.get("extents"), dict) else None
    if ext:
        lines.append({"key": "extents", "text": far_field_words(ext, bool(p.get("grounded"))),
                      "source": "our default: room for the wake behind and little blockage, the usual external-aero "
                                "margins; the box is widened if the body would block more than 3% of it",
                      "check": False})
    if p.get("yaw_deg") is not None:
        lines.append({"key": "yaw_deg", "text": f"Yawed {float(p['yaw_deg']):g}°", "source": "from your words: the box is "
                      f"built along {p.get('flow_axis')}; turn the inflow {float(p['yaw_deg']):g}° in your solver",
                      "check": False})
    return lines


__all__ = ["BY_PICTURES", "BY_SHAPE", "BY_WORDS", "DEFAULT_UP", "DIRECTION_SURE", "direction_choices", "far_field_words",
           "direction_line", "direction_question", "ground_line", "horizontal", "settle", "setup_lines", "slender"]
