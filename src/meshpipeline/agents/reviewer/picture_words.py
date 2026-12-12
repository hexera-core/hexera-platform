# Responsibility: Say what each picture the reviewer looked at shows, in two to five plain words, for the run box.
# Owns: the caption of the opening view, of the CAD comparison views and of every viewer tool's picture.
# Boundaries: pure - words from a tool's name and arguments; it renders nothing and never changes what the model sees.
"""THE CAPTION UNDER A REVIEW PICTURE.

The run box shows every picture the reviewer looked at (agents/reviewer/visual._LivePictures). A grid of
thumbnails with no words left the reader guessing what a red part on white was (owner, 3 Dec), so each picture
carries a short caption: "Wall, front", "Middle slice, x", "Layers at the wall, z", "CAD vs mesh, whole body".
The words come from the tool the reviewer called and its arguments - what was asked for - never from the model's
prose, and never name a tool.
"""
from __future__ import annotations

import re
from typing import Any

from meshpipeline.agents.reviewer.cad_views import VIEW_BODY, VIEW_EDGE, VIEW_THIN

#: the opening picture: the whole mesh, or (VER-21) the CAD beside it at body scale
OPENING = "Whole mesh"
OPENING_CAD = "CAD vs mesh, whole body"
#: the CAD comparison close-ups, by view id
CAD_VIEWS = {VIEW_BODY: OPENING_CAD, VIEW_THIN: "CAD vs mesh, thin part", VIEW_EDGE: "CAD vs mesh, sharp edge"}
#: the viewer's camera presets, as a person says them
PRESETS = {"iso": "angled view", "isometric": "angled view", "front": "front", "back": "back", "rear": "back",
           "left": "left side", "right": "right side", "side": "side", "top": "top", "bottom": "underneath"}
#: the most characters a caption keeps (a long boundary name is cut, not wrapped over three lines)
MAX_CHARS = 34

_FACE = re.compile(r"^(?:part_?\d+_)?face_?(\d+)$", re.IGNORECASE)
#: a CAD or mesher id: Mid_7, Part_1, Body_2, ID_1, Solid_3, Shell_4
_ID = re.compile(r"^(mid|midsurface|shell|part|body|id|solid|volume)[_ ]?\d+$", re.IGNORECASE)
_REGION = re.compile(r"^(slice|nearwall)_([xyz])(?:_centre)?$", re.IGNORECASE)
#: the preview's OWN group names, never the user's: an FEA preview draws the whole outer surface as one group named
#: "free" (engines/fea_review.ONE_PREVIEW_GROUP) beside the volume's "solid" - "Free, angled view" read as a word the
#: customer never gave (owner, 10 Dec)
OWN_GROUPS = {"free": "Outer surface", "solid": "Whole part"}
#: NOTE-spec31 (dev, 11 Dec, hex round 2: "Model part 1 solid, angled view" four times): an analysis model's groups are
#: named by us, "Model_<body>" (its plates) and "Model_<body>_solid" (its bricks and tetrahedra: engines/model_route) -
#: the caption says the body, never our group's name; and a caption said before in the same review is numbered
RULE_MODEL_GROUP = "NOTE-spec31"
_MODEL_GROUP = re.compile(r"^model_(.+?)(?:_solid)?$", re.IGNORECASE)


def _name(raw: Any) -> str:
    """A boundary or region name as a person reads it: 'car_wall' -> 'Car wall', 'Part_1_Face_3' -> 'Face 3', the
    preview's own 'free' -> 'Outer surface'."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.lower() in OWN_GROUPS:
        return OWN_GROUPS[s.lower()]
    own = _MODEL_GROUP.match(s)
    if own:
        return _name(own.group(1)) or "Your part"
    # VER-mark24: no CAD or internal id on screen ("Mid 7 shown, close-up", c5 10 Dec): a numbered face, a shell's
    # mid-surface group or a numbered part/body is said by what it is
    if _FACE.match(s):
        return "A face"
    if _ID.match(s):
        kind = _ID.match(s).group(1).lower()
        return "Shell surface" if kind in ("mid", "midsurface", "shell") else "Your part"
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s).strip()
    return (s[:1].upper() + s[1:].lower()) if s else ""


def _cut(text: str) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= MAX_CHARS else t[:MAX_CHARS - 1].rstrip(" ,") + "…"


def region_words(region: Any) -> str:
    """An inspection region's slice, in words: the generic ones (engines/manifest._inspection_regions) by what they
    cut, an engine's own by its name."""
    m = _REGION.match(str(region or ""))
    if m:
        kind, axis = m.group(1).lower(), m.group(2).lower()
        return f"Middle slice, {axis}" if kind == "slice" else f"Layers at the wall, {axis}"
    n = _name(region)
    return f"Slice: {n.lower()}" if n else "Slice through the mesh"


