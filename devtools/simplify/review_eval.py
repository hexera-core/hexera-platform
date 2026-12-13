# Responsibility: Score the simplification reviewer (agents/simplify_review) against the hand labels of docs/simplification/RECOGNISER-REVIEW.md before it may act: for each labelled part, draw its labelled candidates, ask the real model, and compare.
# Boundaries: a developer tool; it needs OPENAI_API_KEY in its environment (the CRS image route) and the parts on disk. It changes nothing; it prints a table and writes the reviews as JSON.
# Collaborates with: agents/simplify_review/reviewer.py, cad/simplify/views.py, cad/repair_v4/model_route.py (the router outside a server), devtools/simplify/recogniser_labels.json (the labels).
"""SCORE THE REVIEWER AGAINST THE LABELS.

    OPENAI_API_KEY=... python devtools/simplify/review_eval.py --parts-dir ~/hexera-work/complex_cad \\
        --parts-dir ~/hexera-work/unsimplified_cad --out /tmp/review_eval.json

What a review should say, by label: `misread` and `functional_bore` - keep (they are not small features);
`cosmetic` - do not keep; `inside` and `fastener` are reported, not scored (an inside fillet the rules keep anyway; a
fastener hole is a candidate when nothing is modelled in it - its role is context, docs/simplification/RECOGNISER-REVIEW.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

LABELS = Path(__file__).with_name("recogniser_labels.json")
SHOULD_KEEP = {"misread": True, "functional_bore": True, "cosmetic": False}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--parts-dir", action="append", required=True, type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma list of parts")
    a = ap.parse_args(argv)

    from meshpipeline.adapters.model_inference.crs_wave import wave_router_parts
    from meshpipeline.agents.simplify_review.reviewer import review
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.repair_v4 import model_route
    from meshpipeline.cad.simplify.recognise import recognise
    from meshpipeline.cad.simplify.views import review_sheets_from_file
    model_route.require_model_key()
    model_route.set_wave_router_parts(wave_router_parts)
    model_route.install_router()

    labels = json.loads(LABELS.read_text())["parts"]
    pick = set(a.only.split(",")) if a.only else None
    rows, cost, out = [], 0.0, {}
    for part, gold in labels.items():
        if pick and part not in pick:
            continue
        src = next((d / f"{part}.step" for d in a.parts_dir if (d / f"{part}.step").exists()), None)
        if src is None:
            print(f"{part}: not found", file=sys.stderr)
            continue
        cands, _ = recognise(_read_shape(src))
        shown = [c.to_dict() for c in cands if c.id in gold]
        sheets = review_sheets_from_file(src, shown, budget_s=180)
        result = asyncio.run(review(sheets, shown, facts={"candidates": len(cands)}, words="", job_id=part))
        cost += result.cost_usd
        out[part] = result.to_record()
        for fid, label in gold.items():
            r = result.reviews.get(fid)
            rows.append((part, fid, label, r.role if r else "-", (r.keep if r else None), r.why if r else ""))
    a.out.write_text(json.dumps(out, indent=1))
    scored = [(lab, keep) for _, _, lab, _, keep, _ in rows if lab in SHOULD_KEEP and keep is not None]
    right = sum(1 for lab, keep in scored if keep == SHOULD_KEEP[lab])
    print(f"{'part':38s} {'id':10s} {'label':16s} {'role':14s} keep  why")
    for part, fid, lab, role, keep, why in rows:
        mark = "" if lab not in SHOULD_KEEP or keep is None else ("ok" if keep == SHOULD_KEEP[lab] else "XX")
        print(f"{part[:38]:38s} {fid:10s} {lab:16s} {role:14s} {str(keep):5s} {mark:2s} {why[:70]}")
    for lab in SHOULD_KEEP:
        got = [keep for lb, keep in scored if lb == lab]
        if got:
            print(f"{lab}: {sum(1 for k in got if k == SHOULD_KEEP[lab])}/{len(got)} as it should be")
    print(f"scored {right}/{len(scored)}; unreviewed {sum(1 for r in rows if r[4] is None)}; cost ${cost:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
