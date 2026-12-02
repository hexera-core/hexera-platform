#!/usr/bin/env python3
# Responsibility: Prove, with ONE real paid call, that the CRS model route (`model_route.metered_call`, the route the
#                 verifier uses) takes images: render a real before/after site pair with `site_renders`, send it, and
#                 ask a question only the pictures answer.
# Owns: nothing the product uses; it is evidence for CRS v5 PR D1.
# Boundaries: it spends money (well under $0.50, metered by a per-file ledger), so it refuses to run without
#             `--spend`. It needs the native libs (OCP, vtk) to render and OPENAI_API_KEY in the environment; it never
#             prints the key.
"""Prove image input on the CRS model route.

    OPENAI_API_KEY="$(gcloud secrets versions access latest --secret openai-api-key --project hexera-dev)" \\
        PYTHONPATH=src python devtools/validation/v4_eval/prove_model_images.py --spend --out /tmp/prove-images

It builds a 40 x 20 x 10 mm plate with a thin fin on top (the "input") and the plain plate (the "output"), renders
the fin's site with `render_sites`, and sends the two close-ups to the route in a RANDOM order, asking which picture
shows the fin and what colour the outline box is. Text alone cannot answer: the order is drawn at run time and is
not in the prompt. The answer, the order, the cost and the ledger row are written to `<out>/result.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
import time
from pathlib import Path

FIN = (38.0, 9.5, 10.0, 40.0, 10.5, 14.0)
USD_CEILING = 0.50


def _write_step(shape, path: Path) -> None:
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    writer.Write(str(path))


def build_pair(out: Path) -> tuple[Path, Path]:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(40, 20, 10)).Shape()
    fin = BRepPrimAPI_MakeBox(gp_Pnt(*FIN[:3]), gp_Pnt(*FIN[3:])).Shape()
    _write_step(BRepAlgoAPI_Fuse(plate, fin).Shape(), out / "in.step")
    _write_step(plate, out / "out.step")
    return out / "in.step", out / "out.step"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spend", action="store_true", help="required: this makes one real, paid model call")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--route", default="openai:gpt-6-astra")
    a = ap.parse_args(argv)
    if not a.spend:
        print("refusing: pass --spend to make the real call", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)

    from meshpipeline.adapters.model_inference.crs_wave import wave_router_parts
    from meshpipeline.cad.repair_v4 import model_route
    from meshpipeline.cad.repair_v4.model_ledger import WaveLedger
    from meshpipeline.cad.repair_v4.model_route import ModelImage
    from meshpipeline.cad.repair_v4.site_renders import RepairedSite, render_sites

    model_route.require_model_key()                     # NoModelKey, never the key itself
    before, after = build_pair(a.out)
    renders = render_sites(before, after, [RepairedSite("S1", "fin", "remove_fin", bbox=FIN)], budget_s=120)
    if not renders.ok or not renders.sites:
        print(f"render failed: {renders.error}", file=sys.stderr)
        return 1
    pair = renders.sites[0]
    order = ["before", "after"]
    random.SystemRandom().shuffle(order)
    pngs = {"before": pair.before_png, "after": pair.after_png}
    for i, side in enumerate(order, 1):
        (a.out / f"image_{i}.png").write_bytes(pngs[side])  # type: ignore[arg-type]
    fin_in = order.index("before") + 1                  # the input (before) has the fin

    model_route.set_wave_router_parts(wave_router_parts)
    model_route.install_router()
    ledger = WaveLedger.for_file(USD_CEILING)
    call = model_route.metered_call(ledger, "prove_model_images", USD_CEILING, kind="verifier_probe",
                                    max_output_tokens=1024)
    messages = [
        {"role": "system", "content": "You inspect rendered CAD pictures. Answer with one JSON object only."},
        {"role": "user", "content": (
            "Image 1 and image 2 show the same region of a part from the same camera. In exactly one of them a "
            "thin rectangular fin stands on the flat top surface. Reply with JSON: {\"fin_in_image\": 1 or 2, "
            "\"outline_colour\": \"<the colour of the thin wireframe box drawn in both pictures>\", "
            "\"description\": \"<one sentence on what differs>\"}")},
    ]
    images = [ModelImage(pngs[side], "high", f"image {i}") for i, side in enumerate(order, 1)]  # type: ignore[arg-type]
    t0 = time.time()
    priced = asyncio.run(call(messages, [], route=a.route, images=images, job_id="prove-model-images"))
    seconds = time.time() - t0
    reply = priced.reply
    text = reply.assistant_text or ""
    found = re.search(r"\{.*\}", text, re.S)
    try:
        answer = json.loads(found.group(0)) if found else {}
    except json.JSONDecodeError:
        answer = {}
    correct = answer.get("fin_in_image") == fin_in and "red" in str(answer.get("outline_colour", "")).lower()
    [row] = ledger.entries() or [{}]
    result = {
        "route": a.route, "provider": priced.provider, "model": priced.model, "failure": reply.failure_marker,
        "order": order, "fin_in_image_truth": fin_in, "answer": answer, "raw_text": text, "correct": correct,
        "seconds": round(seconds, 2), "cost_usd": round(priced.cost_usd, 6),
        "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens,
        "ledger_row": row, "render_seconds": round(renders.seconds, 2),
    }
    (a.out / "result.json").write_text(json.dumps(result, indent=2, default=str))
    print(json.dumps(result, indent=2, default=str))
    return 0 if correct else 1


if __name__ == "__main__":
    sys.exit(main())
