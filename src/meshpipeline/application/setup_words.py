# Responsibility: Read, by fixed rules, what the user's own words state about an external-flow set-up
# before the geometry check proposes one: whether the part is on the ground or in free air, which way
# the air flows (a signed axis, an axis, where the nose points, "from the front", a crosswind), which
# way is up, and a yaw angle - each with the words that said it, and a conflict when two say
# different things (SETUP-1).
# Boundaries: pure text rules. No model, no file, no geometry. What it reads is the user's; the check
# applies it and never overrides it with a guess. A question ("is it on the ground?") states nothing.
from __future__ import annotations

import re
from dataclasses import dataclass, field

AXES = ("+x", "-x", "+y", "-y", "+z", "-z")

#: A sign written in front of an axis: "+", "-", the minus sign, or a word.
_SIGN = r"(?P<sign>(?<![a-z0-9_])[+\-−]|\bpositive\s+|\bplus\s+|\bnegative\s+|\bminus\s+)"
#: An axis letter standing alone (not inside a word, not a size "1055 x 429").
_LETTER = r"(?<![a-z0-9_])(?P<axis>[xyz])(?![a-z0-9_])"
_SIGNED = _SIGN + r"\s?" + _LETTER
_MAYBE_SIGNED = _SIGN + r"?\s?" + _LETTER


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{p})" for p in parts), re.IGNORECASE)


# ---------------------------------------------------------------------------------- the ground ----
#: Words that put the part ON THE GROUND (a road, a floor, a runway under it).
_ON_GROUND = _rx(
    r"\b(?:on|onto)\s+(?:the\s+|a\s+)?(?:ground|road|floor|runway|tarmac|track)\b",
    r"\bon\s+(?:its|it's|their|the|four|4)\s+(?:wheels|tyres|tires|feet|legs|stilts|pins)\b",
    r"\bwheels?\s+(?:touch(?:ing)?|on)\s+(?:the\s+)?(?:ground|road|floor)\b",
    r"\bgrounded\b",
    r"\bground[\s-]*(?:plane|effect|board|wall|patch|floor)\b",
    r"\b(?:with|add|include|includes|has|have|plus)\s+(?:a\s+|the\s+)?(?:ground|road|floor)\b",
    r"\b(?:moving|rolling|stationary|fixed)\s+(?:ground|road|belt|floor)\b",
)
#: Words that put it IN FREE AIR: no ground under it.
_FREE_AIR = _rx(
    # "free stream" names where the part is, not the speed: "a freestream velocity of 40 m/s" says
    # nothing about a ground
    r"\bfree[\s-]*stream\b(?!\s*(?:velocity|speed|flow\s+speed|of\b|at\b|mach|conditions?|pressure|"
    r"temperature|turbulence|density|reynolds|=|:|\d))",
    r"\bfree[\s-]*(?:air|flight)\b",
    r"\bin\s+flight\b",
    r"\bairborne\b",
    r"\bfree\s+in\s+(?:the\s+)?(?:air|flow)\b",
    r"\b(?:no|without(?:\s+a|\s+the|\s+any)?|minus)\s+(?:ground|floor|road)(?:[\s-]*plane)?\b",
    r"\b(?:away|far)\s+from\s+(?:the\s+|any\s+)?ground\b",
    r"\boff\s+the\s+ground\b",
    r"\bout\s+of\s+ground\s+effect\b",
    r"\b(?:not|isn't|isnt|never)\s+grounded\b",
)
#: A "not" just before a ground phrase turns it round: "not sitting on the ground".
_NEGATED = re.compile(r"\b(?:not|no|never|without|isn't|isnt|aren't|arent|nor)\b(?:\s+\w+){0,2}\s*$", re.IGNORECASE)

# ---------------------------------------------------------------------------- the direction ----
#: WHERE THE NOSE POINTS: "nose towards -x", "the front faces +y", "leading edge at -x". The air
#: meets the nose, so it travels the other way.
_NOSE = re.compile(
    r"\b(?:nose|front|bow|leading\s+edge)(?:\s+(?:end|tip))?\s+(?:is\s+|lies\s+|sits\s+)?"
    r"(?:points?(?:ing)?|fac(?:es|ing|e)|aimed|directed)?\s*(?:towards?|to|at|on|in|along|into)?\s*"
    r"(?:the\s+)?(?:direction\s+(?:of\s+)?)?" + _MAYBE_SIGNED + r"(?:[\s-]*(?:end|side|axis|direction))?",
    re.IGNORECASE)
#: WHERE THE AIR COMES FROM: "wind from -x", "flow coming from +y" - it travels the other way.
_FROM = re.compile(r"\bfrom\s+(?:the\s+)?" + _SIGNED + r"(?:[\s-]*(?:end|side|direction))?", re.IGNORECASE)
#: Which way is UP: "z up", "+y is up", "up is -z", "y-up".
_UP = re.compile(
    r"(?:" + _MAYBE_SIGNED + r"[\s-]*(?:is\s+|axis\s+is\s+|points\s+)?up(?:wards?)?\b)"
    r"|(?:\bup\s+(?:is\s+|=\s*|along\s+)?(?P<sign2>[+\-−])?\s?(?<![a-z0-9_])(?P<axis2>[xyz])(?![a-z0-9_]))",
    re.IGNORECASE)
