# Responsibility: the MIRROR BREAK for a low_quality mesher defect: find the mirror pairs in the bodies it sits in
#                 (`mirror_kernel.v5_mirror_pairs`), aim `split_mirror` (one face of each pair, cut once off its middle)
#                 at them, and put that repair on the defect's menu.
# Owns: `wants_mirror`, `aim_mirror`, `mirror_menu` (pure), `find_mirror` (one kernel call through the pool), the
#       constants.
# Boundaries: no OCCT here. The kernel half is `mirror_kernel.py`; the op is `repair_v4/ops/local_facets.SplitMirror`;
#             the tournament calls `find_mirror` beside its tiny-edge and sibling searches and `mirror_menu` when it
#             builds a brief; `seq.params_for` reads `cause["mirror_faces"]`.
"""Why break a mirror. Measured on the shaft-in-bore part (e63710eae340 and its six ABC copies; 7 bodies, gmsh_alt =
MeshAdapt 2D + Frontal 3D at a twentieth of the diagonal, 21.9 mm): after #610/#611 the copies were valid and passed
three members, and gmsh_alt failed with SICN 1.8e-6 - 9.8e-6. Every one of its worst tets was FLAT - four exactly
coplanar nodes, two on each face of a MIRROR PAIR of one body: a serration tooth's two flanks on the shaft (1.31 mm
apart, sized by the check's thin-wall law), the two r 0.762 fillets, two webs and two rims of the housing's sheave
(4.8 - 7.9 mm apart, under one 21.9 mm element). A mesher meshes mirror-image faces into mirror-image meshes, and any
two mirrored node pairs lie in one plane; where the material between the faces is about one element thick the
Frontal fill closes across with that quad. Nothing is small or narrow there, so no other row of the menu moves it.

Cutting ONE face of each pair once, off its middle, makes the two meshes differ; nothing moves. Measured locally (arm64
gmsh 4.15.2, the panel's own child): the shaft alone at the part's element size went 9.25e-5 -> 0.081 with one flank
of each tooth cut, and stayed 0.0016 with BOTH flanks cut at the same place (the meshes still mirrored) - it is the
asymmetry, not the cut. The whole delivered copy (985de5aaaaab) with every pair under h/2 cut (106 faces, all seven
bodies): worst 1.8e-6 -> 0.0095 cut at 0.37 of each face, 0.0165 (every body passing) cut at 0.3; cutting the partner
too, at 0.2, made it worse (0.0023). The cloud's x86 panel is the judge; local runs are directional.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.workspace import Workspace

OP = "split_mirror"
#: where the cut falls along the face's long direction (a share of its span: off the middle, so never mirrored)
AT = 0.3
#: a pair is one the mesher spans with about one element: at most this share of the defect's element size apart
GAP_OF_H = 0.5
#: at most this many pairs are cut in one repair (one face each). The shaft-in-bore part has ~105 under h/2 over its
#: seven bodies; cutting only the failing body's (24-64, lane G cloud run 1) MOVED the fold to the next body's pairs
MAX_PAIRS = 160
#: "part": the pairs of EVERY body are cut in one op (the located failure's pairs first); a body left mirrored still
#: folds, and one body at a time costs a round each
SCOPE = "part"
#: two mirrored points agree within this share of the element size (the part's own modelling precision is far finer)
TOL_OF_H = 1e-4


def wants_mirror(defect: Defect) -> bool:
    """A low_quality MESHER defect whose mirror pairs were not looked for yet. Pure."""
    from meshpipeline.cad.repair_v5 import quality as QL

    return (defect.cls == QL.LOW_QUALITY and defect.kind == "mesher"
            and "mirror_faces" not in (defect.cause or {}))


def aim_mirror(defect: Defect, pairs: Sequence[Sequence[Any]], located: set[Any]) -> Defect:
    """`defect` with split_mirror aimed at the FIRST face of each mirror pair (`pairs`: [a, b, gap_mm] as stable ids),
    and whether the located failure sits on a pair (`mirror_located`: the repair then leads the menu). Pure."""
    faces = [p[0] for p in pairs]
    on = any(p[0] in located or p[1] in located for p in pairs)
    gaps = [float(p[2]) for p in pairs]
    cause = {**(defect.cause or {}), "mirror_faces": faces, "mirror_partners": [p[1] for p in pairs],
             "mirror_located": on, "mirror_at": AT}
    return dataclasses.replace(defect, cause=cause,
                               rule=f"{defect.rule}; + {len(faces)} mirror pair(s) in its bodies for {OP} "
                                    f"({min(gaps):.3g}-{max(gaps):.3g} mm apart"
                                    f"{', the located faces among them' if on else ''})")


def mirror_menu(defect: Defect, menu: Sequence[tuple[str, ...]]) -> tuple[tuple[str, ...], ...]:
    """`menu` with split_mirror on it when the defect's cause names mirror faces: FIRST (its rule seed) when the
    located failure sits on a mirror pair, else last. Unchanged otherwise. Pure."""
    menu = tuple(menu)
    cause = defect.cause or {}
    if not cause.get("mirror_faces") or (OP,) in menu:
        return menu
    return ((OP,), *menu) if cause.get("mirror_located") else (*menu, (OP,))


def find_mirror(pool: Any, ws: Workspace, defect: Defect) -> Defect | None:
    """`defect` with split_mirror aimed at the mirror pairs of the bodies it sits in (its alone body, or the bodies of
    its located faces), or None (none found, or nothing measured). One kernel call."""
    from meshpipeline.cad.repair_v4.sites import _call, _reverse
    from meshpipeline.cad.repair_v5 import quality as QL

    alone = (defect.measurement or {}).get("alone") or {}
    h = QL.h_of(defect) or float(alone.get("h_mm") or (defect.cause or {}).get("h_mm") or 0.0)
    if not h:
        return None
    located = [e for e in [*((defect.cause or {}).get("aim") or []), *defect.entities] if str(e)[:1] == "F"]
    seeds = [ws.indices[e] for e in located if e in ws.indices]
    # a body that fails alone scopes the search to it too
    bodies = [ws.indices[b] for b in alone.get("bodies") or [] if b in ws.indices]
    if not seeds and not bodies:
        return None
    got = _call(pool, "v5_mirror_pairs", {"brep_path": ws.brep_path, "faces": seeds, "solids": bodies, "scope": SCOPE,
                                          "max_gap_mm": GAP_OF_H * h,
                                          "tol_mm": TOL_OF_H * h, "max_pairs": MAX_PAIRS})
    reverse = _reverse(ws)
    pairs = [[reverse[("F", int(a))], reverse[("F", int(b))], gap] for a, b, gap in (got or {}).get("pairs") or []
             if ("F", int(a)) in reverse and ("F", int(b)) in reverse]
    return aim_mirror(defect, pairs, set(located)) if pairs else None

