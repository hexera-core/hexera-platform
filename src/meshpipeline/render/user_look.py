# Responsibility: Draw the USER'S COPY of a review picture in the 3D viewport's look - a copper part (one muted colour
#       per part on an assembly), dark mesh lines and a soft sheen on a SEE-THROUGH background, so the page puts the
#       user's own viewport background behind it - and say where that copy is kept beside the reviewer's own picture.
# Owns: the viewport look's numbers (from ui/css/tokens.css and ui/js/viewer/viewer.js), which part a patch belongs to,
#       dressing a scene in that look for one picture and putting it back exactly, reading the picture back with clean
#       see-through edges, the label plates, and the default charcoal a page with no setting (the report) puts behind it.
# Boundaries: the AI reviewer's pictures are NEVER drawn here: they stay render/review_palette's white background and
#       contrast-measured colours, byte for byte. A copy that cannot be drawn is left out - the page then shows the
#       reviewer's picture, as an older run does - and never costs the review.
# Collaborates with: sandbox/backend.py and sandbox/capture.py (each viewer picture), agents/reviewer/cad_views.py (the
#       CAD-beside-the-mesh pictures), agents/reviewer/render_runtime.py + visual.py (the page gets the copy),
#       application/signoff_delivery.py (the report gets the copy).
"""THE PICTURES IN THE CHAT LOOK LIKE THE VIEWPORT BESIDE THEM.

The reviewer's pictures are drawn for a vision model: a white background and bright colours that clear a 3:1
contrast against it (render/review_palette). Shown to a person next to the viewport - charcoal gradient, copper
part, dark lines - they looked like another product (owner, 14 Dec: "can't the background of these pics be the same
as the renderer, otherwise it just seems super off").

So every picture the reviewer takes gets a second copy, drawn from the same camera in the same scene with the
viewport's look, and saved beside it as `NNN.user.png`. The model is shown the original; the chat and the sign-off
report show the copy. The scene is dressed for the copy and put back exactly as it was before the next view, so the
reviewer's pictures are byte-identical to the ones drawn with no copy at all (tests hold this).

THE BACKGROUND IS THE USER'S (14 Dec): the console lets each user pick the viewport's background (charcoal by default,
a navy-to-slate one, a light one), so a gradient baked into the picture is often the wrong one. The copy is drawn on
nothing - alpha 0 wherever there is no part - and the chat paints the viewport's own gradient behind it (ui/css
theme.css, `img.e-look`). The edges are read back clean: the renderer averages its 8 samples in linear light, so an
edge pixel is un-premultiplied there (`see_through`), never left with a dark fringe that shows on a light background.
The sign-off report has no setting: it puts the default charcoal behind each copy (`report_png`).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE = "PIC-look1"
#: drawing the copies can be switched off (a test proves the reviewer's pictures do not change either way)
ENABLED = True

#: the event's mark on a picture that is a user's copy: the page paints the viewport's gradient behind those only (an
#: older run's white pictures get none)
LOOK = "viewport"
#: the viewport's default gradient (the charcoal theme, 14 Dec): near-black charcoal at the top, warm charcoal at the
#: foot - what the report puts behind a copy; the chat uses the user's own (--viewer-canvas-top / --viewer-canvas)
BACKGROUND_TOP: tuple[int, int, int] = (0x14, 0x13, 0x11)
BACKGROUND_FOOT: tuple[int, int, int] = (0x38, 0x33, 0x2E)
#: one part copper (--part-body); an assembly one muted colour per part (--part-tint-1..7), in this order
PART_COLOURS: tuple[tuple[int, int, int], ...] = (
    (0xB0, 0x65, 0x3A),     # copper
    (0xC5, 0x8F, 0xA3),     # dusty rose
    (0xBD, 0xB7, 0x84),     # khaki
    (0x8F, 0xBF, 0xBF),     # sea glass
    (0xD4, 0xAD, 0x3C),     # mustard
    (0x8A, 0xA8, 0x3A),     # olive
    (0x8E, 0x5A, 0xA6),     # plum
    (0xA8, 0x9F, 0x91),     # stone
)
#: a far field or enclosing domain frames the body: a quiet slate, never a part's colour
CONTEXT_COLOUR: tuple[int, int, int] = (0x6E, 0x7C, 0x8C)
CONTEXT_ROLES: frozenset[str] = frozenset({"farfield", "far_field", "external", "domain"})
#: dark mesh lines on every cell, one pixel (viewer.js _EDGE)
EDGE: tuple[int, int, int] = (28, 23, 20)
LINE_WIDTH = 1.0
#: the viewport's light on a part (viewer.js _AMB/_DIF/_SPEC)
AMBIENT = 0.20
DIFFUSE = 0.85
SPECULAR = 0.22
SPECULAR_POWER = 28.0
#: a section through the volume: the part's colour, unlit, so every cell reads the same and its lines read on it
SLICE_COLOUR = PART_COLOURS[0]
#: labels drawn into a picture: light words on a dark see-through plate (never a white box)
LABEL_TEXT: tuple[int, int, int] = (236, 232, 225)
LABEL_PLATE: tuple[int, int, int, int] = (14, 13, 12, 179)    # rgba(14,13,12,.7): warm, never navy
#: the scale bar of the CAD comparison: the site's red, which reads on charcoal
BAR: tuple[int, int, int] = (226, 72, 64)
#: the copy is kept beside the reviewer's picture: 004.png -> 004.user.png
SUFFIX = ".user.png"

_FACE = re.compile(r"^Face_\d+$")
_MODEL = re.compile(r"^(model_.+?)(?:_solid)?$", re.IGNORECASE)
#: the preview's own one-part group names (engines/fea_review): the whole part, one colour
_OWN_GROUPS = frozenset({"free", "solid"})


def user_path(path: str | Path) -> Path:
    """Where the user's copy of the picture at `path` is kept: beside it, `<stem>.user.png`."""
    p = Path(path)
    return p.with_name(p.stem + SUFFIX)


