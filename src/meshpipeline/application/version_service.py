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
#: how many builds a family may use past its first round: one more per level (Areen, 19 Dec: every build looks and fixes,
#: and the same fix goes on every level) - to give a level the family's shared fix, or to put a step right when the
#: real counts miss the ratio, or both in one build
FAMILY_FIXES = 3
#: what a family's workers do: look and fix (the default), or build once untouched when the user's own words ask
FAMILY_MODES = ("fix", "as_set")
#: THE COUNT PROBE (application/family_probe.probe, installed where the meshers run; None: the levels are sized by the
#: ratio alone, as before)
_count_probe: Any = None


def use_count_probe(probe: Any) -> Any:
    """Install the family's count probe (the queue's adapter: application/family_probe.probe; tests: a fake). Returns
    the one it replaces."""
    global _count_probe
    old, _count_probe = _count_probe, probe
    return old


def probed_plan(session_id: str, commands: list[dict], ratio: float, cells: float, *, base_as: str,
                engine: str | None) -> tuple[list[dict] | None, dict | None, str]:
    """ROUND 1 HITS THE RATIO (integration, 19 Dec: families spent their spare builds evening out steps - a 30 mm block
    came out 1.23 / 1.18 for 1.3 - because a real part's count grows slower than size^-3): two quick test meshes of the
    plan's own commands (on a small part the fine and coarse levels themselves, at most family_probe.PROBE_CELLS
    cells) give how this part's count grows; each level's size is then set so the count steps by ratio^3. (plan, fit, words), or (None, None, words) when the probe could not run - the family
    then keeps the ratio-only plan, and the words say so. Never raises."""
    from meshpipeline.application import family_probe as FP
    if _count_probe is None:
        return None, None, ""

    fit, why = count_test(session_id, commands, ratio, cells, base_as=base_as, engine=engine)
    if fit is not None:
        try:
            plan = FP.level_plan(fit, float(ratio), ROLES, ROLES.index(base_as))
        except FP.ProbeFailed as e:
            fit, why = None, str(e)
    if fit is None:
        return None, None, (f"The count test did not work ({why}), so the levels are sized by the ratio alone: a step "
                            "may come out uneven, and a spare build evens it.")
    sizes = ", ".join(f"{m['role']} \u00d7 {m['scale']:.3f}" for m in plan)
    return plan, fit, f"{_test_words(fit)}, so the levels are sized {sizes} to step {float(ratio):.2f} each."


def count_test(session_id: str, commands: list[dict], ratio: float, cells: float, *, base_as: str = "medium",
               engine: str | None, at: tuple[float, float] | None = None) -> tuple[dict | None, str]:
    """The probe on these commands (every size scaled together, the mesher's automatic sizes with them): (its fit with
    the two test meshes kept under "points", "") or (None, the plain reason). Never raises."""
    from meshpipeline.application import family_probe as FP
    if _count_probe is None:
        return None, "no mesher here to run the test meshes"

    def scaled(k: float) -> list[dict]:
        how = f"mesh family count test: the {base_as} mesh's size x {k:.4f}"
        return level_scaled(scaled_commands(commands, k, how, dims=3, engine=engine), k, how, dims=3, engine=engine)
    try:
        points = _count_probe(str(session_id), scaled, ratio=float(ratio), guess=float(cells), engine=engine,
                              levels=len(ROLES), **({"at": at} if at else {}))
        return {**FP.fit(points), "points": [list(x) for x in sorted(points)]}, ""
    except FP.ProbeFailed as why:
        return None, str(why)
    except Exception as exc:  # noqa: BLE001 - the family keeps its plan, said
        logger.warning("family count probe failed", exc_info=True)
        return None, type(exc).__name__


def _test_words(fit: Mapping) -> str:
    from meshpipeline.application import family_probe as FP
    (k1, n1), (k2, n2) = fit["points"]
    return (f"Count test: two test meshes ({int(n1):,} cells at every size \u00d7 {k1:.3f}, {int(n2):,} at "
            f"\u00d7 {k2:.3f}) show this part's count grows as size^-{FP.exponent(fit, 1.0):.2f}")
#: the ops a worker's fix is made of that never go on another level: its own count, its engine, a rework of its own mesh
_NOT_SHARED = ("count_target", "engine", "rework")
#: what a family worker is told about fixing (each level's worker is one of three, building at the same time)
FAMILY_FIX_RULE = ("This is one level of a mesh family: every level gets the SAME fix, so the levels stay comparable. "
                   "Look at your mesh and fix its bad spots, but only with commands that rebuild from the CAD and can "
                   "go on every level: a local size at a face, edge or spot (set as this level's own size), "
                   "set_optimise, set_growth, set_graded_size, set_mesh_faces_as_one. Never rework_region here: it "
                   "changes only this level's own mesh. Use the simplest fix that lifts the elements over the floor, "
                   "and say in your report which commands you added and what is left.")
#: how far a measured ratio may be from the wanted one and still be called met, as a fact for Opus
RATIO_TOLERANCE = 0.05


