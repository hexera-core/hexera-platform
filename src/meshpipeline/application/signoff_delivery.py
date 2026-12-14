# Responsibility: Write the sign-off report of a delivered run (RESULT-5) on the worker at the end of the run, store
#                 it and bind it to the job, so the result screen's Report button and the Download menu hand it over.
# Boundaries: The page is render/signoff_report.py's; its rows are the final result's own (final_result.signoff_lines,
#             from the same TerminalAssembly the terminal commit renders) and the manifest's requirement report. This
#             module only gathers them from the workspace and stores the bytes. NOTHING HERE MAY END A RUN: every
#             failure is logged and swallowed, except being fenced, which the caller must see.
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

SIGNOFF_LOGICAL_KEY = "signoff_report"
#: a picture bigger than this is left out of the page (the page is one file; four reviewer screens are ~1 MB)
MAX_PICTURE_BYTES = 3 * 1024 * 1024


def _purpose_words(purpose: str, view: dict) -> str:
    fea = view.get("fea") if isinstance(view.get("fea"), dict) else {}
    p = str(purpose or "").lower()
    if "therm" in p:
        return "Thermal analysis"
    if fea:
        return "Structural analysis (FEA)"
    return "Flow analysis (CFD)"


def _part_name(geometry_name: str) -> str:
    name = Path(str(geometry_name or "")).name
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.strip() or "Your part"


def _pictures(workspace: Path) -> list[dict]:
    """The reviewer's pictures (application/chat_views.pick), each as a data URL so the page stands alone - PIC-look1:
    each in its user's copy (the viewport's look, render/user_look) when the review drew one, else as the reviewer saw
    it. A copy is see-through; the report has no background setting, so it is put on the viewport's default charcoal
    (user_look.report_png) - opaque, as a printed page needs."""
    try:
        from meshpipeline.application.chat_views import pick
        from meshpipeline.render.user_look import report_png, user_path
        out = []
        for path, caption in pick(workspace):
            copy, data = user_path(path), b""
            if copy.is_file() and copy.stat().st_size:
                try:
                    data = report_png(copy.read_bytes())
                except Exception:  # noqa: BLE001 - a copy that cannot be read: the reviewer's own picture
                    logger.warning("signoff report: the user's copy %s could not be read", copy.name, exc_info=True)
            if not data:
                data = Path(path).read_bytes()
            if len(data) > MAX_PICTURE_BYTES:
                continue
            cap = str(caption or "")
            out.append({"src": "data:image/png;base64," + base64.b64encode(data).decode("ascii"),
                        "caption": cap[:1].upper() + cap[1:]})
        return out
    except Exception:  # noqa: BLE001 - a page without pictures is still the page
        logger.warning("signoff report: the reviewer's pictures could not be read", exc_info=True)
        return []


def build_id() -> str:
    """The build the run ran on: the package version and the git tree the image was built from - "" when the image
    was built without one (the Dockerfile's default is the word "unknown"): the report then has no build line at all,
    never "unknown" or a guess, and it appears by itself the day the build passes its tree."""
    from meshpipeline import __version__
    from meshpipeline.settings.env import optional_env
    tree = str(optional_env("MESH_SOURCE_TREE", "") or "").strip()
    if not tree or tree.lower() == "unknown":
        return ""
    return f"{__version__} ({tree[:12]})"


