# Responsibility: Give an external hex core mesh of a body on the ground the box patches a solver needs - the face the air enters by, the face it leaves by, the two sides and the top - in place of the one far-field patch, when the approved patches name them; and say which box was built and why.
# Owns: the box split rule (LAD-cfd-912), the side and top patch names it reads off the approved patches, the split of the delivered polyMesh's far-field patch.
# Boundaries: it never moves a face or a point: the far-field patch's faces are put in the order of the new patches (OpenFOAM keeps each patch's faces together) and the boundary file is rewritten; a mesh it cannot read (not ascii, or one face per line) is left as it was, said in the record.
# Collaborates with: engines/bodyfit/driver.py (the plan carries the names, `box_patches`), engines/bodyfit/runner.py (the split after the route is picked), engines/case_contract.py (the patches the plan names).
"""LAD-cfd-912 (placeholder id), THE BOX A SOLVER NEEDS.

A body on the ground (a car, the Windsor body) sits in a wind tunnel: the air comes in by one face of the box (a
velocity inlet), leaves by the face opposite (a pressure outlet), and the two sides and the top are slip walls or
symmetry - four different conditions, which one far-field patch cannot carry. The engine meshed one `farfield` patch
over all five faces (lab, 3 Dec: Windsor grounded, 1,163 far-field faces), so the user had to split it in the solver.

With the ground and the flow axis confirmed, and the approved patches naming the four (inlet and outlet by their
type, the sides and the top by name), the delivered mesh carries them, each face of the box put in the patch whose
plane it lies in. A body in FREE AIR keeps the one far-field patch: there the freestream condition (inletOutlet /
freestream) sets the inflow and the outflow itself from the flow direction, so one patch is right and lets the
solver turn the flow (an angle of attack, a yaw) without a new mesh.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-912"
#: the approved patch names read as the box's sides and top (the application's own names, any case)
SIDE_NAMES = frozenset({"sides", "side", "side_walls", "sidewalls"})
TOP_NAMES = frozenset({"top", "ceiling", "roof"})
#: the patch types the sides and the top may be approved under
SIDE_TYPES = frozenset({"farfield", "symmetry", "patch", "slip", ""})
#: the OpenFOAM type each box patch is written with
FOAM_TYPE = {"inlet": "patch", "outlet": "patch", "sides": "patch", "top": "patch"}


def names_of(patches) -> dict:
    """{"inlet", "outlet", "sides", "top": approved name} - the four the approved patches name, else {}."""
    rows = [p for p in patches or () if isinstance(p, dict) and str(p.get("name") or "").strip()]

    def by_type(kind: str) -> str:
        return next((str(p["name"]) for p in rows if str(p.get("type") or "") == kind), "")

    def by_name(names: frozenset) -> str:
        return next((str(p["name"]) for p in rows if str(p["name"]).strip().lower() in names
                     and str(p.get("type") or "") in SIDE_TYPES), "")
    out = {"inlet": by_type("inlet"), "outlet": by_type("outlet"), "sides": by_name(SIDE_NAMES),
           "top": by_name(TOP_NAMES)}
    return out if all(out.values()) else {}


def box_choice(patches, ground: dict | None) -> tuple[dict, str]:
    """(the four names or {}, the plain sentence of which box was built and why)."""
    names = names_of(patches)
    if ground and names:
        return names, ("The box around the body has its own inlet, outlet, sides and top, so each gets its own "
                       "condition in your solver (the floor is the ground).")
    if ground:
        return {}, ("The box's inlet, outlet, sides and top are one far-field patch with the ground apart: split "
                    "them in your solver to give each its own condition.")
    return {}, ("The body is in free air, so the box is one far-field patch: a freestream condition there sets the "
                "inflow and outflow from the flow direction, and the flow can be turned without a new mesh.")


def face_keys(centres, lo, hi, flow_axis: int, flow_sign: int, ground: dict) -> np.ndarray:
    """Each box face's patch ("inlet", "outlet", "sides", "top"), by the box plane nearest its centre: the plane the
    flow enters by, the one it leaves by, the floor's opposite (top), the rest (sides)."""
    c = np.asarray(centres, float)
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    d = np.concatenate([np.abs(c - lo), np.abs(c - hi)], axis=1)          # 6 planes: (axis, min) then (axis, max)
    gi = int(ground["axis"]) + (0 if ground["side"] == "min" else 3)
    d[:, gi] = np.inf                                                     # the floor is the ground's own patch
    k = np.argmin(d, axis=1)
    axis, is_max = k % 3, k >= 3
    enter_max = int(flow_sign) < 0
    out = np.full(len(c), "sides", dtype=object)
    on_flow = axis == int(flow_axis)
    out[on_flow & (is_max == enter_max)] = "inlet"
    out[on_flow & (is_max != enter_max)] = "outlet"
    out[(axis == int(ground["axis"])) & (k != gi)] = "top"
    return out


