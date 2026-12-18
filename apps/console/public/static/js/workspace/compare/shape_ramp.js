// Responsibility: The shape ramp for a compare cell: the same stops, the same limit rule and the same past colour as
// the Viewer's own heatmap (viewer.js STOPS / ramp()), so a build looks the same in the grid as alone.
// Boundaries: a read-only mirror. viewer.js is not touched and stays the source; if its ramp ever changes, the test
// test_ws_compare_grid.py::test_shape_ramp_mirrors_the_viewer fails and this copy is brought in line.

export const SHAPE_STOPS = [[0, [110, 109, 101]], [0.5, [175, 174, 162]], [0.8, [236, 180, 92]], [1.0, [226, 44, 44]]];
export const SHAPE_PAST = [140, 14, 18];

/** A measure where lower is worse is held as its distance from a perfect element (best - v), as the viewer does. */
export function flipFor(m) {
  if (!m.low) return { flip: (v) => v, limit: m.limit, max: m.max, floor: m.floor || 0, scale_to: m.scale_to || 0 };
  const best = m.best ?? 1;
  return {
    flip: (v) => best - v,
    limit: best - m.limit,
    max: best - (m.min == null ? m.limit : m.min),
    floor: 0, scale_to: 0,
  };
}

/** The viewer's ramp for a (flipped) measure: { color(v, out, o), lo, hi, css, limitFrac, open }. `maxOverride`
 *  widens the top end so several builds share one range. */
export function shapeRamp(fm, maxOverride = null) {
  const lim = fm.limit || 1, lo = fm.floor || 0;
  const max = maxOverride != null ? Math.max(maxOverride, fm.max || 0) : (fm.max || 0);
  const open = fm.scale_to > 0 && lim > fm.scale_to;
  const hi = open ? fm.scale_to : Math.max(lim * 1.3, max);
  const span = open ? (hi - lo) : (lim - lo);
  const pts = SHAPE_STOPS.map(([f, c]) => [lo + f * span, c]).concat(open ? [] : [[hi, SHAPE_PAST]]);
  const color = (v, out, o) => {
    if (!(v > lo)) { out[o] = pts[0][1][0]; out[o + 1] = pts[0][1][1]; out[o + 2] = pts[0][1][2]; return; }
    let i = 1; while (i < pts.length - 1 && v > pts[i][0]) i++;
    const [a, ca] = pts[i - 1], [b, cb] = pts[i], t = Math.min(1, Math.max(0, (v - a) / ((b - a) || 1)));
    out[o] = ca[0] + (cb[0] - ca[0]) * t; out[o + 1] = ca[1] + (cb[1] - ca[1]) * t; out[o + 2] = ca[2] + (cb[2] - ca[2]) * t;
  };
  const pc = (v) => (100 * (v - lo) / ((hi - lo) || 1)).toFixed(1) + "%";
  return { color, lo, hi, open, limitFrac: (lim - lo) / ((hi - lo) || 1),
           css: (dir = "to right") => `linear-gradient(${dir},${pts.map(([v, c]) => `rgb(${c}) ${pc(v)}`).join(",")})` };
}