def level_band(ratio: float) -> float:
    """How far one family level's count may move from its plan: its share of the ratio's tolerance. A step is
    (cells ratio)^(1/3), so a count off by x moves its step by about ratio * x / 3; a step's two levels are built apart and
    may move opposite ways, so each gets half: x = 3 * RATIO_TOLERANCE / (2 * ratio) (5.8 % at 1.3, 3.75 % at 2)."""
    return 3.0 * RATIO_TOLERANCE / (2.0 * float(ratio))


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
                         name: str | None = None, cells: float | None = None, shell: bool = False,
                         mode: str = "fix") -> dict:
    """Make the family study (kind "family", waiting for its card's Proceed) and return {"study", "card", "warnings"}.

    ON A FRESH PART (Areen, 18 Dec: "give me a coarse, medium and fine mesh" gets this card straight away; no mesh is
    needed first): `commands` are the plan's own for the `base_as` member and `cells` about how many cells it will have.
    Every size they set is scaled for the other two, and all three build at once.
    WITH A BUILD ALREADY DELIVERED (`base_build`): that build is the `base_as` member as it is, never built again; only
    the other two are built, from its `commands`.
    EVERY LEVEL LOOKS AND FIXES (Areen, 19 Dec): `mode` "fix" (the default) has each level's worker fix its bad spots
    with commands every level can take, and the same fix then goes on every level; "as_set" (built once, bad spots
    left) only when the user's own words asked for it (the tool checks them)."""
    if mode not in FAMILY_MODES:
        raise VersionError("a family's mode is fix (the default) or as_set (only when the user asked for untouched "
                           "meshes)")
    from meshpipeline.application import build_commands as BC
    commands, bad = BC.as_commands(commands or [])
    if bad:
        raise VersionError(BC.not_read(bad))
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
    count_fit, probe_words = None, ""
    if not base_build and dims == 3 and (engine or "gmsh") == "gmsh":
        # (a base build's members are sized by a count target around its real count: no probe)
        probed, count_fit, probe_words = await asyncio.to_thread(probed_plan, str(session_id), commands, r, n_cells,
                                                                 base_as=base_as, engine=engine)
        if probed:
            plan = probed
            n_cells = next(m["cells"] for m in plan if m["role"] == base_as)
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
        vary=[{"field": "cells", "from": plan[0]["cells"], "to": plan[-1]["cells"]}], worker_mode=mode,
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
               "commands": commands, "engine": engine, "fixes": FAMILY_FIXES, "mode": mode, "shared_fix": [],
               "size_mm": max(sizes) if sizes else None, "count_fit": count_fit, "probe_words": probe_words}
    now = _now()
    await store().insert_proposal({"id": f"vf_{uuid.uuid4().hex}", "session_id": str(session_id), "kind": "family",
                                   "status": "proposed", "study_id": study_id,
                                   "build_number": int(base_build) if base_build else None,
                                   "payload": payload, "version_id": None, "created_at": now, "updated_at": now})
    warnings = [probe_words] if probe_words and not count_fit else []
    if r < G.RECOMMENDED_RATIO:
        warnings.append(f"the ratio {r:.2f} is below the 1.3 Celik et al. recommend; the GCI will be less reliable")
    fine = plan[-1]["cells"]
    if fine > 20_000_000:
        warnings.append(f"the fine mesh is about {count_words(fine)} cells, above 20 M: it needs the user's own words")
    return {"study": study_id, "card": family_card_proposed(study_id, payload), "warnings": warnings,
            "budget_words": family_budget_words(payload), "spare": FAMILY_FIXES, "mode": mode,
            **({"count_test": probe_words} if count_fit else {})}


def family_budget_words(pay: Mapping) -> str:
    """THE FAMILY'S BUDGET IN WORDS, for the card and Opus's message: the meshes of the first round and the builds past
    it, and what those are for."""
    n = sum(1 for m in pay["plan"] if not m.get("kept"))
    head = f"{n} meshes at once" if n != 1 else "1 mesh"
    fixes = int(pay.get("fixes") or 0)
    if not fixes:
        return head
    if pay.get("mode") == "as_set":
        return f"{head}, plus up to {fixes} more builds if the steps come out uneven"
    return (f"{head}, each looked at and its bad spots fixed, plus up to {fixes} more builds (one per level) to put "
            "the same fix on every level or even out a step")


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
    rows.append(["Builds", family_budget_words(pay)])
    rows.append(["Bad spots", "As you asked: each mesh built once, bad spots stay as they are"
                 if pay.get("mode") == "as_set" else "Each mesh looked at and fixed, the same fix on every level"])
    rows.append(["Saved as", pay["set"]])
    return {"kind": "family", "ref": study_id, "title": f"Mesh family · {pay['name']}", "rows": rows, "more": 0,
            "buttons": ["proceed"]}


def level_scaled(commands: list[dict], scale: float, how: str, *, dims: int = 3, engine: str | None = None) -> list[dict]:
    """A level's commands with its scale for the mesher's automatic sizes too (19 Dec lab plate: the gmsh route sizes a
    face from its own wall and curvature, the same mm on every level, so the coarse level - whose base size was above
    them - was refined where the medium was not and came out with more cells). One automatic-refinement command, on
    everywhere as it is by default, carries the scale; the gmsh FEA sizer divides its counts by it. Not for a shell (its
    route takes no set_* commands) nor for another engine (it reads the command its own way)."""
    if abs(float(scale) - 1.0) <= 1e-9 or dims != 3 or (engine or "gmsh") != "gmsh" \
            or any(c.get("level_scale") for c in commands):
        return commands
    return [{"op": "auto_refinement", "on": True, "where": ["all"], "level_scale": round(float(scale), 6),
             "sources": {"level_scale": {"from": "derived", "how": how}}}, *commands]


def _family_brief(pay: Mapping, m: Mapping, scale: float, cells: int, why: str = "") -> dict:
    """One member's brief: the same settings as every member, the family's shared fix (when there is one) on top, with
    its own size scale and nothing else changed."""
    fix = [dict(c) for c in pay.get("shared_fix") or []]
    as_set = pay.get("mode") == "as_set"
    note = (f"Mesh family, {m['role']}: {why or f'every size x {scale:.4f}'} (about {count_words(cells)} cells)."
            + (f" Keep fixed: {', '.join(pay['keep_words'])}." if pay.get("keep_words") else ""))
    if as_set:
        note += " Change nothing else."
    else:
        if fix:
            note += (" The family's shared fix is already in your commands (" + fix_words(fix) + "): every level has "
                     "it. Fix more only where a bad spot is still left, and the same way: what you add goes on the "
                     "other levels too.")
        note += " " + FAMILY_FIX_RULE
    if pay.get("base_build"):
        how = (f"mesh family, {m['role']}: build #{pay['base_build']} had {int(pay['base_cells'])} cells; every size "
               f"\u00d7 {scale:.4f} gives about {cells}")
        # (a count target scales every size the commands set, a fix's local sizes too: the fix goes on as it is)
        commands = member_commands(with_fix(pay["commands"], fix), cells, how, engine=pay.get("engine"))
    else:
        how = f"mesh family, {m['role']}: the {pay['base_as']} mesh's size x {scale:.4f}"
        commands = scaled_commands(with_fix(pay["commands"], fix), scale, how, dims=int(pay.get("dims") or 3),
                                   engine=pay.get("engine"))
    commands = level_scaled(commands, scale, how, dims=int(pay.get("dims") or 3), engine=pay.get("engine"))
    if not as_set and not m.get("kept"):
        note += (f" This level's count sets the family's step: keep it within {level_band(pay['ratio']):.1%} "
                 f"of about {count_words(cells)} cells. A fix that needs more cells than that is not kept here: say it "
                 "in your report, and the lead puts it on every level.")
    return {"commands": commands, "mode": "as_set" if as_set else "fix", "report": pay["card_numbers"],
            "parent": pay.get("base_build"), "rework_of": None, "note": note,
            **({"family_cells": int(cells), "family_band": round(level_band(pay["ratio"]), 4)}
               if not as_set and not m.get("kept") else {})}


