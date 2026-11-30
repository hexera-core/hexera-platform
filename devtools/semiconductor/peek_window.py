#!/usr/bin/env python3
"""What a detail window's patch actually carries, off the decomposed run that just finished."""
from __future__ import annotations

import sys
from pathlib import Path

WS = Path(sys.argv[1] if len(sys.argv) > 1
          else "/work/runs/prove-unit_cell_100um-2across-2r-merge0")

from meshpipeline.render.boundary_quality import open_quality  # noqa: E402
from meshpipeline.render.detail_window import detail_at  # noqa: E402

pm = WS / "constant" / "fluid" / "polyMesh"
q = open_quality(pm)
print("quality sidecar metrics:", q.metrics)
print("basis:", {m: q.basis(m) for m in q.metrics})
print()

# the window, centred on the interface so it certainly catches coolant faces
import json  # noqa: E402

meta = json.loads((pm / "boundaryIndex" / "meta.json").read_text())
lo, hi = meta["bbox"]["min"], meta["bbox"]["max"]
mid = [(lo[i] + hi[i]) / 2 for i in range(3)]
span = max(hi[i] - lo[i] for i in range(3))

win = detail_at(WS, centre=tuple(mid), radius=span * 0.25)
print(f"faces_in_range {win.get('faces_in_range'):,}  returned {win.get('faces_returned'):,}")
print()
for p in (win.get("patches") or [])[:3]:
    print("patch:", p.get("name"))
    for k, v in sorted(p.items()):
        if isinstance(v, (bytes, bytearray)):
            print(f"    {k:<18} <{len(v)} bytes>")
        elif isinstance(v, (list, tuple)):
            print(f"    {k:<18} list of {len(v)}  first={v[:3]}")
        else:
            print(f"    {k:<18} {str(v)[:70]}")
    print()
