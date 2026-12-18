# Responsibility: Move a finished run's artifacts into durable storage and bind them to the job.
# Owns: the contract checks, upload, the delivery record, conflict detection and orphan reporting.
# Boundaries: it delivers what the engine declared.
# Collaborates with: contracts/object_storage.py, application/execution_fence.py and the artifact repository.
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from meshpipeline.contracts.object_storage import get_object_store
from meshpipeline.persistence.models import ArtifactType, FailedReason
from meshpipeline.persistence.repositories.artifact_repository import (
    ArtifactRepository,
    DeliveryOutcome,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrphanObject:
    object_key: str
    checksum: str | None
    size_bytes: int
    logical_key: str
    artifact_type: ArtifactType
    delivery_attempt: int


class RequiredArtifactDeliveryError(RuntimeError):

    def __init__(self, message: str, *, orphans: list[OrphanObject] | None = None) -> None:
        super().__init__(message)
        self.orphans = list(orphans or [])

    @property
    def orphaned_objects(self) -> list[str]:
        return [o.object_key for o in self.orphans]


class ArtifactDeliveryConflict(RequiredArtifactDeliveryError):
    pass


@dataclass(frozen=True)
class _Planned:
    artifact_type: ArtifactType
    logical_key: str
    object_key: str
    content_type: str
    local_path: Path
    required: bool
    #: RUN-7: an artifact streamed from the files a big result kept in its exchange bucket - the
    #: bytes, made on demand, and their length when it is known - instead of a local file
    chunks: Callable[[], Iterator[bytes]] | None = None
    expect_bytes: int | None = None


def _opener():
    from meshpipeline.contracts.kept_objects import kept_reader
    return kept_reader()


def _kept_raw(k) -> Callable[[], Iterator[bytes]]:
    from meshpipeline.engines.bucket_files import raw_chunks
    return lambda: raw_chunks(k, _opener())


def release_kept(workspace: Path) -> int:
    """Delete the exchange copies of the files this delivery streamed from the bucket (RUN-7)."""
    from meshpipeline.contracts.kept_objects import kept_deleter
    from meshpipeline.engines.bucket_files import kept, release
    deleter = kept_deleter()
    if deleter is None or not kept(workspace):
        return 0
    return release(workspace, deleter)


@dataclass
class ArtifactDeliveryReport:
    planned: list[str] = field(default_factory=list)
    required: list[str] = field(default_factory=list)
    delivered: list[dict] = field(default_factory=list)      # {type, storage_key, size_bytes, checksum}
    optional_failures: list[str] = field(default_factory=list)
    orphans: list[OrphanObject] = field(default_factory=list)
    #: every object this call stored AND registered, as an orphan descriptor. If the registration
    #: transaction is then refused (the worker was fenced) these objects belong to no committed
    #: row, and the reconciler - which adopts an object a ready row owns and deletes one nobody
    #: owns - is told about each of them.
    stored: list[OrphanObject] = field(default_factory=list)

    @property
    def orphaned_objects(self) -> list[str]:
        return [o.object_key for o in self.orphans]

    def required_all_delivered(self) -> bool:
        _done = {d["type"] for d in self.delivered}
        return all(r in _done for r in self.required)


def _md5_hex(path: Path) -> str:
    h = hashlib.md5()  # noqa: S324 - integrity check against the store's own md5/etag, not a secret
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_integrity(stored, local_path: Path) -> str | None:
    local_size = local_path.stat().st_size
    if stored.size_bytes != local_size:
        return f"size mismatch (local {local_size}, stored {stored.size_bytes})"
    ck = (stored.checksum or "").strip().strip('"').lower()
    if ck and "-" not in ck and len(ck) == 32:
        try:
            int(ck, 16)
        except ValueError:
            return None
        if ck != _md5_hex(local_path):
            return "checksum mismatch - the stored object does not match the delivered bytes"
    return None


def _upload_streamed(store, p: _Planned, *, scratch_dir: Path):
    """RUN-7: upload a streamed artifact. A store that streams (adapters/object_storage/minio) takes
    the bytes straight from the exchange bucket; one that does not is given a file written here
    first - a local stack, whose results are never big enough to be kept."""
    assert p.chunks is not None
    stream = getattr(store, "upload_stream", None)
    if callable(stream):
        return stream(chunks=p.chunks(), object_key=p.object_key, content_type=p.content_type)
    fd, name = tempfile.mkstemp(prefix="stream_", dir=str(scratch_dir))
    tmp = Path(name)
    try:
        md5 = hashlib.md5()  # noqa: S324 - an integrity record of the bytes sent, not a secret
        with os.fdopen(fd, "wb") as fh:
            for chunk in p.chunks():
                fh.write(chunk)
                md5.update(chunk)
        stored = store.upload_file(local_path=tmp, object_key=p.object_key,
                                   content_type=p.content_type)
        from meshpipeline.contracts.object_storage import StoredObject
        return StoredObject(object_key=stored.object_key, size_bytes=stored.size_bytes,
                            content_type=stored.content_type, checksum=md5.hexdigest())
    finally:
        tmp.unlink(missing_ok=True)


def _verify_streamed(store, stored, p: _Planned) -> str | None:
    """A streamed artifact's integrity: the bytes sent are the length the record says (when it
    says), and the store holds that many - read back from the store, not assumed."""
    if p.expect_bytes is not None and stored.size_bytes != p.expect_bytes:
        return f"size mismatch (expected {p.expect_bytes}, sent {stored.size_bytes})"
    try:
        held = store.stat_object(object_key=stored.object_key)
    except Exception as exc:  # noqa: BLE001
        return f"the stored object cannot be read back ({type(exc).__name__})"
    if int(held.size_bytes) != int(stored.size_bytes):
        return f"size mismatch (sent {stored.size_bytes}, stored {held.size_bytes})"
    return None


class BundleContractError(RequiredArtifactDeliveryError):
    pass


def resolve_engine(workspace: Path, declared_engine: str):
    from meshpipeline.engines.registry import UnknownEngineError, get_spec

    if not declared_engine:
        raise BundleContractError(
            "no engine on the durable execution - the deliverable contract cannot be resolved")
    try:
        spec = get_spec(declared_engine)
    except (UnknownEngineError, KeyError) as exc:
        raise BundleContractError(f"unknown engine {declared_engine!r}") from exc
    if not spec.implemented or not spec.deliverable:
        raise BundleContractError(f"engine {declared_engine!r} declares no deliverable")

    manifest_path = workspace / "mesh_manifest.json"
    if not manifest_path.exists():
        raise BundleContractError(
            f"{declared_engine}: mesh_manifest.json is missing - a successful engine run writes it")
    try:
        manifest = json.loads(manifest_path.read_text())
    except Exception as exc:  # noqa: BLE001
        raise BundleContractError(f"{declared_engine}: mesh_manifest.json is unreadable") from exc
    mode = str(manifest.get("mesh_mode", "") or "")
    if mode and mode != spec.name:
        # Disagreement is an integrity failure, not a tie to break: one of the two is describing
        # a different run, and shipping either answer would mislabel the user's download.
        raise BundleContractError(
            f"manifest engine {mode!r} disagrees with the execution's engine {spec.name!r}")

    from meshpipeline.engines.bucket_files import present
    if not ((workspace / spec.deliverable.marker).exists() or present(workspace, spec.deliverable.marker)):
        raise BundleContractError(
            f"{spec.name}: declared marker {spec.deliverable.marker} is absent")
    return spec


def _member_ok(workspace: Path, member) -> str:
    rel = member.path
    if rel.startswith("/") or ".." in Path(rel).parts:
        return f"{rel}: declared path is not workspace-relative"
    target = workspace / rel
    if not target.exists():
        # a big file kept in the exchange bucket is part of the result (RUN-7): its record says
        # how big it is, and an empty one is refused when the record is read
        from meshpipeline.engines.bucket_files import kept
        if member.kind != "dir" and Path(rel).as_posix() in kept(workspace):
            return ""
        return f"{rel}: missing"
    resolved, root = target.resolve(), workspace.resolve()
    if not str(resolved).startswith(str(root)):
        return f"{rel}: resolves outside the workspace (symlink escape)"
    if member.kind == "dir":
        if not target.is_dir():
            return f"{rel}: declared a directory but is not one"
        if not any(target.iterdir()):
            return f"{rel}: required directory is empty"
    else:
        if not target.is_file():
            return f"{rel}: declared a file but is not one"
        if target.stat().st_size == 0:
            return f"{rel}: required file is empty"
    return ""


def verify_workspace_contract(workspace: Path, spec) -> None:
    problems = [why for m in spec.deliverable.members if m.required
                and (why := _member_ok(workspace, m))]
    if problems:
        raise BundleContractError(
            f"{spec.name}: deliverable contract not satisfied - " + "; ".join(problems))


def verify_archive(path: Path, spec) -> None:
    if not path.exists() or path.stat().st_size == 0:
        raise BundleContractError(f"{spec.name}: archive is empty")
    with tarfile.open(path) as tf:
        names = tf.getnames()
        for ti in tf.getmembers():
            if ti.issym() or ti.islnk():
                raise BundleContractError(f"{spec.name}: archive contains a link: {ti.name}")
    verify_names(names, spec)


def verify_names(names: list[str], spec) -> None:
    """The bundle's member names against the engine's declaration: inside its prefix, none escaping
    it, every required member and the marker there. (A streamed bundle - RUN-7 - is checked here
    before it is sent: its entries are only ever regular files and directories.)"""
    d = spec.deliverable
    for name in names:
        if name.startswith("/") or ".." in Path(name).parts:
            raise BundleContractError(f"{spec.name}: archive member escapes root: {name}")
        if not name.startswith(f"{d.prefix}/"):
            raise BundleContractError(
                f"{spec.name}: archive member outside the declared prefix: {name}")
    present = set(names)
    missing = [m.path for m in d.members if m.required
               and f"{d.prefix}/{m.path}" not in present]
    if missing:
        raise BundleContractError(
            f"{spec.name}: archive is missing required member(s): {', '.join(missing)}")
    if f"{d.prefix}/{d.marker}" not in present:
        raise BundleContractError(f"{spec.name}: archive does not carry the declared marker")


def is_fea_workspace(workspace: Path) -> bool:
    """Whether the delivered mesh is an FEA plan's - read as the verdict reads it (the manifest's
    quality.fea.plan), not by a file a workspace may merely carry."""
    try:
        q = (json.loads((Path(workspace) / "mesh_manifest.json").read_text()) or {}).get("quality") or {}
    except (OSError, ValueError, AttributeError):
        return False
    if not isinstance(q, dict):
        return False
    fea = q.get("fea")
    return bool(isinstance(fea, dict) and fea.get("plan")) or str(q.get("quality_bar") or "") == "fea"


def fea_viewer_fallback(workspace: Path, why: str) -> dict:
    """The viewer payload of an FEA mesh whose surface could not be rendered: no surface to draw, the
    FEA result block (checks, solvers, downloads) and the note - the result screen still opens."""
    from meshpipeline.engines.fea_results import FEA_VIEW_MISSING

    logger.warning("FEA viewer: the 3D view was not built (%s); the mesh is delivered without it", why[:300])
    fea = None
    try:
        from meshpipeline.engines.fea_results import results
        fea = results(workspace)
    except Exception:  # noqa: BLE001 - the note still stands
        logger.warning("FEA viewer: the result block could not be built either", exc_info=True)
    surface: dict = {"kind": "stl", "mesh_units": "m", "patches": [], "view_note": FEA_VIEW_MISSING}
    if fea:
        surface["fea"] = {**fea, "view_note": FEA_VIEW_MISSING}
    return {"engine": "gmsh", "mesh_available": True, "surface": surface, "quality": {}, "review": None,
            "view_note": FEA_VIEW_MISSING}


def fea_export_plan(job_id: uuid.UUID, workspace: Path) -> list[_Planned]:
    """AN FEA MESH'S SOLVER FILES, one download each (FEA build step 6: mesh once, export many - the
    user picks the solver at download). Each is an optional `mesh` row under its own logical key;
    the bundle still carries them all. Nothing for any other run."""
    from meshpipeline.engines.fea_engineer import is_engineer_workspace
    from meshpipeline.engines.fea_writers import EXPORT_ARTIFACTS
    if not (workspace / "fea_plan.json").exists() and not is_engineer_workspace(workspace):
        # (the AI mesh engineer's FEA solid writes no fea_plan.json: its solver files are offered all the same)
        return []
    from meshpipeline.artifact_keys import export_key
    from meshpipeline.engines.bucket_files import kept
    held = kept(workspace)
    out = []
    from meshpipeline.engines.shell_delivery import is_model_workspace, is_shell_workspace
    shell = is_shell_workspace(workspace)
    model = is_model_workspace(workspace)
    for logical, file_name, _label in EXPORT_ARTIFACTS:
        if shell and file_name.startswith("mesh."):
            # SHSTAGE-7: a delivered shell's mesh.inp is its own shell.inp, the delivery's marker - offered once
            continue
        if model and file_name.startswith("shell"):
            # NOTE-spec18: an analysis model's shell.* files are copies of its first decks (model_*), kept for the
            # delivery's own steps: offered they read "Shell mesh: ... CQUAD4 / CTRIA3" on a mesh of bricks
            continue
        src = workspace / file_name
        if src.exists() and src.stat().st_size > 0:
            out.append(_Planned(ArtifactType.mesh, logical, export_key(str(job_id), file_name),
                                "text/plain", src, required=False))
        elif file_name in held:
            # kept in the exchange bucket (RUN-7): streamed from there, never through this disk
            k = held[file_name]
            out.append(_Planned(ArtifactType.mesh, logical, export_key(str(job_id), file_name),
                                "text/plain", src, required=False, chunks=_kept_raw(k),
                                expect_bytes=k.bytes))
    return out


def cfd_export_plan(job_id: uuid.UUID, workspace: Path) -> list[_Planned]:
    """A FLOW MESH'S SOLVER FILES, one download each (engines/cfd_exports.py: the OpenFOAM case as a
    zip, the Fluent mesh, the EnSight case - written on the mesher). Only the files that belong to
    the mesh delivered (cfd_exports.offered); nothing for any other run."""
    from meshpipeline.engines.cfd_exports import offered
    from meshpipeline.engines.fea_engineer import is_engineer_workspace
    if (workspace / "fea_plan.json").exists() or is_engineer_workspace(workspace):
        return []
    from meshpipeline.artifact_keys import export_key
    from meshpipeline.engines.bucket_files import kept
    held = kept(workspace)
    out = []
    for logical, file_name, _label in offered(workspace, held):
        src = workspace / file_name
        if src.is_file():
            out.append(_Planned(ArtifactType.mesh, logical, export_key(str(job_id), file_name),
                                "application/zip", src, required=False))
        else:
            k = held[file_name]
            out.append(_Planned(ArtifactType.mesh, logical, export_key(str(job_id), file_name),
                                "application/zip", src, required=False, chunks=_kept_raw(k),
                                expect_bytes=k.bytes))
    return out


def plan_artifacts(job_id: uuid.UUID, workspace: Path, scratch: list[Path], engine: str) -> list[_Planned]:
    """The delivery plan of a finished workspace - what upload_job_artifacts uploads - for a delivery that registers
    no job rows (a study build, application/study_workers.keep_outputs). `scratch` collects the files it wrote."""
    return _build_plan(job_id, Path(workspace), scratch, engine)


def upload_planned(store, p: _Planned, *, scratch_dir: Path):
    """One planned artifact uploaded and checked as upload_job_artifacts does it (a streamed one from the exchange
    bucket, RUN-7); an object that fails the check is deleted and the upload raises."""
    stored = (_upload_streamed(store, p, scratch_dir=scratch_dir) if p.chunks is not None
              else store.upload_file(local_path=p.local_path, object_key=p.object_key, content_type=p.content_type))
    bad = _verify_streamed(store, stored, p) if p.chunks is not None else _verify_integrity(stored, p.local_path)
    if bad:
        try:
            store.delete_object(object_key=stored.object_key)
        except Exception:  # noqa: BLE001 - a stray object is the store's to sweep
            logger.warning("artifact_uploader: %s not deleted after a failed check", stored.object_key)
        raise RequiredArtifactDeliveryError(f"{p.artifact_type.value} failed its integrity check: {bad}")
    return stored


def _build_plan(job_id: uuid.UUID, workspace: Path, scratch: list[Path],
                engine: str) -> list[_Planned]:
    plan: list[_Planned] = []
    from meshpipeline.engines.cfd_exports import ENGINES as _FLOW_ENGINES

    # OPTIONAL: the boundary surface for quick viewing (the solver mesh lives in the bundle).
    # surface_mesh.msh is the boundary this run PRODUCED. mesh.msh is the CAD the mesher snapped to,
    # written for the reviewer to navigate by and kept for it. Prefer the produced one: serving the
    # other handed a user their own upload back - for a 3.3M-cell NACA 0012, 232 facets against the
    # 170,511 the run generated - under a label that reads as "here is my mesh".
    from meshpipeline.engines.surface_deliverable import SURFACE_MSH
    mesh_path = workspace / SURFACE_MSH
    if not (mesh_path.exists() and mesh_path.stat().st_size > 0):
        mesh_path = workspace / "mesh.msh"
    from meshpipeline.engines.bucket_files import kept
    held = kept(workspace)
    if engine in _FLOW_ENGINES:
        # A FLOW MESH'S boundary .msh is the viewer's own file, not a download: the user gets the
        # OpenFOAM case and the solver files (cfd_export_plan), and the bundle carries the rest
        pass
    elif mesh_path.exists() and mesh_path.stat().st_size > 0:
        from meshpipeline.artifact_keys import mesh_artifact_key
        plan.append(_Planned(ArtifactType.mesh, ArtifactType.mesh.value,
                             mesh_artifact_key(str(job_id)),
                             "application/octet-stream", mesh_path, required=False))
    elif mesh_path.name in held:
        # gmsh's mesh of a big FEA result stayed in the exchange bucket (RUN-7): streamed from there
        from meshpipeline.artifact_keys import mesh_artifact_key
        k = held[mesh_path.name]
        plan.append(_Planned(ArtifactType.mesh, ArtifactType.mesh.value,
                             mesh_artifact_key(str(job_id)),
                             "application/octet-stream", mesh_path, required=False,
                             chunks=_kept_raw(k), expect_bytes=k.bytes))

    plan.extend(fea_export_plan(job_id, workspace))
    if engine in _FLOW_ENGINES:
        plan.extend(cfd_export_plan(job_id, workspace))

    # REQUIRED: the engine-declared deliverable bundle (spec.deliverable) - what the user is promised.
    # requiredness is decided by the ONE artifact policy, keyed on the engine whose
    # deliverable this is - never by a literal here.
    from meshpipeline.application.artifact_policy import is_required_class
    spec = resolve_engine(workspace, engine)
    verify_workspace_contract(workspace, spec)
    _recipe = spec.deliverable

    # The VIEWER payload, rendered here because this process owns the engine workspace. The API
    # has no workspace in a hosted deployment, so anything it needs to show must become durable
    # before this one is cleaned up.
    from meshpipeline.application.viewer_payload import (
        VIEWER_LOGICAL_KEY,
        ViewerPayloadError,
        build_viewer_payload,
    )
    # AN FEA MESH is delivered whether or not its 3D view can be built: the deck and the solver
    # files are the deliverable, and the result screen says the view is missing (Areen, 24 Oct)
    _fea = is_fea_workspace(workspace)
    try:
        _payload = build_viewer_payload(workspace)
    except ViewerPayloadError as exc:
        if not _fea:
            raise BundleContractError(
                f"{spec.name}: the delivered mesh produces no viewer payload ({exc})") from exc
        _payload = fea_viewer_fallback(workspace, str(exc))
    except Exception as exc:  # noqa: BLE001 - only for FEA: a view that cannot be built is a note
        if not _fea:
            raise
        _payload = fea_viewer_fallback(workspace, f"{type(exc).__name__}: {exc}")
    _vfd, _vname = tempfile.mkstemp(prefix="viewer_", suffix=".json", dir=str(workspace))
    os.close(_vfd)
    _vpath = Path(_vname)
    _vpath.write_text(json.dumps(_payload, sort_keys=True, default=str))
    scratch.append(_vpath)
    # RESULT-5: the few parts of the payload the sign-off report reads at the end of the run (application/
    # signoff_delivery), kept beside the workspace - small, no patches. A report without them has no quality table.
    try:
        from meshpipeline.render.signoff_report import VIEW_FILE, view_facts
        (workspace / VIEW_FILE).write_text(json.dumps(view_facts(_payload), sort_keys=True, default=str))
    except Exception:  # noqa: BLE001 - a reading aid; the mesh is the deliverable
        logger.warning("signoff report: the view facts were not kept", exc_info=True)
    plan.append(_Planned(ArtifactType.viewer_data, VIEWER_LOGICAL_KEY,
                         f"jobs/{job_id}/{VIEWER_LOGICAL_KEY}.json",
                         "application/json", _vpath,
                         required=is_required_class(spec.name, VIEWER_LOGICAL_KEY,
                                                    "structural" if _fea else "")))
    # THE INSIDE OF AN FEA SOLID FOR SECTION (engines/fea_section): read by the viewer the first time Section is turned
    # on. Internal (the viewer_data class is never offered for download) and optional: without it the view clips the
    # surface. Only when this payload says it is there - a file left by an earlier attempt is not this mesh's.
    from meshpipeline.engines.fea_section import SECTION_FILE, SECTION_LOGICAL_KEY
    _section = workspace / SECTION_FILE
    if _section.exists():
        scratch.append(_section)            # (never packed into the review seed)
        if ((_payload.get("surface") or {}).get("section") or {}).get("volume"):
            plan.append(_Planned(ArtifactType.viewer_data, SECTION_LOGICAL_KEY,
                                 f"jobs/{job_id}/{SECTION_FILE}", "application/gzip", _section, required=False))

    # THE MESH REPORT (render/mesh_report.py): every limit, place, hot spot, solver check and joint the short
    # result screen leaves out, as one page in the Everything bundle - written from the same payload the
    # viewer is served, so the copy in the bundle and the one the result screen downloads are the same.
    # A report that cannot be written never costs the user their mesh: the bundle ships without it.
    _bundle: _Planned | None = None
    _members = [m.path for m in _recipe.members]
    if engine in _FLOW_ENGINES:
        # the bundle carries a solver file only when it belongs to the mesh delivered (cfd_exports.offered)
        from meshpipeline.engines.cfd_exports import FILES as _FLOW_FILES
        from meshpipeline.engines.cfd_exports import offered as _offered
        _good = {f for _k, f, _l in _offered(workspace, held)}
        _members = [m for m in _members if m not in _FLOW_FILES or m in _good]
    try:
        from meshpipeline.render.mesh_report import REPORT_FILE, mesh_report_html
        (workspace / REPORT_FILE).write_text(mesh_report_html(json.loads(_vpath.read_text())), encoding="utf-8")
        if REPORT_FILE not in _members:
            _members.append(REPORT_FILE)
    except Exception:  # noqa: BLE001 - the report is a reading aid; the mesh is the deliverable
        logger.warning("mesh report: not written; the bundle ships without it", exc_info=True)
    if any(Path(r).as_posix() in held or any(k.startswith(f"{Path(r).as_posix()}/") for k in held)
           for r in _members):
        # A BIG RESULT (RUN-7): some members stayed in the exchange bucket. The bundle is streamed
        # into the store - each kept member's object passed through as it is stored, the rest
        # packed here - one .tar.gz any gzip reader reads, and not a byte of it on this disk
        from meshpipeline.engines.bucket_files import bundle_chunks, bundle_entries
        _entries = bundle_entries(workspace, _members, _recipe.prefix)
        _links = [name for name, _p, _k in _entries if _p is not None and _p.is_symlink()]
        if _links:
            raise BundleContractError(f"{spec.name}: archive contains a link: {_links[0]}")
        verify_names([name for name, _p, _k in _entries], spec)
        _bundle = _Planned(ArtifactType.mesh_bundle, ArtifactType.mesh_bundle.value,
                           f"jobs/{job_id}/{_recipe.bundle}", "application/gzip",
                           workspace / _recipe.bundle,
                           required=is_required_class(spec.name, ArtifactType.mesh_bundle.value),
                           chunks=lambda: bundle_chunks(_entries, _opener()))
    else:
        _fd, _tmpname = tempfile.mkstemp(prefix="bundle_", suffix=".tar.gz", dir=str(workspace))
        os.close(_fd)
        _tmp = Path(_tmpname)
        # DETERMINISTIC bundle: gzip mtime=0 and normalised tar entries (mtime/uid/gid/names),
        # so the SAME content yields the SAME checksum across rebuilds. Otherwise a same-attempt
        # retry would look like different content and trip the conflict guard.
        def _norm(ti: tarfile.TarInfo) -> tarfile.TarInfo:
            ti.mtime = 0
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            return ti

        with gzip.GzipFile(filename="", fileobj=open(_tmp, "wb"), mode="wb", mtime=0) as _gz:  # noqa: SIM115
            with tarfile.open(fileobj=_gz, mode="w") as _ctar:
                for _rel in sorted(_members):
                    _cp = workspace / _rel
                    if _cp.exists():          # optional members ship when present
                        _ctar.add(_cp, arcname=f"{_recipe.prefix}/{_rel}", filter=_norm)
        verify_archive(_tmp, spec)
        scratch.append(_tmp)
        _bundle = _Planned(ArtifactType.mesh_bundle, ArtifactType.mesh_bundle.value,
                           f"jobs/{job_id}/{_recipe.bundle}",
                           "application/gzip", _tmp,
                           required=is_required_class(spec.name,
                                                      ArtifactType.mesh_bundle.value))

    plan.append(_bundle)

    # THE REVIEW SEED (VER-17): what a second look at this mesh needs, so it works on any worker - this
    # attempt sits only on this machine's disk. Internal: the viewer_data class is never offered for
    # download. Optional: a seed that cannot be made never costs the user their mesh.
    from meshpipeline.application import review_seed
    from meshpipeline.artifact_keys import review_seed_key
    _sfd, _sname = tempfile.mkstemp(prefix="review_seed_", suffix=".tgz", dir=str(workspace))
    os.close(_sfd)
    _seed = Path(_sname)
    scratch.append(_seed)
    # this delivery's own scratch files (their names are random) stay out, so a repeated delivery of
    # the same attempt stores the same bytes and never trips the conflict guard
    if review_seed.pack(str(job_id), workspace, _seed, skip=scratch):
        plan.append(_Planned(ArtifactType.viewer_data, review_seed.SEED_LOGICAL_KEY,
                             review_seed_key(str(job_id)), "application/gzip", _seed, required=False))
    # THE DELIVERED MESH, FOR THE CHAT (CHAT-llm10): a few of the reviewer's own pictures of this mesh and their
    # captions, kept so the chat can see how it came out. Internal and optional, as the seed (after it: not packed).
    from meshpipeline.application import chat_views
    for _logical, _key, _ctype, _path in chat_views.planned(str(job_id), workspace, scratch):
        plan.append(_Planned(ArtifactType.viewer_data, _logical, _key, _ctype, _path, required=False))
    return plan


def _orphan_descriptor(p: _Planned, stored, delivery_attempt: int) -> OrphanObject:
    return OrphanObject(object_key=p.object_key, checksum=stored.checksum,
                        size_bytes=stored.size_bytes, logical_key=p.logical_key,
                        artifact_type=p.artifact_type, delivery_attempt=delivery_attempt)


async def upload_job_artifacts(db, job_id: uuid.UUID, workspace: Path, *,
                               engine: str,
                               delivery_attempt: int = 0,
                               execution_generation: int = 0) -> ArtifactDeliveryReport:
    # delivery_attempt is the caller's retry_count (final_state["retry_count"]), NOT the
    # SimulationJob.current_attempt column, which can lag the in-flight attempt.
    workspace = Path(workspace)
    if not workspace.exists():
        # A success path with no workspace cannot have produced the promised deliverable.
        raise RequiredArtifactDeliveryError(
            f"workspace {workspace} does not exist - no deliverable to publish")

    store = get_object_store()
    artifact_repo = ArtifactRepository()
    scratch: list[Path] = []
    report = ArtifactDeliveryReport()

    try:
        plan = _build_plan(job_id, workspace, scratch, engine)
        report.planned = [p.artifact_type.value for p in plan]
        report.required = [p.artifact_type.value for p in plan if p.required]

        # FAIL CLOSED: a succeeded mesh run promises a deliverable. No required artifact in the plan
        # (e.g. the bundle marker never materialised) is a delivery failure, not an empty success.
        if not report.required:
            raise RequiredArtifactDeliveryError(
                f"no required deliverable was produced for job {job_id} - refusing to report success")

        for p in plan:
            # 1: local source must be a regular file (never follow a symlink out of the workspace).
            # A streamed one (RUN-7) has none: its bytes come from the exchange bucket.
            if p.chunks is None and not (p.local_path.is_file() and not p.local_path.is_symlink()):
                _msg = f"required source missing for {p.artifact_type.value}: {p.local_path}"
                if p.required:
                    raise RequiredArtifactDeliveryError(_msg)
                report.optional_failures.append(p.artifact_type.value)
                continue

            # 2: upload. A required upload failure aborts delivery (no orphan - nothing was stored).
            try:
                stored = (_upload_streamed(store, p, scratch_dir=workspace) if p.chunks is not None
                          else store.upload_file(local_path=p.local_path, object_key=p.object_key,
                                                 content_type=p.content_type))
            except Exception as exc:  # noqa: BLE001
                logger.warning("artifact_uploader: upload failed for %s key=%s: %s",
                               p.artifact_type.value, p.object_key, exc)
                if p.required:
                    raise RequiredArtifactDeliveryError(
                        f"required upload failed for {p.artifact_type.value}: {exc}") from exc
                report.optional_failures.append(p.artifact_type.value)
                continue

            _orphan_of = _orphan_descriptor(p, stored, delivery_attempt)

            # 3: integrity - the stored bytes must match the local file (size always; checksum when
            # the store reports an md5-shaped one). A corrupt/truncated object is NOT ready.
            _bad = (_verify_streamed(store, stored, p) if p.chunks is not None
                    else _verify_integrity(stored, p.local_path))
            if _bad:
                logger.warning("artifact_uploader: integrity check failed for %s key=%s: %s",
                               p.artifact_type.value, p.object_key, _bad)
                _o = _reconcile_or_delete(store, _orphan_of, report)
                if p.required:
                    raise RequiredArtifactDeliveryError(
                        f"required artifact {p.artifact_type.value} failed integrity: {_bad}",
                        orphans=[_o] if _o else [])
                report.optional_failures.append(p.artifact_type.value)
                continue

            # 4: register the Artifact row ATOMICALLY (INSERT … ON CONFLICT with an attempt CAS): the
            # DB, not a prior read, resolves concurrency, so two workers cannot duplicate a row and a
            # stale attempt cannot overwrite the winner. A row failure after a successful upload is an
            # ORPHAN: best-effort delete, else a durable reconciliation record.
            try:
                outcome = await artifact_repo.deliver_artifact(
                    db, job_id=job_id, logical_key=p.logical_key, artifact_type=p.artifact_type,
                    storage_key=stored.object_key, size_bytes=stored.size_bytes,
                    checksum=stored.checksum, delivery_attempt=delivery_attempt,
                    execution_generation=execution_generation)
            except Exception as exc:  # noqa: BLE001
                logger.warning("artifact_uploader: row write failed for %s key=%s: %s "
                               "(object stored - reconciling)", p.artifact_type.value, p.object_key, exc)
                _o = _reconcile_or_delete(store, _orphan_of, report)
                if p.required:
                    raise RequiredArtifactDeliveryError(
                        f"required artifact {p.artifact_type.value} could not be registered: {exc}",
                        orphans=[_o] if _o else []) from exc
                report.optional_failures.append(p.artifact_type.value)
                continue

            if outcome == DeliveryOutcome.conflict:
                # A different-content ready row exists at the same attempt: never overwrite it.
                logger.error("artifact_uploader: delivery CONFLICT for %s key=%s - a different ready "
                             "artifact already exists", p.artifact_type.value, p.object_key)
                _o = _reconcile_or_delete(store, _orphan_of, report)
                if p.required:
                    raise ArtifactDeliveryConflict(
                        f"required artifact {p.artifact_type.value} conflicts with an existing ready "
                        "deliverable - refusing to overwrite", orphans=[_o] if _o else [])
                report.optional_failures.append(p.artifact_type.value)
                continue

            # created / updated / idempotent / superseded → the logical artifact IS ready (superseded
            # means a NEWER attempt already delivered it, which still satisfies the contract).
            report.delivered.append({"type": p.artifact_type.value, "storage_key": stored.object_key,
                                     "size_bytes": stored.size_bytes, "checksum": stored.checksum,
                                     "outcome": outcome.value})
            report.stored.append(_orphan_of)
            logger.info("artifact_uploader: delivered %s (%d bytes, %s) - key=%s",
                        p.artifact_type.value, stored.size_bytes, outcome.value, stored.object_key)
    finally:
        for _t in scratch:
            try:
                _t.unlink()
            except Exception:  # noqa: BLE001
                pass

    return report


def _reconcile_or_delete(store, orphan: OrphanObject,
                         report: ArtifactDeliveryReport) -> OrphanObject | None:
    try:
        store.delete_object(object_key=orphan.object_key)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.error("artifact_uploader: could not delete orphan object %s: %s - durable "
                     "reconciliation record required", orphan.object_key, exc)
        report.orphans.append(orphan)
        return orphan


# #
# DELIVERY OF A SUCCEEDED RUN - deliver the mesh, or downgrade the run.
# Extracted from application/pipeline_run._run_async, where the retry loop and its downgrade sat as
# ~91 inline lines. One change reason: a succeeded mesh run MUST deliver its required artifact, and
# a run whose mesh cannot reach the user did not succeed. Reporting `succeeded` for an undelivered
# mesh hands the user a result they cannot fetch, so the downgrade belongs with the delivery it
# judges - not in the orchestrator that merely sequences it.
# ORDERING CONTRACT, unchanged: deliver FIRST, commit status ONCE afterwards. A client must never
# see `succeeded` before the mesh is fetchable, and an upload failure must never require flipping an
# already-committed `succeeded` back to `failed`.
# #

_DELIVERY_ATTEMPTS = 3


class RunDelivery(NamedTuple):

    delivered: list                          #: artifact rows the run may report; EMPTY on failure
    succeeded: bool
    failed_reason: FailedReason | None       #: set only when the run must be downgraded
    error: Exception | None


async def deliver_succeeded_run(session_factory, *, job_id: str, owner_id: str, workspace: str,
                                engine: str, delivery_attempt: int, execution_generation: int,
                                jlog, publish, persist_orphans,
                                fence_commit=None) -> RunDelivery:
    # `fence_commit(db)` is the orchestrator's: awaited in the registration transaction just before
    # it commits, it holds the claim under the job row's lock or raises StaleWorkerFenced. This
    # module stays neutral about ownership (it never reads or binds it), so the check is handed in
    # the way `publish` and `persist_orphans` are.
    from pathlib import Path as _Path

    from meshpipeline.contracts.execution_guard import StaleWorkerFenced
    from meshpipeline.errors import (
        FailureClass,
        classify_exception,
        failed_reason_for,
        record_dead_letter,
    )

    upload_exc: Exception | None = None
    delivered: list = []

    # No workspace to deliver FROM is itself a delivery failure - never a silent success.
    if not workspace:
        upload_exc = RuntimeError("no workspace to deliver artifacts from")
    else:
        for attempt in range(_DELIVERY_ATTEMPTS):
            report = None
            try:
                async with session_factory() as adb:
                    report = await upload_job_artifacts(
                        adb, uuid.UUID(job_id), _Path(workspace),
                        # the engine the EXECUTION resolved, not one guessed from the workspace:
                        # two engines share a deliverable marker
                        engine=engine,
                        delivery_attempt=delivery_attempt,
                        execution_generation=execution_generation,
                    )
                    # THE REGISTRATION IS FENCED UNDER THE FINALIZE'S LOCK. The orchestrator's
                    # ownership check before delivery is read-only, so an owner's cancel that
                    # commits between that check and this commit would otherwise leave artifact
                    # rows - download links - on a cancelled job. Taking the job row's lock here,
                    # in the rows' own transaction, serialises with the cancel: a fenced worker's
                    # rows roll back with this session and never become visible.
                    if fence_commit is not None:
                        await fence_commit(adb)
                    await adb.commit()
                # Any orphan whose immediate delete failed gets a DURABLE reconciliation record
                # (survives restart; a bounded reconciler cleans/adopts it safely).
                await persist_orphans(owner_id, job_id, getattr(report, "orphans", []))
                # Defence in depth: a normal return already guarantees every required artifact was
                # delivered (the uploader raises otherwise), but assert it so a future change cannot
                # quietly reintroduce a partial success.
                if not report.required_all_delivered():
                    raise RuntimeError(
                        "delivery report missing a required artifact despite normal return")
                delivered = report.delivered
                # the run's big files kept in the exchange bucket are in the artifact store now,
                # committed: their exchange copies go (RUN-7; the bucket's lifecycle backs this up)
                release_kept(_Path(workspace))
                # Delivery succeeds at most once per run, so the announcement is ONE operation
                # however many upload attempts preceded it.
                publish(job_id).note(
                    f"Packaged your mesh - {len(delivered)} file(s) ready to download",
                    op_id="delivered")
                return RunDelivery(delivered, True, None, None)
            except StaleWorkerFenced:
                # NOT A DELIVERY FAILURE, and nothing to retry or downgrade: this worker no longer
                # owns the job (its owner cancelled it, or a newer generation took it over). The
                # rows rolled back with the session; the objects it stored are nobody's, and the
                # reconciler cleans them. Nothing is announced - the job's owner speaks for it now.
                await persist_orphans(owner_id, job_id, list(getattr(report, "stored", []) or []))
                raise
            except Exception as exc:                      # noqa: BLE001 - classified below
                upload_exc = exc
                # Persist any orphans the failed attempt reported, so an undeletable object is
                # durably reconcilable even on the failure path.
                await persist_orphans(owner_id, job_id, getattr(exc, "orphans", []))
                jlog.warning("Artifact upload attempt %d/%d failed: %s",
                             attempt + 1, _DELIVERY_ATTEMPTS, exc)
                if attempt < _DELIVERY_ATTEMPTS - 1:
                    await asyncio.sleep(2 ** attempt)

    # DELIVERY FAILED (store unreachable, a required deliverable that could not be uploaded AND
    # registered, or no workspace at all). Downgrade to a SYSTEM failure; the caller's single status
    # commit records it. Reporting `succeeded` would hand the user a result they cannot fetch.
    sf = classify_exception(upload_exc, "minio") if upload_exc else None
    fc = sf.failure_class if (sf and sf.failure_class.is_system) else FailureClass.DEPENDENCY_DOWN
    jlog.error("Artifact delivery FAILED - marking job FAILED (delivery failure, not success) - "
               "job_id=%s: %s", job_id, upload_exc)
    try:
        reason = FailedReason(failed_reason_for(fc))
    except ValueError:
        reason = FailedReason.unhandled
    record_dead_letter(job_id, fc, "minio", f"artifact delivery failed: {upload_exc}")
    try:
        from meshpipeline.metrics import failure as _mfail
        _mfail(fc.value, "minio")
    except Exception:                                     # noqa: BLE001 - metrics never fail a run
        pass
    # The terminal verdict is application-rendered by the caller (delivery_failed category); no
    # message is set here so a single renderer owns the closing.
    publish(job_id).error("Your mesh was built and reviewed, but we could not store it for "
                          "download - this is our fault, not your geometry's. Nothing has "
                          "been delivered.", op_id="delivery-failed")
    return RunDelivery([], False, reason, upload_exc)