# ------------------------------------------------------------------------- the same fix on every level of a family
def _what(c: Mapping) -> dict:
    """A command as what it builds: its id, sources, note and warnings do not change the mesh."""
    return {k: v for k, v in dict(c).items() if k not in ("id", "sources", "note", "warnings")}


#: the fields of a command that name its places (mesh_faces_as_one names its faces, not a where)
_PLACES = ("where", "faces", "parts", "edges")


def _key(c: Mapping) -> str:
    """Which setting a command is: the same op on the same places is the same setting (a later one wins). Two merges of
    different faces are two settings (lab run 19 Dec: F9+F10 and F11+F12 read as one, and the family's fix lost one)."""
    places = [sorted(map(str, v)) if isinstance(v, list) and k != "where" else v
              for k in _PLACES for v in [c.get(k)]]
    return json.dumps([c.get("op"), *places], sort_keys=True, default=str)


def _rounded(c: Mapping) -> str:
    # (a number is a number: 3 and 3.0 are the same size - 19 Dec lab block, the medium's face size 3 and the coarse's
    # 3.89019 / 1.29673 = 3.0 read as two fixes, so every level carried the shared fix and two were said to lack it)
    def r(v: Any) -> Any:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(f"{float(v):.4g}")
        if isinstance(v, Mapping):
            return {k: r(x) for k, x in v.items()}
        if isinstance(v, list):
            return [r(x) for x in v]
        return v
    return json.dumps(r(_what(c)), sort_keys=True, default=str)


def with_fix(commands: Iterable[Any], fix: Iterable[Any]) -> list[dict]:
    """The commands with the fix on top: a fix command replaces the command of the same setting, else is added."""
    fix = [_what(c) for c in fix or [] if isinstance(c, Mapping) and c.get("op")]
    keys = {_key(c) for c in fix}
    return [dict(c) for c in commands or [] if isinstance(c, Mapping) and _key(c) not in keys] + fix


def level_fix(brief_commands: Iterable[Any], delivered: Iterable[Any], scale: float = 1.0) -> dict:
    """WHAT ONE LEVEL'S WORKER ADDED to the commands its brief set: {"fix": [commands, every size divided by the level's
    scale, so they read as the family's own], "own_rework": True when it reworked spots of its own mesh (that never goes
    on another level)}. A command the brief set and the worker kept is no fix."""
    given = {_key(c): _rounded(c) for c in brief_commands or [] if isinstance(c, Mapping) and c.get("op")}
    last: dict[str, dict] = {}
    for c in delivered or []:
        if isinstance(c, Mapping) and c.get("op"):
            last[_key(c)] = _what(c)
    fix, rework = [], False
    for k, c in last.items():
        if c.get("op") == "rework":
            rework = True
            continue
        if c.get("op") in _NOT_SHARED or given.get(k) == _rounded(c) or c.get("level_scale"):
            continue
        if abs(float(scale) - 1.0) > 1e-9:
            c = scaled_commands([c], 1.0 / float(scale), "")[0]
            c.pop("sources", None)
            c = _what(c)
        fix.append(c)
    return {"fix": sorted(fix, key=_key), "own_rework": rework}


def shared_fix(levels: list[list[dict]], before: Iterable[Any] = (), dropped: Iterable[str] = ()) -> list[dict]:
    """THE FAMILY'S ONE FIX: every setting any level's worker added (and the shared fix so far). Where two levels set
    the same thing differently, a size takes the smaller (the safer for the elements it fixes) and anything else the
    finer level's (levels come coarse to fine). `dropped`: the settings the lead took out (fix_family remove, by
    _key) - no level's fix brings them back."""
    gone = set(dropped or ())
    out: dict[str, dict] = {_key(c): _what(c) for c in before or []
                            if isinstance(c, Mapping) and c.get("op") and _key(c) not in gone}
    for fix in levels:
        for c in fix:
            k = _key(c)
            if k in gone:
                continue
            had = out.get(k)
            if had is not None and str(c.get("op")) in SIZE_KEYS:
                sizes = [(_num(had.get(f)), _num(c.get(f))) for f in SIZE_KEYS[str(c["op"])]]
                if all(a is not None and b is not None and a <= b for a, b in sizes):
                    continue
            out[k] = dict(c)
    return sorted(out.values(), key=_key)


def _removed(remove: Iterable[Any], have: list[Mapping]) -> set[str]:
    """The keys of the settings `remove` names (op and places; a size need not match), each one that is in `have`.
    A name that matches none is refused with what the shared fix holds."""
    keys = {_key(c): c for c in have if isinstance(c, Mapping) and c.get("op")}
    out = set()
    for c in remove or []:
        k = _key(c) if isinstance(c, Mapping) else None
        if k not in keys:
            raise VersionError(f"nothing in the family's fix is {fix_words([c]) if isinstance(c, Mapping) else c!r}; "
                               f"it holds: {fix_words(list(keys.values()))}. Name a setting by its op and places")
        out.add(k)
    return out


