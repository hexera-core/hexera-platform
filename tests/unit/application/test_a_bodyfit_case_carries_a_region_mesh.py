# A body-fitted bundle could satisfy "it has a mesh in it" with the UNSNAPPED BACKGROUND BLOCK.
#
# `Deliverable.must_contain` is the layer that refuses a case with no cells in it - the one thing
# between job b8f09ae9's failure and a customer. It is evaluated with `fnmatch`, and `fnmatch` is
# not pathlib: its `*` CROSSES `/`. So the single-star pattern this engine carried,
# `*/polyMesh/points`, was satisfied by `constant/polyMesh/points` with `*` standing for the one
# segment `constant`.
#
# On this chain `constant/polyMesh` is blockMesh's coarse unsnapped background box. The cells that
# are delivered live in `constant/<region>/polyMesh`, and only there: this deliverable declares no
# `processor*` member, and the runner drops the decomposed copy once every region is merged. So the
# pattern needs TWO stars, which require a region between them.
#
# The sibling cfmesh_conjugate route keeps ONE star on purpose - it also delivers decomposed, and
# that path satisfies the rule from `processor*/constant/<region>/polyMesh`. Same pattern, two
# different deliverables; see tests/unit/application/test_the_delivered_case_has_a_mesh_in_it.py.
from __future__ import annotations

import tarfile
from pathlib import Path

import pytest

from meshpipeline.application.artifact_uploader import BundleContractError, verify_archive
from meshpipeline.engines.registry import get_spec

SPEC = get_spec("bodyfit")
REGIONS = ("fluid", "solid")
#: What OpenFOAM reads a mesh out of. `boundary` alone is a patch table.
CELLS = ("points", "faces", "owner", "neighbour")


def _case(root: Path, *, regions: bool) -> Path:
    """A finished workspace. `regions=False` is the hollow one: the background block only."""
    (root / "system").mkdir(parents=True, exist_ok=True)
    (root / "system" / "controlDict").write_text("x")
    if regions:
        for r in REGIONS:
            pm = root / "constant" / r / "polyMesh"
            pm.mkdir(parents=True, exist_ok=True)
            for f in CELLS:
                (pm / f).write_text("0()")
    else:
        pm = root / "constant" / "polyMesh"
        pm.mkdir(parents=True, exist_ok=True)
        for f in CELLS:
            (pm / f).write_text("0()")
    # the marker is written by write_coupled_case on a successful chain
    (root / "constant" / "regionProperties").write_text("regions ( fluid ( fluid ) );")
    (root / "bodyfit_report.json").write_text("{}")
    (root / "bodyfit_plan.json").write_text("{}")
    return root


def _bundle(root: Path, out: Path) -> Path:
    """The archive the uploader would build, through the recipe's own expansion."""
    d = SPEC.deliverable
    with tarfile.open(out, "w") as tf:
        for rel in d.expand(root):
            tf.add(root / rel, arcname=f"{d.prefix}/{rel}")
    return out


def test_a_bundle_carrying_only_the_background_block_is_refused(tmp_path):
    """THE DEFECT. Every declared member exists, the marker is there, and the only polyMesh is the
    unsnapped box blockMesh wrote before anything was snapped to the part."""
    ws = _case(tmp_path / "ws", regions=False)
    with pytest.raises(BundleContractError) as e:
        verify_archive(_bundle(ws, tmp_path / "b.tar"), SPEC)
    said = str(e.value)
    assert "no mesh inside it" in said, said
    for f in CELLS:
        assert f in said, (f, said)


def test_a_bundle_with_both_delivered_regions_passes(tmp_path):
    ws = _case(tmp_path / "ws", regions=True)
    verify_archive(_bundle(ws, tmp_path / "b.tar"), SPEC)


def test_the_rule_names_a_region_and_not_just_any_directory():
    """Read off the spec, so a single star cannot creep back in."""
    for pat in SPEC.deliverable.must_contain:
        assert pat.startswith("*/*/"), (
            f"{pat} is satisfied by constant/polyMesh, which is the background block")
    assert len(SPEC.deliverable.must_contain) == len(CELLS)
    assert not any(m.is_glob and m.path.startswith("processor")
                   for m in SPEC.deliverable.members), (
        "this deliverable would then have a decomposed path, which the two stars would refuse")
