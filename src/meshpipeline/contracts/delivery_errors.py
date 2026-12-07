# Responsibility: Carry the delivery contract's failures, so the mesher and the uploader raise and catch the same ones.
# Owns: the three delivery errors and the one shape the first of them reports (an object stored with no row).
# Boundaries: exceptions and a Protocol; it stores nothing, uploads nothing and knows no engine, job or table.
# Collaborates with: application/artifact_uploader.py (raises all three, and supplies the OrphanObject that satisfies Orphan), engines/bundled_delivery.py (raises BundleContractError where the bundle is built, on the mesher).
"""THE FAILURES BOTH SIDES OF A DELIVERY SPEAK.

A bundle is verified twice against the engine's own declaration: once on the MESHER, where
`engines/bundled_delivery.build_bundle` writes it, and once at HOME, where
`application/artifact_uploader` delivers whatever it finds. One verification, one error. These
classes live here because the mesher may not import the application - engines/ is below it - and a
second error class on the engine side would mean a caller that catches one does not catch the
other.

THE INHERITANCE IS LOAD-BEARING, not tidiness: a workspace that carries no bundle at all raises
BundleContractError, and the delivery tests catch that as RequiredArtifactDeliveryError. Splitting
them would make a missing bundle stop being a delivery failure.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Orphan(Protocol):
    """An object that reached storage with no row to own it.

    DECLARED AS A SHAPE rather than imported, because the only concrete one -
    application/artifact_uploader.OrphanObject - carries a persistence enum (ArtifactType) and
    contracts/ may not import persistence. RequiredArtifactDeliveryError reads `object_key` and
    nothing else, so the shape is all that was ever needed here.
    """

    # READ-ONLY, declared as a property. A plain `object_key: str` is a MUTABLE member, and the
    # only concrete orphan is a frozen dataclass, so mypy refuses it as a match - measured, it is
    # the one new error this move added. A property is also a non-method member, so
    # isinstance() reads it and issubclass() refuses the Protocol; isinstance is what is wanted.
    @property
    def object_key(self) -> str: ...


class RequiredArtifactDeliveryError(RuntimeError):
    """A delivery that had to succeed did not. `orphans` is what reached storage before it failed."""

    def __init__(self, message: str, *, orphans: list[Orphan] | None = None) -> None:
        super().__init__(message)
        self.orphans = list(orphans or [])

    @property
    def orphaned_objects(self) -> list[str]:
        return [o.object_key for o in self.orphans]


class ArtifactDeliveryConflict(RequiredArtifactDeliveryError):
    pass


class BundleContractError(RequiredArtifactDeliveryError):
    """The bundle does not match what the engine declared it would deliver."""