def fix_words(fix: Iterable[Any]) -> str:
    """A fix in a few words for Opus: each command's op, numbers and places ("size 0.8 mm at F12 · optimise netgen")."""
    out = []
    for c in fix or []:
        c = dict(c)
        op = str(c.pop("op", "") or "")
        where = c.pop("where", None) or c.pop("faces", None)
        nums = ", ".join((f"{v:g}" if k.removesuffix("_mm") == op else f"{k.removesuffix('_mm')} {v:g}")
                         + (" mm" if k.endswith("_mm") else "") for k, v in c.items()
                         if isinstance(v, int | float) and not isinstance(v, bool))
        words = " ".join(str(v) for k, v in c.items() if isinstance(v, str))
        place = ", ".join(_place_words(w) for w in where) if isinstance(where, list) else str(where or "")
        out.append(" ".join(x for x in (op.replace("_", " "), words, nums,
                                         f"at {place}" if place and place not in ("all", "None") else "") if x))
    return " · ".join(out) or "none"


def _place_words(w: Any) -> str:
    if isinstance(w, Mapping) and isinstance(w.get("sphere"), list) and len(w["sphere"]) == 4:
        x, y, z, r = w["sphere"]
        return f"within {r:g} mm of ({x:g}, {y:g}, {z:g})"
    return str(w)


#: what each fix command is called on the card (the user never sees face or edge ids)
_FIX_CARD = {"mesh_faces_as_one": ("faces meshed as one", "places"), "optimise": ("a shape pass", ""),
             "size": ("a finer size", "places"), "growth": ("growth", ""), "graded_size": ("a graded size", "places"),
             "small_features": ("small features merged", "")}


def fix_card_words(fix: Iterable[Any]) -> str:
    """The family's shared fix on its card, in plain words and no ids: "faces meshed as one at 2 places · a shape
    pass · a finer size of 0.039 mm at 2 places"."""
    groups: dict[str, list[dict]] = {}
    for c in fix or []:
        if isinstance(c, Mapping) and c.get("op"):
            groups.setdefault(str(c["op"]), []).append(dict(c))
    out = []
    for op, cs in groups.items():
        name, counted = _FIX_CARD.get(op, (op.replace("_", " "), ""))
        sizes = sorted({float(v) for c in cs for k, v in c.items() if k.endswith("_mm") and isinstance(v, int | float)
                        and not isinstance(v, bool)})
        rates = sorted({float(c["rate"]) for c in cs if isinstance(c.get("rate"), int | float)})
        line = name
        if sizes:
            line += " of " + " and ".join(f"{v:.3g} mm" for v in sizes)
        elif rates:
            line += " " + " and ".join(f"{v:g}" for v in rates)
        if counted:
            n = len(cs) if op == "mesh_faces_as_one" else sum(
                len(c["where"]) if isinstance(c.get("where"), list) and c["where"] != ["all"] else 0 for c in cs)
            if n:
                line += f" at {n} place{'s' if n != 1 else ''}"
        out.append(line)
    return " · ".join(out) or "none"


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
        if (p["payload"].get("extend") or {}).get("members"):
            return await _start_extension(session_id, str(study_id), p)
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


async def family_members(study_id: str) -> list[int]:
    """THE FAMILY'S OWN MESHES: the build that stands for each member now (coarse, medium, fine), after any rebuild -
    not the first round's - the delivered ones only. What its compare shows. [] when this study is no started or
    finished family."""
    found = [p for p in await store().find_proposals(study_id=str(study_id), kind="family")
             if p["status"] in ("started", "done")]
    if not found:
        return []
    p = found[-1]
    return [int(m["build"]) for m in await _members(p["session_id"], p["payload"])
            if m["build"] is not None and m["build_obj"] is not None and _delivered(m["build_obj"])]


async def family_facts(study_id: str) -> str:
    """WHAT THE FAMILY'S BUILDS CAME TO, for Opus when a round ends: every member's real cells, the real ratios against
    the wanted one, and what can be done inside the family. "" when this study is no started family."""
    found = [p for p in await store().find_proposals(study_id=str(study_id), kind="family") if p["status"] == "started"]
    if not found:
        return ""
    p = found[-1]
    pay, dims = p["payload"], int(p["payload"].get("dims") or 3)
    members = await _members(p["session_id"], pay)
    table = family_table(members, dims)
    fixes = await asyncio.to_thread(level_fixes, str(study_id), pay, members)
    lines = [f"MESH FAMILY “{pay['set']}”: the wanted ratio is {pay['ratio']:.2f} per direction."]
    for m, want in zip(table["members"], pay["plan"], strict=True):
        line = (f"#{m['build']}, {count_words(m['cells'])} cells (about {count_words(want['cells'])} on the card)"
                if m["delivered"] and m["cells"] else f"#{m['build']} delivered no mesh" if m["build"] else "not built")
        if m["delivered"]:
            if m.get("worst_shape") is not None:
                line += f", worst shape {value_words('worst_shape', m['worst_shape'])}"
            if m.get("under_floor") is not None:
                line += f", {int(m['under_floor'])} under the quality floor"
            got = fixes.get(m["role"])
            if got is not None:
                line += f"; its fix: {fix_words(got['fix'])}" + (
                    " (it also reworked spots of its own mesh, which can't go on the other levels)"
                    if got["own_rework"] else "")
        lines.append(f"  {m['role']}: {line}")
    off = []
    plan = pay["plan"]
    for a, b, r in zip(plan, plan[1:], table["ratios"], strict=False):
        pair = f"{a['role']} to {b['role']}"
        if a.get("added") or b.get("added"):
            lines.append(f"  {pair}: " + (f"{r:.2f} per direction" if r else "no ratio, a mesh is missing")
                         + " (a mesh added at its own size, not held to the ratio)")
            continue
        if r is None:
            off.append(pair)
            lines.append(f"  {pair}: no ratio, a mesh is missing")
        else:
            miss = abs(r - float(pay["ratio"])) > RATIO_TOLERANCE
            off += [pair] if miss else []
            lines.append(f"  {pair}: {r:.2f} per direction" + (" (misses the wanted ratio)" if miss else ""))
    left = await asyncio.to_thread(_builds_left, str(study_id))
    lines += _fix_lines(pay, table, fixes, off, left)
    return "\n".join(lines)


