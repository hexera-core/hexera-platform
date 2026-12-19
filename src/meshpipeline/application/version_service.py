# Responsibility: VERSIONS - TAGGED MESHES TO HAND OFF (workspace package 06, spec F11, F15, 6.6, 6.7): a version is a copy
#   of one build's chosen outputs (mesh files, report, settings, pictures) under versions/{id}/ in the bucket, with a
#   name, a number, a note and key numbers, so build clean-up never removes it. Also the mesh family (three builds, one
#   refinement ratio, saved as one version set) and the version offered when a study ends.
# Owns: the mesh_versions and version_proposals records (revision 0030), the proposal -> Proceed -> version path, the
#   bundle copy, list / get / diff / a fresh signed bundle link / soft delete, the family's briefs and its version set,
#   and the card rows for the version and family cards (filled from the record, never typed by Opus).
# Boundaries: Opus chooses every name, number, note, bundle and family ratio; code checks, copies and records. Nothing is
#   tagged without the press of its card's Proceed (contracts/start_gate). It never edits a build: the build's
#   version label goes through build_ledger.set_version. It never solves: the GCI is application/gci.py's arithmetic.
# Collaborates with: application/build_ledger.py (builds and their facts), application/study_service.py (the family
#   study), contracts/object_storage.py (the store), persistence artifact rows (what a build delivered),
#   engineer/ws_tools/versions.py (the tools and hooks), api/v1/workspace/versions.py (the endpoints).
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import math
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from meshpipeline.application import gci as G

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------------------------------------------- records
#: The two tables of revision 0030, in their own metadata (not the ORM Base: the schema stays the migration's).
_MD = sa.MetaData()
VERSIONS = sa.Table(
    "mesh_versions", _MD,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("session_id", PG_UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("major", sa.Integer(), nullable=False),
    sa.Column("minor", sa.Integer(), nullable=False),
    sa.Column("build_id", sa.String(64), nullable=True),
    sa.Column("build_number", sa.Integer(), nullable=False),
    sa.Column("follows_id", sa.String(64), nullable=True),
    sa.Column("note", sa.Text(), nullable=False),
    sa.Column("bundle_key", sa.String(1024), nullable=True),
    sa.Column("bundle", JSONB(), nullable=False),
    sa.Column("key_numbers", JSONB(), nullable=False),
    sa.Column("settings", JSONB(), nullable=False),
    sa.Column("facts", JSONB(), nullable=False),
    sa.Column("family", JSONB(), nullable=True),
    sa.Column("study_id", sa.String(64), nullable=True),
    sa.Column("proposal_id", sa.String(64), nullable=True),
    sa.Column("created_by", sa.Text(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
)
PROPOSALS = sa.Table(
    "version_proposals", _MD,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("session_id", PG_UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("study_id", sa.String(64), nullable=True),
    sa.Column("build_number", sa.Integer(), nullable=True),
    sa.Column("payload", JSONB(), nullable=False),
    sa.Column("version_id", sa.String(64), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)
#: proposal kinds: a version card, a family card, a version offered when a study ended (pending until the turn ends)
PROPOSAL_KINDS = ("version", "family", "offer")
#: proposal states: proposed (card shown, waiting for Proceed), made (the version exists), pending (an offer waiting
#: for the lead's turn to end), offered (the offer became a version card), skipped (the lead proposed one itself),
#: started (a family's builds are running), done (a family's set is saved)
PROPOSAL_STATES = ("proposed", "made", "pending", "offered", "skipped", "started", "done")


class VersionError(Exception):
    """A request the record cannot answer; the message is a plain sentence for Opus or the page."""


class NotFound(VersionError):
    pass


class Store(Protocol):
    async def insert_version(self, row: dict) -> None: ...
    async def get_version(self, version_id: str) -> dict | None: ...
    async def list_versions(self, session_id: str, *, include_deleted: bool = False) -> list[dict]: ...
    async def soft_delete(self, version_id: str, at: datetime) -> None: ...
    async def insert_proposal(self, row: dict) -> None: ...
    async def get_proposal(self, proposal_id: str) -> dict | None: ...
    async def update_proposal(self, proposal_id: str, **fields: Any) -> None: ...
    async def find_proposals(self, **where: Any) -> list[dict]: ...
    async def creator_name(self, session_id: str) -> str: ...
    async def build_artifacts(self, job_id: str) -> list[Any]: ...


def _sid(session_id: Any) -> uuid.UUID:
    return session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))


def _row(r: Any) -> dict:
    d = dict(r._mapping) if hasattr(r, "_mapping") else dict(r)
    if d.get("session_id") is not None:
        d["session_id"] = str(d["session_id"])
    return d


class SqlStore:
    """The records in Postgres, through the request-scoped session (persistence/session.get_db)."""

    async def insert_version(self, row: dict) -> None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            await db.execute(sa.insert(VERSIONS).values(**{**row, "session_id": _sid(row["session_id"])}))

    async def get_version(self, version_id: str) -> dict | None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            got = (await db.execute(sa.select(VERSIONS).where(VERSIONS.c.id == str(version_id)))).first()
        return _row(got) if got is not None else None

    async def list_versions(self, session_id: str, *, include_deleted: bool = False) -> list[dict]:
        from meshpipeline.persistence.session import get_db
        q = sa.select(VERSIONS).where(VERSIONS.c.session_id == _sid(session_id))
        if not include_deleted:
            q = q.where(VERSIONS.c.deleted_at.is_(None))
        async with get_db() as db:
            rows = (await db.execute(q.order_by(VERSIONS.c.created_at, VERSIONS.c.id))).all()
        return [_row(r) for r in rows]

    async def soft_delete(self, version_id: str, at: datetime) -> None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            await db.execute(sa.update(VERSIONS).where(VERSIONS.c.id == str(version_id),
                                                       VERSIONS.c.deleted_at.is_(None)).values(deleted_at=at))

    async def insert_proposal(self, row: dict) -> None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            await db.execute(sa.insert(PROPOSALS).values(**{**row, "session_id": _sid(row["session_id"])}))

    async def get_proposal(self, proposal_id: str) -> dict | None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            got = (await db.execute(sa.select(PROPOSALS).where(PROPOSALS.c.id == str(proposal_id)))).first()
        return _row(got) if got is not None else None

    async def update_proposal(self, proposal_id: str, **fields: Any) -> None:
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            await db.execute(sa.update(PROPOSALS).where(PROPOSALS.c.id == str(proposal_id)).values(**fields))

    async def find_proposals(self, **where: Any) -> list[dict]:
        from meshpipeline.persistence.session import get_db
        q = sa.select(PROPOSALS)
        for key, value in where.items():
            col = PROPOSALS.c[key]
            q = q.where(col == (_sid(value) if key == "session_id" else value))
        async with get_db() as db:
            rows = (await db.execute(q.order_by(PROPOSALS.c.created_at, PROPOSALS.c.id))).all()
        return [_row(r) for r in rows]

    async def creator_name(self, session_id: str) -> str:
        """The name of the person whose part this is, as their account holds it ("" when the account has none)."""
        from meshpipeline.persistence.models import ChatSession, User
        from meshpipeline.persistence.session import get_db
        try:
            async with get_db() as db:
                owner = (await db.execute(sa.select(ChatSession.owner_id).where(
                    ChatSession.id == _sid(session_id)))).scalar_one_or_none()
                if not owner:
                    return ""
                conds = [User.firebase_uid == str(owner)]
                try:
                    conds.append(User.id == uuid.UUID(str(owner)))
                except ValueError:
                    pass
                user = (await db.execute(sa.select(User.name, User.email).where(sa.or_(*conds)).limit(1))).first()
        except Exception:  # noqa: BLE001 - a version is still made without its maker's name
            logger.warning("versions: the maker's name was not read - session=%s", session_id, exc_info=True)
            return ""
        if user is None:
            return ""
        return str(user.name or "").strip() or str(user.email or "").split("@")[0]

    async def build_artifacts(self, job_id: str) -> list[Any]:
        from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            return list(await ArtifactRepository().get_by_job(db, uuid.UUID(str(job_id))))


class MemoryStore:
    """The same records in memory: for unit tests and lab scripts that run without Postgres."""

    def __init__(self, *, creator: str = "", artifacts: Mapping[str, list] | None = None) -> None:
        self.versions: dict[str, dict] = {}
        self.proposals: dict[str, dict] = {}
        self.creator = creator
        self.artifacts: dict[str, list] = {str(k): list(v) for k, v in (artifacts or {}).items()}

    async def insert_version(self, row: dict) -> None:
        if row["id"] in self.versions:
            raise VersionError("that version id is taken")
        self.versions[row["id"]] = {**row, "session_id": str(row["session_id"])}

    async def get_version(self, version_id: str) -> dict | None:
        got = self.versions.get(str(version_id))
        return dict(got) if got else None

    async def list_versions(self, session_id: str, *, include_deleted: bool = False) -> list[dict]:
        rows = [dict(v) for v in self.versions.values() if v["session_id"] == str(session_id)
                and (include_deleted or v.get("deleted_at") is None)]
        return sorted(rows, key=lambda v: (v["created_at"], v["id"]))

    async def soft_delete(self, version_id: str, at: datetime) -> None:
        got = self.versions.get(str(version_id))
        if got is not None and got.get("deleted_at") is None:
            got["deleted_at"] = at

    async def insert_proposal(self, row: dict) -> None:
        self.proposals[row["id"]] = {**row, "session_id": str(row["session_id"])}

    async def get_proposal(self, proposal_id: str) -> dict | None:
        got = self.proposals.get(str(proposal_id))
        return dict(got) if got else None

    async def update_proposal(self, proposal_id: str, **fields: Any) -> None:
        self.proposals[str(proposal_id)].update(fields)

    async def find_proposals(self, **where: Any) -> list[dict]:
        rows = [dict(p) for p in self.proposals.values()
                if all(str(p.get(k)) == str(v) if k == "session_id" else p.get(k) == v for k, v in where.items())]
        return sorted(rows, key=lambda p: (p["created_at"], p["id"]))

    async def creator_name(self, session_id: str) -> str:
        return self.creator

    async def build_artifacts(self, job_id: str) -> list[Any]:
        return list(self.artifacts.get(str(job_id), []))


_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = SqlStore()
    return _store


# ---------------------------------------------------------------------------------------------------------- the seams
def _ledger():
    return importlib.import_module("meshpipeline.application.build_ledger")


def _studies():
    return importlib.import_module("meshpipeline.application.study_service")


def _objects():
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def _g(obj: Any, key: str, default: Any = None) -> Any:
    """A field of a contract model or of its dict form."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _plain(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(by_alias=True, mode="json")
    return obj


async def _build(session_id: str, number: int) -> Any:
    return await asyncio.to_thread(_ledger().get_build, str(session_id), int(number))


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(at: Any) -> str | None:
    if at is None:
        return None
    if isinstance(at, datetime):
        return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(at)


# -------------------------------------------------------------------------------------------------- words for numbers
#: The contract's fact keys (spec 8.2) with their label, unit and kind. A key the ledger adds later is shown by its
#: key's words and treated as a measure.
FIELDS: dict[str, tuple[str, str, str]] = {
    "base_size_mm": ("Base size", "mm", "setting"),
    "growth": ("Growth", "", "setting"),
    "layers": ("Layers", "", "setting"),
    "first_layer_mm": ("First layer", "mm", "setting"),
    "cells": ("Cells", "", "measure"),
    "nodes": ("Nodes", "", "measure"),
    "worst_shape": ("Worst shape", "", "measure"),
    "under_floor": ("Under the floor", "", "measure"),
    "size_min_mm": ("Smallest size", "mm", "measure"),
    "size_median_mm": ("Median size", "mm", "measure"),
    "size_max_mm": ("Largest size", "mm", "measure"),
    "layer_cover_pct": ("Layer cover", "%", "measure"),
    "y_plus_est_max": ("y+ estimate, highest", "", "measure"),
    "cad_gap_max_mm": ("CAD gap, largest", "mm", "measure"),
    "cells_across_min": ("Cells across, fewest", "", "measure"),
}
#: facts that may hold the meshed domain's volume (for h = (V / N)^(1/3)); the first one present is used
_VOLUME_KEYS = ("mesh_volume_mm3", "domain_volume_mm3", "volume_mm3")
_COUNT_KEYS = ("cells", "nodes", "under_floor", "layers", "cells_across_min")


def label(key: str) -> str:
    meta = FIELDS.get(key)
    return meta[0] if meta else key.replace("_", " ").strip().capitalize()


def is_setting(key: str, ledger_fields: Mapping[str, str] | None = None) -> bool:
    if ledger_fields and key in ledger_fields:
        return ledger_fields[key] == "setting"
    meta = FIELDS.get(key)
    return bool(meta and meta[2] == "setting")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(float(value)) else None


def count_words(n: float) -> str:
    """3400000 -> "3.4 M", 812000 -> "812 k", 4500 -> "4,500"."""
    n = float(n)
    if abs(n) >= 1e6:
        return f"{n / 1e6:.1f} M".replace(".0 M", " M") if abs(n) < 1e8 else f"{n / 1e6:.0f} M"
    if abs(n) >= 1e5:
        return f"{n / 1e3:.0f} k"
    return f"{n:,.0f}"


def value_words(key: str, value: Any) -> str:
    """A fact as the page shows it: "3.4 M", "0.23", "4 mm", "97.2 %"."""
    x = _num(value)
    if x is None:
        return str(value)
    if key in _COUNT_KEYS:
        return count_words(x)
    unit = FIELDS.get(key, ("", "", ""))[1]
    text = f"{x:.3g}" if abs(x) < 1e5 else f"{x:,.0f}"
    if "e" in text:
        text = f"{x:.4f}".rstrip("0").rstrip(".")
    return f"{text} {unit}".strip() if unit else text


# ------------------------------------------------------------------------------------------------------------ numbers
_NUMBER = re.compile(r"^\s*v?\s*(\d{1,4})\.(\d{1,4})\s*$", re.IGNORECASE)


def parse_number(number: Any) -> tuple[int, int]:
    m = _NUMBER.match(str(number or ""))
    if not m:
        raise VersionError(f"the version number must look like 1.2 (major.minor); {number!r} does not")
    return int(m.group(1)), int(m.group(2))


def number_words(major: int, minor: int) -> str:
    return f"{major}.{minor}"


def _live_of(rows: Iterable[dict], name: str) -> list[dict]:
    key = name.strip().casefold()
    return [r for r in rows if r.get("deleted_at") is None and str(r["name"]).strip().casefold() == key]


def next_minor(rows: Iterable[dict], name: str) -> str:
    """The number after the newest live version of this name (1.0 when there is none) - a default Opus may change."""
    live = _live_of(rows, name)
    if not live:
        return "1.0"
    major, minor = max((r["major"], r["minor"]) for r in live)
    return number_words(major, minor + 1)


def _follows(rows: Iterable[dict], name: str, major: int, minor: int) -> dict | None:
    """The newest live version of this name below this number."""
    below = [r for r in _live_of(rows, name) if (r["major"], r["minor"]) < (major, minor)]
    return max(below, key=lambda r: (r["major"], r["minor"], _iso(r["created_at"]) or "")) if below else None


def _latest_ids(rows: Iterable[dict]) -> set[str]:
    """Per name, every live version with the highest number (a family set's three share one)."""
    best: dict[str, tuple[int, int]] = {}
    live = [r for r in rows if r.get("deleted_at") is None]
    for r in live:
        k = str(r["name"]).strip().casefold()
        best[k] = max(best.get(k, (-1, -1)), (r["major"], r["minor"]))
    return {r["id"] for r in live if (r["major"], r["minor"]) == best[str(r["name"]).strip().casefold()]}


def shape(row: dict, *, latest: bool) -> dict:
    """A version record as the contract's Version (8.5)."""
    bundle = row.get("bundle") or {}
    return {
        "id": row["id"], "name": row["name"], "number": number_words(row["major"], row["minor"]),
        "latest": bool(latest), "build": int(row["build_number"]), "follows": row.get("follows_id"),
        "note": row.get("note") or "", "key_numbers": dict(row.get("key_numbers") or {}),
        "bundle": {"files": list(bundle.get("files") or []), "bytes": bundle.get("bytes")},
        "family": row.get("family"), "created_by": row.get("created_by") or "",
        "created_at": _iso(row.get("created_at")),
    }


# ---------------------------------------------------------------------------------------------------- bundle contents
OUTPUT_KINDS = ("mesh", "bundle", "report", "pictures", "settings", "log")
#: artifact classes a version may carry (the customer's downloads, less the CAD: a version is a mesh to hand off)
_CARRIED = {"mesh_bundle": "bundle", "mesh": "mesh", "mesh_hints": "settings", "repair_report": "report",
            "signoff_report": "report"}


@dataclass(frozen=True)
class Item:
    """One thing a version can carry: a stored file of the build, its settings, or its pictures."""

    ref: str                 # the artifact's logical key, "settings" or "pictures"
    kind: str                # an Output kind
    label: str
    bytes: int | None = None
    key: str | None = None   # the object key of a stored file
    name: str = ""           # the file name inside the bundle


def _artifact_label(cls: str, logical_key: str, engine: str) -> str:
    """The download's name, as the job's download menu gives it (api/v1/simulation._artifact_label)."""
    from meshpipeline.engines.cfd_exports import EXPORT_ARTIFACTS as FLOW_EXPORTS
    from meshpipeline.engines.fea_writers import EXPORT_ARTIFACTS
    for key, _file, words in (*EXPORT_ARTIFACTS, *FLOW_EXPORTS):
        if logical_key == key:
            return words
    if cls == "mesh":
        return "Full mesh, gmsh format (.msh)"
    if cls == "repair_report":
        return "CAD inspection report (.json)"
    if cls == "mesh_hints":
        return "Mesh-size hints (.json)"
    if cls == "signoff_report":
        return "Sign-off report (.html)"
    if cls == "mesh_bundle":
        try:
            from meshpipeline.engines.registry import get_spec
            return f"{get_spec(engine).deliverable.label} (.tar.gz)"
        except Exception:  # noqa: BLE001 - an unknown engine still gets a true name
            return "Mesh case (.tar.gz)"
    return cls.replace("_", " ").capitalize()


def _export_file(logical_key: str) -> str | None:
    from meshpipeline.engines.cfd_exports import EXPORT_ARTIFACTS as FLOW_EXPORTS
    from meshpipeline.engines.fea_writers import EXPORT_ARTIFACTS
    for key, file, _words in (*EXPORT_ARTIFACTS, *FLOW_EXPORTS):
        if logical_key == key:
            return file
    return None


def _file_name(cls: str, logical_key: str, storage_key: str) -> str:
    named = _export_file(logical_key)
    if named:
        return named
    tail = str(storage_key or "").rsplit("/", 1)[-1]
    return tail or f"{logical_key or cls}"


def _picture_key(picture: Any) -> str | None:
    """A picture's object key, when the record holds one (a key, or a url that is a bare key, not a link)."""
    for k in ("key", "object_key", "storage_key"):
        v = _g(picture, k)
        if v:
            return str(v)
    url = str(_g(picture, "url") or "")
    if url and "://" not in url and not url.startswith("/") and "?" not in url:
        return url
    return None


async def _study_artifacts(build: Any) -> list[dict]:
    """A family or study build's downloads (it has no job: its worker kept them under the study,
    application/study_workers.keep_outputs), as the rows a job's artifacts give. [] when none were kept."""
    from meshpipeline.application.build_mesh import mesh_of
    m = mesh_of(build)
    if m is None or m.job_id or not m.study_id:
        return []
    from meshpipeline.application.study_workers import study_outputs
    _engine, rows = await asyncio.to_thread(study_outputs, m.study_id, m.number)
    return [{"artifact_type": t, "logical_key": k, "storage_key": key, "size_bytes": size} for t, k, key, size in rows]


async def available_items(build: Any) -> list[Item]:
    """What the build delivered that a version can carry, in the download menu's order: the case bundle, the solver
    files, the mesh, the reports; then the settings and the pictures."""
    from meshpipeline.engines.cfd_exports import ENGINES as FLOW_ENGINES
    engine = str(_g(build, "engine") or "")
    items: list[Item] = []
    job_id = _g(build, "job_id")
    rows = await store().build_artifacts(str(job_id)) if job_id else await _study_artifacts(build)
    for a in rows:
        cls = str(getattr(_g(a, "artifact_type"), "value", _g(a, "artifact_type")) or "")
        logical = str(_g(a, "logical_key") or cls)
        export = _export_file(logical)
        if cls not in _CARRIED and not export:
            continue
        if engine in FLOW_ENGINES and logical == "mesh" and cls == "mesh":
            continue  # a flow mesh's boundary .msh is the viewer's own file, not a download
        kind = "mesh" if export else _CARRIED[cls]
        items.append(Item(ref=logical, kind=kind, label=_artifact_label(cls, logical, engine),
                          bytes=int(_g(a, "size_bytes") or 0) or None, key=str(_g(a, "storage_key")),
                          name=_file_name(cls, logical, str(_g(a, "storage_key")))))
    order = {"bundle": 0, "mesh": 1, "report": 2, "settings": 3, "log": 4}
    items.sort(key=lambda i: order.get(i.kind, 9))
    if _settings_of(build):
        items.append(Item(ref="settings", kind="settings", label="Settings", name="settings.json"))
    pics = [p for p in (_g(build, "pictures") or []) if _picture_key(p)]
    if pics:
        items.append(Item(ref="pictures", kind="pictures", label=f"{len(pics)} pictures" if len(pics) > 1
                          else "1 picture"))
    return items


def _match(items: list[Item], wanted: Iterable[Any]) -> tuple[list[Item], list[str]]:
    """The items Opus named - by label, file name, logical key, kind, or "all" - in the menu's order; and the names
    that matched nothing."""
    chosen: set[str] = set()
    unknown: list[str] = []
    for raw in wanted or []:
        w = str(raw or "").strip().casefold()
        if not w:
            continue
        if w in ("all", "everything"):
            chosen.update(i.ref for i in items)
            continue
        hit = [i for i in items if w in (i.label.casefold(), i.ref.casefold(), i.kind, i.name.casefold(),
                                         i.label.split(" - ")[0].casefold())]
        if not hit:
            hit = [i for i in items if w in i.label.casefold()]
        if hit:
            chosen.update(i.ref for i in hit)
        else:
            unknown.append(str(raw))
    return [i for i in items if i.ref in chosen], unknown


def _short(item_label: str) -> str:
    """A label without its trailing caveat, for a card row ("Ansys Fluent mesh (.msh)")."""
    return item_label.split(" - ")[0].strip()


# ------------------------------------------------------------------------------------------------------------- facts
def _facts_of(build: Any) -> dict:
    facts = _plain(_g(build, "facts")) or {}
    return {str(k): v for k, v in dict(facts).items() if v is not None}


def _settings_of(build: Any) -> dict:
    return {k: v for k, v in _facts_of(build).items() if is_setting(k)}


def _key_numbers(build: Any, keys: Iterable[Any]) -> tuple[dict, list[str]]:
    """The chosen facts' values from the record; the keys the build did not measure are left out and listed."""
    facts = _facts_of(build)
    got: dict = {}
    missing: list[str] = []
    for k in keys or []:
        k = str(k)
        if k in facts:
            got[k] = facts[k]
        else:
            missing.append(k)
    return got, missing


def _keys_of(key_numbers: Any) -> list[str]:
    """Opus names key numbers as a list of fact keys; a dict's keys are taken and its values ignored (a number shown
    always comes from the record)."""
    if isinstance(key_numbers, Mapping):
        return [str(k) for k in key_numbers]
    if isinstance(key_numbers, str):
        return [key_numbers]
    return [str(k) for k in key_numbers or []]


def _delivered(build: Any) -> bool:
    return str(_g(build, "status") or "") in ("passed", "notes")


# -------------------------------------------------------------------------------------------------------- the version
async def propose(session_id: str, *, name: str, build: int, number: str, note: str = "", bundle: Iterable[Any] = (),
                  key_numbers: Any = (), study_id: str | None = None) -> dict:
    """Record a proposal and return {"proposal", "card", "warnings"}; the caller sends the card. Nothing is tagged."""
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not name:
        raise VersionError("a version needs a name")
    if len(name) > 120:
        raise VersionError("the name is longer than 120 characters; give a shorter one")
    major, minor = parse_number(number)
    b = await _build(session_id, build)
    if b is None:
        raise NotFound(f"there is no build #{int(build)} on this part")
    if not _delivered(b):
        raise VersionError(f"build #{int(build)} has no delivered mesh to tag (it is {_g(b, 'status') or 'not done'})")
    rows = await store().list_versions(session_id)
    if any((r["major"], r["minor"]) == (major, minor) for r in _live_of(rows, name)):
        raise VersionError(f"{name} v{major}.{minor} already exists; the next free number is "
                           f"{next_minor(rows, name)}")
    items = await available_items(b)
    chosen, unknown = _match(items, bundle)
    if not chosen:
        offer = ", ".join(i.label for i in items) or "nothing"
        raise VersionError("none of the bundle's names matched what the build delivered; it has: " + offer)
    numbers, unmeasured = _key_numbers(b, _keys_of(key_numbers))
    prev = _follows(rows, name, major, minor)
    pid = f"vp_{uuid.uuid4().hex}"
    payload = {"name": name, "major": major, "minor": minor, "build": int(build),
               "build_id": _g(b, "id"), "note": str(note or "").strip(), "items": [i.ref for i in chosen],
               "labels": [i.label for i in chosen], "key_numbers": numbers,
               "follows": prev["id"] if prev else None}
    now = _now()
    await store().insert_proposal({"id": pid, "session_id": str(session_id), "kind": "version", "status": "proposed",
                                   "study_id": study_id, "build_number": int(build), "payload": payload,
                                   "version_id": None, "created_at": now, "updated_at": now})
    warnings = []
    if unknown:
        warnings.append("not in this build's outputs, left out: " + ", ".join(unknown))
    if unmeasured:
        warnings.append("not measured on this build, left out of the key numbers: " + ", ".join(unmeasured))
    return {"proposal": pid, "card": version_card(pid, payload, prev), "warnings": warnings}


def version_card(pid: str, payload: Mapping, prev: Mapping | None) -> dict:
    """The version card (kind "version", one Proceed; its title starts "Version", application/card_rule), every row
    from the proposal's record."""
    num = number_words(payload["major"], payload["minor"])
    rows = [["Name", payload["name"]],
            ["Version", f"v{num}" + (f" (follows v{number_words(prev['major'], prev['minor'])})" if prev else "")],
            ["From", f"Build #{payload['build']}"]]
    if payload.get("note"):
        rows.append(["Note", payload["note"]])
    rows.append(["Bundle", " · ".join(_short(x) for x in payload.get("labels") or [])])
    kn = payload.get("key_numbers") or {}
    if kn:
        rows.append(["Key numbers", " · ".join(f"{label(k)} {value_words(k, v)}" for k, v in kn.items())])
    from meshpipeline.application import card_rule as CR
    return {"kind": "version", "ref": pid, "title": CR.title("version", f"{payload['name']} v{num}"), "rows": rows,
            "more": 0,
            "buttons": ["proceed"]}


async def make(session_id: str, proposal_id: str) -> dict:
    """Make the version a proposal describes (on the press of the card's Proceed - contracts/start_gate checks that): copy the chosen files to
    versions/{id}/, record it, and label the build. Returns the Version shape."""
    p = await store().get_proposal(proposal_id)
    if p is None or p["session_id"] != str(session_id) or p["kind"] != "version":
        raise NotFound("there is no such version proposal on this part")
    if p["status"] == "made" and p.get("version_id"):
        got = await store().get_version(p["version_id"])
        if got is not None:
            return await _shaped(got)
    if p["status"] != "proposed":
        raise VersionError("that proposal is no longer waiting for Proceed")
    from meshpipeline.contracts import start_gate
    start_gate.require_version(str(p["id"]))
    pay = dict(p["payload"])
    row = await _write_version(session_id, name=pay["name"], major=pay["major"], minor=pay["minor"],
                               build=pay["build"], note=pay.get("note") or "", item_refs=pay["items"],
                               key_numbers=pay.get("key_numbers") or {}, family=None, study_id=p.get("study_id"),
                               proposal_id=p["id"])
    await store().update_proposal(p["id"], status="made", version_id=row["id"], updated_at=_now())
    return await _shaped(row)


async def _write_version(session_id: str, *, name: str, major: int, minor: int, build: int, note: str,
                         item_refs: list[str], key_numbers: dict, family: dict | None, study_id: str | None,
                         proposal_id: str | None) -> dict:
    b = await _build(session_id, build)
    if b is None:
        raise NotFound(f"build #{build} is no longer on this part")
    rows = await store().list_versions(session_id)
    # a family set's three members share one number; any other version's number is its own
    if family is None and any((r["major"], r["minor"]) == (major, minor) for r in _live_of(rows, name)):
        raise VersionError(f"{name} v{major}.{minor} already exists; the next free number is "
                           f"{next_minor(rows, name)}")
    items = [i for i in await available_items(b) if i.ref in set(item_refs)]
    if not items:
        raise VersionError(f"build #{build} no longer has the files the proposal named")
    vid = f"v_{uuid.uuid4().hex}"
    prev = _follows(rows, name, major, minor)
    facts = _facts_of(b)
    meta = {"name": name, "number": number_words(major, minor), "build": build, "note": note,
            "key_numbers": key_numbers, "family": family, "follows": prev["id"] if prev else None}
    bundle = await asyncio.to_thread(_copy_bundle, vid, items, b, meta)
    row = {"id": vid, "session_id": str(session_id), "name": name, "major": major, "minor": minor,
           "build_id": _g(b, "id"), "build_number": int(build), "follows_id": prev["id"] if prev else None,
           "note": note, "bundle_key": bundle["key"], "bundle": bundle["record"], "key_numbers": key_numbers,
           "settings": _settings_of(b), "facts": facts, "family": family, "study_id": study_id,
           "proposal_id": proposal_id, "created_by": await store().creator_name(session_id),
           "created_at": _now(), "deleted_at": None}
    await store().insert_version(row)
    await _label_build(session_id, build)
    return row


def bundle_prefix(version_id: str) -> str:
    return f"versions/{version_id}/"


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", text).strip(" .") or "version"


def _copy_bundle(vid: str, items: list[Item], build: Any, meta: dict) -> dict:
    """Copy each chosen file byte for byte to versions/{vid}/files/, write the settings and a version.json, and pack
    them into one archive versions/{vid}/<name> v<number>.zip for the single download link. Blocking: run in a
    thread. Returns {"key": the archive's key, "record": {"files", "bytes", "objects"}}."""
    objects = _objects()
    prefix = bundle_prefix(vid)
    copied: list[dict] = []
    files: list[str] = []
    with tempfile.TemporaryDirectory(prefix="hexera_version_") as tmp:
        work = Path(tmp)
        packed: list[tuple[Path, str]] = []
        for item in items:
            if item.ref == "settings":
                path = work / "settings.json"
                path.write_text(json.dumps({"build": meta["build"], "settings": _settings_of(build),
                                            "facts": _facts_of(build)}, indent=2, sort_keys=True), encoding="utf-8")
                packed.append((path, "settings.json"))
                files.append(item.label)
                continue
            if item.ref == "pictures":
                n = 0
                for k, pic in enumerate(p for p in (_g(build, "pictures") or []) if _picture_key(p)):
                    src = _picture_key(pic) or ""
                    ext = Path(src).suffix or ".png"
                    arc = f"pictures/{k + 1:02d}{ext}"
                    path = work / arc
                    path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        objects.download_file(object_key=src, destination=path)
                    except Exception:  # noqa: BLE001 - one picture never stops a version
                        logger.warning("versions: picture %s was not copied", src, exc_info=True)
                        continue
                    copied.append(_upload(objects, path, prefix + "files/" + arc, src))
                    packed.append((path, arc))
                    n += 1
                if n:
                    files.append(f"{n} pictures" if n > 1 else "1 picture")
                continue
            arc = item.name or item.ref
            path = work / "files" / arc
            path.parent.mkdir(parents=True, exist_ok=True)
            objects.download_file(object_key=str(item.key), destination=path)
            copied.append(_upload(objects, path, prefix + "files/" + arc, str(item.key)))
            packed.append((path, arc))
            files.append(item.label)
        manifest = work / "version.json"
        manifest.write_text(json.dumps({**meta, "version": vid, "files": [
            {"name": c["name"], "bytes": c["bytes"], "from": c["from"]} for c in copied]}, indent=2),
            encoding="utf-8")
        archive = work / f"{_safe(meta['name'])} v{meta['number']}.zip"
        with zipfile.ZipFile(archive, "w", allowZip64=True) as z:
            z.write(manifest, "version.json", compress_type=zipfile.ZIP_DEFLATED)
            for path, arc in packed:
                packed_already = path.suffix.lower() in (".zip", ".gz", ".tgz", ".png", ".jpg", ".jpeg", ".webp")
                z.write(path, arc, compress_type=zipfile.ZIP_STORED if packed_already else zipfile.ZIP_DEFLATED)
        key = prefix + archive.name
        stored = objects.upload_file(local_path=archive, object_key=key, content_type="application/zip")
        size = int(getattr(stored, "size_bytes", 0) or archive.stat().st_size)
    return {"key": key, "record": {"files": files, "bytes": size, "objects": copied}}


def _upload(objects: Any, path: Path, key: str, source: str) -> dict:
    """Upload one copied file and check its size against the source's; a short copy is an error, never a version."""
    size = path.stat().st_size
    stored = objects.upload_file(local_path=path, object_key=key)
    got = int(getattr(stored, "size_bytes", size) or size)
    if got != size:
        raise VersionError(f"a file did not copy whole ({got} of {size} bytes); nothing was saved")
    try:
        src = objects.stat_object(object_key=source)
        if int(src.size_bytes) != size:
            raise VersionError(f"a file did not copy whole ({size} of {src.size_bytes} bytes); nothing was saved")
    except VersionError:
        raise
    except Exception:  # noqa: BLE001 - a store without stat still copied the bytes it downloaded
        pass
    return {"name": key.rsplit("/files/", 1)[-1], "key": key, "bytes": size, "from": source}


async def _label_build(session_id: str, build: int) -> None:
    """The build's version label is its newest live version's "Name v1.2" (none when every one is deleted)."""
    rows = [r for r in await store().list_versions(session_id) if int(r["build_number"]) == int(build)]
    newest = max(rows, key=lambda r: (_iso(r["created_at"]) or "", r["major"], r["minor"]), default=None)
    text = f"{newest['name']} v{number_words(newest['major'], newest['minor'])}" if newest else None
    try:
        await asyncio.to_thread(_ledger().set_version, str(session_id), int(build), text)
    except Exception:  # noqa: BLE001 - the version stands; the chip on the build is only its label
        logger.warning("versions: build #%s's version label was not set", build, exc_info=True)


async def _shaped(row: dict) -> dict:
    rows = await store().list_versions(row["session_id"])
    return shape(row, latest=row["id"] in _latest_ids(rows))


async def list_versions(session_id: str) -> list[dict]:
    """Every live version of the part, grouped by name (oldest group first), newest number first within a name."""
    rows = await store().list_versions(session_id)
    latest = _latest_ids(rows)
    first_seen: dict[str, int] = {}
    for i, r in enumerate(rows):
        first_seen.setdefault(str(r["name"]).strip().casefold(), i)
    rows.sort(key=lambda r: (first_seen[str(r["name"]).strip().casefold()], -r["major"], -r["minor"],
                             str((r.get("family") or {}).get("role") or "")))
    return [shape(r, latest=r["id"] in latest) for r in rows]


async def get_record(version_id: str) -> dict:
    """The live version's record (its session_id is how the endpoint checks the caller's tenant)."""
    row = await store().get_version(version_id)
    if row is None or row.get("deleted_at") is not None:
        raise NotFound("That version is not there. It may have been deleted.")
    return row


async def get_version(version_id: str) -> dict:
    return await _shaped(await get_record(version_id))


def _changes(old: Mapping, new: Mapping, keys: Iterable[str]) -> list[dict]:
    out = []
    for k in keys:
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        x, y = _num(a), _num(b)
        if x is not None and y is not None and math.isclose(x, y, rel_tol=1e-12, abs_tol=0.0):
            continue
        out.append({"field": k, "old": a, "new": b})
    return out


def _ordered_keys(*facts: Mapping) -> list[str]:
    seen = list(FIELDS)
    extra = sorted({k for f in facts for k in f} - set(seen))
    return [k for k in [*seen, *extra] if any(k in f for f in facts)]


async def diff(version_id: str, from_id: str | None = None) -> dict:
    """The settings and numbers that differ between two versions of a part (from their builds' facts as tagged). With
    no `from`, against the version it follows."""
    new = await get_record(version_id)
    if not from_id:
        from_id = new.get("follows_id")
        if not from_id:
            raise NotFound(f"{new['name']} v{number_words(new['major'], new['minor'])} is the first of its name; "
                           "there is no earlier version to compare with.")
    old = await store().get_version(from_id)
    if old is None or old.get("deleted_at") is not None or old["session_id"] != new["session_id"]:
        raise NotFound("The version to compare with is not there.")
    of, nf = dict(old.get("facts") or {}), dict(new.get("facts") or {})
    keys = _ordered_keys(of, nf)
    return {"from": number_words(old["major"], old["minor"]), "to": number_words(new["major"], new["minor"]),
            "settings": _changes(of, nf, [k for k in keys if is_setting(k)]),
            "numbers": _changes(of, nf, [k for k in keys if not is_setting(k)])}


#: how long a bundle link lives: long enough for a multi-GB download to finish on a slow line (a resumed download is
#: checked again, so the life must cover the whole transfer)
LINK_LIFE = timedelta(hours=6)


async def bundle_link(version_id: str) -> dict:
    """A freshly signed link to the version's archive, and its size."""
    row = await get_record(version_id)
    key = row.get("bundle_key")
    if not key:
        raise NotFound("This version has no bundle to download.")
    name = f"{_safe(row['name'])} v{number_words(row['major'], row['minor'])}.zip"
    url = await asyncio.to_thread(_objects().create_download_url, object_key=key, expires_in=LINK_LIFE,
                                  download_name=name)
    return {"url": url, "bytes": (row.get("bundle") or {}).get("bytes")}


async def delete(version_id: str) -> None:
    """Soft delete: the version leaves the list; its row, its files and its build stay."""
    row = await get_record(version_id)
    await store().soft_delete(row["id"], _now())
    await _label_build(row["session_id"], int(row["build_number"]))


# ------------------------------------------------------------------------------------------------- the mesh family
ROLES = ("coarse", "medium", "fine")


def _dims(build: Any) -> int:
    """3 for a volume mesh; 2 for a shell (surface) mesh, where h = (A / N)^(1/2)."""
    words = " ".join(str(_g(build, k) or "") for k in ("engine", "route")).casefold()
    return 2 if "shell" in words else 3


def family_targets(cells: float, ratio: float, *, base_as: str = "medium", dims: int = 3) -> list[dict]:
    """The three members' cell targets and size scales from the base build's cells and the ratio per direction:
    coarse has every size x ratio, fine every size / ratio, around the base's role."""
    if base_as not in ROLES:
        raise VersionError("the base build's role must be coarse, medium or fine")
    at = ROLES.index(base_as)
    out = []
    for i, role in enumerate(ROLES):
        steps = i - at                      # +1 = one step finer
        scale = ratio ** (-steps)           # sizes multiply by this
        out.append({"role": role, "scale": scale, "cells": int(round(cells * ratio ** (dims * steps)))})
    return out


def _keep_words(keep: Iterable[Any], facts: Mapping) -> list[str]:
    words = []
    for k in keep or []:
        k = str(k).strip()
        if not k:
            continue
        words.append(f"{label(k)} {value_words(k, facts[k])}" if k in facts else (label(k) if k in FIELDS else k))
    return words


def _family_name(name: str, rows: Iterable[dict]) -> tuple[str, int]:
    """The set's version name ("Wing family") and its number: one more than the sets of that name so far."""
    vname = f"{name} family"
    live = _live_of(rows, vname)
    return vname, 1 + max((r["major"] for r in live), default=0)


#: the keys of a mesher command that are a size in mm, and scale with the mesh (layer heights and the widths of features
#: to mesh over are the part's own: they stay)
SIZE_KEYS = {"size": ("size_mm",), "graded_size": ("near_mm", "far_mm"), "domain": ("far_cell_mm",)}
#: how many builds a family may use past its first round, to put a member right when the real counts miss the ratio
FAMILY_FIXES = 2
#: how far a measured ratio may be from the wanted one and still be called met, as a fact for Opus
RATIO_TOLERANCE = 0.05


def _with_engine(commands: list[dict], engine: str | None) -> list[dict]:
    """The commands with the engine as an `op: engine` command (the study engine reads a worker's engine from there), so
    all three members mesh with the same engine."""
    if engine and not any(c.get("op") == "engine" and c.get("engine") for c in commands):
        commands = [*commands, {"op": "engine", "engine": str(engine)}]
    return commands


def member_commands(commands: Iterable[Any], cells: int, how: str, engine: str | None = None) -> list[dict]:
    """The base build's commands with its count target (if any) replaced by this member's: the mesher scales every size
    together to reach it, while an absolute length the base set (a first-layer height) stays as it was."""
    out = _with_engine([dict(c) for c in commands or [] if isinstance(c, Mapping) and c.get("op") != "count_target"],
                       engine)
    out.append({"op": "count_target", "elements": int(cells),
                "sources": {"elements": {"from": "derived", "how": how}}})
    return out


def has_size(commands: Iterable[Any]) -> bool:
    """Whether the commands set a size or a count a family can scale."""
    return any(c.get("op") in (*SIZE_KEYS, "expression_size", "count_target") and c.get("op") != "domain"
               for c in commands or [] if isinstance(c, Mapping))


def scaled_commands(commands: Iterable[Any], scale: float, how: str, *, dims: int = 3,
                    engine: str | None = None) -> list[dict]:
    """The medium's commands with every size they set multiplied by `scale`, and nothing else changed (a first-layer
    height, a growth rate, a count through a wall stay). A count target becomes the count that scale gives."""
    out = []
    for c in commands or []:
        if not isinstance(c, Mapping) or not c.get("op"):
            continue
        c = dict(c)
        told = dict(c.get("sources") or {})
        why = {"from": "derived", "how": how}
        for k in SIZE_KEYS.get(str(c["op"]), ()):
            v = _num(c.get(k))
            if v and abs(scale - 1) > 1e-9:
                c[k], told[k] = round(v * scale, 6), why
        if c["op"] == "expression_size" and c.get("expression") and abs(scale - 1) > 1e-9:
            c["expression"], told["expression"] = f"{scale:.6g}*({c['expression']})", why
        if c["op"] == "count_target" and _num(c.get("elements")) and abs(scale - 1) > 1e-9:
            c["elements"], told["elements"] = int(round(float(c["elements"]) * scale ** -dims)), why
        if told:
            c["sources"] = told
        out.append(c)
    return _with_engine(out, engine)


async def propose_family(session_id: str, *, base_build: int | None = None, ratio: float, commands: Iterable[Any],
                         keep: Iterable[Any] = (), count: int = 3, base_as: str = "medium",
                         name: str | None = None, cells: float | None = None, shell: bool = False) -> dict:
    """Make the family study (kind "family", waiting for its card's Proceed) and return {"study", "card", "warnings"}.

    ON A FRESH PART (Areen, 18 Dec: "give me a coarse, medium and fine mesh" gets this card straight away; no mesh is
    needed first): `commands` are the plan's own for the `base_as` member and `cells` about how many cells it will have.
    Every size they set is scaled for the other two, and all three build at once.
    WITH A BUILD ALREADY DELIVERED (`base_build`): that build is the `base_as` member as it is, never built again; only
    the other two are built, from its `commands`."""
    commands = [dict(c) for c in commands or [] if isinstance(c, Mapping) and c.get("op")]
    if not commands:
        raise VersionError("give the commands the family is built from: on a fresh part your plan's own, with a size; "
                           "with a base build, that build's (look_build shows them)")
    if int(count) != 3:
        raise VersionError("a mesh family is three meshes (coarse, medium, fine); give count 3")
    r = float(ratio)
    if not math.isfinite(r) or r <= 1.0:
        raise VersionError("the refinement ratio must be above 1 (1.3 or more per direction is the usual)")
    facts: dict[str, Any] = {}
    engine = next((str(c["engine"]) for c in commands if c.get("op") == "engine" and c.get("engine")), None)
    b = None
    if base_build:
        b = await _build(session_id, base_build)
        if b is None:
            raise NotFound(f"there is no build #{int(base_build)} on this part")
        if not _delivered(b):
            raise VersionError(f"build #{int(base_build)} delivered no mesh, so it can't be a member. Leave base_build "
                               "out: the family then builds all three from the commands you give")
        facts = _facts_of(b)
        n_cells = _num(facts.get("cells"))
        if not n_cells:
            raise VersionError(f"build #{int(base_build)} has no cell count. Leave base_build out and give about how "
                               "many cells the medium mesh will have")
        dims, engine = _dims(b), engine or _g(b, "engine") or None
    else:
        n_cells = _num(cells)
        if not n_cells or n_cells <= 0:
            raise VersionError(f"give cells: about how many cells the {base_as} mesh will have with these commands "
                               "(your estimate; the card says 'about')")
        if not has_size(commands):
            raise VersionError("these commands set no size, so the three meshes would be the same: give the "
                               f"{base_as} mesh's size (or a count target) first")
        dims = 2 if shell else 3
    plan = family_targets(n_cells, r, base_as=base_as, dims=dims)
    rows = await store().list_versions(session_id)
    base_name = (str(name or "").strip() or (_name_from_label(_g(b, "version")) if b is not None else "")
                 or _latest_name(rows) or "Part")
    vname, k = _family_name(base_name, rows)
    set_name = f"{vname} v{k}"
    keep_keys = [str(x) for x in keep or [] if str(x).strip()]
    keep_words = _keep_words(keep_keys, facts)
    card_numbers = ["cells", "worst_shape"] + [x for x in keep_keys if x in FIELDS and x not in ("cells", "worst_shape")]
    plan_words = ("Coarse, medium and fine" + (f" around #{int(base_build)}" if base_build else "")
                  + f": every size \u00d7 {r:.2f} per step"
                  + (f"; kept fixed: {', '.join(keep_words)}" if keep_words else "") + ".")
    to_build = 2 if base_build else 3
    S = _studies()
    study = await asyncio.to_thread(
        S.create_study, str(session_id), kind="family", name=set_name, aim=None, limits=[],
        vary=[{"field": "cells", "from": plan[0]["cells"], "to": plan[-1]["cells"]}], worker_mode="as_set",
        plan=plan_words, budget_builds=to_build + FAMILY_FIXES, card_numbers=card_numbers,
        # the card shows every member's count before Proceed, so the fine member is not held below what it says
        user_cells=max(int(m["cells"]) for m in plan), engine=engine)
    study_id = str(_g(study, "id"))
    if base_build:
        for m in plan:
            if m["role"] == base_as:
                m["build"], m["kept"] = int(base_build), True
    sizes = [v for c in commands for k2 in SIZE_KEYS.get(str(c.get("op")), ()) if c.get("op") != "domain"
             for v in [_num(c.get(k2))] if v]
    payload = {"base_build": int(base_build) if base_build else None, "ratio": r, "keep": keep_keys,
               "keep_words": keep_words, "dims": dims, "base_as": base_as, "base_cells": n_cells, "name": base_name,
               "version_name": vname, "set_number": k, "set": set_name, "plan": plan, "card_numbers": card_numbers,
               "commands": commands, "engine": engine, "fixes": FAMILY_FIXES,
               "size_mm": max(sizes) if sizes else None}
    now = _now()
    await store().insert_proposal({"id": f"vf_{uuid.uuid4().hex}", "session_id": str(session_id), "kind": "family",
                                   "status": "proposed", "study_id": study_id,
                                   "build_number": int(base_build) if base_build else None,
                                   "payload": payload, "version_id": None, "created_at": now, "updated_at": now})
    warnings = []
    if r < G.RECOMMENDED_RATIO:
        warnings.append(f"the ratio {r:.2f} is below the 1.3 Celik et al. recommend; the GCI will be less reliable")
    fine = plan[-1]["cells"]
    if fine > 20_000_000:
        warnings.append(f"the fine mesh is about {count_words(fine)} cells, above 20 M: it needs the user's own words")
    return {"study": study_id, "card": family_card_proposed(study_id, payload), "warnings": warnings}


def _name_from_label(text: Any) -> str:
    """"Wing v1.2" -> "Wing"."""
    m = re.match(r"^(.*?)\s+v\d+\.\d+$", str(text or "").strip())
    return m.group(1).strip() if m else ""


def _latest_name(rows: list[dict]) -> str:
    live = [r for r in rows if r.get("deleted_at") is None and not r.get("family")]
    return str(max(live, key=lambda r: _iso(r["created_at"]) or "")["name"]) if live else ""


def family_card_proposed(study_id: str, pay: Mapping) -> dict:
    """THE FAMILY CARD before its Proceed: one row per mesh with its size and about how many cells (an estimate: the
    finished card has the real ones), the ratio, what stays fixed, how many builds one press covers."""
    rows = []
    for m in pay["plan"]:
        if m.get("kept"):
            rows.append([m["role"].capitalize(), f"build #{m['build']}, as it is · {count_words(m['cells'])} cells"])
            continue
        size = pay.get("size_mm") if pay.get("base_build") is None else None
        how = (f"{size * m['scale']:.3g} mm" if size else f"every size \u00d7 {m['scale']:.2f}")
        rows.append([m["role"].capitalize(), f"{how} · about {count_words(m['cells'])} cells"])
    rows.append(["Ratio", f"{pay['ratio']:.2f} per direction"])
    if pay.get("keep_words"):
        rows.append(["Kept fixed", " · ".join(pay["keep_words"])])
    n = sum(1 for m in pay["plan"] if not m.get("kept"))
    rows.append(["Builds", f"{n} at once" + (f", and up to {pay['fixes']} more if the real counts miss the ratio"
                                              if pay.get("fixes") else "")])
    rows.append(["Saved as", pay["set"]])
    return {"kind": "family", "ref": study_id, "title": f"Mesh family · {pay['name']}", "rows": rows, "more": 0,
            "buttons": ["proceed"]}


def _family_brief(pay: Mapping, m: Mapping, scale: float, cells: int, why: str = "") -> dict:
    """One member's brief: the same settings as every member, with its own size scale and nothing else changed."""
    note = (f"Mesh family, {m['role']}: {why or f'every size x {scale:.4f}'} (about {count_words(cells)} cells)."
            + (f" Keep fixed: {', '.join(pay['keep_words'])}." if pay.get("keep_words") else "")
            + " Change nothing else.")
    if pay.get("base_build"):
        how = (f"mesh family, {m['role']}: build #{pay['base_build']} had {int(pay['base_cells'])} cells; every size "
               f"\u00d7 {scale:.4f} gives about {cells}")
        commands = member_commands(pay["commands"], cells, how, engine=pay.get("engine"))
    else:
        how = f"mesh family, {m['role']}: the {pay['base_as']} mesh's size x {scale:.4f}"
        commands = scaled_commands(pay["commands"], scale, how, dims=int(pay.get("dims") or 3), engine=pay.get("engine"))
    return {"commands": commands, "mode": "as_set", "report": pay["card_numbers"], "parent": pay.get("base_build"),
            "rework_of": None, "note": note}


async def _family_of(session_id: str, study_id: str) -> dict:
    found = [p for p in await store().find_proposals(study_id=str(study_id), kind="family")
             if p["session_id"] == str(session_id)]
    if not found:
        raise NotFound("there is no such mesh family on this part")
    return found[-1]


async def start_family(session_id: str, study_id: str) -> dict:
    """THE PRESS OF ITS CARD'S PROCEED: one round, every member that is not already built, all at once. Returns
    {"round", "builds"}."""
    p = await _family_of(session_id, study_id)
    if p["status"] != "proposed":
        raise VersionError("that mesh family has already started")
    pay = dict(p["payload"])
    todo = [m for m in pay["plan"] if not m.get("kept")]
    briefs = [_family_brief(pay, m, float(m["scale"]), int(m["cells"])) for m in todo]
    rnd = await asyncio.to_thread(_studies().start_round, str(study_id),
                                  why=("Coarse, medium and fine, " if len(todo) == 3 else
                                       " and ".join(m["role"] for m in todo).capitalize()
                                       + f" around #{pay['base_build']}, ")
                                  + f"ratio {pay['ratio']:.2f} per direction.", briefs=briefs)
    for m, w in zip(todo, list(_g(rnd, "workers") or []), strict=False):
        m["build"] = _g(w, "build")
    await store().update_proposal(p["id"], status="started", payload=pay, updated_at=_now())
    return {"round": _g(rnd, "n"), "builds": {m["role"]: m.get("build") for m in pay["plan"]},
            "started": [m["build"] for m in todo if m.get("build") is not None]}


async def _members(session_id: str, pay: Mapping) -> list[dict]:
    """Each member with the build that stands for it: its newest delivered one, else its newest."""
    out = []
    for m in pay["plan"]:
        tries = [n for n in (m.get("build"), *reversed(m.get("earlier") or [])) if n]
        built = [(n, await _build(session_id, n)) for n in tries]
        n, b = next(((n, b) for n, b in built if b is not None and _delivered(b)), built[0] if built else (None, None))
        out.append({"role": m["role"], "build": n, "build_obj": b})
    return out


async def family_facts(study_id: str) -> str:
    """WHAT THE FAMILY'S BUILDS CAME TO, for Opus when a round ends: every member's real cells, the real ratios against
    the wanted one, and what can be done inside the family. "" when this study is no started family."""
    found = [p for p in await store().find_proposals(study_id=str(study_id), kind="family") if p["status"] == "started"]
    if not found:
        return ""
    p = found[-1]
    pay, dims = p["payload"], int(p["payload"].get("dims") or 3)
    table = family_table(await _members(p["session_id"], pay), dims)
    lines = [f"MESH FAMILY “{pay['set']}”: the wanted ratio is {pay['ratio']:.2f} per direction."]
    for m, want in zip(table["members"], pay["plan"], strict=True):
        lines.append(f"  {m['role']}: " + (f"#{m['build']}, {count_words(m['cells'])} cells"
                                             f" (about {count_words(want['cells'])} on the card)" if m["delivered"] and m["cells"]
                                             else f"#{m['build']} delivered no mesh" if m["build"] else "not built"))
    off = []
    for pair, r in zip(("coarse to medium", "medium to fine"), table["ratios"], strict=True):
        if r is None:
            off.append(pair)
            lines.append(f"  {pair}: no ratio, a mesh is missing")
        else:
            miss = abs(r - float(pay["ratio"])) > RATIO_TOLERANCE
            off += [pair] if miss else []
            lines.append(f"  {pair}: {r:.2f} per direction" + (" (misses the wanted ratio)" if miss else ""))
    lines.append("Say so in one line and put it right inside this family with fix_family: the member's size is scaled "
                 "from its real count. Never ask the user to start over." if off else
                 "The ratio is met. End the family with end_study (no best): its three meshes are then saved together "
                 "and the card shows the table.")
    return "\n".join(lines)


async def family_fix_briefs(session_id: str, study_id: str, roles: Iterable[str]) -> tuple[list[dict], list[str]]:
    """The builds that put members right inside a running family: each one's size scale from its own real cell count to
    the count the wanted ratio asks of it, around the medium's real count (or the nearest built member's). (briefs,
    roles)."""
    p = await _family_of(session_id, study_id)
    if p["status"] != "started":
        raise VersionError("that mesh family has not started, or its set is saved already")
    pay = dict(p["payload"])
    dims, r = int(pay.get("dims") or 3), float(pay["ratio"])
    want = [x for x in dict.fromkeys(str(x) for x in roles or []) if x in ROLES]
    if not want:
        raise VersionError("name the meshes to put right: coarse, medium or fine")
    kept = [m["role"] for m in pay["plan"] if m.get("kept") and m["role"] in want]
    if kept:
        raise VersionError(f"the {kept[0]} mesh is build #{pay['base_build']} as it is; scale the others to it")
    real = {m["role"]: _num(_facts_of(m["build_obj"]).get("cells")) for m in await _members(session_id, pay)
            if m["build_obj"] is not None and _delivered(m["build_obj"])}
    fixed = [x for x in ("medium", "coarse", "fine") if real.get(x) and x not in want]
    if not fixed:
        raise VersionError("no other mesh of this family is built, so there is nothing to scale to: name fewer meshes")
    ref = fixed[0]
    briefs = []
    for role in want:
        m = next(x for x in pay["plan"] if x["role"] == role)
        cells = int(round(real[ref] * r ** (dims * (ROLES.index(role) - ROLES.index(ref)))))
        now_scale = float(m.get("scale_now") or m["scale"])
        scale = now_scale * (real[role] / cells) ** (1.0 / dims) if real.get(role) else now_scale
        m["next_scale"] = scale
        briefs.append(_family_brief(pay, m, scale, cells,
                                    why=f"its size scaled again so it has ratio {r:.2f} to the {ref} mesh"))
    await store().update_proposal(p["id"], payload=pay, updated_at=_now())
    return briefs, want


async def family_fix_started(session_id: str, study_id: str, roles: Iterable[str], builds: Iterable[int]) -> None:
    """The new build of each member that was put right now stands for it (the one before stays as its earlier try)."""
    p = await _family_of(session_id, study_id)
    pay = dict(p["payload"])
    for role, n in zip(roles, builds, strict=False):
        m = next(x for x in pay["plan"] if x["role"] == role)
        if m.get("build"):
            m["earlier"] = [*(m.get("earlier") or []), m["build"]]
        m["build"], m["scale_now"] = int(n), m.pop("next_scale", None) or m["scale"]
    await store().update_proposal(p["id"], payload=pay, updated_at=_now())


def _h(facts: Mapping, dims: int) -> float | None:
    cells = _num(facts.get("cells"))
    for k in _VOLUME_KEYS:
        v = _num(facts.get(k))
        if v and cells:
            return G.cell_size(cells=cells, volume=v, area=v, dims=dims)
    return None


async def finish_family(study_id: str) -> dict | None:
    """When the family's study ends: save each delivered member as a version of the set, and return the family card
    with the real numbers (None when this study is not a started family)."""
    found = [p for p in await store().find_proposals(study_id=str(study_id), kind="family")
             if p["status"] == "started"]
    if not found:
        return None
    p = found[-1]
    pay = dict(p["payload"])
    sid = p["session_id"]
    members = []
    saved: list[str] = []
    for member in await _members(sid, pay):
        role, n, b = member["role"], member["build"], member["build_obj"]
        if b is not None and _delivered(b):
            numbers, _missing = _key_numbers(b, pay["card_numbers"])
            refs = [i.ref for i in await available_items(b)]
            try:
                row = await _write_version(sid, name=pay["version_name"], major=int(pay["set_number"]), minor=0,
                                           build=int(n), note=f"{role.capitalize()} of {pay['set']} "
                                                              f"(ratio {pay['ratio']:.2f}).",
                                           item_refs=refs, key_numbers=numbers,
                                           family={"role": role, "set": pay["set"]}, study_id=str(study_id),
                                           proposal_id=p["id"])
                member["version"] = row["id"]
                saved.append(role)
            except Exception as e:  # noqa: BLE001 - one member's copy never loses the others
                logger.warning("versions: family %s member %s was not saved", pay["set"], role, exc_info=True)
                member["error"] = str(e) if isinstance(e, VersionError) else "its files could not be copied"
        members.append(member)
    await store().update_proposal(p["id"], status="done", updated_at=_now(),
                                  payload={**pay, "saved": saved})
    return family_card_done(str(study_id), pay, members)


def family_table(members: list[dict], dims: int) -> dict:
    """Cells, h and worst shape per member from the record, and the ratios between neighbours (h from the meshed
    volume when it is measured, else the ratios from the cells alone)."""
    rows = []
    for m in members:
        facts = _facts_of(m.get("build_obj")) if m.get("build_obj") is not None else {}
        rows.append({"role": m["role"], "build": m.get("build"), "cells": _num(facts.get("cells")),
                     "h_mm": _h(facts, dims), "worst_shape": _num(facts.get("worst_shape")),
                     "delivered": m.get("build_obj") is not None and _delivered(m["build_obj"])})
    ratios = []
    for a, b in zip(rows, rows[1:], strict=False):   # coarse -> medium, medium -> fine
        if a["cells"] and b["cells"]:
            ratios.append((b["cells"] / a["cells"]) ** (1.0 / dims))
        else:
            ratios.append(None)
    return {"members": rows, "ratios": ratios}


def family_card_done(study_id: str, pay: Mapping, members: list[dict]) -> dict:
    table = family_table(members, int(pay.get("dims") or 3))
    rows = []
    for m in table["members"]:
        if not m["delivered"]:
            rows.append([m["role"].capitalize(), f"build #{m['build']} was not delivered" if m["build"]
                         else "not built"])
            continue
        bits = [f"#{m['build']}"]
        if m["cells"]:
            bits.append(f"{count_words(m['cells'])} cells")
        if m["h_mm"]:
            bits.append(f"h {m['h_mm']:.3g} mm")
        if m["worst_shape"] is not None:
            bits.append(f"worst shape {value_words('worst_shape', m['worst_shape'])}")
        rows.append([m["role"].capitalize(), " · ".join(bits)])
    measured = [r for r in table["ratios"] if r]
    if measured:
        rows.append(["Ratio", " · ".join(f"{r:.2f}" for r in measured)])
    saved = sum(1 for m in members if m.get("version"))
    rows.append(["Saved as", pay["set"] if saved == 3 else f"{pay['set']} ({saved} of 3)"])
    return {"kind": "family", "ref": study_id, "title": f"Mesh family · {pay['name']}", "rows": rows, "more": 0,
            "buttons": []}


# ------------------------------------------------------------------------------------- the version at a study's end
async def study_ended(study_id: str) -> list[tuple[str, dict]]:
    """A study ended or stopped. A family saves its set; any other study with a best build gets a version offer, unless
    the lead proposed one for that build during the study. A stopped study's offer is sent now; an ended one waits for
    the lead's turn to end (the lead usually proposes its own as it ends the study). Returns (session_id, card) pairs
    to send now."""
    S = _studies()
    st = await asyncio.to_thread(S.get_study, str(study_id))
    if st is None:
        return []
    kind = str(_g(st, "kind") or "study")
    if kind == "family":
        fam = await store().find_proposals(study_id=str(study_id), kind="family")
        card = await finish_family(str(study_id))
        return [(fam[-1]["session_id"], card)] if card is not None and fam else []
    sid = await _study_session(S, str(study_id), st)
    best = _plain(_g(st, "best")) or {}
    n = best.get("build") if isinstance(best, Mapping) else None
    if not n or not sid:
        return []
    if await _proposed_for(sid, int(n), since=_g(st, "started_at")):
        return []
    if await store().find_proposals(study_id=str(study_id), kind="offer"):
        return []
    now = _now()
    oid = f"vo_{uuid.uuid4().hex}"
    await store().insert_proposal({"id": oid, "session_id": sid, "kind": "offer", "status": "pending",
                                   "study_id": str(study_id), "build_number": int(n),
                                   "payload": {"why": str(best.get("why") or ""), "name": str(_g(st, "name") or ""),
                                               "card_numbers": list(_g(st, "card_numbers") or [])},
                                   "version_id": None, "created_at": now, "updated_at": now})
    if str(_g(st, "status") or "") == "stopped":
        return await flush_offers(sid)
    return []


async def _study_session(S: Any, study_id: str, st: Any) -> str:
    """The part a study belongs to: the contract's Study does not carry it, the study engine's record does."""
    sid = _g(st, "session_id")
    if not sid and hasattr(S, "study_record"):
        rec = await asyncio.to_thread(S.study_record, study_id)
        sid = _g(rec, "session_id")
    return str(sid or "")


async def _proposed_for(session_id: str, build: int, *, since: Any = None) -> bool:
    cutoff = since if isinstance(since, datetime) else _parse_time(since)
    for p in await store().find_proposals(session_id=str(session_id), kind="version"):
        if int(p.get("build_number") or 0) != int(build):
            continue
        at = p["created_at"]
        if cutoff is None or (isinstance(at, datetime) and at >= cutoff):
            return True
    return False


def _parse_time(text: Any) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


async def flush_offers(session_id: str) -> list[tuple[str, dict]]:
    """The pending study-end offers of this part become version cards, unless the lead proposed one for the same build
    after the offer was noted. Defaults, as facts Opus or the user may change before Proceed: the part's newest version
    name (else the study's name), the next number of that name, the study's own why as the note, every file the build
    delivered, and the study's card numbers."""
    out: list[tuple[str, dict]] = []
    for o in await store().find_proposals(session_id=str(session_id), kind="offer", status="pending"):
        n = int(o["build_number"])
        if await _proposed_for(session_id, n, since=o["created_at"]):
            await store().update_proposal(o["id"], status="skipped", updated_at=_now())
            continue
        pay = o["payload"] or {}
        rows = await store().list_versions(session_id)
        name = _latest_name(rows) or str(pay.get("name") or "") or "Part"
        try:
            got = await propose(session_id, name=name, build=n, number=next_minor(rows, name),
                                note=str(pay.get("why") or ""), bundle=["all"],
                                key_numbers=pay.get("card_numbers") or [], study_id=o.get("study_id"))
        except VersionError:
            logger.warning("versions: the study-end offer for build #%s was not made", n, exc_info=True)
            await store().update_proposal(o["id"], status="skipped", updated_at=_now())
            continue
        await store().update_proposal(o["id"], status="offered", version_id=got["proposal"], updated_at=_now())
        out.append((str(session_id), got["card"]))
    return out


__all__ = ["FIELDS", "LINK_LIFE", "PROPOSALS", "ROLES", "VERSIONS", "Item", "MemoryStore", "NotFound", "SqlStore",
           "VersionError", "available_items", "bundle_link", "bundle_prefix", "count_words", "delete", "diff",
           "family_facts", "family_fix_briefs", "family_fix_started", "family_table", "family_targets", "finish_family", "flush_offers", "get_record", "get_version",
           "list_versions", "make", "next_minor", "parse_number", "propose", "propose_family", "shape",
           "start_family", "store", "study_ended", "value_words", "version_card"]
