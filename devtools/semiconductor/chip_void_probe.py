#!/usr/bin/env python3
"""Measure what the chip stack we BUILD actually contains, band by band, against what the file says.

WHY THIS EXISTS. Corintis said their chip ECXML declares fills for two voids in the stack, and
knew the 70 um and 50 um sizes by heart. We had those voids listed as an open question for them.
It is not a question for them: both fills ARE declared in the file. One is built correctly and one
is not, and the one that is not also does damage somewhere else. That is two findings, not one, and
neither is visible from the declaration - only from the built solids.

WHAT IT MEASURES, and why it has to be the built model and not the file. `solid2dBlock` carries a
`<size>` along its normal that Icepak writes as a SENTINEL: 1 mm here, and the existing comment at
ecxml_build.py:1108 records 3333 m having been seen in that field. So reading the declaration tells
you what the authoring tool wrote, not what the gap is. The only way to know whether a fill landed
in its gap is to build the solids and clip each z band against them.

  usage: chip_void_probe.py <chip.ecxml>
  e.g.  chip_void_probe.py /home/rehaan/corintis_in/chip.ecxml

Read-only. No cloud, no docker, about a minute.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Bands to measure, in metres, from the declared stack. A band is named by what SHOULD fill it.
BANDS = [
    ("the 70 um void above the substrate", 0.00596, 0.00603),
    ("the 50 um void above the metallization", 0.00610, 0.00615),
    ("the TIM band", 0.00685, 0.00715),
]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    path = Path(argv[1])
    if not path.exists():
        print(f"no such file: {path}")
        return 2

    import meshpipeline
    print(f"meshpipeline from {meshpipeline.__file__}")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common

    from meshpipeline.cad.ingest.ecxml import read_ecxml
    from meshpipeline.cad.ingest.ecxml_build import (
        _Box,
        _occ_box,
        _volume,
        build,
        solid_regions_of,
    )

    model = read_ecxml(path)
    result = build(model)
    solids = solid_regions_of(result)
    print(f"file   {path}")
    print("built  %d regions, %d of them solid" % (len(result.named), len(solids)))

    # The stack footprint. The file sets no solutionDomain, so the domain IS the bounding box of
    # every object and that is the area a fill is measured against.
    dom = result.sidecar["domain"]["box_m"]
    lo = [float(v) for v in dom["min"]]
    hi = [float(v) for v in dom["max"]]
    print(f"stack  x {lo[0]:.6f}..{hi[0]:.6f}  y {lo[1]:.6f}..{hi[1]:.6f}  z {lo[2]:.6f}..{hi[2]:.6f} m")
    print(f"       footprint {(hi[0] - lo[0]) * 1e3:.2f} x {(hi[1] - lo[1]) * 1e3:.2f} mm")

    print()
    print("the stack, bottom to top, as BUILT:")
    rows = []
    for r in result.sidecar["regions"]:
        for ob in r.get("objects", []):
            b = ob.get("box_m")
            if b:
                rows.append((float(b["min"][2]), float(b["max"][2]), ob["name"],
                             ob.get("material"), r["name"]))
    for z0, z1, name, mat, region in sorted(rows):
        print("    z %.6f .. %.6f  (%7.1f um)  %-26s %-22s -> %s"
              % (z0, z1, (z1 - z0) * 1e6, name, str(mat)[:22], region))

    print()
    for label, z0, z1 in BANDS:
        clip = _Box([lo[0], lo[1], z0], [hi[0], hi[1], z1])
        box = _occ_box(clip)
        total = clip.volume()
        print(f"{label}   z {z0:.5f}..{z1:.5f}  ({(z1 - z0) * 1e6:.1f} um thick, {total:.6e} m3)")
        filled = 0.0
        rows = []
        for name, shape in solids:
            cut = BRepAlgoAPI_Common(shape, box)
            cut.Build()
            if not cut.IsDone():
                continue
            v = _volume(cut.Shape())
            if v > total * 1e-6:
                rows.append((name, v))
                filled += v
        for name, v in sorted(rows, key=lambda r: -r[1]):
            print("    %-28s %.6e m3   %6.2f%% of the band" % (name, v, 100 * v / total))
        print("    OCCUPANCY {:.2f}%{}".format(100 * filled / total,
                                          "   <-- EMPTY, this band is air" if filled < total * 0.01
                                          else ""))
        print()

    print("thin gaps the build reports:")
    for g in result.sidecar.get("thin_gaps", []):
        print("    %-52s %.3e m (%.1f um)" % (" / ".join(g["between"]), g["gap_m"],
                                              g["gap_m"] * 1e6))
    tol = result.sidecar.get("tolerances_m", {})
    if "smallest_gap" in tol:
        print("    tolerances_m.smallest_gap  {:.3e} m ({:.1f} um)".format(tol["smallest_gap"], tol["smallest_gap"] * 1e6))

    print()
    print("notes that name an overlap:")
    for n in result.notes:
        if "overwrite" in n or "Overlap" in n:
            print("    " + n)

    print()
    print("every powerDissipation in the file:")
    raw = path.read_text(errors="replace")
    import re
    vals = re.findall(r"<powerDissipation>([^<]*)</powerDissipation>", raw)
    nz = [v for v in vals if v.strip() not in ("0", "0.0", "0.00", "")]
    print("    %d elements, %d non-zero" % (len(vals), len(nz)))
    if nz:
        print(f"    non-zero: {nz[:10]}")
    root = re.search(r"<name>([^<]*)</name>", raw)
    if root:
        print(f"    first <name> in the file: {root.group(1)!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