def _builds_left(study_id: str) -> int:
    st = _studies().get_study(str(study_id))
    budget = _g(st, "budget") or {}
    return int(_g(budget, "builds") or 0) - int(_g(budget, "used") or 0)


def level_fixes(study_id: str, pay: Mapping, members: list[dict]) -> dict[str, dict]:
    """Each delivered level's own fix, read from what its worker kept (study_workers.kept_commands), by role."""
    from meshpipeline.application import study_workers as SW
    out: dict[str, dict] = {}
    for m in members:
        if m.get("build") is None or m.get("build_obj") is None or not _delivered(m["build_obj"]):
            continue
        kept = SW.kept_commands(str(study_id), int(m["build"]))
        if kept is None:
            continue
        plan = next(x for x in pay["plan"] if x["role"] == m["role"])
        scale = 1.0 if pay.get("base_build") else float(plan.get("scale_now") or plan["scale"])
        # (against the family's own commands at this level's scale, not its brief: a shared fix it was given counts)
        base = pay["commands"] if pay.get("base_build") else scaled_commands(pay["commands"], scale, "")
        out[m["role"]] = level_fix(base, kept.get("delivered") or [], scale)
    return out


def _fix_lines(pay: Mapping, table: Mapping, fixes: dict[str, dict], off: list[str], left: int) -> list[str]:
    """What the family's fixes and steps come to, and what Opus can do about them inside what the user approved."""
    if pay.get("mode") == "as_set":
        out = ["As the user asked, each mesh was built once and its bad spots stay as they are: say so plainly."]
        if off:
            out.append(f"A step misses the ratio: fix_family puts it right ({left} build(s) left). Never ask the "
                       "user to start over.")
        else:
            out.append("The ratio is met. End the family with end_study (no best): its meshes are then saved "
                       "together and the card shows the table.")
        return out
    gone = set(pay.get("dropped_fix") or ())
    have = {r: {_rounded(c) for c in f["fix"] if _key(c) not in gone} for r, f in fixes.items()}
    shared = shared_fix([fixes[r]["fix"] for r in ROLES if r in fixes], pay.get("shared_fix") or [], gone)
    want = {_rounded(c) for c in shared}
    lacking = [m["role"] for m in table["members"] if m["delivered"] and m["role"] in have
               and have[m["role"]] != want]
    bad = [m["role"] for m in table["members"] if m["delivered"] and (m.get("under_floor") or 0) > 0]
    redo = [r for r in ROLES if r in set(lacking) | set(off_roles(off))]
    out = []
    if shared and lacking:
        out.append("The levels were not fixed the same way, so they are not comparable yet. The family's shared fix "
                   f"(every level gets it): {fix_words(shared)}. Lacking part of it: {', '.join(lacking)}.")
    elif shared:
        out.append(f"Every level carries the same fix: {fix_words(shared)}.")
    else:
        out.append("No level needed a fix.")
    if bad:
        out.append("Still under the quality floor after its own fix: " + ", ".join(
            f"{m['role']} {int(m['under_floor'])}" for m in table["members"] if m["role"] in bad) + ".")
    every = [m["role"] for m in table["members"] if m["delivered"]]
    if not redo and bad and left >= len(every):
        # EVERY BUILD LOOKS AND FIXES (Areen, 19 Dec): bad spots left with approved builds left are fixed, not asked
        out.append(f"Bad spots are still left and {left} of the approved build(s) are left: fix them now, the same way "
                   f"on every level - fix_family with roles {every} and `fix`: your commands for those spots, written "
                   "in the medium mesh's sizes (every level gets them scaled), e.g. a finer size at the spot, the "
                   "spot's faces meshed as one, a shape pass. Never ask the user's leave for builds they approved.")
        return out
    if not redo:
        out.append("The ratio is met and the levels are comparable. End the family with end_study (no best): its "
                   "meshes are then saved together and the card shows the table."
                   + (" Say plainly where the bad spots left are, how many, and what it would take." if bad else ""))
        return out
    if left >= len(redo):
        out.append(f"fix_family with roles {redo} rebuilds each with the shared fix, its size scaled from its real "
                   f"count when its step is off: {len(redo)} of the {left} build(s) left. Say so in one line. Never "
                   "ask the user to start over."
                   + (" Bad spots the shared fix does not clear: add your own commands for them in `fix`." if bad
                      else ""))
    else:
        out.append(f"Only {left} build(s) are left of what the user approved, and {', '.join(redo)} would take "
                   f"{len(redo)}. Rebuild what fits with fix_family (the levels it leaves out stay as they are), or "
                   "end the family. Then say plainly what stays as it is (which level, where, how many) and what it "
                   "would take: one more build per level, say if they want it. Never promise to come back to it.")
    return out


def off_roles(off: Iterable[str]) -> list[str]:
    """The members to rebuild for steps that miss the ratio: the coarse for coarse to medium, the fine for medium to
    fine (the medium stays the reference)."""
    out = []
    for pair in off:
        out.append("coarse" if pair.startswith("coarse") else "fine")
    return out


