# Responsibility: Verify the result screen of a mesh a change delivered (real console, 10 Dec): one "Mesh | Repair" switch, never the replaced mesh's left behind beside the new one, and no empty band where the FEA lines have nothing to say.
# Boundaries: the shipped viewer and repair modules in a real browser; only the network is stood in for (the surfaces of the two meshes).
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_repair_v5 import _repair

pytestmark = pytest.mark.ui

OLD, NEW = "cm-old", "cm-new"

STUB = r"""(() => {
  window.__CM = __CFG__;
  const json = (x, s) => Promise.resolve(new Response(JSON.stringify(x),
    {status: s || 200, headers: {'Content-Type': 'application/json'}}));
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => {
    const s = String(u), c = window.__CM;
    if (s.includes('/api/v1/ws/ticket')) return json({detail: 'no stream here'}, 404);
    if (s.includes('/client-config')) return json({});
    if (s.includes('/simulation/__OLD__/surface')) return json(c.old);
    if (s.includes('/simulation/__NEW__/surface')) return json(c.neu);
    if (s.includes('/api/v1/')) return json({detail: 'not here'}, 404);
    return real(u, o);
  };
})();""".replace("__OLD__", OLD).replace("__NEW__", NEW)


def test_a_changed_mesh_has_one_mesh_repair_switch(live, tmp_path):
    """063.png: the "Mesh | Repair" bar was drawn twice - the replaced mesh's switch stayed above the new one's."""
    old = _payload(tmp_path / "old")
    neu = json.loads(json.dumps(old))
    neu["cell_count"] = 24
    live.evaluate(STUB.replace("__CFG__", json.dumps({"old": old, "neu": neu})))
    out = live.evaluate("""(async () => {
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      const { openRepairResult } = await import('/static/js/render/repair.js');
      const stage = document.getElementById('stage');
      const rep = {pass: true, repair: __REPAIR__, files: []};
      await openViewer('__OLD__', stage, {metrics: {pass: true}, files: []});
      openRepairResult('__OLD__', null, rep, {tabWith: document.getElementById('viewer-__OLD__')});
      const before = document.querySelectorAll('.rr-tabs').length;
      await openViewer('__NEW__', stage, {metrics: {pass: true}, files: [], replaces: '__OLD__'});
      openRepairResult('__NEW__', null, rep, {tabWith: document.getElementById('viewer-__NEW__')});
      return {before, after: document.querySelectorAll('.rr-tabs').length,
              left: ['rr-tabs-__OLD__', 'repair-__OLD__', 'viewer-__OLD__'].filter((id) => document.getElementById(id)),
              tabs: [...document.querySelectorAll('.rr-tabs [role=tab]')].map((t) => t.textContent)};
    })()""".replace("__OLD__", OLD).replace("__NEW__", NEW).replace("__REPAIR__", json.dumps(_repair())),
        timeout=90)
    assert out == {"before": 1, "after": 1, "left": [], "tabs": ["Mesh", "Repair"]}, out
    assert_clean(live, "a changed mesh beside its repair")


def _rgba(css: str) -> tuple[float, float, float, float]:
    nums = [float(x) for x in css[css.index("(") + 1:css.index(")")].replace("/", ",").split(",")]
    return nums[0], nums[1], nums[2], (nums[3] if len(nums) > 3 else 1.0)


def _luminance(rgb) -> float:
    def lin(c: float) -> float:
        c /= 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_the_hints_on_the_mesh_can_be_read_over_a_light_mesh(live):
    """003.png: "Click the mesh to mark a spot" in faint text on a see-through pill, over a light mesh, was hard to
    read. Over the lightest mesh (white behind the pill) the hint and the count keep WCAG's 4.5:1 for small text."""
    out = live.evaluate("""(() => {
      return ['v-hint', 'v-count'].map((c) => {
        const el = document.createElement('div'); el.className = c; el.textContent = 'Click the mesh to mark a spot';
        document.body.appendChild(el);
        const cs = getComputedStyle(el), got = {cls: c, bg: cs.backgroundColor, fg: cs.color};
        el.remove();
        return got;
      });
    })()""")
    for got in out:
        r, g, b, a = _rgba(got["bg"])
        behind = [a * v + (1 - a) * 255.0 for v in (r, g, b)]        # the pill over a white mesh
        fg = _rgba(got["fg"])[:3]
        hi, lo = sorted((_luminance(fg), _luminance(behind)), reverse=True)
        ratio = (hi + 0.05) / (lo + 0.05)
        assert ratio >= 4.5, (got, round(ratio, 2))


def test_fea_lines_with_nothing_to_say_draw_no_empty_band(live):
    """063.png: an empty band between Download and Hot spots - the FEA section drawn with no line in it."""
    out = live.evaluate("""(async () => {
      const { feaResultsHtml } = await import('/static/js/viewer/fea_results.js');
      return {bare: feaResultsHtml('j', {summary: 'x', check: {outcome: 'pass', rows: []}}),
              joined: feaResultsHtml('j', {assembly: {open_bonded: []}}),
              said: feaResultsHtml('j', {faces_short: 'All 12 faces of your CAD are named groups.'}),
              parts: feaResultsHtml('j', {assembly: {open_bonded: [], words: 'Bonded: one mesh.'}})};
    })()""")
    assert out["bare"] == "" and out["joined"] == "", out
    assert "fe-faces-short" in out["said"] and "All 12 faces" in out["said"]
    assert "Bonded: one mesh." in out["parts"] and out["parts"].count("tr-sum") == 1