def is_user_copy(path: str | Path) -> bool:
    return str(path).endswith(SUFFIX)


def part_key(name: str) -> str:
    """The part a patch belongs to, as the viewport colours it (viewer.js colourSlot): every CAD face of a part
    (Part_k_Face_j) takes its part's colour, Face_j on one part is the one part; an analysis model's plates and its
    solid (Model_<body>, Model_<body>_solid) are one body; the preview's own groups ("free", "solid") are the one part.
    Any other patch (a CFD inlet, wall, outlet) is its own."""
    n = str(name or "")
    k = n.rfind("_Face_")
    if k >= 0:
        return n[:k]
    if _FACE.match(n) or n.lower() in _OWN_GROUPS:
        return ""
    m = _MODEL.match(n)
    if m:
        return m.group(1).lower()
    return "#" + n


def assign(names: Iterable[str], roles: Mapping[str, str] | None = None) -> dict[str, tuple[int, int, int]]:
    """Each patch's colour in the user's copy: one per part, in the order the parts first appear (as the viewport
    does); a patch named wall (any name starting "wall", any case) first, so a CFD wall is the body's copper and the
    inlet, outlet ... follow in order; a context patch (far field) the quiet slate."""
    role_map = {str(k): str(v).strip().lower() for k, v in (roles or {}).items()}
    slot: dict[str, int] = {}
    out: dict[str, tuple[int, int, int]] = {}
    given = [str(n) for n in names]
    # a stable sort: the wall patches first, every other patch keeping its own order
    for n in sorted(given, key=lambda s: not s.lower().startswith("wall")):
        if role_map.get(n, "") in CONTEXT_ROLES:
            out[n] = CONTEXT_COLOUR
            continue
        key = part_key(n)
        if key not in slot:
            slot[key] = len(slot)
        out[n] = PART_COLOURS[slot[key] % len(PART_COLOURS)]
    return {n: out[n] for n in given}


def unit(rgb: Sequence[int]) -> tuple[float, float, float]:
    return (rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)


def gradient(height: int, width: int):
    """The viewport's background as an RGB array (near-black charcoal at the top to warm charcoal at the foot), for compositing and for tests."""
    import numpy as np
    t = np.linspace(0.0, 1.0, max(int(height), 1))[:, None]
    top, foot = np.asarray(BACKGROUND_TOP, float), np.asarray(BACKGROUND_FOOT, float)
    rows = np.rint(top + (foot - top) * t).astype(np.uint8)
    return np.repeat(rows[:, None, :], max(int(width), 1), axis=1)


def clear_background(renderer: Any) -> None:
    """Nothing behind one VTK renderer: black at alpha 0, so where there is no part the picture is see-through and an
    edge pixel is the part's colour times its coverage (see_through un-premultiplies it)."""
    renderer.SetGradientBackground(False)
    renderer.SetBackground(0.0, 0.0, 0.0)
    renderer.SetBackgroundAlpha(0.0)
    # lit from both sides, as vtk.js lights them: a face whose normal points away (a mesher's inward wall) is lit as
    # its other side, never left at the ambient floor - black, its lines lost in it
    renderer.SetTwoSidedLighting(True)


def style(prop: Any, rgb: Sequence[int], *, edges: bool = True) -> None:
    """One VTK surface property in the viewport's look."""
    prop.SetColor(*unit(rgb))
    prop.SetEdgeVisibility(bool(edges))
    prop.SetEdgeColor(*unit(EDGE))
    prop.SetLineWidth(LINE_WIDTH)
    prop.SetAmbient(AMBIENT)
    prop.SetDiffuse(DIFFUSE)
    prop.SetSpecular(SPECULAR)
    prop.SetSpecularPower(SPECULAR_POWER)
    prop.SetSpecularColor(1.0, 1.0, 1.0)


