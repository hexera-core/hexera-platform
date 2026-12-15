/* THE INSIDE OF AN FEA SOLID FOR SECTION (Areen, 15 Dec). The cut through a solid used to clip the surface triangles
   only, so it looked hollow. Now the tetrahedra come too (engines/fea_section.py packs them, read once the first time
   Section is turned on), and the cut keeps WHOLE elements on the kept side of the plane, as ANSA and Abaqus do: the faces
   where kept elements meet cut-away ones fill the plane with real element shapes, so the elements across a wall can be
   counted by eye, and "Colour by" colours them too.
   The work per plane position is one pass over the elements (their centres are found once): a 405,213-element part
   is a few milliseconds. Pure functions here; viewer.js draws what they return. */

/** a tetrahedron's faces, face f opposite corner f (engines/fea_section.FACES) */
export const FACES = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]];

/** The section file's bytes (gunzipped by the browser) read into typed arrays, with each element's centre. */
export function readSection(buf) {
  const dv = new DataView(buf);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== "HXSV") throw new Error("not a section file");
  const hl = dv.getUint32(4, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, hl)));
  let at = 8 + hl;
  const P = head.n_points | 0, T = head.n_tets | 0;
  const take = (Ctor, n) => { const a = new Ctor(buf, at, n); at += n * Ctor.BYTES_PER_ELEMENT; return a; };
  const pts = take(Float32Array, P * 3), tets = take(Uint32Array, T * 4), nbr = take(Int32Array, T * 4);
  const values = {};
  (head.metrics || []).forEach((k) => { values[k] = take(Float32Array, T); });
  const cen = new Float32Array(T * 3);
  for (let t = 0; t < T; t++) {
    const a = tets[4 * t] * 3, b = tets[4 * t + 1] * 3, c = tets[4 * t + 2] * 3, d = tets[4 * t + 3] * 3;
    for (let k = 0; k < 3; k++) cen[3 * t + k] = (pts[a + k] + pts[b + k] + pts[c + k] + pts[d + k]) / 4;
  }
  return { head, pts, tets, nbr, values, cen, patches: head.patches || [], nTets: T, nPoints: P };
}

/** THE CUT at `at` along axis k (0, 1, 2): every element whose centre is on the kept side (at or below `at`; above it
 *  with `flip`) is kept whole. Returns the faces to draw, three point indices each, with the element behind each face:
 *  `skin` (on the part's surface, with its patch: -1 for none) and `cut` (shared with a cut-away element - the plane's
 *  own face). `skinShown(patch)`: false leaves a hidden part's faces out. Reuses `into`'s buffers when given. */
export function crinkle(vol, k, at, flip, skinShown, into) {
  const { tets, nbr, cen, nTets: T } = vol;
  // the skin can be no bigger than the part's whole surface; the plane's faces grow as they come (a few per element
  // across the cut), so a two-million-element part never holds four faces an element in memory
  if (vol.nSkinMax == null) { let n = 0; for (let i = 0; i < nbr.length; i++) if (nbr[i] < 0) n++; vol.nSkinMax = n; }
  const out = into || {
    skinTri: new Uint32Array(vol.nSkinMax * 3), skinTet: new Uint32Array(vol.nSkinMax),
    skinPatch: new Int32Array(vol.nSkinMax), cutTri: new Uint32Array(3 * 4096), cutTet: new Uint32Array(4096),
  };
  const kept = (t) => (flip ? cen[3 * t + k] > at : cen[3 * t + k] <= at);
  let ns = 0, nc = 0;
  for (let t = 0; t < T; t++) {
    if (!kept(t)) continue;
    for (let f = 0; f < 4; f++) {
      const o = nbr[4 * t + f];
      if (o >= 0) {
        if (kept(o)) continue;                 // between two kept elements: inside, not drawn
        if (nc === out.cutTet.length) {        // more of the plane than held: twice the room
          const tri = new Uint32Array(out.cutTri.length * 2); tri.set(out.cutTri); out.cutTri = tri;
          const tt = new Uint32Array(out.cutTet.length * 2); tt.set(out.cutTet); out.cutTet = tt;
        }
        const F = FACES[f];
        out.cutTri[3 * nc] = tets[4 * t + F[0]]; out.cutTri[3 * nc + 1] = tets[4 * t + F[1]];
        out.cutTri[3 * nc + 2] = tets[4 * t + F[2]]; out.cutTet[nc++] = t;
      } else {
        const patch = o <= -2 ? -2 - o : -1;
        if (skinShown && !skinShown(patch)) continue;
        const F = FACES[f];
        out.skinTri[3 * ns] = tets[4 * t + F[0]]; out.skinTri[3 * ns + 1] = tets[4 * t + F[1]];
        out.skinTri[3 * ns + 2] = tets[4 * t + F[2]]; out.skinTet[ns] = t; out.skinPatch[ns++] = patch;
      }
    }
  }
  out.nSkin = ns; out.nCut = nc;
  return out;
}

/** vtk's cell array for n triangles of `tri` ([3, a, b, c] each), into `buf` when it is big enough */
export function polysOf(tri, n, buf) {
  const a = buf && buf.length >= n * 4 ? buf : new Uint32Array(Math.max(4, n * 4));
  for (let i = 0; i < n; i++) {
    a[4 * i] = 3; a[4 * i + 1] = tri[3 * i]; a[4 * i + 2] = tri[3 * i + 1]; a[4 * i + 3] = tri[3 * i + 2];
  }
  return a;
}