def report_html(result, *, workspace: str | Path, geometry_name: str = "", when: datetime | None = None) -> str:
    """The sign-off report page of one delivered result (a final_result.FinalResult) from its workspace. "" when the
    run delivered nothing. Raises only on a workspace it cannot read at all - the caller swallows that."""
    from meshpipeline.application.final_result import TerminalStatus, signoff_lines
    from meshpipeline.render.signoff_report import VIEW_FILE, facts_of, signoff_html
    if result.status != TerminalStatus.succeeded:
        return ""
    ws = Path(workspace)
    try:
        manifest = json.loads((ws / "mesh_manifest.json").read_text())
    except Exception:  # noqa: BLE001 - no manifest: no asks to list, the rest stands
        manifest = {}
    q = manifest.get("quality") if isinstance(manifest, dict) else None
    req = q.get("requirements") if isinstance(q, dict) else None
    try:
        view = json.loads((ws / VIEW_FILE).read_text())
    except Exception:  # noqa: BLE001 - no view kept: no quality table, the rest stands
        view = {}
    when = when or datetime.now(UTC)
    facts = facts_of(signoff_lines(result), part=_part_name(geometry_name), when=when.strftime("%d %B %Y").lstrip("0"),
                     purpose=_purpose_words(result.purpose, view), requirements=req, view=view,
                     pictures=_pictures(ws), build=build_id())
    return signoff_html(facts)


async def deliver_signoff_report(session_factory, *, job_id: str, result, workspace: str, geometry_name: str = "",
                                 owner_id: str = "", delivery_attempt: int = 0, execution_generation: int = 0,
                                 fence_commit=None) -> str:
    """Write, store and bind the sign-off report. Returns the outcome's name, or "" (nothing delivered, or a failure
    that was logged). Content-addressed key, as the repair report's (repair_report_delivery)."""
    if not workspace:
        return ""
    from meshpipeline.artifact_keys import signoff_report_key
    from meshpipeline.contracts.execution_guard import StaleWorkerFenced
    from meshpipeline.persistence.models import ArtifactType
    from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository
    object_key = ""
    scratch: Path | None = None
    stored = None
    try:
        html = report_html(result, workspace=workspace, geometry_name=geometry_name)
        if not html:
            return ""
        body = html.encode("utf-8")
        object_key = signoff_report_key(str(job_id), hashlib.sha256(body).hexdigest())
        from meshpipeline.contracts.object_storage import get_object_store
        fd, name = tempfile.mkstemp(prefix="signoff_", suffix=".html")
        os.close(fd)
        scratch = Path(name)
        scratch.write_bytes(body)
        stored = get_object_store().upload_file(local_path=scratch, object_key=object_key,
                                                content_type="text/html; charset=utf-8")
        async with session_factory() as db:
            outcome = await ArtifactRepository().deliver_artifact(
                db, job_id=uuid.UUID(str(job_id)), logical_key=SIGNOFF_LOGICAL_KEY,
                artifact_type=ArtifactType.signoff_report, storage_key=object_key,
                size_bytes=int(stored.size_bytes or 0), checksum=stored.checksum,
                delivery_attempt=delivery_attempt, execution_generation=execution_generation)
            if fence_commit is not None:
                await fence_commit(db)
            await db.commit()
        logger.info("signoff_delivery: %s key=%s bytes=%d - job_id=%s", outcome.value, object_key, len(body), job_id)
        return outcome.value
    except StaleWorkerFenced:
        logger.warning("signoff_delivery: fenced before the row committed - job_id=%s", job_id)
        raise
    except Exception as exc:  # noqa: BLE001 - the report is a reading aid; the mesh is the deliverable
        logger.warning("signoff_delivery: the sign-off report was not delivered (%s) - the run is unaffected - "
                       "job_id=%s", exc, job_id, exc_info=True)
        if object_key and stored is not None:
            from meshpipeline.application.repair_report_delivery import _discard_orphan
            await _discard_orphan(session_factory, object_key, job_id=job_id, owner_id=owner_id,
                                  logical_key=SIGNOFF_LOGICAL_KEY, artifact_type=ArtifactType.signoff_report,
                                  delivery_attempt=delivery_attempt, stored=stored)
        return ""
    finally:
        if scratch is not None:
            scratch.unlink(missing_ok=True)


__all__ = ["MAX_PICTURE_BYTES", "SIGNOFF_LOGICAL_KEY", "build_id", "deliver_signoff_report", "report_html"]