async def family_fix_briefs(session_id: str, study_id: str, roles: Iterable[str],
                            fix: Iterable[Any] = (), notes: list[str] | None = None,
                            remove: Iterable[Any] = ()) -> tuple[list[dict], list[str]]:
    """The builds that put members right inside a running family: each one's size scale from its own real cell count to
    the count the wanted ratio asks of it, around the medium's real count (or the nearest built member's). (briefs,
    roles). `remove`: settings to take out of the shared fix (each named by its op and places, as the shared fix lists
    them: 19 Dec lab shaft, the coarse level's finer chamfer size went on every level and could not be taken off)."""
    p = await _family_of(session_id, study_id)
    if p["status"] != "started":
        raise VersionError("that mesh family has not started, or its set is saved already")
    pay = dict(p["payload"])
    dims, r = int(pay.get("dims") or 3), float(pay["ratio"])
    want = [x for x in dict.fromkeys(str(x) for x in roles or []) if x in ROLES]
    if not want:
        raise VersionError("name the meshes to put right: coarse, medium or fine")
    members = await _members(session_id, pay)
    from meshpipeline.application import build_commands as BC
    own, bad = BC.as_commands(fix or [])
    if bad:
        raise VersionError(BC.not_read(bad))
    if own and pay.get("mode") == "as_set":
        raise VersionError("the user asked for these meshes untouched (as set): no fix goes on them")
    if pay.get("mode") != "as_set":
        # THE SAME FIX ON EVERY LEVEL: what each level's worker added so far, as one fix every rebuilt level gets, with
        # the lead's own fix (in the medium mesh's sizes) for bad spots no worker cleared (19 Dec lab plate: the sliver
        # merge crashed gmsh on every level, no worker found a fix, and the family ended with 31-49 elements under the
        # floor on each level and 3 approved builds unused)
        fixes = await asyncio.to_thread(level_fixes, str(study_id), pay, members)
        lead_fix = [dict(c) for c in own if c.get("op") not in _NOT_SHARED]
        gone = _removed(remove, [*(pay.get("shared_fix") or []), *(c for f in fixes.values() for c in f["fix"])])
        # (a setting the lead puts back with its own fix is back; one it takes out stays out of every later round)
        gone = (set(pay.get("dropped_fix") or ()) - {_key(c) for c in lead_fix}) | gone
        pay["dropped_fix"] = sorted(gone)
        pay["shared_fix"] = shared_fix([fixes[x]["fix"] for x in ROLES if x in fixes],
                                       [*(pay.get("shared_fix") or []), *lead_fix], gone)
        if notes is not None and remove:
            notes.append(f"The shared fix is now: {fix_words(pay['shared_fix'])}.")
    kept = [m["role"] for m in pay["plan"] if m.get("kept") and m["role"] in want]
    if kept and not pay.get("shared_fix"):
        raise VersionError(f"the {kept[0]} mesh is build #{pay['base_build']} as it is; scale the others to it")
    real = {m["role"]: _num(_facts_of(m["build_obj"]).get("cells")) for m in members
            if m["build_obj"] is not None and _delivered(m["build_obj"])}
    fixed = [x for x in ("medium", "coarse", "fine") if real.get(x) and x not in want]
    # every level rebuilt (to give each the shared fix): the sizes stay as they are around the medium's real count
    ref = fixed[0] if fixed else next((x for x in ("medium", "coarse", "fine") if real.get(x)), None)
    if ref is None:
        raise VersionError("no mesh of this family is built yet, so there is nothing to scale to")
    # THE SHARED FIX CHANGES THE COUNT (19 Dec lab shaft: rebuilt with a finer chamfer size and a shape pass, the medium
    # went 3,958 -> 4,567 and the fine 9,734 -> 8,485, so levels resized from their round-1 counts stepped 1.34 / 1.23):
    # a count test of the commands with the shared fix sizes every rebuilt level, around the reference's count
    sized = await asyncio.to_thread(_fix_round_sizes, str(session_id), pay, want, ref, real, notes)
    briefs, top = [], 0
    for role in want:
        m = next(x for x in pay["plan"] if x["role"] == role)
        if m.get("kept"):
            # the delivered base build given as a member: rebuilt from its own commands with the shared fix
            m["next_scale"] = 1.0
            briefs.append(_family_brief(pay, m, 1.0, int(real.get(role) or pay["base_cells"]),
                                        why=f"build #{pay['base_build']} again with the family's shared fix"))
            continue
        cells = int(round(real[ref] * r ** (dims * (ROLES.index(role) - ROLES.index(ref)))))
        now_scale = float(m.get("scale_now") or m["scale"])
        scale = now_scale * (real[role] / cells) ** (1.0 / _growth(pay, now_scale, dims)) \
            if real.get(role) and role != ref else now_scale
        if role in sized:
            scale, cells = sized[role]
        m["next_scale"] = scale
        top = max(top, cells)
        briefs.append(_family_brief(pay, m, scale, cells,
                                    why=(f"its size scaled again so it has ratio {r:.2f} to the {ref} mesh"
                                         if role != ref else "the same size again") +
                                        (", with the family's shared fix" if pay.get("shared_fix") else "")))
    if top:
        # THE CEILING FOLLOWS THE RATIO (19 Dec lab block: the fine level resized from real counts to keep 1.3 needed
        # ~10,300 cells, the study still held builds to the card's 7,690, so its clean fix was not kept and the step
        # stayed at 1.20): the count the approved ratio asks, with room for "about"
        raise_to = getattr(_studies(), "raise_cell_ceiling", None)
        if raise_to is not None:
            # (no further than a level may keep: its share of the ratio's tolerance, level_band)
            await asyncio.to_thread(raise_to, str(study_id), int(round(top * (1.0 + level_band(r)))))
    await store().update_proposal(p["id"], payload=pay, updated_at=_now())
    return briefs, want


