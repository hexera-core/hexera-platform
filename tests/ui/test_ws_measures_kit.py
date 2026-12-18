# Responsibility: What package 07's UI tests share: a synthetic mesh payload in the /surface shape (contract 8.6), a
#                 stand-in for the workspace registry, a stand-in viewer, and screenshots at a set width.
# Boundaries: holds no test of its own. The page and the modules under test are the shipped ones; only the registry
#             (B1's seam) and the network answers are stood in for, so the tests run before and after the seam lands.
from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path

import numpy as np

# pictures go outside the checkout, so a test run never dirties the tree
SHOTS = Path(os.environ.get("WS07_SHOTS", str(Path.home() / "ws_viewer_compare" / "shots")))


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()


def mesh_payload(stacks: int = 40, slices: int = 80, seed: int = 0, scale: float = 1.0,
                 size_metrics: bool = True, limits: dict | None = None) -> dict:
    """A body like a stretched sphere (a fuselage-ish shape) of quads, split into three patches with regions:
    "Body" (upper half), "Belly" (lower half) and a named "Nose" cap. Per-face values vary over the surface and
    with `seed`, so builds differ. Every face has every shape value; y+ estimate and layers only on the walls."""
    rng = np.random.default_rng(seed)
    limits = limits or {}
    pts = []
    for i in range(stacks + 1):
        th = math.pi * i / stacks
        for j in range(slices):
            ph = 2 * math.pi * j / slices
            pts.append((2.4 * scale * math.cos(th), scale * math.sin(th) * math.cos(ph),
                        0.8 * scale * math.sin(th) * math.sin(ph)))
    pts = np.array(pts, dtype=np.float32)
    faces = {"p_body": [], "p_belly": [], "p_nose": []}
    centres = {"p_body": [], "p_belly": [], "p_nose": []}
    for i in range(stacks):
        for j in range(slices):
            a, b = i * slices + j, i * slices + (j + 1) % slices
            c, d = (i + 1) * slices + (j + 1) % slices, (i + 1) * slices + j
            quad = (a, b, c, d)
            cen = pts[list(quad)].mean(axis=0)
            name = "p_nose" if i < max(1, stacks // 8) else ("p_body" if cen[2] >= 0 else "p_belly")
            faces[name].append(quad)
            centres[name].append(cen)
    patches, qpat = [], {}
    sj_all, fl_all = [], []
    for name, quads in faces.items():
        # each patch carries every point (simple and valid: unused points are fine)
        polys = np.array([[4, *q] for q in quads], dtype=np.uint32).ravel()
        patches.append({"name": name, "type": "wall", "points_b64": _b64(pts), "polys_b64": _b64(polys),
                        "face_count": len(quads)})
        cen = np.array(centres[name], dtype=np.float64)
        x = (cen[:, 0] / (2.4 * scale) + 1) / 2          # 0 at the tail, 1 at the nose
        noise = rng.normal(0, 0.02, len(quads))
        sj = np.clip(0.95 - 0.8 * x ** 3 + noise + 0.03 * seed, 0.02, 1.0).astype(np.float32)
        q = {"scaled_jacobian_b64": _b64(sj)}
        sj_all.append(sj)
        if size_metrics:
            size = (0.4 + 3.0 * (1 - x) + rng.normal(0, 0.05, len(quads)) + 0.2 * seed).astype(np.float32)
            fl = (0.012 + 0.04 * x ** 2 + 0.002 * seed + rng.normal(0, 0.001, len(quads))).astype(np.float32)
            yp = (fl / 0.02 * 0.9).astype(np.float32)
            lay = np.clip(np.round(8 - 6 * x ** 4 + rng.normal(0, 0.3, len(quads))), 0, 10).astype(np.float32)
            gap = np.abs(0.01 + 0.03 * np.sin(cen[:, 1] * 3) + rng.normal(0, 0.003, len(quads))).astype(np.float32)
            q.update(size_b64=_b64(size), first_layer_mm_b64=_b64(fl), y_plus_est_b64=_b64(yp),
                     layers_b64=_b64(lay), cad_gap_mm_b64=_b64(gap))
            fl_all.append(fl)
        qpat[name] = q
    sj_cat = np.concatenate(sj_all)
    metrics = {"scaled_jacobian": {"label": "scaled Jacobian", "unit": "", "limit": 0.1, "low": True, "best": 1.0,
                                   "min": float(sj_cat.min()), "max": float(sj_cat.max()), "family": "shape"}}
    workspace = {}
    if size_metrics:
        # as the viewer's own surface route sends it (package 03): size in metrics with no limit, the four new
        # measures described apart in workspace_metrics (the grid-surface route merges them into metrics)
        metrics["size"] = {"label": "cell size", "unit": "mm", "family": "size"}
        workspace.update({
            "first_layer_mm": {"label": "first layer", "unit": "mm", "family": "size",
                               **({"limit": limits["first_layer_mm"]} if "first_layer_mm" in limits else {})},
            "y_plus_est": {"label": "y+ estimate", "unit": "", "family": "size", "limit": limits.get("y_plus_est", 1.0)},
            "layers": {"label": "layers", "unit": "", "family": "size"},
            "cad_gap_mm": {"label": "distance to CAD", "unit": "mm", "family": "size", "limit": limits.get("cad_gap_mm", 0.05)},
        })
    return {
        "patches": patches, "is_mesh": True,
        "quality_fields": {"noun": "face", "metrics": metrics, "workspace_metrics": workspace, "patches": qpat},
        "regions": [{"name": "Body", "kind": "part", "patches": ["p_body", "p_belly"]},
                    {"name": "Nose cap", "kind": "named_faces", "patches": ["p_nose"]},
                    {"name": "Upper skin", "kind": "named_faces", "patches": ["p_body"]},
                    {"name": "Lower skin with a very long name that must be cut short", "kind": "named_faces",
                     "patches": ["p_belly"]}],
    }


# A stand-in for B1's registry: the same names (README 5.2), recording what packages register and open.
FAKE_REGISTRY = r"""
window.__reg = (() => {
  const R = {rows: [], windows: {}, cards: {}, push: {}, viewerFns: [], opened: [], sheets: []};
  const css = (h) => { if (R.sheets.includes(h)) return; R.sheets.push(h);
    const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = h; document.head.appendChild(l); };
  return {R,
    registerColourBy: (r) => R.rows.push(r),
    onViewer: (f) => R.viewerFns.push(f),
    onPush: (s, f) => { (R.push[s] = R.push[s] || []).push(f); return () => {}; },
    emitPush: (m) => (R.push[m.status] || []).forEach((f) => f(m)),
    registerWindow: (w) => { R.windows[w.id] = w; },
    registerCard: (k, c) => { R.cards[k] = c; },
    openWindow: (id, a) => R.opened.push([id, a]),
    currentPart: () => ({sid: 's1', build: 6}),
    css};
})();
"""

# A clean stage over the app page: a chat-width column on the left (as the workspace keeps the chat there) and the
# work area on the right, in the page's own theme.
STAGE = r"""
(() => {
  const old = document.getElementById('ws07'); if (old) old.remove();
  const s = document.createElement('div'); s.id = 'ws07';
  s.style.cssText = 'position:fixed;inset:0;z-index:9999;display:grid;grid-template-columns:var(--chatw,420px) 1fr;'
    + 'background:var(--canvas);font-family:var(--sans);color:var(--text)';
  s.innerHTML = '<aside id="ws07-chat" style="border-right:1px solid var(--divider);padding:16px;overflow:auto;'
    + 'background:var(--background)"></aside><main id="ws07-win" style="position:relative;min-width:0;min-height:0;'
    + 'overflow:hidden"></main>';
  document.body.appendChild(s);
  return true;
})()
"""

# A stand-in viewer whose mesh is drawn for real (one vtk scene, through compare/grid.js), with the viewerApi names.
FAKE_VIEWER = r"""
async (PAYLOAD, job) => {
  const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
  await loadVtk();
  const { decodePatches, faceValues } = await import('/static/js/workspace/compare/payload.js');
  const { mountScene } = await import('/static/js/workspace/compare/grid.js');
  const win = document.getElementById('ws07-win');
  win.innerHTML = `<div class="viewer" id="viewer-${job}" style="position:absolute;inset:0">
      <div class="ws-cmp-cell" style="position:absolute;inset:0;border-radius:0"><div class="ws-cmp-view" style="position:absolute;inset:0"></div></div>
      <div class="gl" style="position:absolute;inset:0;z-index:1"></div>
      <div class="menu" style="position:absolute;top:12px;right:12px;z-index:3;display:flex;gap:6px"></div>
      <div class="key" style="position:absolute;right:12px;bottom:12px;z-index:3"></div></div>`;
  const root = win.firstElementChild;
  const patches = decodePatches(PAYLOAD);
  const scene = mountScene(root.querySelector('.gl'), [root.querySelector('.ws-cmp-cell')], [{patches}]);
  const calls = {colours: [], shown: [], surface: [], section: []};
  let surface = 'edges', section = false;
  const api = {
    sid: 's1', build: 6, job, surf: PAYLOAD, faceCount: patches.reduce((s, p) => s + p.nCells, 0),
    keyHost: root.querySelector('.key'), menuHost: root.querySelector('.menu'),
    values: (k) => faceValues(PAYLOAD, patches, k),
    setFaceColours: (rgb) => { calls.colours.push(rgb ? rgb.slice() : null); scene.setColours(0, rgb); },
    selectFaces: () => {}, camera: () => scene.camera(0), setCamera: () => {}, onCamera: () => {},
    render: () => scene.render(),
    patches: patches.map((p) => p.name),
    showPatches: (names) => { calls.shown.push(names); },
    setSurface: (m) => { surface = m; calls.surface.push(m); }, surface: () => surface,
    setSection: (on) => { section = !!on; calls.section.push(!!on); }, section: () => section,
  };
  window.__vapi = api; window.__vcalls = calls; window.__vscene = scene;
  return true;
}
"""


def open_stage(live, width: int = 1440, height: int = 900, chat: int = 420) -> None:
    set_width(live, width, height)
    live.evaluate(FAKE_REGISTRY)
    live.evaluate(STAGE)
    live.evaluate(f"document.getElementById('ws07').style.setProperty('--chatw', '{chat}px'); true")


def open_viewer(live, payload: dict, job: str = "ws07job") -> None:
    live.evaluate(f"({FAKE_VIEWER})({json.dumps(payload)}, {json.dumps(job)})", timeout=90)


def set_width(page, width: int, height: int = 900) -> None:
    page._send("Emulation.setDeviceMetricsOverride",
               {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})


def shot(page, name: str, clip: dict | None = None) -> Path:
    SHOTS.mkdir(parents=True, exist_ok=True)
    # the picture is of the settled page: every fade and slide has ended (they run 150-200 ms)
    page.evaluate("""Promise.all(document.getAnimations()
      .filter((a) => a.effect && Number.isFinite(a.effect.getComputedTiming().endTime))
      .map((a) => a.finished.catch(() => null))).then(() => true)""", timeout=10)
    page.settle(0.1)
    params = {"format": "png"}
    if clip:
        params["clip"] = {**clip, "scale": 1}
    data = page._send("Page.captureScreenshot", params, timeout=60)["data"]
    out = SHOTS / f"{name}.png"
    out.write_bytes(base64.b64decode(data))
    return out


def js(obj) -> str:
    return json.dumps(obj)
