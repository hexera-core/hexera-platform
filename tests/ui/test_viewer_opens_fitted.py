# Responsibility: Verify every scene opens with the whole part on screen and a small margin - a long pipe, a flat pan
# and a tall bracket, in a wide pane and a tall one - re-fits when the pane is resized before the user moves the
# camera, and leaves the camera alone once they have.
# Boundaries: boxes stand in for parts; only the network is stood in for. It reads the camera and projects the box's
# corners itself (a pinhole at the camera's own view angle), never pixels.
from __future__ import annotations

import base64
import json
import math
import struct

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

#: live walk 3 Dec: the pipe ran off both ends, the pan off both sides, the bracket off the left and top
SHAPES = {
    "long pipe": (1.0, 0.1, 0.1),
    "flat pan": (0.57, 0.27, 0.024),
    "tall bracket": (0.05, 0.06, 0.2),
}
#: the browser window giving a wide viewer pane (a big screen) and a tall narrow one (a small laptop window)
PANES = {"wide": (2560, 800), "tall": (1000, 900)}
#: the box must sit inside this share of the half-pane: a margin all round
EDGE = 0.97
#: and must not be a speck either: the fit is snug
SNUG = 0.6


def _box(dx: float, dy: float, dz: float) -> list:
    return [(x, y, z) for z in (0.0, dz) for y in (0.0, dy) for x in (0.0, dx)]


def _patch(name: str, pts: list) -> dict:
    quads = [(0, 1, 3, 2), (4, 5, 7, 6), (0, 1, 5, 4), (2, 3, 7, 6), (0, 2, 6, 4), (1, 3, 7, 5)]
    flat = [c for p in pts for c in p]
    polys = [v for q in quads for v in (4, *q)]
    return {"name": name, "type": "wall", "face_count": len(quads),
            "points_b64": base64.b64encode(struct.pack(f"<{len(flat)}f", *flat)).decode(),
            "polys_b64": base64.b64encode(struct.pack(f"<{len(polys)}I", *polys)).decode()}


def _mesh(pts: list) -> dict:
    # a fine mesh: its typical cell is small, so the zoom-out stop comes from the fit, not from the grid
    return {"kind": "mesh", "mesh_units": "m", "is_mesh": True, "cell_count": 100000, "parts": [],
            "patches": [_patch("wall", pts)], "cell_stats": {"typ": 1e-4, "p10": 5e-5},
            "quality": {"cells": 100000, "engine": "gmsh", "units": "m"}}


def _worst(cam: dict, pts: list) -> float:
    """The largest |screen coordinate| of any corner, 1.0 being the pane's edge."""
    f, p, up = cam["focal"], cam["position"], cam["up"]
    fwd = [f[i] - p[i] for i in range(3)]
    n = math.hypot(*fwd)
    fwd = [c / n for c in fwd]
    right = [fwd[1] * up[2] - fwd[2] * up[1], fwd[2] * up[0] - fwd[0] * up[2], fwd[0] * up[1] - fwd[1] * up[0]]
    rn = math.hypot(*right)
    right = [c / rn for c in right]
    upv = [right[1] * fwd[2] - right[2] * fwd[1], right[2] * fwd[0] - right[0] * fwd[2],
           right[0] * fwd[1] - right[1] * fwd[0]]
    t = math.tan(math.radians(cam.get("angle", 30.0) / 2))
    w, h = cam["size"]
    worst = 0.0
    for c in pts:
        d = [c[i] - p[i] for i in range(3)]
        z = sum(d[i] * fwd[i] for i in range(3))
        if z <= 0:
            return math.inf
        x = sum(d[i] * right[i] for i in range(3)) / (z * t * w / h)
        y = sum(d[i] * upv[i] for i in range(3)) / (z * t)
        worst = max(worst, abs(x), abs(y))
    return worst


def _window(live, size: tuple[int, int] | None) -> None:
    """Size the browser window as a user would, or give it back its own size."""
    if size is None:
        live._send("Emulation.clearDeviceMetricsOverride")
    else:
        live._send("Emulation.setDeviceMetricsOverride",
                   {"width": size[0], "height": size[1], "deviceScaleFactor": 1, "mobile": False})
    live.settle(0.5)


