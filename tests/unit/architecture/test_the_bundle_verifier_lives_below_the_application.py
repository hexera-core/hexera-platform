# Responsibility: Verify the bundle's writer, verifier and errors sit below the application, as ONE
# of each, so the mesher never has to reach up to deliver.
# Boundaries: identities, the error hierarchy and module source; it builds no bundle and uploads nothing.
#
# WHY THIS FILE EXISTS. engines/bundled_delivery.py:180 imported BUNDLE_ARCHIVE_LEVEL and
# verify_archive from application/artifact_uploader at call time, which is engines/ reaching up
# into application/ - the one layering violation on this branch, and two architecture tests failed
# on it. The import was there for a good reason, stated where it sat: the bundle's checksum is part
# of its identity and a second implementation would be a second answer. So the fix moved the two
# symbols down rather than copying them.
#
# test_layer_direction already catches the edge coming back. What it cannot catch is the OTHER way
# this breaks: someone meeting a future import error by copying verify_archive back up, leaving two
# verifiers that agree today. Every test in the repo would still pass. These do not.

import ast
from pathlib import Path

import pytest

from meshpipeline.application import artifact_uploader as AU
from meshpipeline.contracts import delivery_errors as DE
from meshpipeline.engines import bundled_delivery as BD
from meshpipeline.persistence.models import ArtifactType

SRC = Path(AU.__file__).resolve().parents[1]


def _assigned_names(path: Path) -> set[str]:
    """Every name this module ASSIGNS at its top level - an import does not count."""
    out = set()
    for node in ast.parse(path.read_text(encoding="utf-8", errors="replace")).body:
        if isinstance(node, ast.Assign):
            out |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
    return out


# #
# one of each
# #

def test_there_is_one_verifier_and_the_uploader_uses_the_engine_side_one():
    assert AU.verify_archive is BD.verify_archive
    assert "verify_archive" not in _assigned_names(Path(AU.__file__)), (
        "the uploader defines a verifier of its own again - two implementations of a check whose "
        "answer is part of the bundle's identity")


def test_there_is_one_archive_level_and_it_is_declared_on_the_engine_side():
    assert AU.BUNDLE_ARCHIVE_LEVEL == BD.BUNDLE_ARCHIVE_LEVEL == 6
    assert "BUNDLE_ARCHIVE_LEVEL" not in _assigned_names(Path(AU.__file__)), (
        "the uploader declares the level again; two numbers that agree today is how they stop "
        "agreeing")
    # and it is still NAMED where the plan is built, not inlined (the delivered-bundle test reads
    # this same source for it)
    assert "level=BUNDLE_ARCHIVE_LEVEL" in Path(AU.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["BundleContractError", "RequiredArtifactDeliveryError",
                                  "ArtifactDeliveryConflict"])
def test_each_delivery_error_is_one_class_wherever_it_is_reached_from(name):
    assert getattr(AU, name) is getattr(DE, name)
    assert name not in _assigned_names(Path(AU.__file__)), f"{name} is defined twice"


def test_the_engine_side_raises_the_same_bundle_error_the_uploader_catches():
    assert BD.BundleContractError is AU.BundleContractError


# #
# the hierarchy, which is load-bearing
# #

def test_a_bundle_contract_failure_is_still_a_delivery_failure():
    """Two delivery tests catch a workspace with NO BUNDLE as RequiredArtifactDeliveryError. If
    the bundle error stopped being one of those, a missing bundle would stop being a failed
    delivery - and nothing else in the suite would say so."""
    assert issubclass(DE.BundleContractError, DE.RequiredArtifactDeliveryError)
    assert issubclass(DE.ArtifactDeliveryConflict, DE.RequiredArtifactDeliveryError)
    with pytest.raises(AU.RequiredArtifactDeliveryError):
        raise AU.BundleContractError("a bundle that does not match what the engine declared")


def test_the_error_still_reports_what_reached_storage_with_no_row():
    orphan = AU.OrphanObject(object_key="jobs/j/mesh.tar.gz", checksum=None, size_bytes=1,
                             logical_key="mesh_bundle", artifact_type=ArtifactType.mesh_bundle,
                             delivery_attempt=1)
    # The concrete orphan keeps its persistence enum and stays in the application; the error reads
    # the SHAPE, which is why it could come down at all.
    assert isinstance(orphan, DE.Orphan)
    err = AU.RequiredArtifactDeliveryError("boom", orphans=[orphan])
    assert err.orphaned_objects == ["jobs/j/mesh.tar.gz"]
    assert AU.RequiredArtifactDeliveryError("nothing stored").orphaned_objects == []


# #
# and the new home stays a place the mesher may import
# #

def test_the_errors_module_imports_no_layer_the_mesher_cannot_reach():
    """It lives in contracts/, which may not import application, engines, persistence or the rest.
    An annotation that named OrphanObject is exactly what kept these classes up in the application,
    so the one that replaced it must not quietly come back."""
    tree = ast.parse(Path(DE.__file__).read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
    banned = ("application", "agents", "api", "engines", "persistence", "pipeline", "runtime")
    assert not [m for m in mods for b in banned
                if m == f"meshpipeline.{b}" or m.startswith(f"meshpipeline.{b}.")], sorted(mods)


def test_the_mesher_side_reaches_nothing_above_it_for_the_bundle():
    """The file the edge was in, read the way test_layer_direction reads it."""
    lines = Path(BD.__file__).read_text(encoding="utf-8", errors="replace").splitlines()
    assert not [f"{i}: {ln.strip()}" for i, ln in enumerate(lines, 1)
                if ln.strip().startswith(("from meshpipeline.application",
                                          "import meshpipeline.application"))]
