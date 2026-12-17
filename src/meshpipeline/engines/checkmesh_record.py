# Responsibility: Read checkMesh's own verdict off a delivered mesh's quality record, in one spelling.
# Boundaries: a pure reader over a manifest's `quality` dict. It measures nothing, judges nothing
#             and holds no threshold: there is no bar here and none is wanted (nobody has measured
#             a mesh-quality production limit for a conjugate mesh, and a bar invented to fit one
#             part would refuse meshes already delivered). What it owns is SAYING what checkMesh
#             said, so no reader has to open the OpenFOAM logs to find out.
# Collaborates with: engines/cfmesh_conjugate/foam_exec (writes the keys), .../finalize (publishes
#             them whole-mesh), .../conjugate (the three-state verdict), .../gates (what a passed
#             gate is published as), application/final_result (the delivered record's caveat).
"""WHAT CHECKMESH SAID ABOUT A DELIVERED MESH, read from the one record that outlives the run.

WHY THIS IS A MODULE AND NOT A LINE IN THREE PLACES. Job 79e1a3e4's 279,286,964-cell cold plate
was delivered with `checkmesh_verdict: "failed"` in its own manifest - five failed checks on the
coolant and five on the metal - and nothing a customer reads said so: no gate reads the key, the
terminal record's `requirement_caveats` was `[]`, and the delivery manifest carried the same `[]`.
Three different readers now need the same answer, and three copies of "is this string 'failed'"
would be three ways for them to disagree about one mesh.

AND THE SPELLING TABLE LIVES HERE FOR THAT REASON TOO. Two engines write these keys - cfMesh's
conjugate route writes "failed"/"ok" and bodyfit writes "passed" - so a reader keyed on one word
reads the other engine's clean mesh as unjudged. `cfmesh_conjugate.conjugate.checkmesh_verdict`
imports the table from here, so there is exactly one of it.
"""
from __future__ import annotations

from collections.abc import Mapping

#: The two words a verdict is folded onto.
CHECKMESH_OK = "ok"
CHECKMESH_FAILED = "failed"

#: The spellings a verdict may arrive under, folded onto those two words. The log parser owns the
#: text and this module owns the shape, so a reasonable synonym is translated rather than refused -
#: and anything unrecognised is carried through VERBATIM, never quietly turned into either word.
#: An unknown verdict is a thing to look at; it is not a pass.
VERDICT_WORDS = {
    "ok": CHECKMESH_OK, "mesh ok": CHECKMESH_OK, "mesh_ok": CHECKMESH_OK,
    "pass": CHECKMESH_OK, "passed": CHECKMESH_OK,
    "fail": CHECKMESH_FAILED, "failed": CHECKMESH_FAILED, "failure": CHECKMESH_FAILED,
}
#: And the spellings that mean "checkMesh printed no verdict", which must become None and not a
#: verdict named after the absence.
VERDICT_ABSENT = ("", "none", "null", "absent", "missing", "unknown", "no verdict", "unmeasured")


#: HOW A REGION IS NAMED TO SOMEONE WHO HAS NEVER OPENED AN OPENFOAM CASE. Every producer of
#: `checkmesh_failed_names` is a two-region cold-plate route - cfMesh's conjugate engine and
#: bodyfit - and both call their regions `fluid` and `solid`; the product's own prose calls them
#: the coolant and the metal, and a customer reading "5 failed checks on `solid`" is being handed
#: a directory name. Held HERE rather than in either engine because the tick on the page
#: (cfmesh_conjugate/gates) and the caveat on the delivered record (application/final_result) must
#: not rename one mesh's regions two different ways. A region not listed keeps its own name.
REGION_WORDS = {"fluid": "coolant", "solid": "metal"}


def verdict_of(quality: Mapping | None) -> str | None:
    """CHECKMESH_FAILED, CHECKMESH_OK, an unrecognised word verbatim, or None for no verdict.

    THE STRING FORM ONLY, which is what a manifest carries. `finalize.quality_of` publishes
    `checkmesh_verdict` only when EVERY delivered region reached a verdict, so an absent key here
    means "at least one region was not judged" and must never read as a pass. The bool fallbacks
    and the count derivations are `conjugate.checkmesh_verdict`'s, over a single region's report.
    """
    if not isinstance(quality, Mapping):
        return None
    raw = quality.get("checkmesh_verdict")
    if not isinstance(raw, str):
        return None
    word = raw.strip().lower()
    return None if word in VERDICT_ABSENT else VERDICT_WORDS.get(word, raw.strip())


def failed_names_by_region(quality: Mapping | None) -> dict[str, list[str]]:
    """The failed checks checkMesh named, grouped by the region they were named in.

    READ OFF THE PREFIX `finalize.quality_of` PUTS THERE - `f"{region}:{line}"` - because the
    coolant and the metal are checked separately and "Concave cells found" in one of them is a
    different fact from the same line in the other. A line with no prefix is kept under "" rather
    than dropped: an unattributed failed check is still a failed check.
    """
    out: dict[str, list[str]] = {}
    for raw in (quality or {}).get("checkmesh_failed_names") or ():
        line = str(raw).strip()
        if not line:
            continue
        region, sep, rest = line.partition(":")
        name = rest.strip().lstrip("*").strip() if sep else ""
        out.setdefault(region.strip() if sep else "", []).append(name or line.lstrip("*").strip())
    return out


def shortfall(quality: Mapping | None, *, words: Mapping | None = None) -> dict | None:
    """What checkMesh held against this mesh, or None when it held nothing against it.

    None covers BOTH "checkMesh passed" and "no verdict was published", and the two are kept apart
    by `verdict`: a caller that has to tell them apart reads `verdict_of` itself. What this
    function is for is the one question the delivered record never answered - is there something
    checkMesh said that nobody has been told?

    `words` renames a region for a reader who has never seen an OpenFOAM case ({"fluid":
    "coolant"}); an unnamed region keeps its own name.
    """
    if verdict_of(quality) != CHECKMESH_FAILED:
        return None
    by_region = failed_names_by_region(quality)
    say = dict(words or {})
    regions = [{"region": r, "words": str(say.get(r, r)), "failed": len(names),
                "names": list(names)}
               for r, names in sorted(by_region.items())]
    return {"verdict": CHECKMESH_FAILED, "regions": regions,
            "failed_total": sum(r["failed"] for r in regions)}


def said(record: Mapping | None) -> str:
    """One clause naming what failed where: "5 checks on the coolant and 5 on the metal"."""
    rows = [r for r in (record or {}).get("regions") or () if isinstance(r, Mapping)]
    if not rows:
        return ""
    parts = [f"{int(r.get('failed') or 0)} on the {r.get('words') or r.get('region')}"
             for r in rows]
    head = parts[0].replace(" on the ", " of its own checks on the ", 1)
    return head if len(parts) == 1 else " and ".join([head, *parts[1:]])


__all__ = ["CHECKMESH_FAILED", "CHECKMESH_OK", "REGION_WORDS", "VERDICT_ABSENT",
           "VERDICT_WORDS",
           "failed_names_by_region", "said", "shortfall", "verdict_of"]
