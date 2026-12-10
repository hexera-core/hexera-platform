# Responsibility: The command that turns an assembly's CAD and a model spec into a checked analysis model: build it
# (engines/model_build.py), write every deck (engines/model_deck.py), check it and run CalculiX where installed
# (engines/model_check.py), and keep the record (model_record.json) beside the decks.
# Boundaries: a thin driver; all decisions are in the modules it calls.
# Collaborates with: engines/model_build.py, engines/model_check.py.
"""python -m meshpipeline.engines.model_run <cad> <out folder> [--names a,b,...] [--spec spec.json] [--no-run]"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

RECORD = "model_record.json"


def run(cad: Path | str, out: Path | str, *, names: list[str] | None = None, spec: dict | None = None,
        solve: bool = True, title: str | None = None) -> dict:
    from meshpipeline.engines import model_build as mb
    from meshpipeline.engines import model_check as mc

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    m, rec = mb.build(cad, out / "work", names=names, spec_raw=spec, title=title or f"Hexera model of {Path(cad).name}")
    rec["decks"] = mb.write_decks(m, rec, out)
    rec["checks"] = mc.check(m, rec, rec["decks"], out, run=solve)
    (out / RECORD).write_text(json.dumps(rec, indent=1, default=_plain))
    return rec


def _plain(v):
    import numpy as np

    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    return str(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="model_run")
    ap.add_argument("cad")
    ap.add_argument("out")
    ap.add_argument("--names", default="")
    ap.add_argument("--spec", default="")
    ap.add_argument("--no-run", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    spec = json.loads(Path(a.spec).read_text()) if a.spec else None
    names = [x for x in a.names.split(",") if x] or None
    rec = run(a.cad, a.out, names=names, spec=spec, solve=not a.no_run)
    print(json.dumps({k: rec.get(k) for k in ("counts", "nodes", "joints_found", "bolt_circles", "seconds")},
                     default=_plain))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["RECORD", "main", "run"]
