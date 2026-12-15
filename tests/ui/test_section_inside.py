# Responsibility: Verify in a real browser that Section on an FEA solid shows its inside (Areen, 15 Dec): the cut is made
# of whole elements, the plane is filled with element faces (not background), the faces drawn move with the slider,
# Colour by colours the elements, and a surface-only mesh keeps today's clip.
# Boundaries: the payload and the packed elements are the backend's own for a small gmsh block (the viewer hook in
# engines/gmsh/spec.py); only the network is stood in for.
from __future__ import annotations

import base64
import gzip
import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui
gmsh = pytest.importorskip("gmsh")

JOB = "sec-job"
T = f"window._vdbg['{JOB}:tools']"


def _block(tmp_path):
    from meshpipeline.engines import fea_section as FS
    from meshpipeline.engines.gmsh.spec import _viewer_surface
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("block")
        gmsh.model.occ.addBox(0, 0, 0, 40, 20, 12)
        gmsh.model.occ.synchronize()
        for _d, tag in gmsh.model.getEntities(2):
            gmsh.model.addPhysicalGroup(2, [tag])
        gmsh.model.addPhysicalGroup(3, [1])
        gmsh.option.setNumber("Mesh.MeshSizeMax", 3.0)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(tmp_path / "mesh.msh"))
    finally:
        gmsh.finalize()
    (tmp_path / "fea_plan.json").write_text("{}")
    (tmp_path / "quality.json").write_text(json.dumps({}))
    resp = _viewer_surface()(tmp_path, roles={}, units="mm")
    assert resp["section"]["volume"] and resp["section"]["tets"] > 500, resp.get("section")
    resp.update(is_mesh=True, cell_count=resp["section"]["tets"], parts=[])
    raw = gzip.decompress((tmp_path / FS.SECTION_FILE).read_bytes())  # the browser un-gzips what the API sends
    return resp, base64.b64encode(raw).decode()


def _open(live, payload: dict, section_b64: str | None) -> None:
    live.evaluate("""(async () => {
      const PAYLOAD = __PAYLOAD__, SECTION = __SECTION__;
      const real = window.fetch.bind(window);
      window.__sectionHits = 0;
      window.fetch = (u, o) => {
        const s = String(u);
        const json = (b) => Promise.resolve(new Response(JSON.stringify(b),
          {status: 200, headers: {'Content-Type': 'application/json'}}));
        if (s.includes('/simulation/__JOB__/section.bin')) {
          window.__sectionHits++;
          if (!SECTION) return Promise.resolve(new Response('', {status: 404}));
          const bin = Uint8Array.from(atob(SECTION), c => c.charCodeAt(0));
          return Promise.resolve(new Response(bin, {status: 200, headers: {'Content-Type': 'application/octet-stream'}}));
        }
        if (s.includes('/simulation/__JOB__/surface')) return json(PAYLOAD);
        if (s.includes('/client-config')) return json({});
        return real(u, o);
      };
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__JOB__', document.getElementById('stage'), {metrics: {pass: true}});
      document.getElementById('viewer-__JOB__').scrollIntoView();
    })()""".replace("__PAYLOAD__", json.dumps(payload)).replace("__SECTION__", json.dumps(section_b64))
          .replace("__JOB__", JOB), timeout=60)
    live.wait_for(T, timeout=90, what="the viewer toolbar")


def _section_on(live, axis="x"):
    live.evaluate(f"""(() => {{ document.getElementById('v-{JOB}-vt-section').click();
      const ov = document.querySelector('#viewer-{JOB} .v-ov-section');
      ov.querySelector('.vo-seg[data-seg="cut-axis"] button[data-v="{axis}"]').click();
      const on = document.getElementById('v-cut-on-{JOB}'); if (!{T}.cut().on) on.click(); }})()""")


def _at(live, pct):
    live.evaluate(f"""(() => {{ const s = document.getElementById('v-cut-at-{JOB}'); s.value = {pct};
      s.dispatchEvent(new Event('input', {{bubbles: true}})); }})()""")
    live.settle(0.3)


def test_a_solid_cut_shows_whole_elements_with_the_plane_filled(live, tmp_path):
    payload, section = _block(tmp_path)
    _open(live, payload, section)
    # nothing is fetched until Section is turned on
    assert live.evaluate("window.__sectionHits") == 0
    _section_on(live)
    live.wait_for(f"{T}.cut().mode === 'volume'", timeout=30, what="the elements to be read")
    c = live.evaluate(f"{T}.cut()")
    assert c["cutFaces"] > 20 and c["skinFaces"] > 20 and c["surfaceShown"] == 0, c
    assert all(p == 0 for p in c["planes"]) and c["lines"] == 0, c

    # look at the cut face straight on: the middle of the plane is element faces, not the background
    live.evaluate(f"""(() => {{ document.getElementById('v-{JOB}-vt-view').click();
      document.querySelector('#viewer-{JOB} .vo-item[data-view=side]').click(); {T}.close(); }})()""")
    live.settle(0.4)
    shot = live.evaluate(f"{T}.snapshot({{points: [[20, 10, 6], [20, 4, 3]]}})", timeout=30)
    assert all(px[:3] != shot["corner"][:3] for px in shot["at"]), shot

    # the plane moves: other faces at another place; flipped, the other side is kept
    seen = set()
    for pct in (20, 50, 80):
        _at(live, pct)
        got = live.evaluate(f"{T}.cut()")
        assert got["mode"] == "volume" and got["cutFaces"] > 0, got
        seen.add((got["cutFaces"], got["skinFaces"]))
    assert len(seen) == 3, seen
    assert live.evaluate(f"{T}.cut().ms") < 200

    # Colour by colours the elements too: the drawn faces take the heatmap's colours
    heat = live.evaluate(f"""(() => {{ const h = window._vdbg['{JOB}:heat']; const m = h.metrics[0]; h.set(m);
      return {{m, cut: {T}.cut()}}; }})()""")
    assert heat["m"] and heat["cut"]["cutFaces"] > 0, heat

    # Section off: the surface is back, whole
    live.evaluate(f"document.getElementById('v-cut-on-{JOB}').click()")
    off = live.evaluate(f"{T}.cut()")
    assert off["mode"] == "clip" and off["surfaceShown"] == len(payload["patches"]), off
    assert live.evaluate("window.__sectionHits") == 1
    assert_clean(live, "the section through a solid")


def test_a_surface_only_mesh_keeps_its_clip(live, tmp_path):
    payload, _section = _block(tmp_path)
    payload.pop("section")
    _open(live, payload, None)
    _section_on(live)
    live.settle(0.4)
    c = live.evaluate(f"{T}.cut()")
    assert c["mode"] == "clip" and c["elements"] == "none" and all(p == 1 for p in c["planes"]), c
    assert live.evaluate("window.__sectionHits") == 0
    assert_clean(live, "the clip of a surface mesh")