_PROP_FIELDS = ("Color", "EdgeVisibility", "EdgeColor", "LineWidth", "Ambient", "Diffuse", "Specular",
                "SpecularPower", "SpecularColor")
_BACK_FIELDS = ("Color", "Ambient", "Diffuse", "Specular", "SpecularPower", "SpecularColor")
_RENDERER_FIELDS = ("GradientBackground", "Background", "Background2", "BackgroundAlpha", "TwoSidedLighting")


def _save(obj: Any, fields: Sequence[str]) -> dict[str, Any]:
    return {f: getattr(obj, f"Get{f}")() for f in fields}


def _restore(obj: Any, saved: Mapping[str, Any]) -> None:
    for f, v in saved.items():
        setter = getattr(obj, f"Set{f}")
        if isinstance(v, tuple):
            setter(*v)
        else:
            setter(v)


def headlight() -> Any:
    """The viewport's light: one headlight at the camera (vtk.js makes this light for a renderer with none), so every
    face turned to the viewer is lit and no side of a part goes black with its lines lost in it."""
    import vtk
    light = vtk.vtkLight()
    light.SetLightTypeToHeadlight()
    light.SetIntensity(1.0)
    return light


def use_headlight(renderer: Any) -> None:
    """A renderer of the user's own (a new plotter) lit as the viewport is: its lights replaced by the headlight."""
    renderer.RemoveAllLights()
    renderer.AddLight(headlight())


@contextmanager
def dressed(renderers: Iterable[Any], actors: Mapping[Any, Sequence[int]]) -> Iterator[None]:
    """The scene in the viewport's look for one picture, then exactly as it was: every actor's colour, lines and light,
    every renderer's background and lights are read before and written back after, whatever happens in between - the
    reviewer's next picture is drawn from the scene it would have been drawn from with no copy at all."""
    renderers = list(renderers)
    saved_r = [(r, _save(r, _RENDERER_FIELDS)) for r in renderers]
    saved_lights: list[tuple[Any, Any, list[tuple[Any, int]]]] = []
    saved_a = []
    for actor, _rgb in actors.items():
        back = actor.GetBackfaceProperty()
        saved_a.append((actor, _save(actor.GetProperty(), _PROP_FIELDS),
                        back, _save(back, _BACK_FIELDS) if back is not None else None))
    try:
        for r, _ in saved_r:
            clear_background(r)
            # the reviewer's light (one, from above-left) is switched off for the copy and the viewport's headlight
            # put in; after, the headlight is taken out and every light switched back as it was
            lights = r.GetLights()
            own = []
            lights.InitTraversal()
            for _ in range(lights.GetNumberOfItems()):
                li = lights.GetNextItem()
                own.append((li, li.GetSwitch()))
                li.SetSwitch(False)
            h = headlight()
            r.AddLight(h)
            saved_lights.append((r, h, own))
        for actor, rgb in actors.items():
            style(actor.GetProperty(), rgb, edges=bool(actor.GetProperty().GetEdgeVisibility()))
            back = actor.GetBackfaceProperty()
            if back is not None:
                back.SetColor(*unit(rgb))
                back.SetAmbient(AMBIENT)
                back.SetDiffuse(DIFFUSE)
                back.SetSpecular(SPECULAR)
                back.SetSpecularPower(SPECULAR_POWER)
                back.SetSpecularColor(1.0, 1.0, 1.0)
        yield
    finally:
        for actor, front, back, back_saved in saved_a:
            _restore(actor.GetProperty(), front)
            if back is not None and back_saved is not None:
                _restore(back, back_saved)
        for r, h, own in saved_lights:
            r.RemoveLight(h)
            for li, switch in own:
                li.SetSwitch(switch)
        for r, s in saved_r:
            _restore(r, s)


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # an older Pillow: its small bitmap font
        return ImageFont.load_default()