#: A signed axis written out: "+x", "-y", "positive z", "x+".
_ANY_SIGNED = re.compile(_SIGNED + r"|(?<![a-z0-9_])(?P<axis_b>[xyz])(?P<sign_b>[+\-−])(?![a-z0-9_])", re.IGNORECASE)
#: An axis named as a direction without a sign: "along x", "in the y direction", "z-direction",
#: "x is the flow direction".
_PLAIN = re.compile(
    r"\balong\s+(?:the\s+)?(?P<a1>[xyz])(?![a-z0-9_])(?:[\s-]*axis)?"
    r"|(?<![a-z0-9_])(?P<a2>[xyz])[\s-]?(?:direction|axis\s+flow|wise)\b"
    r"|\bin\s+(?:the\s+)?(?P<a3>[xyz])(?![a-z0-9_])(?:[\s-]*(?:direction|axis))"
    r"|(?<![a-z0-9_])(?P<a4>[xyz])\s+is\s+(?:the\s+)?(?:flow|stream|wind)(?:wise)?\s*(?:direction|axis)?\b",
    re.IGNORECASE)
#: The air meets the part's front and runs to its back: along its length, nose first.
_ALONG_LENGTH = _rx(
    r"\bfrom\s+(?:the\s+)?front\b", r"\bhead[\s-]*on\b", r"\bfront[\s-]+to[\s-]+(?:back|rear|tail)\b",
    r"\bnose[\s-]+first\b", r"\balong\s+(?:its|the)\s+length\b", r"\blength[\s-]*wise\b",
    r"\b(?:zero|no|0)\s*(?:°|deg(?:rees?)?)?\s*yaw\b")
#: The air comes at the part's side: across its length, along the ground.
_ACROSS = _rx(r"\bcross[\s-]*wind\b", r"\bfrom\s+(?:the\s+)?side\b", r"\bside[\s-]*wind\b", r"\bbroadside\b",
              r"\bacross\s+(?:its|the)\s+length\b")
#: A yaw angle: "yawed 10 degrees", "10° yaw", "yaw angle of 5 deg", "at 7.5 degrees of yaw".
_YAW = re.compile(
    r"\byaw(?:ed)?(?:\s+angle)?(?:\s+(?:of|at|=|by|is))?\s*(?P<v1>[+\-−]?\d+(?:\.\d+)?)\s*(?:°|º|deg(?:rees?)?\b)?"
    r"|(?P<v2>[+\-−]?\d+(?:\.\d+)?)\s*(?:°|º|deg(?:rees?)?)\s*(?:of\s+)?yaw",
    re.IGNORECASE)


@dataclass(frozen=True)
class SetupWords:
    """What the user's words state about the set-up. None / empty: the words say nothing about it."""

    grounded: bool | None = None
    ground_said: str = ""
    #: the direction the air travels, as a signed axis, when the words settle it
    flow_axis: str | None = None
    #: the axis the air travels along when the words name it without a sign ("along x")
    flow_line: str | None = None
    flow_said: str = ""
    #: the nose's axis when the words say where the nose points (the air then travels away from it)
    nose_axis: str | None = None
    along_length: bool = False
    across: bool = False
    up_axis: str | None = None
    up_said: str = ""
    yaw_deg: float | None = None
    yaw_said: str = ""
    conflicts: tuple[str, ...] = field(default_factory=tuple)

    @property
    def says_direction(self) -> bool:
        return bool(self.flow_axis or self.flow_line or self.along_length or self.across)


def _flip(axis: str) -> str:
    return ("-" if axis[0] == "+" else "+") + axis[1]


def _sign_of(text: str | None) -> str:
    t = (text or "").strip().lower()
    return "-" if t in ("-", "−", "negative", "minus") else "+"


def _statements(text: str) -> list[str]:
    """The text cut into statements; a question states nothing and is left out. A decimal point
    ("1.05 m") is no full stop."""
    parts = re.split(r"(?<=[!?;\n])|(?<=\.)(?!\d)", str(text or ""))
    return [s for s in parts if s.strip() and not s.rstrip().endswith("?")]


def _blank(text: str, m: re.Match) -> str:
    return text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]


def _quote(text: str) -> str:
    return " ".join(text.split())[:80]


