// Responsibility: VIEW-thick1 on the stage - before the run, every CAD face painted by the wall the check measured
// under it on the muted ramp the shell's mid-surface uses (thin dark blue, thick sand), a legend of the range in mm
// and of the faces with no wall measured, the thin spots dotted, and one line under the pointer: "1.52 mm wall".
// Owns: the Thickness legend and its colours; the painting, the dots and the hover line are the shared face paint
// (sizes_view.mountFacePaint).
// Boundaries: the walls are the check's, served from what it stored (application/wall_map); nothing here measures.
// A face with no wall measured keeps the part's own grey - never a made-up value.
import { esc } from "../core/format.js";
import { SHELL_RAMP, wallColour } from "../render/fea_form.js";
import { mmText, mountFacePaint } from "./sizes_view.js";

const rgb = (c) => `rgb(${c.map((v) => Math.round(v * 255)).join(",")})`;

/** The legend: "Wall", the ramp, its range in mm; how many faces have no wall measured; what the dots are. Pure. */
export function thickLegendHtml(got, plain = [0.525, 0.522, 0.486]) {
  const lo = Number(got.min_mm), hi = Number(got.max_mm);
  const one = Math.abs(hi - lo) <= 1e-9;
  const stops = SHELL_RAMP.map((c, i) => `${rgb(c)} ${Math.round(100 * i / (SHELL_RAMP.length - 1))}%`).join(", ");
  const bar = one ? rgb(wallColour(lo, lo, hi)) : `linear-gradient(90deg, ${stops})`;
  const n = Number(got.unmeasured_faces) || 0;
  const marks = (got.marks || []).filter((m) => Number.isFinite(Number(m.mm)));
  return `<div class="gs-lg-ramp"><span>Wall</span><i class="gs-ramp" style="background:${bar}"></i>`
    + `<span class="gs-lg-v">${one ? esc(mmText(lo)) : `${esc(mmText(lo))} – ${esc(mmText(hi))}`}</span></div>`
    + (n ? `<p class="gs-lg-note"><i class="gs-sw gs-sw-fill" style="background:${rgb(plain)}"></i>`
      + `${n} ${n === 1 ? "face" : "faces"}: wall not measured</p>` : "")
    // the dots' own thinnest reading: a thin spot is thinner than the wall its face is painted by
    + (marks.length ? `<p class="gs-lg-note"><i class="gs-sw gs-sw-dot gs-sw-mark"></i>Thinnest spots, from ${esc(mmText(Math.min(...marks.map((m) => Number(m.mm)))))}</p>` : "");
}

/** Mount the Thickness view (see sizes_view.mountFacePaint for `s`). Drawn off until `set(true)`. */
export function mountThickness(s, got) {
  const lo = Number(got.min_mm), hi = Number(got.max_mm);
  return mountFacePaint(s, got, {
    colour: (f) => (f.wall_mm == null ? null : wallColour(Number(f.wall_mm), lo, hi)),
    legendHtml: thickLegendHtml(got, s.plain), cls: "gs-thick", label: "Wall thickness",
  });
}
