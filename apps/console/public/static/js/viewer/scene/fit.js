// Responsibility: Frame a box in a vtk camera so the whole of it is on screen with a small margin,
// for any pane shape and any box shape, keeping the direction the camera looks from and its up.
// Owns: the one fit every scene uses (mesh viewer, live preview, CAD stage, thermal stage, Repair
// tab, review view, parts view).
// Boundaries: it moves the camera only. It draws nothing, renders nothing and never decides WHEN
// to fit - the caller does (on open, on Fit, on a resize until the user takes the camera).

/* WHY NOT ren.resetCamera(). vtk fits the box's bounding SPHERE to the view's height. A long pipe,
 * a flat pan or a tall bracket fills only part of its sphere along some directions and all of it
 * along others, and a pane narrower than it is tall cuts the sphere off at the sides. Each scene
 * then patched it its own way (an aspect dolly here, a 0.85 zoom-out stop there), and parts ran off
 * the pane edge on open (live walk 3 Dec: bracket, pan, pipe, car; mesh viewer, CAD stage and
 * Repair tab). Here the box's eight corners are measured across and up the screen from where the
 * camera looks, and the camera stands back until every corner is inside the view with a margin. */

/** The share of the pane, from its middle to its edge, the part may fill: 0.9 leaves a 5% band
 *  of the pane's width (and height) clear on each side. */
export const FIT_FILL = 0.9;

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a) => { const l = Math.hypot(a[0], a[1], a[2]); return l > 1e-12 ? a.map((v) => v / l) : null; };

/** True when `b` is a real [xmin,xmax,ymin,ymax,zmin,zmax] box (vtk hands back [1,-1,...] for "nothing shown"). */
export function validBounds(b) {
  return !!b && b.length === 6 && b.every(Number.isFinite) && b[1] >= b[0] && b[3] >= b[2] && b[5] >= b[4];
}

/**
 * Put the whole of `bounds` on screen in `cam`, looking the way the camera already looks.
 * `aspect` is the drawing surface's width / height. Returns the camera's distance to the box centre,
 * or 0 when there was nothing to fit (the camera is left alone).
 */
export function fitBounds(cam, bounds, aspect, fill = FIT_FILL) {
  if (!validBounds(bounds)) return 0;
  const a = Number.isFinite(aspect) && aspect > 0 ? aspect : 1;
  const centre = [(bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2, (bounds[4] + bounds[5]) / 2];
  const diag = Math.hypot(bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]) || 1e-9;
  // v points from the part towards the camera; up is made square to it; right completes the frame
  const v = unit(sub(cam.getPosition(), cam.getFocalPoint())) || [0, 0, 1];
  let up = cam.getViewUp().slice();
  up = unit(sub(up, v.map((c) => c * dot(up, v)))) || unit(cross(v, Math.abs(v[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0]));
  const right = cross(up, v);
  const tV = Math.tan((cam.getViewAngle() * Math.PI / 180) / 2) * fill, tH = tV * a;
  let dist = 0, halfH = 0, nearest = 0;
  for (let k = 0; k < 8; k++) {
    const c = sub([bounds[k & 1 ? 1 : 0], bounds[k & 2 ? 3 : 2], bounds[k & 4 ? 5 : 4]], centre);
    const x = Math.abs(dot(c, right)), y = Math.abs(dot(c, up)), z = dot(c, v);
    // a corner z nearer the camera is seen at a depth of dist - z: it must still fit there
    dist = Math.max(dist, z + Math.max(x / tH, y / tV));
    halfH = Math.max(halfH, y, x / a);
    nearest = Math.max(nearest, z);
  }
  // never inside the box, however flat it is to the view
  dist = Math.max(dist, nearest + 0.05 * diag, 1e-9);
  cam.setFocalPoint(...centre);
  // the view up is left as the caller set it (an axis the user chose reads back as that axis);
  // vtk squares it to the view itself, as `up` is squared here
  cam.setPosition(centre[0] + v[0] * dist, centre[1] + v[1] * dist, centre[2] + v[2] * dist);
  cam.setParallelScale(Math.max(halfH, 1e-9) / fill);
  return dist;
}

/** The aspect of a vtk API render window (its drawing size), 1 when it has none yet. */
export function aspectOf(apiRW) {
  const s = apiRW && apiRW.getSize && apiRW.getSize();
  return s && s[0] > 0 && s[1] > 0 ? s[0] / s[1] : 1;
}