def read_setup_words(text: str) -> SetupWords:
    """Everything the user's words state about an external-flow set-up (SETUP-1)."""
    ground: dict[bool, str] = {}
    axes: dict[str, str] = {}              # signed flow axis -> the words
    lines: dict[str, str] = {}             # axis letter -> the words
    noses: dict[str, str] = {}
    ups: dict[str, str] = {}
    along = across = ""
    yaw: tuple[float, str] | None = None
    for raw in _statements(text):
        s = raw.lower()
        # the ground: free-air phrases first (they hold "ground" too: "no ground", "out of ground effect")
        for m in _FREE_AIR.finditer(s):
            ground.setdefault(False, _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        for m in _ON_GROUND.finditer(s):
            said = _quote(raw[m.start():m.end()])
            ground.setdefault(not _NEGATED.search(s[:m.start()]), said)
        # which way is up (before any axis: "+z up" is not a flow direction)
        for m in _UP.finditer(s):
            letter = m.group("axis") or m.group("axis2")
            sign = m.group("sign") or m.group("sign2")
            ups.setdefault(_sign_of(sign) + letter.lower(), _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        # where the nose points, where the air comes from: the air travels the other way
        for m in _NOSE.finditer(s):
            letter = m.group("axis").lower()
            if m.group("sign"):
                noses.setdefault(_sign_of(m.group("sign")) + letter, _quote(raw[m.start():m.end()]))
            else:
                lines.setdefault(letter, _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        for m in _FROM.finditer(s):
            axes.setdefault(_flip(_sign_of(m.group("sign")) + m.group("axis").lower()), _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        for m in _YAW.finditer(s):
            v = (m.group("v1") or m.group("v2")).replace("−", "-")
            if yaw is None:
                yaw = (float(v), _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        for m in _ALONG_LENGTH.finditer(s):
            along = along or _quote(raw[m.start():m.end()])
            s = _blank(s, m)
        for m in _ACROSS.finditer(s):
            across = across or _quote(raw[m.start():m.end()])
            s = _blank(s, m)
        for m in _ANY_SIGNED.finditer(s):
            letter = (m.group("axis") or m.group("axis_b")).lower()
            sign = m.group("sign") if m.group("axis") else m.group("sign_b")
            axes.setdefault(_sign_of(sign) + letter, _quote(raw[m.start():m.end()]))
            s = _blank(s, m)
        for m in _PLAIN.finditer(s):
            letter = next(g for g in (m.group("a1"), m.group("a2"), m.group("a3"), m.group("a4")) if g).lower()
            lines.setdefault(letter, _quote(raw[m.start():m.end()]))
    return _settle(ground, axes, lines, noses, ups, along, across, yaw)


def _settle(ground, axes, lines, noses, ups, along, across, yaw) -> SetupWords:
    conflicts: list[str] = []
    grounded, ground_said = None, ""
    if len(ground) == 2:
        conflicts.append(f"you said both \"{ground[True]}\" and \"{ground[False]}\"")
    elif ground:
        grounded, ground_said = next(iter(ground.items()))
    # a nose names the flow the other way; every signed statement must agree
    said = dict(axes)
    for nose, words in noses.items():
        said.setdefault(_flip(nose), words)
    flow_axis, flow_said, nose_axis = None, "", None
    if len(said) > 1:
        conflicts.append("you named more than one flow direction (" + ", ".join(f"\"{w}\"" for w in said.values()) + ")")
    elif said:
        flow_axis, flow_said = next(iter(said.items()))
        nose_axis = next((n for n in noses if _flip(n) == flow_axis), None)
    flow_line = None
    others = {k: v for k, v in lines.items() if not flow_axis or k != flow_axis[1]}
    if flow_axis and others:
        conflicts.append(f"\"{flow_said}\" and \"{next(iter(others.values()))}\" name different axes")
        flow_axis, flow_said, nose_axis = None, "", None
    elif not flow_axis and len(lines) > 1:
        conflicts.append("you named more than one flow axis (" + ", ".join(f"\"{w}\"" for w in lines.values()) + ")")
    elif not flow_axis and lines:
        flow_line, flow_said = next(iter(lines.items()))
    if along and across:
        conflicts.append(f"\"{along}\" and \"{across}\" disagree")
        along = across = ""
    up_axis, up_said = None, ""
    if len(ups) == 1:
        up_axis, up_said = next(iter(ups.items()))
    elif len(ups) > 1:
        conflicts.append("you named more than one up axis")
    if up_axis and (flow_axis or flow_line or "")[-1:] == up_axis[1] and grounded:
        conflicts.append(f"the flow along {flow_axis or flow_line} runs into the ground under {up_axis} up")
    return SetupWords(grounded=grounded, ground_said=ground_said, flow_axis=flow_axis, flow_line=flow_line,
                      flow_said=flow_said or along or across, nose_axis=nose_axis, along_length=bool(along),
                      across=bool(across), up_axis=up_axis, up_said=up_said,
                      yaw_deg=yaw[0] if yaw else None, yaw_said=yaw[1] if yaw else "",
                      conflicts=tuple(conflicts))


def stated_flow_axes(text: str) -> set[str]:
    """The signed flow directions the words state (a nose's or a "from" turned round): what the
    picture model's flow_axis must be to count as the user's words."""
    w = read_setup_words(text)
    return {w.flow_axis} if w.flow_axis else set()


__all__ = ["AXES", "SetupWords", "read_setup_words", "stated_flow_axes"]
