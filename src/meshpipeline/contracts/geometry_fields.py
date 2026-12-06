# Responsibility: Name, in one place, every fact the geometry check can fill in for the user - what
# it is called, what kind of answer it takes, when it applies, and how it reads once confirmed -
# so the model's answer form, the confirm endpoint, the console's form and the intake's
# declaration cannot drift apart.
# Boundaries: a registry and pure helpers. It reads no file, calls no model and stores nothing.
from __future__ import annotations

from dataclasses import dataclass, field

AXES = ("+x", "-x", "+y", "-y", "+z", "-z")
#: WHICH WAY IS UP: the axis of the part that points to the sky in the real world, in the order
#: the console lists them. +z is what CAD means by up and what a part is shown with when nothing
#: says otherwise; a car drawn upside down is "-z". It turns the views, never the file.
UP_AXES = ("+z", "-z", "+y", "-y", "+x", "-x")
DEFAULT_UP = "+z"
#: Far-field margins in body lengths when nobody has said otherwise: a bluff body's wake needs
#: room behind it, the rest a little less.
DEFAULT_EXTENTS = {"upstream": 5.0, "downstream": 10.0, "lateral": 5.0, "vertical": 5.0}


@dataclass(frozen=True)
class GeometryField:
    key: str
    label: str
    kind: str                      # select | number | bool | text | openings | point | size
    applies: str = "both"          # internal | external | both
    options: tuple = ()            # (value, label) pairs for a select
    editable: bool = True
    help: str = ""


#: WHAT THE FILE CAN BE CONFIRMED AS, in the words the form shows. An assembly of solid parts is
#: one closed solid per region - each part, and the fluid around them - as a thermal model (ECXML)
#: arrives: the input a multi-region (conjugate heat transfer) mesh is built from.
INPUT_KIND_OPTIONS: tuple[tuple[str, str], ...] = (
    ("body-surface", "the part's wall, hollow inside for the fluid"),
    ("fluid-domain", "the fluid volume itself"),
    ("solid-body", "a solid body the fluid flows around"),
    ("solid-assembly", "an assembly of solid parts, each its own region"),
)


#: THE REGISTRY. Order is display order. Adding a fact the check can fill in starts here; the
#: tests hold the confirm model and the console form to this list.
FIELDS: tuple[GeometryField, ...] = (
    GeometryField("part", "The part", "text", help="what the part is, in a few words"),
    GeometryField("input_kind", "The file is", "select", options=INPUT_KIND_OPTIONS),
    GeometryField("flow", "The fluid flows", "select", options=(
        ("internal", "through the part"), ("external", "around the part"))),
    GeometryField("up_axis", "Up", "select", options=tuple((a, a.upper()) for a in UP_AXES),
                  help="the axis of the part that points up in the real world; the 3D views "
                       "open with it"),
    GeometryField("openings", "Openings", "openings", applies="internal",
                  help="one row per sticker: name and role; size and position are measured"),
    GeometryField("seed_point_mm", "A point inside the flow", "point", applies="internal", editable=False),
    GeometryField("flow_axis", "The fluid travels along", "select", applies="external",
                  options=tuple((a, a) for a in AXES) + (("unknown", "not sure"),),
                  help="the direction the flow moves past the part"),
    GeometryField("reference_length_mm", "Reference length (mm)", "number", applies="external",
                  help="the part's length along the flow, following the flow axis until the user "
                       "types their own; the margins below are multiples of it"),
    GeometryField("extents", "Far-field margins (body lengths)", "extents", applies="external",
                  help="upstream, downstream, to each side, above"),
    GeometryField("grounded", "The part stands on the ground", "bool", applies="external"),
    GeometryField("size_mm", "Overall size", "size", editable=False),
)

FIELD_KEYS = tuple(f.key for f in FIELDS)
EXTERNAL_KEYS = tuple(f.key for f in FIELDS if f.applies == "external")


def form_spec() -> list[dict]:
    """The registry as the console reads it: one entry per field, in display order."""
    return [{"key": f.key, "label": f.label, "kind": f.kind, "applies": f.applies,
             "options": [list(o) for o in f.options], "editable": f.editable, "help": f.help}
            for f in FIELDS]


def up_or_default(up_axis) -> str:
    """The up axis when it is one of the six, else +z."""
    return up_axis if up_axis in UP_AXES else DEFAULT_UP