def label(img, text: str, xy: tuple[int, int], *, size: int = 18, anchor_bottom: bool = False):
    """Words drawn into a picture (a PIL image, changed in place): light text on a dark see-through plate with rounded
    corners. `xy` is the plate's top-left corner, or its bottom-left with `anchor_bottom`."""
    from PIL import Image, ImageDraw
    if not text:
        return img
    font = _font(size)
    probe = ImageDraw.Draw(img)
    x0, y0, x1, y1 = probe.textbbox((0, 0), text, font=font)
    pad_x, pad_y = max(size // 2, 6), max(size // 3, 4)
    w, h = (x1 - x0) + 2 * pad_x, (y1 - y0) + 2 * pad_y
    x, y = xy
    if anchor_bottom:
        y -= h
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    d.rounded_rectangle((x, y, x + w, y + h), radius=max(h // 4, 3), fill=LABEL_PLATE)
    d.text((x + pad_x - x0, y + pad_y - y0), text, font=font, fill=(*LABEL_TEXT, 255))
    base = img.convert("RGBA")
    base.alpha_composite(over)
    out = base.convert(img.mode)
    img.paste(out)
    return img


def _to_linear(x):
    import numpy as np
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def _to_srgb(x):
    import numpy as np
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)


def unpremultiply(rgba):
    """A see-through read-back with clean edges. The renderer averages its samples in linear light over a black,
    alpha-0 background, so an edge pixel covered `a` of the way holds srgb(a * linear(colour)): left so, it carries a
    dark fringe that shows on a light page. Each partly covered pixel gets back its own colour, srgb(linear(c) / a);
    a pixel with nothing in it is black at alpha 0; a full one is untouched."""
    import numpy as np
    out = np.array(rgba, dtype=np.uint8, copy=True)
    alpha = out[:, :, 3]
    out[alpha == 0, :3] = 0
    part = (alpha > 0) & (alpha < 255)
    if part.any():
        a = alpha[part].astype(float)[:, None] / 255.0
        lin = _to_linear(out[part, :3].astype(float) / 255.0) / a
        out[part, :3] = np.rint(np.clip(_to_srgb(np.clip(lin, 0.0, 1.0)), 0.0, 1.0) * 255.0).astype(np.uint8)
    return out


def see_through(plotter: Any, **kwargs: Any):
    """The plotter's picture with its alpha (RGBA, uint8): see-through where there is no part, the edges clean
    (unpremultiply). The plotter's own screenshot setting is put back after, so the reviewer's next picture is read
    exactly as before."""
    import numpy as np
    rw = plotter.render_window
    if rw is None:
        raise RuntimeError("pyvista plotter has no render window (already closed?)")
    planes = rw.GetAlphaBitPlanes()
    was = getattr(plotter, "image_transparent_background", False)
    try:
        if not planes:
            rw.SetAlphaBitPlanes(1)
        rw.Render()
        shot = plotter.screenshot(return_img=True, transparent_background=True, **kwargs)
    finally:
        plotter.image_transparent_background = was
        if not planes:
            rw.SetAlphaBitPlanes(planes)
    img = np.asarray(shot)
    if img.ndim != 3 or img.shape[2] != 4:
        raise RuntimeError("the renderer gave no alpha for the user's copy")
    return unpremultiply(img)


def on_background(rgba):
    """A see-through copy on the viewport's default charcoal (RGB, uint8), mixed as a browser mixes it."""
    import numpy as np
    a = np.asarray(rgba)
    if a.ndim != 3 or a.shape[2] != 4:
        return a[:, :, :3] if a.ndim == 3 else a
    k = a[:, :, 3:4].astype(float) / 255.0
    bg = gradient(a.shape[0], a.shape[1]).astype(float)
    return np.rint(a[:, :, :3].astype(float) * k + bg * (1.0 - k)).astype(np.uint8)


def report_png(data: bytes) -> bytes:
    """The report's picture of a copy: on the default charcoal, opaque (the report has no background setting)."""
    import io

    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.mode not in ("RGBA", "LA", "PA") and "transparency" not in im.info:
        return data
    buf = io.BytesIO()
    Image.fromarray(on_background(np.asarray(im.convert("RGBA")))).save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def png_bytes(array) -> bytes:
    """A copy as PNG, its alpha kept (RGBA), or RGB when it has none."""
    import io

    import numpy as np
    from PIL import Image
    buf = io.BytesIO()
    a = np.asarray(array).astype(np.uint8)
    # the fastest compression: the page gets a small WebP of it anyway (agents/reviewer/visual.compact_user_picture)
    Image.fromarray(a).save(buf, format="PNG", compress_level=1)      # 4 channels: RGBA
    return buf.getvalue()


__all__ = ["AMBIENT", "BACKGROUND_FOOT", "BACKGROUND_TOP", "BAR", "CONTEXT_COLOUR", "CONTEXT_ROLES", "DIFFUSE",
           "EDGE", "ENABLED", "LABEL_PLATE", "LABEL_TEXT", "LINE_WIDTH", "LOOK", "PART_COLOURS", "RULE",
           "SLICE_COLOUR", "SPECULAR", "SPECULAR_POWER", "SUFFIX", "assign", "clear_background", "dressed", "gradient",
           "headlight", "is_user_copy", "label", "on_background", "part_key", "png_bytes", "report_png", "see_through",
           "style", "unit", "unpremultiply", "use_headlight", "user_path"]
