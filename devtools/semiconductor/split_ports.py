#!/usr/bin/env python3
# Responsibility: name the two ends of the coolant on a split mesh, so a solver can drive it.
# Boundaries: writes two dictionaries and runs two OpenFOAM utilities. It meshes nothing and
# solves nothing, and it never touches a region other than the fluid.
"""GIVE THE COOLANT AN INLET AND AN OUTLET.

WHY THIS IS A SEPARATE STEP AND NOT PART OF THE ENGINE. What the engine delivers is a mesh whose
outer boundary is ONE patch. That is deliberate and it is the right default: a customer who has not
said which opening is which must not be handed a mesh that has guessed, and this product could not
even express "leave the patches unnamed" until recently. So the engine leaves `domain_box` whole,
and anyone who wants to drive the mesh says which end is which themselves.

The acceptance test is one of those. It is OUR run, on OUR cut planes - the fin field window is cut
out of the middle of the plate, so neither end is a real Corintis port and nothing the customer
said applies to them. Which end the coolant enters is therefore a choice I make and record, not a
fact about their part.

WHAT IT DOES. After `splitMeshRegions`, the fluid region owns whichever `domain_box` faces were
wetted. The two cut planes at the ends of the window are where the channels are open. So:

    topoSet     take the fluid's `domain_box` faces, keep the ones in a thin slab at each end
    createPatch move those faces off `domain_box` into patches called `inlet` and `outlet`

and then read the boundary file back, because the only thing worth trusting is what is on disk.

THE TRAP THAT COST A WHOLE CHAIN. `-dict` and `-region` together do not mean what they look like.
`topoSet -region fluid -dict system/topoSetDict.ports` resolves that path UNDER THE REGION, goes
looking for `system/fluid/system/topoSetDict.ports`, and dies - and the surrounding chain still
exited 0, so nothing downstream called it a failure. The dictionary goes at
`system/<region>/<utilityDict>` and `-dict` is not passed at all.
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: How far either side of the cut plane a face centre may sit and still count as on it. The faces
#: ARE on the plane, so this only has to beat floating point; it is deliberately far below the
#: finest cell so it can never reach into the mesh and take a face that is not on the boundary.
SLAB_M = 1.0e-6

#: The region whose ends are being named. Only ever the fluid: naming an end of the metal would be
#: meaningless and naming an end of the die would be wrong.
FLUID = "fluid"

#: The patch the engine leaves the whole outer boundary as.
OUTER = "domain_box"


class PortError(RuntimeError):
    """The ports could not be made, or could not be read back."""


@dataclass(frozen=True)
class Ports:
    """Which axis the window is cut along, and where."""

    axis: str = "x"
    #: The two cut planes, in metres, low then high.
    low: float = 0.0
    high: float = 0.0
    #: The rest of the domain, so the slab is a slab and not an infinite plane. (lo, hi) per axis.
    bounds: tuple = ()
    #: Which end the coolant enters. A CHOICE, recorded, because on a window cut out of the middle
    #: of a plate neither end is one of the customer's ports.
    inlet_at: str = "low"

    @property
    def inlet_axis(self) -> str:
        """The block face the inlet lies on, in the form `cht.inlet_vector` wants."""
        return f"{self.axis}{'min' if self.inlet_at == 'low' else 'max'}"

    def _slab(self, at: float) -> tuple[tuple, tuple]:
        i = "xyz".index(self.axis)
        lo = [b[0] - SLAB_M for b in self.bounds]
        hi = [b[1] + SLAB_M for b in self.bounds]
        lo[i], hi[i] = at - SLAB_M, at + SLAB_M
        return tuple(lo), tuple(hi)

    def topo_set_dict(self) -> str:
        """Two face sets, each the fluid's outer faces narrowed to one cut plane.

        `new` then `subset`, in that order. The other way round - a box first and the patch as the
        subset - would have taken INTERNAL faces into the set on the first action, and a set that
        has to be narrowed afterwards is a set that was briefly wrong.
        """
        acts = []
        for name, at in (("inletFaces", self.low if self.inlet_at == "low" else self.high),
                         ("outletFaces", self.high if self.inlet_at == "low" else self.low)):
            lo, hi = self._slab(at)
            acts.append(
                f"    {{ name {name}; type faceSet; action new; "
                f"source patchToFace; patch {OUTER}; }}")
            acts.append(
                f"    {{ name {name}; type faceSet; action subset; source boxToFace; "
                f"box ({lo[0]:.9g} {lo[1]:.9g} {lo[2]:.9g}) "
                f"({hi[0]:.9g} {hi[1]:.9g} {hi[2]:.9g}); }}")
        return ("FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
                f"    location \"system/{FLUID}\"; object topoSetDict;\n}}\n\n"
                "actions\n(\n" + "\n".join(acts) + "\n);\n")

    def create_patch_dict(self) -> str:
        """Move the two face sets onto patches of their own.

        `pointSync false` because nothing here moves a point. Both patches are plain `patch` and
        not `wall`: a wall carries no flow and the whole purpose of these two is that it does.
        """
        entries = []
        for name, src in (("inlet", "inletFaces"), ("outlet", "outletFaces")):
            entries.append(
                f"    {{\n        name {name};\n        patchInfo {{ type patch; }}\n"
                f"        constructFrom set;\n        set {src};\n    }}")
        return ("FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
                f"    location \"system/{FLUID}\"; object createPatchDict;\n}}\n\n"
                "pointSync false;\n\npatches\n(\n" + "\n".join(entries) + "\n);\n")


def commands() -> list[tuple[str, str]]:
    """The two utilities, in order, with the dictionary left where the region will find it.

    NO `-dict`. See the module docstring: with `-region` it resolves under the region and the
    failure is silent.
    """
    return [("topoSet", f"topoSet -region {FLUID} -constant"),
            ("createPatch", f"createPatch -region {FLUID} -overwrite")]


_PATCH = re.compile(
    r"^\s{4}(\w+)\s*$\s*\{(?:[^{}]*?)\bnFaces\s+(\d+);", re.M | re.S)


def read_boundary(text: str) -> dict[str, int]:
    """Patch name to face count, from a `polyMesh/boundary` file.

    Read rather than assumed because `createPatch` PRUNES a patch it has emptied. If every
    `domain_box` face on the fluid was one of the two ends, `domain_box` is gone afterwards, and
    code that expects it to still be there with zero faces is wrong in the one case that matters.
    """
    return {name: int(n) for name, n in _PATCH.findall(text)}


def check(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """What has to be true afterwards, or the run is not worth starting."""
    problems = []
    for port in ("inlet", "outlet"):
        if port not in after:
            problems.append(
                f"there is no {port} patch afterwards. `createPatch` prunes a patch it has no "
                f"faces for, so this means the slab at that end caught nothing: either the cut "
                f"plane is not where the ports say it is, or the coolant does not reach it.")
        elif after[port] <= 0:
            problems.append(f"the {port} patch exists with no faces behind it.")
    moved = sum(after.get(p, 0) for p in ("inlet", "outlet"))
    kept = after.get(OUTER, 0)
    had = before.get(OUTER, 0)
    if had and moved + kept != had:
        problems.append(
            f"{OUTER} had {had:,} faces and afterwards there are {moved:,} on the ports and "
            f"{kept:,} left: {moved + kept:,}, which is {abs(had - moved - kept):,} out. Faces "
            "are moved between patches here, never created or destroyed, so a difference means "
            "the sets overlapped or something else was taken.")
    # The two ends must not be the same faces. A slab tolerance large enough to reach both planes
    # would put every face in both sets and `createPatch` would take them for whichever came
    # first, leaving one port with everything and the other pruned.
    if after.get("inlet") and after.get("outlet"):
        hi, lo = max(after["inlet"], after["outlet"]), min(after["inlet"], after["outlet"])
        if lo and hi / lo > 50:
            problems.append(
                f"the two ends are wildly different sizes, {after['inlet']:,} against "
                f"{after['outlet']:,}. On a window cut square across the channels they should be "
                "within a few per cent, so one slab has probably caught faces the other should "
                "have had.")
    return problems


def write(run: Path, ports: Ports) -> list[str]:
    d = run / "system" / FLUID
    d.mkdir(parents=True, exist_ok=True)
    (d / "topoSetDict").write_text(ports.topo_set_dict())
    (d / "createPatchDict").write_text(ports.create_patch_dict())
    return [f"system/{FLUID}/topoSetDict", f"system/{FLUID}/createPatchDict"]


def boundary_path(run: Path) -> Path:
    return run / "constant" / FLUID / "polyMesh" / "boundary"


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        print("usage: split_ports.py <run-dir> [--axis=x] [--inlet=low|high] [--dry]")
        return 2
    run = Path(argv[1])
    axis = "x"
    inlet_at = "low"
    dry = False
    for a in argv[2:]:
        if a.startswith("--axis="):
            axis = a.split("=", 1)[1]
        elif a.startswith("--inlet="):
            inlet_at = a.split("=", 1)[1]
        elif a == "--dry":
            dry = True
    bpath = boundary_path(run)
    if not bpath.is_file():
        print(f"no {bpath}; split the mesh into regions first", file=sys.stderr)
        return 2
    before = read_boundary(bpath.read_text(errors="replace"))
    print(f"the fluid's patches now: {before}")
    if OUTER not in before:
        print(f"the fluid has no {OUTER} patch, so there is nothing to cut the ends out of. "
              f"It has {sorted(before)}.", file=sys.stderr)
        return 1

    bounds, lo, hi = _extent(run, axis)
    ports = Ports(axis=axis, low=lo, high=hi, bounds=bounds, inlet_at=inlet_at)
    print(f"cut planes on {axis}: {lo:.6f} and {hi:.6f} m; coolant enters at the {inlet_at} end "
          f"({ports.inlet_axis})")
    for rel in write(run, ports):
        print(f"  wrote {rel}")
    if dry:
        return 0
    for name, cmd in commands():
        rc = _foam(run, cmd, run / f"log.{name}.ports")
        print(f"  {name} exited {rc}")
        if rc != 0:
            print(f"see log.{name}.ports", file=sys.stderr)
            return 1
    after = read_boundary(bpath.read_text(errors="replace"))
    print(f"the fluid's patches after: {after}")
    problems = check(before, after)
    for p in problems:
        print(f"PROBLEM: {p}", file=sys.stderr)
    return 1 if problems else 0


def _vertices(text: str) -> list[tuple[float, float, float]]:
    """The points in the `vertices ( ... )` block, and nothing else in the file.

    A BLOCK LINE PARSES AS VERTICES. `hex (0 1 3 2 8 9 11 10) (466 4 497) simpleGrading (1 1 1)`
    offers three perfectly good triples, and a search over the whole file took the division counts
    as geometry: the domain came back 6 metres wide and the outlet slab was cut at x = 6 m, where
    it caught no faces at all. A port that caught nothing reads exactly like a window in the wrong
    place, so the bad number was invisible.
    """
    m = re.search(r"\bvertices\b\s*\((.*?)\)\s*;", text, re.S)
    if not m:
        raise PortError("no vertices block in the blockMeshDict")
    trips = re.findall(r"\(\s*([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s*\)", m.group(1))
    return [(float(a), float(b), float(c)) for a, b, c in trips]


def _extent(run: Path, axis: str) -> tuple[tuple, float, float]:
    """The domain box, from the blockMeshDict the engine wrote. Not guessed, and not re-derived."""
    text = (run / "system" / "blockMeshDict").read_text(errors="replace")
    pts = _vertices(text)
    if len(pts) < 8:
        raise PortError(
            f"{run / 'system' / 'blockMeshDict'} has {len(pts)} vertices and a box needs at "
            "least 8")
    cols = list(zip(*pts))
    bounds = tuple((min(c), max(c)) for c in cols)
    for i, ax in enumerate("xyz"):
        if bounds[i][1] - bounds[i][0] <= 0.0:
            raise PortError(f"the blockMeshDict is flat on {ax}: {bounds[i]}")
    # A SANITY BAR ON THE SIZE, because the bug this replaces produced a 6 metre domain and
    # nothing downstream could tell. Nothing on this route is bigger than a hand.
    span = max(bounds[i][1] - bounds[i][0] for i in range(3))
    if span > 1.0:
        raise PortError(
            f"the blockMeshDict reads as {span:.3f} m across, which is not a cold plate. The "
            "vertices block is probably being read wrong.")
    i = "xyz".index(axis)
    return bounds, bounds[i][0], bounds[i][1]


#: The mesh image. OpenFOAM is IN HERE and not on the host, which is how `topoSet` came back
#: 127 - "command not found" - and got reported as the ports not being makeable.
IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"


def foam_command(run: Path, command: str, *, image: str = IMAGE) -> list[str]:
    """The command that runs one FOAM utility against `run`, in the image, as this user.

    Built as a list rather than a shell string so a path with a space in it cannot reshape it,
    and exposed so a test can read it without running docker.
    """
    import os

    uid = os.getuid()
    return ["docker", "run", "--rm", "-u", f"{uid}:{uid}",
            "-v", f"{Path(run).resolve()}:/case", "-w", "/case",
            "--entrypoint", "bash", image, "-lc", f"source {BASHRC}; {command}"]


def _foam(run: Path, command: str, log: Path) -> int:
    with log.open("w") as fh:
        rc = subprocess.run(foam_command(run, command), stdout=fh,
                            stderr=subprocess.STDOUT, check=False).returncode
    if rc == 127:
        # 127 is the shell saying it could not find the program. That is never a mesh problem and
        # it must not be reported as one.
        raise PortError(
            f"{command.split()[0]} was not found, which means the image did not provide it "
            f"rather than anything about the mesh. Command: {' '.join(foam_command(run, command))}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
