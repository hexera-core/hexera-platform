#!/usr/bin/env python3
"""Mesh a CAD file with the PRODUCT's own FEA pass (plan + gmsh FEA adapter), locally, and say whether the product
would accept the mesh. EVAL ONLY.

    PYTHONPATH=src python devtools/validation/product_mesh_probe.py part.step [--to-metres 1e-3] [--timeout 1800] \
        [--keep] [--json out.json]

The pass itself lives in `meshpipeline.engines.product_mesh_check` (shared with CRS's `product_fea` panel member, which
decides whether a repaired file meshes with Hexera); this is its command line. It is a LOWER bound on the product: a
file that passes here passes the product's first pass; one that fails may still pass on a later rung.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from meshpipeline.engines import product_mesh_check as PMC

    if argv and argv[0] == "--plan-only":      # the old planning-child entry point, kept for callers that used it
        return PMC.main(argv)
    p = argparse.ArgumentParser()
    p.add_argument("src", type=Path)
    p.add_argument("--to-metres", type=float, default=PMC.DEFAULT_TO_METRES,
                   help="the file's unit in metres (1e-3: millimetres)")
    p.add_argument("--timeout", type=float, default=1800.0)
    p.add_argument("--keep", action="store_true")
    p.add_argument("--json", type=Path)
    a = p.parse_args(argv)
    os.environ.setdefault("FEA_AI", "off")
    r = PMC.run(a.src, to_metres=a.to_metres, timeout_s=a.timeout, keep=a.keep)
    text = json.dumps(r, indent=1, default=str)
    if a.json:
        a.json.write_text(text)
    print(text)
    return 0 if r.get("status") == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