def _open_viewer(live, job: str, payload: dict) -> None:
    live.evaluate("""(async () => {
      const st = document.getElementById('stage');
      const PAYLOAD = __P__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        const json = (b) => Promise.resolve(new Response(JSON.stringify(b),
          {status: 200, headers: {'Content-Type': 'application/json'}}));
        if (s.includes('/simulation/__J__/surface')) return json(PAYLOAD);
        if (s.includes('/client-config')) return json({});
        return real(u, o);
      };
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__J__', st, {metrics: {pass: true}});
    })()""".replace("__P__", json.dumps(payload)).replace("__J__", job), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['{job}'] && window._vdbg['{job}'].size()[0] > 0", timeout=90,
                  what="the viewer to open")
    live.settle(0.3)


def _viewer_cam(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const d = window._vdbg['{job}'], v = d.view();
      return {{focal: v.focal, position: v.position, up: d.up(), size: (d.seen ? d.seen() : d.size()), angle: 30}}; }})()""")


@pytest.mark.parametrize("pane", list(PANES))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_mesh_viewer_opens_with_the_whole_part_on_screen(live, shape, pane):
    pts = _box(*SHAPES[shape])
    job = f"fit-{shape.replace(' ', '-')}-{pane}"
    try:
        _window(live, PANES[pane])
        _open_viewer(live, job, _mesh(pts))
        cam = _viewer_cam(live, job)
    finally:
        _window(live, None)
    w, h = cam["size"]
    assert (w > h) if pane == "wide" else (h > w), cam          # the pane shape under test
    worst = _worst(cam, pts)
    assert SNUG < worst <= EDGE, (shape, pane, worst, cam)
    assert_clean(live, f"a {shape} in a {pane} pane")


def test_a_resize_before_the_user_moves_re_fits_and_after_does_not(live):
    pts = _box(*SHAPES["long pipe"])
    job = "fit-resize"
    try:
        _window(live, PANES["wide"])
        _open_viewer(live, job, _mesh(pts))
        # the window shrinks: the pane goes tall and narrow before anyone touches the part
        _window(live, PANES["tall"])
        narrow = _viewer_cam(live, job)
        assert narrow["size"][1] > narrow["size"][0], narrow
        assert SNUG < _worst(narrow, pts) <= EDGE, narrow
        # the user zooms with the wheel; a later resize keeps their camera
        box = live.evaluate(f"(() => {{ const r = document.getElementById('v-canvas-{job}').getBoundingClientRect();"
                            " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        live.evaluate(f"""(() => {{ const el = document.getElementById('v-canvas-{job}').querySelector('canvas');
          el.dispatchEvent(new WheelEvent('wheel', {{deltaY: -240, clientX: {box[0]}, clientY: {box[1]},
                                                    bubbles: true, cancelable: true}})); }})()""")
        live.settle(0.3)
        mine = _viewer_cam(live, job)
        _window(live, PANES["wide"])
        after = _viewer_cam(live, job)
    finally:
        _window(live, None)
    assert after["size"][0] > after["size"][1], after                 # it did resize
    assert after["position"] == pytest.approx(mine["position"], rel=1e-6, abs=1e-9), (mine, after)
    assert after["focal"] == pytest.approx(mine["focal"], rel=1e-6, abs=1e-9), (mine, after)
    assert_clean(live, "a resize before and after the user moves the camera")


def _open_repair(live, job: str, pts: list, width: str, height: str, hidden: bool) -> None:
    live.evaluate("""(async () => {
      const st = document.getElementById('stage');
      st.innerHTML = '';
      const host = document.createElement('div');
      host.id = 'fit-repair-host'; host.style.position = 'relative';
      host.style.width = __W__; host.style.height = __H__;
      if (__HIDDEN__) host.style.display = 'none';
      st.appendChild(host);
      const { mountRepairView } = await import('/static/js/viewer/repair_view.js');
      await mountRepairView(host, '__J__', {problems: []},
        {original: {patches: [__PATCH__]}, repaired: null});
    })()""".replace("__W__", json.dumps(width)).replace("__H__", json.dumps(height))
        .replace("__HIDDEN__", "true" if hidden else "false")
        .replace("__PATCH__", json.dumps(_patch("part", pts))).replace("__J__", job), timeout=60)
    live.wait_for(f"!!(window._vdbg||{{}})['repair:{job}']", what="the repair view")
    live.settle(0.3)


@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_repair_tab_opens_fitted_even_when_it_was_mounted_hidden(live, shape):
    # live walk 3 Dec (A14): the Repair tab opened on the original CAD so zoomed in it ran off the pane; the tab is
    # mounted while hidden and only gets its real size when the user opens it
    pts = _box(*SHAPES[shape])
    job = f"fit-rep-{shape.replace(' ', '-')}"
    try:
        _open_repair(live, job, pts, "380px", "760px", hidden=True)
        live.evaluate("document.getElementById('fit-repair-host').style.display = ''")
        live.settle(0.5)
        cam = live.evaluate(f"window._vdbg['repair:{job}'].view()")
    finally:
        live.evaluate(f"(() => {{ const v = window._vdbg['repair:{job}']; if (v) v.stop();"
                      " document.getElementById('stage').innerHTML = ''; })()")
    assert cam["size"][1] > cam["size"][0], cam
    worst = _worst(cam, pts)
    assert SNUG < worst <= EDGE, (shape, worst, cam)
    assert_clean(live, f"the repair tab on a {shape}")


def test_the_shared_fit_holds_for_any_view_and_any_pane(live):
    # the one fit the CAD stage, the thermal stage, the review view and the live preview all call
    out = live.evaluate("""(async () => {
      const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
      const { fitBounds } = await import('/static/js/viewer/scene/fit.js');
      await loadVtk();
      const shapes = __SHAPES__, views = [[1,-1,0.7],[-1,-1,0.8],[0,0,1],[1,0,0],[0.2,-1,0.1]];
      const res = [];
      for (const [name, s] of Object.entries(shapes)) for (const v of views) for (const aspect of [2.0, 0.5]) {
        const cam = vtk.Rendering.Core.vtkCamera.newInstance();
        cam.setFocalPoint(0, 0, 0); cam.setPosition(...v); cam.setViewUp(...(Math.abs(v[2]) > 0.9 ? [0,1,0] : [0,0,1]));
        const b = [0.3, 0.3 + s[0], -0.1, -0.1 + s[1], 2, 2 + s[2]];
        fitBounds(cam, b, aspect);
        res.push({name, v, aspect, focal: cam.getFocalPoint(), position: cam.getPosition(), up: cam.getViewUp(),
                  angle: cam.getViewAngle(), b});
      }
      return res;
    })()""".replace("__SHAPES__", json.dumps(SHAPES)), timeout=60)
    assert len(out) == len(SHAPES) * 5 * 2
    for r in out:
        b = r["b"]
        pts = [(x, y, z) for x in (b[0], b[1]) for y in (b[2], b[3]) for z in (b[4], b[5])]
        cam = {**r, "size": [r["aspect"] * 1000, 1000]}
        worst = _worst(cam, pts)
        assert SNUG < worst <= EDGE, (r["name"], r["v"], r["aspect"], worst)


def test_each_part_is_one_colour_and_parts_differ(live):
    """14 Dec (the pre-processor look): every CAD face of a part takes its part's colour - a part reads as one
    body - while the next part takes the next colour; a one-part model is one colour; a patch that is not a CAD
    face (a CFD wall, inlet) keeps a colour of its own."""
    a, b = _box(1.0, 0.5, 0.2), [(x + 2.0, y, z) for x, y, z in _box(1.0, 0.5, 0.2)]
    asm = _mesh(a)
    asm["patches"] = [_patch("Part_1_Face_1", a), _patch("Part_1_Face_7", a),
                      _patch("Part_2_Face_1", b), _patch("Part_2_Face_3", b)]
    _open_viewer(live, "colour-asm", asm)
    col = live.evaluate("window._vdbg['colour-asm'].colours()")
    assert col["Part_1_Face_1"] == col["Part_1_Face_7"], col
    assert col["Part_2_Face_1"] == col["Part_2_Face_3"], col
    assert col["Part_1_Face_1"] != col["Part_2_Face_1"], col
    one = _mesh(a)
    one["patches"] = [_patch("Face_1", a), _patch("Face_2", a), _patch("Face_9", a)]
    _open_viewer(live, "colour-one", one)
    col = live.evaluate("window._vdbg['colour-one'].colours()")
    assert len({tuple(c) for c in col.values()}) == 1, col
    cfd = _mesh(a)
    cfd["patches"] = [_patch("inlet", a), _patch("outlet", a), _patch("wall", a)]
    _open_viewer(live, "colour-cfd", cfd)
    col = live.evaluate("window._vdbg['colour-cfd'].colours()")
    assert len({tuple(c) for c in col.values()}) == 3, col
    # the wall is the body, though it came last: the theme's part colour (--part-body; olive grey #8c8874 in the
    # brand mix Areen kept on 16 Dec, copper before it) - read from the theme, never written here
    body = live.evaluate("""(() => { const h = getComputedStyle(document.documentElement)
      .getPropertyValue('--part-body').trim().replace('#', '');
      return [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16) / 255); })()""")
    assert col["wall"] == pytest.approx(body, abs=2e-3), (col, body)
    assert_clean(live, "parts coloured one colour each")