#: SETUP-tmp8, A LONG OR FLAT BODY FLOWS ALONG ITS LENGTH, WHICHEVER AXIS IT IS DRAWN ALONG. With nothing
#: saying which way is up, up is +z as drawn, and the flow was only ever looked for across z: a streamlined
#: hull drawn along z (0.86 m long, 0.13 m wide) got its flow across it, a reference length of 0.13 m, a
#: laminar Reynolds number and a 15-layer resolved stack its wall could not hold, where along it the flow is
#: turbulent with 3 wall-function layers. In the find set 12 of 29 external parts had the flow off their
#: longest side. The measured rule, on the three sides sorted long L >= middle M >= short S:
#: - SLENDER: L >= LONG_RATIO x M (a hull 6.6, a fuselage 8-10, a car 2.2-2.6, a rocket 10+; squat bluff
#:   bodies and a cube are 1.0-1.5 and keep the old axis);
#: - FLAT: S <= FLAT_RATIO x M and L >= FLAT_LONG x M (a plate, a board: the flow runs in its plane, along
#:   its length, never through it; a square plate has no length and keeps the old axis).
#: Applied only while up is NOT settled (nothing measured, seen or said it - the file's +z by default) and the
#: long side is that up axis; a part on the ground never flows along its up axis. Said as a guess, with how
#: to change it; what the user types always wins (application/external_setup). LONG_AXIS_ON = [False]: the
#: old reading (the longest side across +z) exactly.
RULE_LONG_AXIS = "SETUP-tmp8"
LONG_AXIS_ON = [True]
LONG_RATIO = 2.0
FLAT_RATIO = 0.25
FLAT_LONG = 1.3


def long_axis(size_mm) -> tuple[str, str] | None:
    """SETUP-tmp8: (the axis letter of the body's length, "slender" or "flat") when the sides say the body has a
    length (see RULE_LONG_AXIS), else None. Ties: the first axis."""
    try:
        sz = [float(v) for v in size_mm]
    except (TypeError, ValueError):
        return None
    if len(sz) != 3 or min(sz) < 0 or max(sz) <= 0:
        return None
    order = sorted(range(3), key=lambda i: -sz[i])           # stable: ties keep the first axis
    L, M, S = (sz[i] for i in order)
    if M > 0 and L >= LONG_RATIO * M:
        return "xyz"[order[0]], "slender"
    if M > 0 and S <= FLAT_RATIO * M and L >= FLAT_LONG * M:
        return "xyz"[order[0]], "flat"
    return None


def long_up_axis(size_mm, up_axis: str = DEFAULT_UP, up_settled: bool = True) -> str | None:
    """SETUP-tmp8: the up axis's letter when the body's length runs along it and nothing settled which way is up
    (`up_settled` False) - the flow then goes along it; None otherwise, and always None with the switch off."""
    if not LONG_AXIS_ON[0] or up_settled:
        return None
    got = long_axis(size_mm)
    up = up_or_default(up_axis)[1]
    return up if got and got[0] == up else None


def up_settled_of(p: dict | None) -> bool:
    """SETUP-tmp8: whether something settled which way is up for this proposal - a measured, seen or said up axis
    (its confidence above 0, or an axis other than the default), or a part on the ground. A proposal that never
    carried an up reading counts as settled (the old reading)."""
    p = p if isinstance(p, dict) else {}
    if p.get("grounded"):
        return True
    if "up_axis_confidence" not in p:
        return True
    if up_or_default(p.get("up_axis")) != DEFAULT_UP:
        return True
    try:
        return float(p.get("up_axis_confidence") or 0.0) > 0.0
    except (TypeError, ValueError):
        return True


def axis_of_longest_side(size_mm, up_axis: str = DEFAULT_UP, up_settled: bool = True) -> str:
    """The code's guess at where the flow goes for a body in a flow: along its longest horizontal
    side - the longer of the two axes across the one that points up - positive sign; the sign is
    for the pictures and the user to settle. SETUP-tmp8: a long or flat body drawn along an up axis
    nothing settled flows along that axis (long_up_axis)."""
    along_up = long_up_axis(size_mm, up_axis, up_settled)
    if along_up:
        return "+" + along_up
    up = "xyz".index(up_or_default(up_axis)[1])
    k = max((i for i in range(3) if i != up), key=lambda i: float(size_mm[i]))   # ties: the first
    return "+" + "xyz"[k]


