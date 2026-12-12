# Responsibility: Verify in a real browser that a picked face is lit on its own side of a thin wall only (11 Dec: a face
# picked on a 1 mm sheet-metal tab was lit in patches on the far side of the tab too).
# Boundaries: the shipped ui/js/viewer/face_pick.js `onSkin` only, evaluated in the page; no viewer, no network.
from __future__ import annotations

SHEET = """(async () => {
  const m = await import('/static/js/viewer/face_pick.js');
  // a 40 x 30 mm tab, THICK mm thick: the top at z = THICK (normals up), the bottom at z = 0 (normals down)
  const quad = (z, up) => { const p = [[0,0,z],[40,0,z],[40,30,z],[0,30,z]]; return up ? [[p[0],p[1],p[2]],[p[0],p[2],p[3]]]
                                                                              : [[p[0],p[2],p[1]],[p[0],p[3],p[2]]]; };
  const tris3 = [...quad(THICK, true), ...quad(0, false)];
  const pts = [], polys = [];
  for (const t of tris3) { polys.push(3); for (const v of t) { polys.push(pts.length / 3); pts.push(...v); } }
  if (FLIP) for (let q = 0; q < polys.length; q += 4) { const a = polys[q + 2]; polys[q + 2] = polys[q + 3]; polys[q + 3] = a; }
  const skin = [{ getPoints: () => ({ getData: () => Float32Array.from(pts) }),
                  getPolys: () => ({ getData: () => Uint32Array.from(polys) }) }];
  // the server's face: the top only
  const fp = [], ft = [];
  for (const t of quad(THICK, true)) for (const v of t) { ft.push(fp.length / 3); fp.push(...v); }
  const got = m.onSkin(skin, Float32Array.from(fp), Uint32Array.from(ft));
  if (!got) return null;
  const zs = [];
  for (const part of got) for (let q = 0; q < part.polys.length; q += 4)
    zs.push(pts[part.polys[q + 1] * 3 + 2]);
  return zs;
})()"""


def _lit(live, thick: float, flip: bool = False):
    return live.evaluate(SHEET.replace("THICK", repr(thick)).replace("FLIP", "true" if flip else "false"))


def test_the_far_side_of_a_thin_tab_is_not_lit(live):
    zs = _lit(live, 1.0)
    assert zs is not None and len(zs) == 2, zs
    assert all(abs(z - 1.0) < 1e-6 for z in zs), zs


def test_it_holds_when_the_skin_is_wound_the_other_way(live):
    zs = _lit(live, 1.0, flip=True)
    assert zs is not None and len(zs) == 2, zs
    assert all(abs(z - 1.0) < 1e-6 for z in zs), zs


def test_a_thick_part_lights_its_face_as_before(live):
    zs = _lit(live, 25.0)
    assert zs is not None and len(zs) == 2 and all(abs(z - 25.0) < 1e-6 for z in zs), zs
