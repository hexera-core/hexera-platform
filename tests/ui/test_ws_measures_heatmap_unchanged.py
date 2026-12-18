# Responsibility: The built-in shape ramp, its key and histogram, and the Element shape card are pixel-identical with
#                 package 07's measures loaded and without them, on the same mesh in the shipped viewer.
# Boundaries: the shipped viewer.js and the backend's own payload (as test_heatmap.py builds it). The measures load
#             through the real registry when B1's seam is there, else through the stand-in.
from __future__ import annotations

import base64
import io
import json
import math

import pytest
from test_ws_measures_kit import FAKE_REGISTRY, SHOTS
from tests.foam_fixtures import write_row_of_hexes

pytestmark = pytest.mark.ui

OVER_SHEAR = 6.0


def _payload(tmp_path) -> dict:
    from meshpipeline.engines.snappy.viewer import polymesh_viewer
    write_row_of_hexes(tmp_path / "constant" / "polyMesh", shear_last_y=OVER_SHEAR)
    surf = polymesh_viewer(tmp_path, roles={"wall": "wall", "inlet": "inlet", "outlet": "outlet"}, units="m")
    surf.update(is_mesh=True, cell_count=3, parts=[],
                quality={"cells": 3, "faces": 16, "engine": "snappy", "units": "m",
                         "max_non_ortho": round(math.degrees(math.atan(OVER_SHEAR / 2.0)), 1),
                         "max_skewness": round(surf["quality_fields"]["metrics"]["skewness"]["max"], 3)})
    return surf


def _open(live, payload, job):
    live.evaluate("""(async () => {
      const PAYLOAD = __PAYLOAD__;
      if (!window.__realFetch) window.__realFetch = window.fetch.bind(window);
      const real = window.__realFetch;
      window.fetch = (u, o) => {
        const s = String(u);
        const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
        if (/\\/simulation\\/[^/]+\\/surface/.test(s)) return json(PAYLOAD);
        if (s.includes('/client-config')) return json({});
        return real(u, o);
      };
      document.querySelectorAll('[id^="viewer-"]').forEach((v) => { v.style.display = 'none'; });
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__JOB__', document.getElementById('stage'), {metrics: {pass: true}});
      document.getElementById('viewer-__JOB__').scrollIntoView();
    })()""".replace("__PAYLOAD__", json.dumps(payload)).replace("__JOB__", job), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['{job}:heat']", timeout=90, what="the viewer with quality fields")
    live.evaluate(f"document.querySelector('#v-heatctl-{job} a[data-metric=non_ortho]').click(); true")
    live.settle(0.6)


def _grab(live, job):
    rect = live.evaluate(f"""(() => {{ const r = document.getElementById('viewer-{job}').getBoundingClientRect();
      return {{x: r.left, y: r.top, width: r.width, height: r.height, scale: 1}}; }})()""")
    png = base64.b64decode(live._send("Page.captureScreenshot", {"format": "png", "clip": rect}, timeout=60)["data"])
    norm = lambda s: s.replace(job, "JOB")  # noqa: E731
    html = live.evaluate(f"""(() => {{ const key = document.querySelector('#viewer-{job} .v-legend');
      const card = document.getElementById('v-shape-{job}');
      return [key ? key.outerHTML : '', card ? card.outerHTML : '']; }})()""")
    return png, [norm(h) for h in html]


def _pixels(png: bytes):
    from PIL import Image
    return Image.open(io.BytesIO(png)).convert("RGB")


def test_shape_ramp_key_and_card_are_identical_with_the_measures_loaded(live, tmp_path):
    payload = _payload(tmp_path)
    # the page loads the packages itself: both pictures are taken with them in, so the Colour by line is the same in both
    # (a busy machine took the first before and the second after). test_ws_frame_seam compares with and without a row.
    live.wait_for("!!globalThis.__hexeraWorkspacePackages", timeout=60, what="the page to start loading its packages")
    live.evaluate("globalThis.__hexeraWorkspacePackages.then(() => true)", timeout=60)
    _open(live, payload, "heat07a")
    before_png, before_html = _grab(live, "heat07a")
    # load package 07's viewer measures: the real registry if B1's seam is there, else the stand-in
    # (the once-a-session orbit hint is not the heatmap: marked seen so it does not sit over viewer b)
    seam = live.evaluate("""(async () => {
      try { sessionStorage.setItem('ws.orbitHint.seen', '1'); } catch (e) {}
      try { await import('/static/js/workspace/registry.js'); await import('/static/js/workspace/measures/index.js'); return true; }
      catch (e) { return false; } })()""")
    if not seam:
        live.evaluate(FAKE_REGISTRY)
        live.evaluate("(async () => { (await import('/static/js/workspace/measures/install.js')).install(window.__reg); return true; })()")
    _open(live, payload, "heat07b")
    after_png, after_html = _grab(live, "heat07b")
    SHOTS.mkdir(parents=True, exist_ok=True)
    a, b = _pixels(before_png), _pixels(after_png)
    from PIL import Image
    pair = Image.new("RGB", (a.width + b.width + 8, max(a.height, b.height)), (0, 0, 0))
    pair.paste(a, (0, 0)); pair.paste(b, (a.width + 8, 0))
    pair.save(SHOTS / "heatmap_before_after.png")
    assert before_html == after_html, "the built-in key or Element shape card changed"
    assert a.size == b.size and a.tobytes() == b.tobytes(), \
        f"the shape heatmap's pixels changed (seam loaded: {seam}); see {SHOTS / 'heatmap_before_after.png'}"