def length_along(size_mm, axis: str) -> float:
    idx = {"x": 0, "y": 1, "z": 2}.get(axis[-1:], 0)
    return float(size_mm[idx])


#: How close a length must be to the part's extent along an axis to BE that extent: the proposal
#: rounds it to 0.01 mm and a re-read in another unit to six decimals, so a thousandth of it is
#: the same number, and a length the user chose is never that close by accident.
_SAME_LENGTH = 1e-3


def same_length(a: float, b: float) -> bool:
    """Whether two lengths are the same number, to the rounding a length goes through."""
    return abs(a - b) <= _SAME_LENGTH * max(abs(a), abs(b))


def length_of_another_axis(reference_length_mm, flow_axis, size_mm) -> tuple[float, str] | None:
    """THE REFERENCE LENGTH LEFT BEHIND BY A WRONG AXIS. The check fills the reference length with
    the part's extent along the axis it guessed; a user who turns the axis keeps that number unless
    something changes it, and the far field - sized in reference lengths - silently shrinks or
    grows with it (the NASA CRM read along +y: its 30.4 m span instead of its 64.6 m length).

    When `reference_length_mm` is the part's extent along an axis the flow does NOT travel along,
    and not its extent along the flow, returns (the extent along the flow, the axis letter the
    length belongs to). None when the length is the one along the flow, belongs to no axis (a
    length the user chose, a chord), or cannot be compared: no length, an unsettled axis, no size."""
    try:
        ref = float(reference_length_mm)
        sizes = [float(v) for v in size_mm]
    except (TypeError, ValueError):
        return None
    k = {"x": 0, "y": 1, "z": 2}.get(str(flow_axis or "")[-1:]) if flow_axis in AXES else None
    if k is None or len(sizes) != 3 or not ref > 0 or not sizes[k] > 0:
        return None
    if same_length(ref, sizes[k]):
        return None
    other = next((i for i in range(3) if i != k and same_length(ref, sizes[i])), None)
    return None if other is None else (sizes[k], "xyz"[other])


def external_defaults(facts: dict, flow_axis: str | None, up_axis: str = DEFAULT_UP,
                      up_settled: bool = True) -> dict:
    """The external-flow facts a proposal carries, whatever the flow turns out to be: the axis the
    model chose when it is one of the six, else the code's guess across the up axis; the reference
    length along it; the default margins; whether the part stands on the ground when the
    measuring step could tell. The measuring step looks for the ground under the file's lowest z,
    so on a part drawn another way up it has nothing to say. Internal cases carry them too,
    unused, so the form never meets a missing key. SETUP-tmp8 (`up_settled` False: nothing settled which
    way is up): a long or flat body drawn along the up axis flows along it - ahead of the readings made
    across that axis, which assumed it was really up."""
    size = facts.get("size_mm") or [0.0, 0.0, 0.0]
    upright = up_or_default(up_axis) == DEFAULT_UP
    along_up = long_up_axis(size, up_axis, up_settled)
    shaped, reading = (None, {}) if along_up else axis_from_reading(facts.get("flow_axis_reading"), up_axis)
    guess = shaped or (facts.get("flow_axis_guess") if upright and not along_up else None) \
        or axis_of_longest_side(size, up_axis, up_settled)
    axis = flow_axis if flow_axis in AXES else guess
    if flow_axis in AXES:
        sure, why = 1.0, "chosen"
    elif along_up:
        sure, why = LONGEST_SIDE_CONFIDENCE, LONG_UP_WHY
    elif shaped:
        sure, why = float(reading.get("confidence") or 0.0), str(reading.get("reason") or "")
    else:
        sure, why = LONGEST_SIDE_CONFIDENCE, "the longest side across the up axis; nothing in the shape says more"
    return {
        "flow_axis": axis,
        "flow_axis_guessed": flow_axis not in AXES,
        "flow_axis_confidence": round(sure, 2),
        "flow_axis_from": why,
        "reference_length_mm": round(length_along(size, axis), 2),
        "extents": dict(DEFAULT_EXTENTS),
        "grounded": bool(facts.get("grounded", False)) and upright,
    }