def caption_for(tool: str, args: dict | None) -> str:
    """The caption of the picture a viewer tool returned. '' only for a tool that draws nothing."""
    a = args if isinstance(args, dict) else {}
    patch = _name(a.get("patch_name"))
    preset = PRESETS.get(str(a.get("preset") or "").lower(), "")
    if tool == "set_camera_preset":
        return _cut(f"Mesh, {preset or 'new angle'}")
    if tool == "go_to_coordinates":
        if patch and preset:
            return _cut(f"{patch}, {preset}")
        return _cut(f"{patch}, close-up" if patch else "Close-up")
    if tool == "zoom_to_region":
        return "Close-up"
    if tool == "zoom":
        try:
            out = float(a.get("factor")) < 1.0
        except (TypeError, ValueError):
            out = False
        return "Zoomed out" if out else "Zoomed in"
    if tool == "move_camera":
        return "Mesh, moved along"
    if tool == "rotate_camera":
        return "Mesh, turned"
    if tool == "inspect_region":
        return _cut(region_words(a.get("region_name")))
    if tool == "toggle_patch":
        if not patch:
            return "Mesh"
        return _cut(f"{patch} shown" if a.get("visible", True) else f"Without {patch.lower()}")
    if tool == "reset_view":
        return OPENING
    return ""


#: the tools that move the camera from where it is: their picture is the last view, moved ("Mesh, front, zoomed out")
RELATIVE = frozenset({"zoom", "zoom_to_region", "move_camera", "rotate_camera"})


class Captioner:
    """Captions through one review, in order: a tool that moves the camera from where it is says what it is looking
    at as the view it moved from does - four bare "Zoomed out" in a row told the reader nothing."""

    def __init__(self) -> None:
        self.base = OPENING
        self.said: dict[str, int] = {}

    def __call__(self, tool: str, args: dict | None) -> str:
        return self._numbered(self._caption(tool, args))

    def _numbered(self, cap: str) -> str:
        """NOTE-spec31: a caption said before in this review carries its count ("Your part, angled view (2)")."""
        if not cap:
            return cap
        n = self.said[cap] = self.said.get(cap, 0) + 1
        if n == 1:
            return cap
        tail = f" ({n})"
        return _cut(cap)[:MAX_CHARS - len(tail)].rstrip(" ,…") + tail if len(cap) + len(tail) > MAX_CHARS else cap + tail

    def _caption(self, tool: str, args: dict | None) -> str:
        cap = caption_for(tool, args)
        if tool in RELATIVE:
            rel = cap.removeprefix("Mesh, ")
            return _cut(f"{self.base}, {rel[:1].lower()}{rel[1:]}") if rel else self.base
        if cap and tool != "inspect_region":
            # a slice is a cut of its own: the camera is where it was
            self.base = cap
        return cap


def opening_caption(cad_opening: bool) -> str:
    return OPENING_CAD if cad_opening else OPENING


def cad_caption(view_id: str) -> str:
    return CAD_VIEWS.get(str(view_id or ""), "CAD vs mesh")


__all__ = ["CAD_VIEWS", "Captioner", "MAX_CHARS", "OWN_GROUPS", "RELATIVE", "OPENING", "OPENING_CAD", "PRESETS",
           "cad_caption", "caption_for", "opening_caption", "region_words"]