def _fix_round_sizes(session_id: str, pay: Mapping, want: list[str], ref: str, real: Mapping[str, float],
                     notes: list[str] | None) -> dict[str, tuple[float, int]]:
    """Each rebuilt level's (scale, cells) from a count test of the family's commands with its shared fix: the reference
    level keeps its scale (its count the test's, or its real one when it is not rebuilt), the others step by ratio^3
    from it. {} when the family had no count test (a base build, a shell, another engine) or this one fails (said); the
    levels are then resized from their real counts."""
    from meshpipeline.application import family_probe as FP
    if pay.get("count_fit") is None or _count_probe is None:
        return {}
    r = float(pay["ratio"])
    commands = with_fix(pay["commands"], pay.get("shared_fix") or [])
    now = [float(m.get("scale_now") or m["scale"]) for m in pay["plan"] if not m.get("kept")]
    fit, why = count_test(session_id, commands, r, float(real.get("medium") or pay["base_cells"]),
                          base_as=str(pay.get("base_as") or "medium"), engine=pay.get("engine"),
                          at=(min(now), max(now)) if now else None)
    if fit is None:
        if notes is not None:
            notes.append(f"The count test with the shared fix did not work ({why}), so the levels are resized from "
                        "their real counts.")
        return {}
    plan = {m["role"]: m for m in pay["plan"]}
    k_ref = float(plan[ref].get("scale_now") or plan[ref]["scale"])
    ref_cells = FP.count(fit, k_ref) if ref in want else float(real[ref])
    model = fit if ref in want else FP.calibrated(fit, ref_cells / FP.count(fit, k_ref))
    out: dict[str, tuple[float, int]] = {}
    try:
        for role in want:
            if plan[role].get("kept"):
                continue
            cells = ref_cells * r ** (3 * (ROLES.index(role) - ROLES.index(ref)))
            out[role] = (k_ref if role == ref else FP.scale_for(model, cells), int(round(cells)))
    except FP.ProbeFailed as why2:
        if notes is not None:
            notes.append(f"The count test with the shared fix did not work ({why2}), so the levels are resized from "
                        "their real counts.")
        return {}
    pay["count_fit"] = fit           # (the fit with the fix is the one a later round reads)
    if notes is not None:
        notes.append(f"{_test_words(fit)} with the shared fix, so the rebuilt levels are sized "
                    + ", ".join(f"{x} \u00d7 {k:.3f}" for x, (k, _n) in out.items())
                    + f" to step {r:.2f} from the {ref} mesh.")
    return out


def _growth(pay: Mapping, scale: float, dims: int) -> float:
    """How fast this part's count grows as its sizes shrink, near `scale`: the count test's fit, else dims."""
    fit = pay.get("count_fit")
    if dims == 3 and isinstance(fit, Mapping):
        from meshpipeline.application import family_probe as FP
        try:
            d = FP.exponent(fit, float(scale))
            if 1.0 <= d <= 4.0:
                return d
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            pass
    return float(dims)


async def family_fix_started(session_id: str, study_id: str, roles: Iterable[str], builds: Iterable[int]) -> None:
    """The new build of each member that was put right now stands for it (the one before stays as its earlier try)."""
    p = await _family_of(session_id, study_id)
    pay = dict(p["payload"])
    for role, n in zip(roles, builds, strict=False):
        m = next(x for x in pay["plan"] if x["role"] == role)
        if m.get("build"):
            m["earlier"] = [*(m.get("earlier") or []), m["build"]]
        m["build"], m["scale_now"] = int(n), m.pop("next_scale", None) or m["scale"]
        m.pop("kept", None)                 # (a base build rebuilt with the shared fix is a member built like the others)
    await store().update_proposal(p["id"], payload=pay, updated_at=_now())


# ------------------------------------------------------------------------------------- one more mesh in a family
def _scale_of(m: Mapping) -> float:
    return float(m.get("scale_now") or m["scale"])


def _cells_at(pay: Mapping, real: Mapping[str, float], scale: float, dims: int) -> int:
    """About how many cells a member at `scale` has: from the real count of the member nearest to it in size (cells go
    as 1/h^dims), else from the nearest one's count on the card."""
    near = sorted(pay["plan"], key=lambda m: abs(math.log(_scale_of(m) / scale)))
    for m in near:
        if real.get(m["role"]):
            return int(round(float(real[m["role"]]) * (_scale_of(m) / scale) ** dims))
    return int(round(float(near[0]["cells"]) * (float(near[0]["scale"]) / scale) ** dims))


def _role_for(scale: float, plan: list[dict], wanted: str, taken: set[str]) -> str:
    role = " ".join(str(wanted or "").split()).casefold()[:24]
    if not role:
        scales = [float(m["scale"]) for m in plan]
        role = "finer" if scale < min(scales) else "coarser" if scale > max(scales) else "in between"
    name, k = role, 2
    while name in taken:
        name, k = f"{role} {k}", k + 1
    return name


async def propose_extension(session_id: str, study_id: str, *, members: Iterable[Any]) -> dict:
    """ONE MORE MESH IN A FAMILY (Areen's stack, 19 Dec: "add one more build to the family, finer, at 1.8 mm" got
    words and no card, then a new one-build study): the card that adds meshes to this same family, started or finished
    - its study, its next round, its budget raised by the builds it adds, saved in its set. Each new mesh is the
    family's base commands at its own size: `size_mm` (the user's number, as it is) or `scale` (every size x it).
    Returns {"study", "card", "warnings"}; nothing builds before the card's Proceed."""
    p = await _family_of(session_id, study_id)
    if p["status"] == "proposed":
        raise VersionError("that mesh family has not started yet: change it with propose_family")
    pay = dict(p["payload"])
    dims, base_size = int(pay.get("dims") or 3), _num(pay.get("size_mm"))
    real = {m["role"]: _num(_facts_of(m["build_obj"]).get("cells")) for m in await _members(session_id, pay)
            if m["build_obj"] is not None and _delivered(m["build_obj"])}
    taken = {m["role"] for m in pay["plan"]}
    adds = []
    for x in members or []:
        if not isinstance(x, Mapping):
            continue
        size, scale = _num(x.get("size_mm")), _num(x.get("scale"))
        if size:
            if not base_size:
                raise VersionError("this family's commands set no size in mm, so a new mesh can't be given one: give "
                                   "its scale (every size of the family's base mesh x scale)")
            scale = size / base_size
        if not scale or not math.isfinite(scale) or scale <= 0:
            raise VersionError("give each new mesh its size_mm (the user's number) or its scale")
        role = _role_for(scale, pay["plan"], str(x.get("role") or ""), taken)
        taken.add(role)
        adds.append({"role": role, "scale": scale, "cells": _cells_at(pay, real, scale, dims), "added": True,
                     **({"size_mm": size} if size else {})})
    if not adds:
        raise VersionError("name the mesh to add: its size_mm (the user's number) or its scale")
    pay["extend"] = {"members": adds}
    await store().update_proposal(p["id"], payload=pay, updated_at=_now())
    warnings = [f"the {a['role']} mesh is about {count_words(a['cells'])} cells, above 20 M: it needs the user's own "
                "words" for a in adds if a["cells"] > 20_000_000]
    return {"study": str(study_id), "card": family_card_extend(str(study_id), pay, real), "warnings": warnings}