#: How sure the longest side is as the flow direction when the shape says nothing else.
LONGEST_SIDE_CONFIDENCE = 0.3
#: SETUP-tmp8: where the flow came from when the long-body rule set it (the card reads "longest side" as the plan rule)
LONG_UP_WHY = "the longest side: a long or flat body flows along its length; nothing says which way is up"


def axis_from_reading(readings, up_axis: str = DEFAULT_UP) -> tuple[str | None, dict]:
    """The flow axis the shape's own reading gives (cad/flow_reading.direction: its readings,
    surest first), across the up axis, and the reading that gave it: ALONG an axis is that axis;
    ACROSS one or more is the one horizontal axis square to them all. A reading that leaves a
    choice (across the up axis alone, a body symmetric both ways) gives way to the next; none
    left: (None, {}) - the longest side and the user settle it then. The sign is + unless the
    reading itself knows which end meets the flow (a vehicle's lower end, its nose: `sign`); else
    that is for the pictures and the user."""
    if isinstance(readings, dict):
        readings = [readings]
    up = up_or_default(up_axis)[1]
    for reading in readings or []:
        if not isinstance(reading, dict):
            continue
        axes = [a for a in (reading.get("axes") or []) if a in ("x", "y", "z")]
        if reading.get("rule") == "along" and len(axes) == 1:
            # a reading that knows which end meets the flow (a vehicle's nose) gives its sign
            sign = "-" if reading.get("sign") == "-" else "+"
            return sign + axes[0], reading
        if reading.get("rule") == "across" and axes:
            left = [a for a in "xyz" if a != up and a not in axes]
            if len(left) == 1:
                return "+" + left[0], reading
    return None, {}


def external_declaration(body) -> list[str]:
    """The sentences the intake reads for a body in a flow, from what the user confirmed."""
    axis = getattr(body, "flow_axis", None) or ""
    if axis not in AXES:
        return ["The flow direction was not settled on the picture; ask for it."]
    lines = [f"The fluid travels along {axis}."]
    ref = getattr(body, "reference_length_mm", None)
    ext = getattr(body, "extents", None) or {}
    if ref:
        lines.append(f"Reference length: {float(ref):.0f} mm along the flow.")
        size = getattr(body, "size_mm", None)
        if getattr(body, "reference_length_typed", False):
            lines.append("The user typed that reference length.")
        elif size and len(size) == 3 and same_length(float(ref), length_along(size, axis)):
            # SETUP-2: never called the user's when they gave none (the Windsor run's "your reference length")
            lines.append("That is the part's length along the flow: our default, not a length the user gave.")
    if ext:
        lines.append("Far-field margins in reference lengths: "
                     f"{float(ext.get('upstream', 0)):g} upstream, {float(ext.get('downstream', 0)):g} downstream, "
                     f"{float(ext.get('lateral', 0)):g} to each side, {float(ext.get('vertical', 0)):g} above.")
    up = up_or_default(getattr(body, "up_axis", None))
    if not getattr(body, "grounded", False):
        lines.append("The part is free in the flow; every far-field face is open.")
    else:
        # INS-9: the floor follows the confirmed up axis - a Y-up file stands on the ground too
        lines.append(f"The part stands on the ground. Up in this file is {up}: the floor of the "
                     f"far-field box, under the part's lowest point along {up}, is a wall patch "
                     "named ground, which the domain builds - it is not a region of the geometry. "
                     f"The flow runs along the ground, so never along the {up[-1]} axis.")
    said = str(getattr(body, "setup_said", "") or "").strip()
    if said:
        lines.append(said)
    return lines


__all__ = ["AXES", "DEFAULT_EXTENTS", "LONGEST_SIDE_CONFIDENCE", "axis_from_reading", "DEFAULT_UP", "EXTERNAL_KEYS", "FIELD_KEYS", "FIELDS",
           "INPUT_KIND_OPTIONS", "GeometryField", "UP_AXES", "axis_of_longest_side",
           "external_declaration", "external_defaults", "form_spec", "length_along",
           "length_of_another_axis", "LONG_AXIS_ON", "long_axis", "long_up_axis", "RULE_LONG_AXIS",
           "same_length", "up_or_default", "up_settled_of"]
_ = field  # dataclasses.field is imported for future registry entries with defaults