_ENTRY = re.compile(r"(\n[ \t]*)([\w.:-]+)\s*\{([^}]*)\}", re.S)


def _int_of(pattern: str, text: str, flags: int = 0) -> int:
    """The first group of `pattern` in `text` as a number; ValueError when it is not there."""
    m = re.search(pattern, text, flags)
    if m is None:
        raise ValueError(f"no {pattern!r}")
    return int(m.group(1))


def _list_lines(text: str, n: int) -> tuple[str, list[str], str] | None:
    """(head, one line per item, tail) of an ascii OpenFOAM list of `n` items written one per line, else None."""
    m = re.search(r"^\s*" + str(n) + r"\s*\n\s*\(\s*\n", text, re.M)
    if not m:
        return None
    end = text.rfind(")")
    body = text[m.end():end].rstrip("\n").split("\n")
    if len(body) != n:
        return None
    return text[:m.end()], body, text[end:]


def split_far_patch(polymesh, spec: dict) -> dict:
    """The far-field patch of the delivered polyMesh split into spec["box_patches"]'s four (face_keys); the record
    {"rule", "split", faces per patch | "why"}. Nothing is changed when the plan names no split or the mesh cannot be
    read so."""
    names = spec.get("box_patches") or {}
    ground = spec.get("ground") or {}
    rec: dict = {"rule": RULE, "split": False}
    if not names or not ground:
        return rec
    pm = Path(polymesh)
    try:
        btext = (pm / "boundary").read_text()
        entries = list(_ENTRY.finditer(btext))
        far = next((e for e in entries if e.group(2) == spec.get("far_name")), None)
        if far is None:
            rec["why"] = "no far-field patch in the mesh"
            return rec
        nf = _int_of(r"nFaces\s+(\d+)", far.group(3))
        sf = _int_of(r"startFace\s+(\d+)", far.group(3))
        ftext, otext = (pm / "faces").read_text(), (pm / "owner").read_text()
        nfaces = _int_of(r"^\s*(\d+)\s*\n\s*\(", ftext, re.M)
        fl, ol = _list_lines(ftext, nfaces), _list_lines(otext, nfaces)
        if fl is None or ol is None:
            rec["why"] = "the mesh is not written one face per line in ascii"
            return rec
        from meshpipeline.engines.layer_census import _points
        P = _points(pm / "points")
        rows = fl[1][sf:sf + nf]
        idx = [np.fromstring(r[r.index("(") + 1:r.rindex(")")], dtype=np.int64, sep=" ") for r in rows]
        cen = np.array([P[i].mean(axis=0) for i in idx]) if idx else np.zeros((0, 3))
        lo, hi = P.min(axis=0), P.max(axis=0)
        keys = face_keys(cen, lo, hi, int(spec["flow_axis"]), int(spec.get("flow_sign") or 1), ground)
        order = [k for k in ("inlet", "outlet", "sides", "top") if (keys == k).any()]
        perm = np.concatenate([np.flatnonzero(keys == k) for k in order]) if order else np.zeros(0, np.int64)
        fl[1][sf:sf + nf] = [rows[i] for i in perm]
        orows = ol[1][sf:sf + nf]
        ol[1][sf:sf + nf] = [orows[i] for i in perm]
        indent = far.group(1)
        blocks, start = [], sf
        for k in order:
            n = int((keys == k).sum())
            blocks.append(f"{indent}{names[k]}{indent}{{{indent}    type            {FOAM_TYPE[k]};"
                          f"{indent}    inGroups        List<word> 1(box);"
                          f"{indent}    nFaces          {n};{indent}    startFace       {start};{indent}}}")
            start += n
        new_b = btext[:far.start()] + "".join(blocks) + btext[far.end():]
        cnt = re.search(r"^(\d+)\s*\n\(", new_b, re.M)
        if cnt:
            new_b = new_b[:cnt.start(1)] + str(int(cnt.group(1)) - 1 + len(order)) + new_b[cnt.end(1):]
        (pm / "faces").write_text(fl[0] + "\n".join(fl[1]) + "\n" + fl[2])
        (pm / "owner").write_text(ol[0] + "\n".join(ol[1]) + "\n" + ol[2])
        (pm / "boundary").write_text(new_b)
        rec.update(split=True, faces={names[k]: int((keys == k).sum()) for k in order})
    except Exception as exc:  # noqa: BLE001 - the mesh as built stands; the record says why
        rec["why"] = f"{type(exc).__name__}: {exc}"[:200]
    return rec


__all__ = ["FOAM_TYPE", "RULE", "box_choice", "face_keys", "names_of", "split_far_patch"]