def family_card_extend(study_id: str, pay: Mapping, real: Mapping[str, float]) -> dict:
    """THE CARD THAT ADDS TO A FAMILY: every mesh it already has as it is, each new one with its size and about how
    many cells, how many builds the press adds, and the set they are saved in."""
    adds = list((pay.get("extend") or {}).get("members") or [])
    rows = []
    for m in sorted([*pay["plan"], *adds], key=lambda m: -float(m["scale"])):
        if m.get("added") and m in adds:
            how = f"{m['size_mm']:.3g} mm" if m.get("size_mm") else f"every size \u00d7 {float(m['scale']):.2f}"
            rows.append([m["role"].capitalize(), f"{how} \u00b7 about {count_words(m['cells'])} cells \u00b7 new"])
        else:
            cells = real.get(m["role"])
            rows.append([m["role"].capitalize(), f"build #{m.get('build')}, as it is"
                         + (f" \u00b7 {count_words(cells)} cells" if cells else "")])
    rows.append(["Builds", f"{len(adds)} more, in this family"])
    rows.append(["Saved as", pay["set"]])
    return {"kind": "family", "ref": study_id, "title": f"Mesh family \u00b7 {pay['name']}", "rows": rows, "more": 0,
            "buttons": ["proceed"]}


def _added_brief(pay: Mapping, a: Mapping) -> dict:
    """An added mesh's brief: built as every level of the family is (_family_brief: the shared fix on top, the same
    mode), from the family's base commands with every size x its own scale - so a count target the base set is left
    out when the family has a size (it would pull the size off the number asked)."""
    sized = [c for c in pay["commands"] if c.get("op") != "count_target"]
    base = sized if has_size(sized) else list(pay["commands"])
    why = (f"added to the family at the size asked, {float(a['size_mm']):g} mm" if a.get("size_mm") else
           f"added to the family, every size x {float(a['scale']):.4f}")
    brief = _family_brief({**pay, "base_build": None, "commands": base}, a, float(a["scale"]), int(a["cells"]),
                          why=why)
    return {**brief, "parent": pay.get("base_build")}


async def _start_extension(session_id: str, study_id: str, p: Mapping) -> dict:
    """THE PRESS OF THE ADDING CARD: the family's study runs again with its budget raised by the meshes added, and one
    round builds them; they join the family's plan in size order, and its end saves them in the same set."""
    pay = dict(p["payload"])
    adds = [dict(a) for a in pay["extend"]["members"]]
    briefs = [_added_brief(pay, a) for a in adds]
    S = _studies()
    await asyncio.to_thread(S.reopen_study, study_id, more_builds=len(adds),
                            user_cells=max(int(a["cells"]) for a in adds))
    rnd = await asyncio.to_thread(S.start_round, study_id, briefs=briefs,
                                  why=" and ".join(a["role"] for a in adds).capitalize() + " mesh, added to the family.")
    for a, w in zip(adds, list(_g(rnd, "workers") or []), strict=False):
        a["build"] = _g(w, "build")
    try:
        from meshpipeline.application import study_lead as LEAD
        await asyncio.to_thread(LEAD.reopened, str(session_id), study_id)       # (its round wakes this chat again)
    except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the builds run; the family's end still saves them
        logger.warning("versions: family %s was not marked open for its lead", study_id, exc_info=True)
    pay["plan"] = sorted([*pay["plan"], *adds], key=lambda m: -float(m["scale"]))
    pay.pop("extend", None)
    await store().update_proposal(p["id"], status="started", payload=pay, updated_at=_now())
    return {"round": _g(rnd, "n"), "builds": {m["role"]: m.get("build") for m in pay["plan"]},
            "started": [a["build"] for a in adds if a.get("build") is not None], "added": [a["role"] for a in adds]}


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
    before = set(pay.get("saved") or [])
    for member in await _members(sid, pay):
        role, n, b = member["role"], member["build"], member["build_obj"]
        if role in before:
            # (saved when the family first ended: a family that was added to keeps those versions as they are)
            member["version"] = "saved before"
            saved.append(role)
        elif b is not None and _delivered(b):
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
                     "under_floor": _num(facts.get("under_floor")),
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
        if m.get("under_floor") is not None:
            bits.append(f"{int(m['under_floor'])} under the floor")
        rows.append([m["role"].capitalize(), " · ".join(bits)])
    measured = [r for r in table["ratios"] if r]
    if measured:
        rows.append(["Ratio", " · ".join(f"{r:.2f}" for r in measured)])
    if pay.get("mode") == "as_set":
        rows.append(["Bad spots", "Built once, as asked: bad spots left as they are"])
    elif pay.get("shared_fix"):
        rows.append(["Same fix", fix_card_words(pay["shared_fix"])])
    saved = sum(1 for m in members if m.get("version"))
    rows.append(["Saved as", pay["set"] if saved == len(members) else f"{pay['set']} ({saved} of {len(members)})"])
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


__all__ = ["level_band", "FIELDS", "LINK_LIFE", "PROPOSALS", "ROLES", "VERSIONS", "Item", "MemoryStore", "NotFound", "SqlStore",
           "VersionError", "available_items", "bundle_link", "bundle_prefix", "count_words", "delete", "diff",
           "family_budget_words", "family_facts", "family_fix_briefs", "family_fix_started", "family_members",
           "family_table", "family_targets", "finish_family", "fix_card_words", "fix_words", "flush_offers",
           "get_record", "get_version", "level_fix", "level_scaled", "list_versions", "make", "next_minor",
           "parse_number", "count_test", "probed_plan", "propose", "propose_family", "shape", "shared_fix", "start_family", "store",
           "study_ended", "use_count_probe", "value_words", "version_card", "with_fix"]
