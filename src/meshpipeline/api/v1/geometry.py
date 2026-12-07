# Responsibility: Serve the geometry check to the console - what the scout proposed and the
# pictures it drew - and record what the user confirmed on it, in the session the intake reads.
# A check is served through the application's time box, so a step whose worker died reads as
# failed with a reason and a way on (a retry, or the chat), never as a spinner that never ends.
# Boundaries: transport. It reads and writes the check's stored objects and the session's declared
# fields; it judges nothing, draws nothing and calls no model itself (a requirement's reply that comes with the
# parts checklist's poll is the intake's own, agents/intake/plan_reply).
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

import meshpipeline.settings.geometry_check as gcfg
from meshpipeline.api.schemas.chat import FACE_ID_PATTERN, MAX_FACES, FaceRef
from meshpipeline.api.security import org_dep, owner_dep

logger = logging.getLogger(__name__)
router = APIRouter()

STATUS_OFF, STATUS_NONE = "off", "none"
_PICTURE_URL_TTL = timedelta(hours=1)

# The declaration's words and the patch shape live with the application, where a unit changed in
# the chat re-reads them too; the route re-exports them for its callers.
from meshpipeline.application.geometry_confirmation import (  # noqa: E402
    CONFIRMED_MARK,
    confirmation_message,
    patches_from,
    with_declaration,
)


class ConfirmedOpening(BaseModel):
    id: int
    name: str = Field(min_length=1, max_length=40)
    role: Literal["inlet", "outlet", "not_an_opening"]
    centroid_mm: list[float] | None = None
    diameter_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    #: AN ANNULUS, as the check measured it (cad/scout): the diameter of the centre rod or hub
    #: standing in the bore, and the area the flow crosses between them. Sent back as the
    #: proposal carried them; anything that is no positive length or area is dropped.
    inner_diameter_mm: float | None = None
    flow_area_mm2: float | None = None
    #: Which way the mouth faces, out of the part: the check's own measurement, for an opening it
    #: proposed and for one the user added on an open end alike. Unit-free, so a change of unit
    #: leaves it as it is. Stored as a unit vector; three numbers that are no direction are dropped.
    normal: list[float] | None = None

    @field_validator("normal")
    @classmethod
    def _normal_is_a_direction(cls, v):
        import math
        if v is None or len(v) != 3 or not all(math.isfinite(x) for x in v):
            return None
        length = math.sqrt(sum(x * x for x in v))
        return [x / length for x in v] if length > 0 else None

    @field_validator("inner_diameter_mm", "flow_area_mm2")
    @classmethod
    def _a_positive_size(cls, v):
        import math
        return v if v is not None and math.isfinite(v) and v > 0 else None


#: the confirmation refused because the marked faces could not be checked (the face map unreadable just now)
MARKS_UNCHECKED = ("The faces you marked could not be checked just now, so nothing was confirmed. Please confirm "
                   "again; your marks are kept.")
#: the marks the form could not show were stored in a confirmation that cannot be read back (not a record)
MARKS_UNREADABLE = ("The faces you marked before can no longer be read, so nothing was confirmed. Mark them again, "
                    "or untick the box to confirm without simplifying.")
#: some marked faces are not on the session's face map (the check ran again while the form was open)
MARKS_GONE = ("Some of the faces you marked are no longer on the model as checked now, so nothing was confirmed. "
              "Reload the part and mark them again, or confirm without marks.")
#: a mark sent without the token of the face map it was read on (MarkRef.map, from face_at's or face_by_id's answer):
#: nothing says which faces it names, and no reload of the part changes that - so not MARKS_GONE
MARKS_UNPLACED = ("The faces you marked came without the model they were marked on, so nothing was confirmed. Mark them "
                  "again on the part (each mark carries the `map` of the face it was read on).")
#: the session's face map is gone (the check re-ran or kept none): the marks name faces nothing can check
MARKS_NO_MAP = ("The model's faces are no longer available to check the faces you marked against, so nothing was "
                "confirmed. Reload the part and mark them again, or confirm without marks.")


def _refuse_a_face_held_and_loaded(body) -> None:
    """422 in plain words when one face is marked both held and loaded for a ticked simplification."""
    if body.simplify and {f.id for f in body.simplify_held} & {f.id for f in body.simplify_loaded}:
        raise HTTPException(422, "A face cannot be both where the part is held and where it is loaded.")


async def _hidden_marks_kept(session_id: str, body) -> dict:
    """The marks an earlier confirmation stored that the form could not show again (it says so: `simplify_marks_lost`,
    as the proposal served it) - kept when the tick is confirmed again with none sent: the form had none to send back,
    and dropping them would let the run remove a feature on a face the customer marked. The worker finds each on the
    part by its size and place (cad/simplify resolve_picks). Never marks a form DID show: sent back without them, the
    customer removed them - judged by what the form showed, never by the map at confirm time (a re-check between the
    draw and Proceed would bring them back). {} otherwise. A store that cannot be read refuses the confirmation (503),
    to be pressed again - the marks are not dropped unchecked."""
    if not body.simplify or not body.simplify_marks_lost or body.simplify_held or body.simplify_loaded:
        return {}
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        raw = await asyncio.to_thread(_stored_bytes, get_object_store(),
                                      check_object_key(str(session_id), "confirmed.json"))
    except Exception as exc:  # noqa: BLE001 - said, and nothing is stored: the customer confirms again
        logger.warning("geometry confirm: the marks confirmed before could not be read (%s) - refused, to be "
                       "confirmed again", type(exc).__name__)
        raise HTTPException(503, MARKS_UNCHECKED) from exc
    try:
        stored = json.loads(raw) if raw else {}
    except (ValueError, TypeError) as exc:
        # READ BUT NOT A RECORD: the same bytes every press - never "confirm again" (503) forever. The marks it held
        # cannot be kept unread: the customer marks them again (or unticks to drop them)
        logger.warning("geometry confirm: the stored confirmation is not a record (%s) - its marks cannot be kept",
                       type(exc).__name__)
        raise HTTPException(409, MARKS_UNREADABLE) from exc
    if not isinstance(stored, dict):
        # PARSED BUT NOT A RECORD (a list, a scalar): as unreadable as one that does not parse - never kept as none
        raise HTTPException(409, MARKS_UNREADABLE)
    faces = stored.get("simplify_faces") if stored.get("simplify") is True else None
    if not isinstance(faces, dict) or not (faces.get("held") or faces.get("loaded")):
        return {}
    return dict(faces)


async def _marked_faces(session_id: str, body) -> dict:
    """The supports and loads marked for simplification, re-read against the session's face map: {"held", "loaded",
    "diag_m"}, or {} when simplification is not ticked or nothing is marked. One role alone is kept: its faces are
    protected and the check uses the standard load (cad/simplify/simplify.py). A face marked both held and loaded
    refuses the confirmation (422) in plain words; a face not on the map (the check re-ran while the form was open)
    refuses it (409, MARKS_GONE), as does a mark made on another map than the session's (its `map` token) and NO face
    map at all (MARKS_NO_MAP), to be marked again on the reloaded part; a mark with no token is refused 422
    (MARKS_UNPLACED). A face map that cannot be READ (the store failed) refuses the confirmation
    (503), to be pressed again: the marks were made, and a mark promises its features are kept - dropped unchecked, the
    run would remove a feature on a face the customer marked."""
    if not (body.simplify and (body.simplify_held or body.simplify_loaded)):
        return {}
    from meshpipeline.application import face_pick
    _refuse_a_face_held_and_loaded(body)
    if any(not f.map for f in [*body.simplify_held, *body.simplify_loaded]):
        raise HTTPException(422, MARKS_UNPLACED)
    try:
        # ONE READ of the map and its token: every mark is checked, measured and stored against the same map, never
        # one map's faces with another's token (a check that keeps a new map while the confirmation runs)
        fm, scale, token = await asyncio.to_thread(face_pick.snapshot, session_id)
    except Exception as exc:  # noqa: BLE001 - said, and nothing is stored: the customer confirms again
        logger.warning("geometry confirm: the face map could not be read (%s) - refused, to be confirmed again",
                       type(exc).__name__)
        raise HTTPException(503, MARKS_UNCHECKED) from exc
    if fm is None:
        # NO MAP AT ALL: every mark would be dropped and the run would use the standard load with nothing protected -
        # a feature on a face the customer marked could be removed. Refused instead: the stage they reload offers
        # marking only where there is a map to mark on
        raise HTTPException(409, MARKS_NO_MAP)
    try:
        held, dropped = face_pick.verify_on(fm, scale, [f.model_dump() for f in body.simplify_held])
        loaded, dropped_l = face_pick.verify_on(fm, scale, [f.model_dump() for f in body.simplify_loaded])
        diag_m = face_pick.diag_on(fm, scale)
    except Exception as exc:  # noqa: BLE001 - a map that cannot be read through: refused, to be confirmed again
        logger.warning("geometry confirm: the marked faces could not be checked (%s) - refused, to be confirmed again",
                       type(exc).__name__)
        raise HTTPException(503, MARKS_UNCHECKED) from exc
    if any(f.map != token for f in [*body.simplify_held, *body.simplify_loaded]):
        # MADE ON ANOTHER MAP (the check ran again while the form was open, or the marks shown again were stored
        # against an older map): the faces may be numbered anew, so the same id can be ANOTHER face - kept, the check
        # would protect and load the wrong one. Refused, to be marked again on the part as it is checked now
        raise HTTPException(409, MARKS_GONE)
    if dropped or dropped_l:
        # A MARK IS A PROMISE its features are kept: one dropped would leave them unprotected (and a role lost would
        # change the load case), so the confirmation is refused, to be marked again - never stored without it
        raise HTTPException(409, MARKS_GONE)
    return {"held": held, "loaded": loaded, "diag_m": diag_m, "map": token}


class MarkRef(FaceRef):
    """A face marked held or loaded on the stage: a picked face, with the token of the face map it was read on (the
    `map` of face_at's and face_by_id's answers, or of the marks shown again). A mark on another map than the
    session's is refused (_marked_faces): a check run again may number the faces anew."""
    map: str = Field(default="", max_length=64)


class ConfirmIn(BaseModel):
    #: the registry's kinds (contracts/geometry_fields INPUT_KIND_OPTIONS); a test holds them equal.
    #: Required, except for a whole thermal model, whose kind and flow the server sets.
    input_kind: Literal["body-surface", "fluid-domain", "solid-body", "solid-assembly"] | None = None
    flow: Literal["internal", "external"] | None = None
    #: THE DETAIL LEVEL the user picked on a thermal model's panel (Quick look, Standard, Fine), in
    #: the mesher's fidelity words: said in the declaration as the user's own choice.
    detail: Literal["draft", "standard", "max"] | None = None
    openings: list[ConfirmedOpening] = []
    seed_point_mm: list[float] | None = None
    size_mm: list[float] | None = None
    part: str = Field(default="", max_length=80)
    # a body in a flow: which way the fluid travels, how long the part is along it, how far the
    # far field reaches in those lengths, and whether the part stands on the ground
    flow_axis: Literal["+x", "-x", "+y", "-y", "+z", "-z", "unknown"] | None = None
    reference_length_mm: float | None = Field(default=None, gt=0)
    #: Whether the user typed the reference length themselves. Left false, a length that is the
    #: part's extent along another axis than the flow's - the check's guess, left behind when the
    #: axis was turned - is corrected to the length along the flow when the form is confirmed.
    reference_length_typed: bool = False
    extents: dict[str, float] | None = None
    grounded: bool = False
    #: WHICH WAY IS UP: the axis of the part that points to the sky, as the stage proposed it or
    #: the user turned it. It turns the views of the part and of its mesh, never the file; left
    #: out, the part is shown as drawn (+z).
    up_axis: Literal["+z", "-z", "+y", "-y", "+x", "-x"] | None = None
    #: THE SCALE THE NUMBERS WERE READ UNDER: metres per unit of the file, as the scout assumed
    #: it when the form was drawn (served on the proposal, sent back with it). A triangle file's
    #: numbers are read as millimetres until the unit is confirmed; when the confirmed unit
    #: differs, every length above is re-read in it before anything is declared.
    scale_to_m: float | None = Field(default=None, gt=0)
    #: THE UNIT THE USER SAYS THE FILE IS IN, from the unit box beside the sizes on the stage. One
    #: that differs from what the session holds (the file's own declaration, or an earlier
    #: answer) is recorded as the user's, exactly as a chat answer is.
    unit: Literal["mm", "cm", "m", "in"] | None = None
    #: SET BY THE SERVER, never taken from the form: the upload's converter fixed the unit (an
    #: ECXML model's geometry is millimetres), so the declaration tells the intake never to ask it.
    unit_fixed: bool = False
    #: SET BY THE SERVER with `unit_fixed`: why the converter's unit is the one (an ECXML model
    #: states its lengths in metres and was converted exactly into millimetres), said in the chat so
    #: a user who knows the source's unit reads that both are true instead of correcting it.
    unit_fixed_reason: str = ""
    #: AN ASSEMBLY'S REGIONS, as the check read them from the file (one per solid, and the fluid):
    #: filled by the server from the check when the form does not send them, and named in the
    #: declaration so the intake knows each part is its own region.
    regions: list[str] | None = None
    #: SET BY THE SERVER, never taken from the form: why the openings have the roles they have,
    #: when the uploaded file declares them (geometry_check.declared_openings_reason) and the user
    #: kept those roles - said in the declaration and carried into the brief.
    openings_reason: str = ""
    #: SET BY THE SERVER from the stored check, never taken from the form: "thermal" when the upload
    #: is a whole thermal model (contracts/intake_formats check_mode), whose air box's sides are the
    #: file's - so a confirmation with no openings declares none and asks nothing about them.
    check_mode: str = ""
    #: SET BY THE SERVER for an FEA part (check_mode "fea"), from the stored check, never the form:
    #: how many bodies the file has, and what the clean check found - said in the declaration.
    bodies: int | None = None
    clean_summary: str = ""
    #: AN FEA ASSEMBLY'S ONE QUESTION, "How are the parts connected?" (design 14): bonded (welded or
    #: glued, the default) or contact (the parts can slide or separate). Sent by the stage; checked
    #: and defaulted by the server, said in the declaration, and read into the run from the stored
    #: confirmation (application/fea_check.confirmed_connection).
    fea_connection: str = ""
    #: SET BY THE SERVER for an FEA assembly, from the stored check: its parts, in plain words.
    parts_summary: str = ""
    #: SET BY THE SERVER for an FEA assembly: where its parts meet, in the stage's own words
    #: (application/fea_check.joints_words), so the chat counts the joints the stage counted.
    joints_summary: str = ""
    #: PLAN-fea-18: the stage's switch for the small-gap joins (on unless the user switched it off);
    #: read into the run from the stored confirmation (application/fea_check.confirmed_gap_joins).
    fea_gap_joins: bool | None = None
    #: SET BY THE SERVER for an FEA assembly with small-gap joints: what the switch decided, in words.
    gap_summary: str = ""
    #: SHSTAGE-5: SET BY THE SERVER at Proceed (application/shell_check.settle): "shell" only when the user's words
    #: asked for one, else "solid" - whatever a client sends here is ignored (the stage has no pick). Said in the
    #: declaration and read into the run from the stored confirmation.
    fea_mesh_as: str = ""
    #: SET BY THE SERVER with the settled choice: "shell (words)" when a shell was asked for ("" otherwise), and
    #: the declaration line that says it.
    fea_mesh_as_picked: str = ""
    mesh_as_summary: str = ""
    #: SHSTAGE-8: A SHELL'S ELEMENTS, "quads" or "triangles", from the shell line's one choice. Sent by the stage; the
    #: server keeps it only when it is the user's own click (it differs from where the control started) - "" when
    #: the control was left as it started, the notes and settings then decide as the run reads them. Read into the
    #: run from the stored confirmation (application/shell_elements.confirmed).
    fea_shell_elements: str = ""
    #: SET BY THE SERVER with it: where the elements in force came from ("stage", "notes", "settings", "default").
    fea_shell_elements_by: str = ""
    #: SURF-4: SET BY THE SERVER at Proceed for a file that is a surface: the wall thickness the user's words gave,
    #: in millimetres (None: none given - the run delivers the shell with its thickness not set). Whatever a client
    #: sends here is ignored. Read into the run from the stored confirmation (application/surface_check).
    fea_shell_thickness_mm: float | None = None
    #: INS-8: THE LEAK SIZE, in the reading's millimetres, when the check found leaks in the
    #: surface: every leak up to that wide is closed for the mesh (never in the file). Sent by the
    #: stage's switch and box; left out, the check's proposal; 0 switches it off. Checked by the
    #: server, said in the declaration and read into the run from the stored confirmation
    #: (application/geometry_confirmation.confirmed_leak_closing).
    close_leaks_mm: float | None = Field(default=None, ge=0)
    #: SET BY THE SERVER with `close_leaks_mm`: what the switch decided, in words.
    leaks_summary: str = ""
    #: PLAN-fea-19/20: the stage's choices for single pairs - by pair key ("Part_1|Part_3") or as rows -
    #: each {"type": bonded|contact|off, "keep": Part_k (an overlap), "reach_mm"}. Checked by the
    #: server and kept only where it differs from the rule; read into the run from the stored
    #: confirmation (application/fea_check.confirmed_pairs).
    fea_pairs: dict | list | None = None
    #: SET BY THE SERVER for an FEA assembly: the pairs the user set, in words.
    pairs_summary: str = ""
    #: PLAN-fea-22: the size the user picked on the stage ("full" or "quicker"), checked against what the check
    #: offered; read into the run from the stored confirmation (application/fea_check.confirmed_plan_choice).
    fea_plan: str = ""
    #: SET BY THE SERVER: the size choice in words, for the declaration.
    plan_summary: str = ""
    #: CRS v5 beta, Decision 1: the form's three-way choice - "meshing" (Repair + mesh, the
    #: default), "standalone" (Repair CAD only: the run delivers a fixed STEP and meshes nothing) or
    #: "off" (Mesh only: no repair). Left out, the default. Read into the run's dispatch payload from
    #: the stored confirmation (application/geometry_confirmation.confirmed_repair_goal).
    #: "off" is the form's "Mesh my file as uploaded (skip CAD repair)" box.
    repair_goal: Literal["meshing", "standalone", "off"] | None = Field(
        default=None,
        description=(
            "What this run does with your CAD. \"meshing\" (the default when omitted): check and "
            "repair the CAD, then mesh the repaired part. \"standalone\": repair the CAD and return "
            "the repaired STEP; no mesh. \"off\": mesh your file exactly as uploaded - the CAD "
            "repair is skipped entirely (no repair check, no repair), and the run says \"Repair "
            "skipped at your request; meshing your file as uploaded\". Any other value is refused "
            "with 422."),
        examples=["off"])
    #: "Auto-accept repairs (skip review)": only when the organisation allows it (its owner's
    #: setting, application/repair_settings) - refused with 403 otherwise. Default False: changes
    #: past the auto-accept threshold wait for the review screen.
    repair_auto_accept: bool = False
    #: "Simplify for faster solves" on the FEA form: the run may remove small holes and fillets
    #: that a local simulation check says barely change the result. Only offered where the
    #: deployment has CAD simplification on (the proposal's `simplify_available`); read into the
    #: run from the stored confirmation (application/geometry_confirmation.confirmed_simplify_choice).
    simplify: bool = False
    #: WHERE THE PART IS HELD AND LOADED, marked on the stage for simplification only (NOTE-17 picks): the check
    #: solves under them and never removes a feature on them. Both, or one role alone (its faces are kept, under the
    #: standard load); re-read against the face map.
    simplify_held: list[MarkRef] = Field(default_factory=list, max_length=MAX_FACES)
    simplify_loaded: list[MarkRef] = Field(default_factory=list, max_length=MAX_FACES)
    #: the form showed the confirmed marks as ones it could not show again (the proposal's `simplify_marks_lost`): sent
    #: with none, they are kept (_hidden_marks_kept). Never judged at confirm time - a re-check between the form's
    #: draw and Proceed would bring back marks the customer removed from a form that DID show them
    simplify_marks_lost: bool = False

    @field_validator("extents")
    @classmethod
    def _extents_are_positive_lengths(cls, v):
        if v is None:
            return v
        import math
        allowed = {"upstream", "downstream", "lateral", "vertical"}
        bad = sorted(k for k in v if k not in allowed)
        if bad:
            raise ValueError(f"unknown far-field margin(s): {', '.join(bad)}")
        for k, x in v.items():
            if not (isinstance(x, (int, float)) and math.isfinite(x) and x > 0):
                raise ValueError(f"the {k} margin must be a positive number of body lengths")
        return {k: float(x) for k, x in v.items()}


# The hold's words and rule live with the application; the route re-exports them for its callers.
from meshpipeline.application.geometry_hold import (  # noqa: E402
    CONTINUE_TEXT,
    DRAWING_MARK,
    HOLD_REPLY,
    purpose_from,
    should_hold,
)

REEXPORTED = (CONTINUE_TEXT, DRAWING_MARK, HOLD_REPLY, purpose_from, should_hold,
              CONFIRMED_MARK, confirmation_message, patches_from, with_declaration)


async def _owned_session(session_id: uuid.UUID, owner_id: str, organization_id: str):
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    from meshpipeline.persistence.session import get_db

    async with get_db() as db:
        session = await SessionRepository().get_for_owner(db, session_id, owner_id,
                                                          organization_id=organization_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    return session


def _read_json(object_key: str) -> dict | None:
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        return json.loads(get_object_store().get_bytes(object_key=object_key))
    except ObjectNotFound:
        return None


def _stored_bytes(store, object_key: str) -> bytes | None:
    """The object's bytes as they stand, or None when there is none."""
    from meshpipeline.contracts.object_storage import ObjectNotFound

    try:
        return store.get_bytes(object_key=object_key)
    except ObjectNotFound:
        return None


def _put_bytes(store, object_key: str, data: bytes) -> None:
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as fh:
        fh.write(data)
        tmp = Path(fh.name)
    try:
        store.upload_file(local_path=tmp, object_key=object_key)
    finally:
        tmp.unlink(missing_ok=True)


def _take_back(store, object_key: str, *, ours: bytes, earlier: bytes | None, session_id: str) -> None:
    """Put the confirmed copy back as it stood before a confirmation that did not land: the copy
    an earlier confirmation stored, when there was one - the session still holds that one's
    declaration, and the hold and the read go by the copy - else none at all. A copy another
    confirmation has written since is that one's, and stays. Best effort: the store may be what
    broke, and the error the user sees is the confirmation's own."""
    try:
        if _stored_bytes(store, object_key) != ours:
            return
        if earlier is None:
            store.delete_object(object_key=object_key)
        else:
            _put_bytes(store, object_key, earlier)
    except Exception:  # noqa: BLE001
        logger.warning("geometry check: could not take back the stored confirmation - session_id=%s", session_id)


async def _with_stand(session_id: str, facts, session, owner_id: str, organization_id: str):
    """NOTE-26: the check's facts with the stage card's count for nothing typed (application/plan_cost.stand) when it
    is kept for this sizing and this team standard; when it is not, it is asked for (once a while) and the facts are
    served as they are. Never raises."""
    from meshpipeline.application import fea_check
    got = (facts or {}).get(fea_check.PLAN_FACT_KEY) if isinstance(facts, dict) else None
    if not isinstance(got, dict) or not got.get("sized"):
        return facts
    try:
        from meshpipeline.application import part_matches as PM
        from meshpipeline.application import plan_cost
        standard = await _meshing_standard_of(organization_id)
        held = await asyncio.to_thread(plan_cost.stand_for, session_id, facts, standard)
        if held is None:
            await asyncio.to_thread(PM.enqueue_stand, session_id, facts, owner_id=owner_id,
                                    request_txt=str(getattr(session, "request_txt", "") or ""), standard=standard)
            return facts
        return {**facts, fea_check.PLAN_FACT_KEY: {**got, "stand": dict(held.get("row") or held["side"])}}
    except Exception as exc:  # noqa: BLE001 - the card shows the sizing's own count
        logger.warning("geometry check: the card's count was not read (%s) - session_id=%s", type(exc).__name__,
                       session_id)
        return facts


async def _meshing_standard_of(organization_id: str) -> dict | None:
    """SHSTAGE-8: the team's meshing standard, for where a shell's element choice starts (its kept reading only:
    no model is asked); None with none, or when it cannot be read (the control then starts on the notes or Quads)."""
    if not organization_id:
        return None
    try:
        from meshpipeline.application import meshing_standard_service
        from meshpipeline.persistence.session import get_db

        async with get_db() as db:
            return await meshing_standard_service.for_dispatch(db, organization_id=organization_id)
    except Exception as exc:  # noqa: BLE001 - a setting never breaks the stage
        logger.warning("geometry check: the meshing standard could not be read (%s)", type(exc).__name__)
        return None


@router.get("/{session_id}/check")
async def get_check(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                    organization_id: str = Depends(org_dep)) -> dict:
    """The check as it stands: `off` (feature disabled), `none` (not started), `pending`,
    `ready` (with the proposal and picture links), `unsupported` or `failed` (with a reason)."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        return {"status": STATUS_OFF}
    session = await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application.geometry_check import (
        RETRY_NAMING,
        check_object_key,
        limits_of,
        naming_pending,
        naming_requested,
        retry_step,
        time_boxed,
    )
    from meshpipeline.application.geometry_progress import progress_view, read_progress
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.persistence.session import get_db

    # EVERY STORE READ RUNS OFF THE EVENT LOOP: the stage polls this route every few seconds, and a
    # read that hangs on the event loop stalled the whole API for 87 s on 2026-10-22 (every other
    # request - job status, tickets, uploads - waited behind it)
    stored = await asyncio.to_thread(_read_json, check_object_key(str(session_id), "scout.json"))
    if stored is None:
        return {"status": STATUS_NONE}
    # THE RECORD'S FACTS AS STORED, kept now: the payload served is often this same dict (time_boxed returns None),
    # and its facts are popped from it below - the marks' map token is read from these (_has_face_map)
    stored_facts = stored.get("facts") if isinstance(stored.get("facts"), dict) else {}
    async with get_db() as db:
        interpretation = await gh.interpretation_payload(db, session, owner_id, organization_id)
        fixing = await gh.unit_fixing_format(db, session, owner_id, organization_id)
    # the naming starts with the user's first answer: until then the stage must say it is
    # waiting for the chat, not that the model is working
    try:
        requested = await asyncio.to_thread(naming_requested, str(session_id))
    except Exception as exc:  # noqa: BLE001 - a marker we cannot read is "not asked yet", never a broken check
        logger.warning("geometry check: naming marker unreadable (%s) - session_id=%s", exc, session_id)
        requested = None
    # THE WORKER'S RECORD: the steps for the live line, and its heartbeat for the time box
    progress = await asyncio.to_thread(read_progress, str(session_id))
    # THE TIME BOX. A scout whose worker stopped beating, or one still queued past its own limit
    # (sized to the file), is served as failed with a plain reason and the step to run again; a
    # preview whose scout stopped is served as the check's result. The read path is the one place
    # that cannot be forgotten, and it stores nothing, so a worker that was merely slow still lands
    # its result - and one that is still beating is never called stuck, however big the file.
    payload = time_boxed(stored, requested, progress=progress) or stored
    from meshpipeline.application import fea_check
    from meshpipeline.contracts.geometry_fields import form_spec
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK
    # WHICH STAGE THE PART OPENS ON, from what the user said the mesh is for (application/
    # purpose_map): "" until the words settle it, so an FEA part never sees the flow form first
    payload["route"] = fea_check.stage_route(payload, getattr(session, "messages", None))
    if payload["route"] == fea_check.STAGE_FEA:
        # the part, its unit and size (the proposal), its bodies and the clean check - no flow form
        # SURF-18: a file with no solid still being read as a surface waits while the check runs (`live`)
        _live = fea_check.check_live(payload)
        # NOTE-26: the card's count for "go now" is the count such a run plans (with the team's standard and the AI
        # step's decision): kept, it is shown; not yet, it is asked for on the geometry worker
        _facts = await _with_stand(str(session_id), payload.get("facts"), session, owner_id, organization_id)
        payload["fea"] = await asyncio.to_thread(fea_check.fea_view, _facts,
                                                 getattr(session, "messages", None), live=_live)
        # SHSTAGE-2: A SHELL ONLY WHEN THE USER'S WORDS ASKED FOR ONE - the shell check as it stands (started now when
        # it was asked for after the naming); nothing at all for a solid, the stage from before shell existed
        from meshpipeline.application import shell_check
        _msgs = getattr(session, "messages", None)
        # SURF-6: A FILE THAT IS A SURFACE is a shell by what it is: its one line, and no mid-surface to extract
        from meshpipeline.application import surface_check
        _shell = surface_check.view(payload.get("facts"), _msgs, live=_live)
        if _shell is None:
            try:
                await asyncio.to_thread(shell_check.start_if_asked, str(session_id), owner_id,
                                        facts=payload.get("facts"), messages=_msgs, interpretation=interpretation)
            except Exception as exc:  # noqa: BLE001 - not started: the run still makes a said shell
                logger.warning("geometry check: the shell check was not started (%s)", type(exc).__name__)
            _shell = await asyncio.to_thread(shell_check.view_for, str(session_id), payload.get("facts"), _msgs)
        if _shell is not None:
            # SHSTAGE-8: a shell's one element choice, Quads | Triangles, on its line (none for a solid)
            from meshpipeline.application import shell_elements
            if _shell.get("mesh_as") == "shell":
                _std = await _meshing_standard_of(organization_id)
                _shell = {**_shell, "elements": shell_elements.view(_shell, _msgs, standard=_std)}
            payload["fea"]["shell"] = _shell
        # ...and NO OPENINGS: a solid part for structural analysis has no inlet or outlet, so the
        # scout's flow openings (read before the purpose was known) are not served on its check
        # (the dry run's stud punch carried 18, the knuckle 7). Stored as they were, for a user who
        # turns the part to CFD.
        if isinstance(payload.get("proposal"), dict):
            payload["proposal"] = fea_check.without_flow_openings(payload["proposal"])
    if payload.get("check_mode") != THERMAL_CHECK and payload["route"] != fea_check.STAGE_FEA:
        # the generic form's fields; a thermal model is served as its `thermal` view instead, an
        # FEA part as its `fea` view (no flow, far field or ground to fill in)
        payload["fields"] = form_spec()
    payload.setdefault("named", payload.get("status") == "ready")
    payload["naming_requested"] = naming_pending(requested)
    # a triangle file carries no unit: until the chat has settled it, the sizes on the stage are
    # in a unit nobody has named, and the stage says so instead of confirming them
    payload["unit_needed"] = unit_needed(session)
    if payload.get("status") == "failed":
        payload.setdefault("retry", retry_step(payload))
    # the check as reported, for the live line, before the stage's fields are added to it
    reported = {k: payload.get(k) for k in ("status", "written_at", "seconds", "naming_seconds", "check_mode",
                                            "source", "step", "retry", "reason", "timed_out", "preview")}
    # the facts the proposal was made from, kept for the flow kind below once they leave the payload
    facts_now: dict = payload["facts"] if isinstance(payload.get("facts"), dict) else {}
    if payload.get("status") in ("ready", "scouted") or payload.get("facts"):
        # the stage opens on a scouted check too, with the code's labels, and keeps them on a
        # naming that failed; the pictures are for the card, which only shows once the check
        # is ready
        if isinstance(payload.get("proposal"), dict):
            # the scale the proposal's numbers were read under, for the confirm to re-read them,
            # and the unit they are read in - on whose word - for the unit box beside the sizes
            if (payload.get("facts") or {}).get("scale_to_m"):
                payload["proposal"]["scale_to_m"] = float(payload["facts"]["scale_to_m"])
            payload["proposal"]["unit"], payload["proposal"]["unit_basis"] = unit_in_effect(interpretation)
            if fixing is not None:
                # THE CONVERTER FIXED IT (an ECXML model's millimetre geometry): the box shows the
                # unit and offers no other, and no other reading is suggested
                payload["proposal"]["unit"] = fixing.fixed_unit
                payload["proposal"]["unit_fixed"] = True
                payload["proposal"]["unit_fixed_reason"] = fixing.fixed_unit_reason
            # THE OTHER READING, when the part is implausible in the unit in effect - a "117 mm"
            # wind turbine blade, a 1 mm car from a triangle file: both lengths in plain words,
            # for the user to pick one before Proceed. Never once the user has named the unit,
            # and never for a unit the converter fixed.
            from meshpipeline.application.geometry_check import unit_suggestion
            suggestion = None if fixing is not None else unit_suggestion(
                payload["proposal"], interpretation, purpose_from(getattr(session, "messages", None)))
            if suggestion is not None:
                payload["proposal"]["unit_suggestion"] = suggestion
        if payload.get("status") == "ready":
            store = get_object_store()
            snapshots = list(payload.get("snapshots", []))

            def _pictures() -> list[dict]:
                return [{"name": s["name"], "facing": s.get("facing", []),
                         "url": store.create_download_url(object_key=s["object_key"],
                                                          expires_in=_PICTURE_URL_TTL)}
                        for s in snapshots]
            payload["pictures"] = await asyncio.to_thread(_pictures)
        payload.pop("snapshots", None)
        payload.pop("upright_sheet", None)  # the six-way picture is the model's question, not the card's
        payload.pop("facts", None)         # the proposal is what the user acts on; facts are its source
        payload["skin"] = bool(payload.pop("skin_key", None))   # whether the 3D stage can open
    confirmed = await asyncio.to_thread(_read_json, check_object_key(str(session_id), "confirmed.json"))
    if confirmed is not None:
        payload["confirmed"] = confirmed
    elif (payload.get("route") == fea_check.STAGE_FLOW and isinstance(payload.get("proposal"), dict)
          and isinstance(facts_now.get("flow_kind"), dict)):
        # THROUGH OR AROUND (FLOW-1, FLOW-4; agents/intake/flow): a flow the user stated in the chat is what the
        # form shows - a reload keeps their answer - and, once the naming has landed, a part the flow-kind
        # authority still leaves undecided, with no words of the user's deciding it, gets the one fixed
        # question in the chat, once (the reply carries it, for the console to draw with its buttons)
        from meshpipeline.agents.intake import flow as intake_flow
        said = getattr(session, "messages", None) or []
        stated = intake_flow.stated_flow_kind(facts_now, said)
        if stated is not None:
            payload["proposal"].update(intake_flow.stage_flow(stated), flow_kind=stated)
        if (payload.get("status") == "ready" and payload.get("named")
                and intake_flow.flow_kind_question_due(said, stated or facts_now["flow_kind"])):
            from meshpipeline.agents.intake.message import ask_flow_kind
            from meshpipeline.application.purpose_map import choices_for
            from meshpipeline.persistence.repositories.session_repository import SessionRepository
            asked = await ask_flow_kind(session_id, owner_id, facts=facts_now, session_repo=SessionRepository(),
                                        db_factory=get_db, logger=logger)
            if asked:
                payload["ask"] = {"reply": asked, "choices": choices_for(asked)}
    # THE LIVE LINE the chat shows while the part is checked: the step running now, the steps
    # done with their times, a note when one runs long, and the way on when one fails - held to
    # this check's own limits (sized to its file)
    # WHERE A WAITING CHECK STANDS (contracts/geometry_check.queue_state): "queued behind 2 other checks", or
    # checking once a worker has it - asked only while a task of this check may still be waiting
    queue = await asyncio.to_thread(_queue_of, str(session_id), reported, requested)
    payload["progress"] = progress_view(reported, requested, progress,
                                        scout_limit_s=limits_of(stored)[0],
                                        naming_limit_s=limits_of(requested, RETRY_NAMING)[0],
                                        confirmed=confirmed is not None,
                                        fea=payload.get("route") == fea_check.STAGE_FEA,
                                        queue=queue)
    # THE REPAIR CHOICE THE FORM SHOWS (CRS v5 beta, Decision 1): what was confirmed (the default,
    # "meshing", until then) and whether the organisation allows "auto-accept repairs"
    if isinstance(payload.get("proposal"), dict):
        from meshpipeline.application import repair_settings
        try:
            async with get_db() as db:
                allowed = await repair_settings.bypass_allowed(db, organization_id=organization_id)
        except Exception:  # noqa: BLE001 - unknown is "not allowed"
            allowed = False
        mine = confirmed if isinstance(confirmed, dict) else {}
        payload["proposal"].update(
            repair_goal=mine.get("repair_goal") or "meshing",
            repair_goal_source="form" if mine.get("repair_goal") else "default",
            repair_auto_accept=bool(mine.get("repair_auto_accept")) and allowed,
            repair_auto_accept_allowed=allowed)
        offer = simplify_offer(payload.get("route"), mine,
                               has_faces=await _has_face_map(str(session_id), mine, stored_facts),
                               source_format=(stored_facts or {}).get("source_format"))
        if offer["simplify_available"]:
            offer["simplify_can_mark"] = await _can_mark(str(session_id), stored_facts)
        payload["proposal"].update(offer)
    return payload


async def _has_face_map(session_id: str, confirmed: dict, facts: dict | None = None) -> bool:
    """Whether the confirmed marks can be shown again: the face map they were checked against (`map`, its token) is
    still the one in force and loads - judged as the confirmation judges a map (face_pick.current). A check run again
    keeps a new map, which may number the faces anew: marks shown again on it would name other faces, and a map that
    will not load would refuse every confirmation carrying them (MARKS_NO_MAP). Read only where marks were confirmed
    with the tick; a store that fails to read shows them (the confirmation then answers 503 - never a loop). `facts`:
    the check record's facts as the caller read them, its map's token among them (face_pick.token_of)."""
    marks = _confirmed_marks(confirmed)
    if not ((confirmed or {}).get("simplify") is True and (marks["held"] or marks["loaded"])):
        return True
    made_on = str(((confirmed or {}).get("simplify_faces") or {}).get("map") or "")
    from meshpipeline.application import face_pick
    try:
        # from the check record the caller already read (GET /check is polled): no second read of it per poll
        now = await asyncio.to_thread(face_pick.token_of, session_id, facts or {})
    except Exception:  # noqa: BLE001 - unknown is shown as before; the confirmation's own read decides
        return True
    return bool(now) and now == made_on


async def _can_mark(session_id: str, facts: dict | None) -> bool:
    """Whether faces can be marked on the part for simplification's check: the check kept a face map that loads
    (face_pick.token_of, from the facts the caller read). Without one - not kept yet (the stage opens while the part is
    still being named; the form follows each poll) or never (no map was kept) - every click would fail, so the form shows
    no marking buttons. A store that fails to read is unknown: the buttons stay, as before (a pick then fails and says so)."""
    from meshpipeline.application import face_pick
    try:
        return bool(await asyncio.to_thread(face_pick.token_of, session_id, facts or {}))
    except Exception:  # noqa: BLE001 - unknown: the marking stays offered
        return True


#: the uploads a simplification rewrites (pipeline/simplify_attempt: STEP only). Not IGES: the repair writes it as STEP
#: only when triage recommends a repair and repair is on, so the box would promise what most IGES runs decline
_SIMPLIFIABLE_FORMATS = ("step", "stp")


def simplify_offer(route, confirmed: dict, *, has_faces: bool = True, source_format: str | None = None) -> dict:
    """CAD SIMPLIFICATION'S BOX on the stage: offered on an FEA part where the deployment has it on
    (`simplify_available`), and showing what was confirmed - unticked until the user ticks it. Never for an upload
    that is not a STEP (`source_format`, the check's: an IGES, a BREP, a Parasolid, a mesh) - offered,
    the declaration would promise a simplified STEP the run declines as `format`; a check that did not say is offered.
    The confirmed marks are shown again only where the check kept a face map (`has_faces`): without one they could
    not be lit, and a confirmation carrying them is refused (MARKS_NO_MAP) - shown again on every reload, the form
    could never pass."""
    import meshpipeline.settings.cad_simplify as scfg
    from meshpipeline.application import fea_check
    from meshpipeline.application.geometry_confirmation import simplify_budget_pct
    on = (confirmed or {}).get("simplify") is True
    fmt = str(source_format or "").lower().lstrip(".")
    return {"simplify_available": (bool(scfg.CAD_SIMPLIFY_ENABLED) and route == fea_check.STAGE_FEA
                                   and (not fmt or fmt in _SIMPLIFIABLE_FORMATS)),
            "simplify": on,
            # the budget the box's words name (the deployment's CAD_SIMPLIFY_BUDGET, as a percentage)
            "simplify_budget_pct": simplify_budget_pct(),
            # THE MARKS CONFIRMED with the tick, shown again with it: a form drawn again (a reload, a change of unit)
            # and confirmed again would otherwise store none, and the run fall back to the standard load
            "simplify_marks": _confirmed_marks(confirmed) if on and has_faces else {"held": [], "loaded": []},
            # ...and when marks were confirmed but are not shown (their map is no longer the one in force), the form
            # says so: the tick alone would otherwise protect nothing, without a word
            "simplify_marks_lost": bool(on and not has_faces and any(_confirmed_marks(confirmed).values())),
            # whether faces can be marked (a face map to click on): answered by the check's endpoint (_can_mark) where
            # the box is offered - True here, so a caller that does not ask never hides the marking
            "simplify_can_mark": True}


def _confirmed_marks(confirmed: dict) -> dict:
    """The faces a confirmation stored as held and loaded, as the stage's chips carry them ({id, label, map}: `map`,
    the token of the face map they were checked against, sent back with them so a confirmation on another map refuses
    them - _marked_faces)."""
    faces = (confirmed or {}).get("simplify_faces")
    faces = faces if isinstance(faces, dict) else {}
    made_on = str(faces.get("map") or "")[:64]

    def refs(role: str) -> list[dict]:
        out = []
        for f in faces.get(role) or []:
            if isinstance(f, dict) and isinstance(f.get("id"), str) and f["id"]:
                out.append({"id": f["id"], "label": str(f.get("label") or f["id"])[:80], "map": made_on})
        return out[:MAX_FACES]
    return {"held": refs("held"), "loaded": refs("loaded")}


def _queue_of(session_id: str, reported: dict | None, requested: dict | None) -> dict:
    """The queue's word on this session's scout and naming tasks (their ids are the session's: runtime/
    composition), for the tasks that may still be waiting."""
    from meshpipeline.contracts.geometry_check import queue_state

    out: dict = {}
    status = str((reported or {}).get("status") or "")
    if status == "pending":
        out["scout"] = queue_state(f"geometry-check-{session_id}")
    if requested and not requested.get("withdrawn") and status in ("scouted", "pending"):
        out["naming"] = queue_state(f"geometry-naming-{session_id}")
    return {k: v for k, v in out.items() if v is not None}


def unit_needed(session) -> bool:
    """Whether the session's file still has no unit - none declared in it, none confirmed in the
    chat - so nothing measured on it can be confirmed yet."""
    return bool(getattr(session, "geometry_source_id", None)) and not getattr(session, "geometry_interpretation_id", None)


def unit_in_effect(interpretation: dict | None) -> tuple[str, str]:
    """The unit the file's numbers are read in, and on whose word: the interpretation the session
    holds (`file_declared` by the file, `user_confirmed` in the chat or on the stage), else the
    scout's assumption of millimetres - which the stage shows beside the part's size, so a 117 m
    blade read as 117 mm is corrected where the sizes are."""
    if interpretation:
        return str(interpretation["unit"]), str(interpretation["basis"])
    from meshpipeline.contracts.geometry_units import LengthUnit

    return LengthUnit.millimetre.value, "assumed"      # what both scouts assume when nothing says


def in_confirmed_unit(body: ConfirmIn, scale_to_metres: float | None) -> ConfirmIn:
    """The confirmation with every length re-read in the unit the chat confirmed. The numbers on
    the form are the file's own, read under the scale the scout assumed (`scale_to_m`, drawn
    with the form and sent back with it); when the unit confirmed since differs, a "466 mm"
    opening in a file drawn in metres is 466,000 mm, and the ports must be bound at that size.
    Untouched when the form carried no scale, or the two agree - the naming re-reads the facts
    the same way, and a form drawn from re-read facts carries the confirmed scale already."""
    if scale_to_metres is None or not body.scale_to_m:
        return body
    k = float(scale_to_metres) / float(body.scale_to_m)
    if abs(k - 1.0) <= 1e-9:
        return body
    from meshpipeline.application.geometry_check import rescaled_lengths

    plain = body.model_dump()
    plain.pop("scale_to_m")
    return ConfirmIn(**rescaled_lengths(plain, k), scale_to_m=float(scale_to_metres))


UNIT_FIRST = ("Say what unit the file is in first - in the box beside the sizes, or in the chat: "
              "millimetres, centimetres, metres or inches. The sizes cannot be confirmed in a unit "
              "nobody has named.")


REPAIR_BYPASS_NOT_ALLOWED = ("Your organisation does not allow repairs to be accepted without "
                             "review. Its owner can allow it in the settings, or leave "
                             "\"auto-accept repairs\" off.")
UNIT_FIXED = ("This file's unit is fixed at {unit}: {reason}. Leave the unit box as it is - the sizes "
              "are already right.")


STILL_RUNNING = ("This geometry check is still running. It can be run again once it reports failed - "
                 "which it does by itself when its time is up.")


class RetryIn(BaseModel):
    #: the step to run again, which must be the one the check reports for a retry; left out, that one
    step: Literal["scout", "naming"] | None = None


@router.post("/{session_id}/check/retry")
async def retry_check(session_id: uuid.UUID, body: RetryIn | None = None,
                      owner_id: str = Depends(owner_dep), organization_id: str = Depends(org_dep)) -> dict:
    """Run a step of the check again - the scout when the part was never measured, the naming
    when it was - and serve the check as it then stands. The way on from a drawing that took
    too long or a naming that never answered; the other way on is the chat, which asks what
    the picture would have settled."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        raise HTTPException(404, "The geometry check is not enabled on this deployment")
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "This session has already been dispatched")
    from meshpipeline.application import geometry_check as gc
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.persistence.session import get_db

    sid = str(session_id)
    stored = gc.read_check(sid)
    if stored is None:
        raise HTTPException(404, "No geometry check has been started for this session")
    try:
        requested = gc.naming_requested(sid)
    except Exception:  # noqa: BLE001 - as the read treats it: not asked yet
        requested = None
    # ONLY A CHECK REPORTED FAILED IS RUN AGAIN, and only its own step: a scout or a naming still
    # within its time is a worker still at work, and a second one would race it for the record;
    # a ready check has nothing to run again. The time box is what turns a lost worker into a
    # failed check, so a retry is never refused for good.
    from meshpipeline.application.geometry_progress import read_progress
    progress = await asyncio.to_thread(read_progress, str(session_id))
    reported = gc.time_boxed(stored, requested, progress=progress) or stored
    step = gc.retry_step(reported) if reported.get("status") == gc.STATUS_FAILED else None
    if step is None:
        raise HTTPException(409, STILL_RUNNING if reported.get("status") in (gc.STATUS_PENDING, gc.STATUS_SCOUTED)
                            else "This geometry check has nothing to run again")
    asked = body.step if body is not None else None
    if asked and asked != step:
        raise HTTPException(409, f"The step to run again on this check is the {step}, not the {asked}")
    async with get_db() as db:
        interpretation = await gh.interpretation_payload(db, session, owner_id, organization_id)
        source = await _source_payload(db, session, owner_id, organization_id)
    if step == gc.RETRY_SCOUT:
        if source is None:
            raise HTTPException(409, "The uploaded file could not be found for this session")
        # the words handed to an earlier naming go back with the new scout's facts
        gc.clear_naming_request(sid)
        gc.start_scout(sid, owner_id, source=source, interpretation=interpretation, where="retry")
    else:
        purpose = str((requested or {}).get("purpose_text") or gh.purpose_from(session.messages))
        if not gc.restart_naming(sid, owner_id, purpose_text=purpose, interpretation=interpretation):
            raise HTTPException(409, "The part has not been measured yet, so its openings cannot be "
                                     "named; run the scout again first")
    logger.info("geometry check %s retried - session_id=%s", step, session_id)
    return await get_check(session_id, owner_id, organization_id)


async def _source_payload(db, session, owner_id: str, organization_id: str) -> dict | None:
    """The uploaded file as the scout reads it, from the session's source row, or None."""
    source_id = getattr(session, "geometry_source_id", None)
    if not source_id:
        return None
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    from meshpipeline.persistence.repositories.geometry_source_repository import GeometrySourceRepository

    row = await GeometrySourceRepository().get_for_owner(db, source_id, owner_id, organization_id=organization_id)
    return GeometrySourceRef.from_row(row).to_payload() if row is not None else None


@router.get("/{session_id}/check/skin")
async def get_check_skin(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                         organization_id: str = Depends(org_dep)) -> Response:
    """The part's skin as the viewer draws it - the structure a delivered surface has - for the
    stage the user turns the part in. 404 when the check stored none.

    The stored bytes are handed through as they are: the worker already wrote the JSON the viewer
    reads, so decoding and re-encoding it here would only make copies. The skin is drawn at a
    picture's tessellation (a few thousand triangles, a few hundred kilobytes; the elbow is
    4,844 and 0.23 MB) and the app's gzip middleware compresses it on the way out."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        raise HTTPException(404, "The geometry check is not enabled on this deployment")
    await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        raw = await asyncio.to_thread(get_object_store().get_bytes,
                                      object_key=check_object_key(str(session_id), "skin.json"))
    except ObjectNotFound:
        raise HTTPException(404, "No skin has been stored for this session's geometry check") from None
    return Response(content=raw, media_type="application/json")


class PartPickIn(BaseModel):
    #: the phrase of the notes the row stands for (its index in the reading), and the parts the user picked for it
    phrase: int = Field(ge=0, le=500)
    parts: list[str] = Field(default_factory=list, max_length=500)


@router.get("/{session_id}/check/parts")
async def get_check_parts(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                          organization_id: str = Depends(org_dep)) -> dict:
    """The parts checklist on the request card (NOTE-4 before approval): which parts the notes mean.
    {"status": "none"} when the notes name no part; "waiting" / "reading" while it is worked out; "done" with
    the rows, the parts and a link to the picture. NOTE-19: once the reading has landed, the reply still owed to the
    user's last requirement is written and kept, and handed back here as `reply` (the send did not wait for it)."""
    session = await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application import part_matches as PM
    got = await asyncio.to_thread(lambda: PM.view(session, owner_id=owner_id))
    if not got or got.get("status") not in ("reading", "waiting"):
        from meshpipeline.agents.intake import plan_reply as PR
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        from meshpipeline.persistence.session import get_db
        reply = await PR.answer_owed(session, got, owner_id=owner_id, session_repo=SessionRepository(),
                                     db_factory=get_db, organization_id=organization_id)
        # NOTE-26: the count line, its own message after the reply, once the cost of the notes as they stand lands
        count = await PR.count_owed(session, owner_id=owner_id, session_repo=SessionRepository(),
                                    db_factory=get_db, organization_id=organization_id)
        if reply or count:
            return {**(got or {"status": "none"}), **({"reply": reply} if reply else {}),
                    **({"count_line": count} if count else {})}
    return got or {"status": "none"}


@router.get("/{session_id}/check/parts/{name}.png")
async def get_check_parts_picture(session_id: uuid.UUID, name: str, owner_id: str = Depends(owner_dep),
                                  organization_id: str = Depends(org_dep)) -> Response:
    """One of the checklist card's pictures (a side of the model, shaded or its part ids), served from the API so the
    console can read which part is under the cursor. 404 when there is none."""
    await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application import part_matches as PM
    data = await asyncio.to_thread(PM.card_picture, str(session_id), name)
    if data is None:
        raise HTTPException(404, "No such picture for this session's parts")
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/{session_id}/check/parts/model")
async def get_check_parts_model(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                                organization_id: str = Depends(org_dep)) -> Response:
    """The checklist's model in 3D (render/part_model): the measured surface, simplified for the browser, each
    triangle's part or area, for the console to turn and pick parts on. The stored JSON is handed through as it is
    (the gzip middleware compresses it). 404 when there is none (the console shows the pictures)."""
    await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application import part_matches as PM
    data = await asyncio.to_thread(PM.model_bytes, str(session_id))
    if data is None:
        raise HTTPException(404, "No parts model for this session")
    return Response(content=data, media_type="application/json", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/{session_id}/check/parts/finalize")
async def finalize_check_parts(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                               organization_id: str = Depends(org_dep)) -> dict:
    """The user finalized their notes: the parts their words name (the first answer and every note) are read now,
    once for the words as they stand; answers with the checklist ("reading", then the rows on the next poll)."""
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "The run has already started, so its notes cannot change.")
    from meshpipeline.application import meshing_standard_service as MSS
    from meshpipeline.application import part_matches as PM
    from meshpipeline.persistence.session import get_db
    # NOTE-26: the reading costs what was typed with the team's standard the run will be dispatched with
    standard = await MSS.for_reading(get_db, organization_id=organization_id)
    got = await asyncio.to_thread(lambda: PM.finalize(session, owner_id=owner_id, **PM.with_standard(standard)))
    return got or {"status": "none"}


@router.post("/{session_id}/check/parts")
async def pick_check_parts(session_id: uuid.UUID, body: PartPickIn, owner_id: str = Depends(owner_dep),
                           organization_id: str = Depends(org_dep)) -> dict:
    """Fix one row of the parts checklist: the parts the user picked for one phrase of their notes, kept for the
    run (the normal Approve takes it). Checked by the same rules as the model's reading."""
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "The run has already started, so its parts cannot be changed. "
                                 "Change them before you approve the next run.")
    from meshpipeline.application import part_matches as PM
    got = await asyncio.to_thread(lambda: PM.pick(session, body.phrase, body.parts))
    if got is None:
        raise HTTPException(409, "Your notes changed since this list was made. Press Finalize notes, then pick again.")
    return got


class FaceAtIn(BaseModel):
    #: where the viewer's ray met the part's skin (metres, the skin's own coordinates), and the skin's normal there
    point_m: list[float] = Field(min_length=3, max_length=3)
    normal: list[float] | None = Field(default=None, min_length=3, max_length=3)

    @field_validator("point_m", "normal")
    @classmethod
    def _finite(cls, v):
        import math
        if v is not None and not all(math.isfinite(x) for x in v):
            raise ValueError("must be finite numbers")
        return v


@router.post("/{session_id}/check/faces/at")
async def check_face_at(session_id: uuid.UUID, body: FaceAtIn, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    """NOTE-17: the face under a click on the settled stage - its engine name (Face_k, Part_k_Face_j, Region_k), the
    chip's plain words ("Face 12 · round Ø20 mm"), its signature and its triangles to highlight; {"id": null} when the
    click is on no face. 404 when the check kept no face map; 409 once the run started."""
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "The run has already started, so faces cannot be picked for it.")
    from meshpipeline.application import face_pick
    got = await asyncio.to_thread(face_pick.face_at, str(session_id), body.point_m, body.normal)
    if got is None:
        raise HTTPException(404, "Faces cannot be picked on this part.")
    return got


@router.get("/{session_id}/check/faces/by-id/{face_id}")
async def check_face_by_id(session_id: uuid.UUID, face_id: str, owner_id: str = Depends(owner_dep),
                           organization_id: str = Depends(org_dep)) -> dict:
    """A face named by its id, as check_face_at answers for a click: what a mark confirmed before needs to be lit
    again when the stage's form is drawn again. {"id": null} when the part has no such face; 404 when the check kept
    no face map; 409 once the run started; 503 when the store could not be read (the mark stays unlit)."""
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "The run has already started, so faces cannot be picked for it.")
    if len(face_id) > 40 or not re.fullmatch(FACE_ID_PATTERN, face_id):
        # the same ids a pick or a mark may carry (FaceRef): anything else names no face, and is said so
        raise HTTPException(422, "Not a face id.")
    from meshpipeline.application import face_pick
    try:
        got = await asyncio.to_thread(face_pick.face_by_id, str(session_id), face_id)
    except Exception as exc:  # noqa: BLE001 - a store that failed: said, never a 500 per mark on every redraw
        logger.warning("geometry check: a marked face could not be looked up (%s) - session_id=%s",
                       type(exc).__name__, session_id)
        raise HTTPException(503, "The part's faces could not be read just now. Try again in a moment.") from exc
    if got is None:
        raise HTTPException(404, "Faces cannot be picked on this part.")
    return got


@router.get("/{session_id}/check/shell-surface")
async def get_check_shell_surface(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                                  organization_id: str = Depends(org_dep)) -> Response:
    """SHSTAGE-4: an FEA part's mid-surface as the stage draws it over the part - triangles in the reading's
    millimetres, each with the wall it stands for, and the open edges (cad/shell_preview overlay.json).
    Fetched once, when the stage's "Mesh as" view says the shell check is ready. 404 until then."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        raise HTTPException(404, "The geometry check is not enabled on this deployment")
    await _owned_session(session_id, owner_id, organization_id)
    from meshpipeline.application.shell_check import OVERLAY_FILE, key
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        raw = await asyncio.to_thread(get_object_store().get_bytes, object_key=key(str(session_id), OVERLAY_FILE))
    except ObjectNotFound:
        raise HTTPException(404, "No mid-surface has been stored for this session's part") from None
    return Response(content=raw, media_type="application/json")


@router.post("/{session_id}/check/confirm")
async def confirm_check(session_id: uuid.UUID, body: ConfirmIn, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    """Record what the user confirmed: the session's declared input kind and patches, a message
    in the conversation the intake treats as declared, and a copy in the check's folder.

    `repair_goal: "off"` meshes the file exactly as uploaded: the run skips CAD repair entirely."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        raise HTTPException(404, "The geometry check is not enabled on this deployment")
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "This session has already been dispatched")
    # THE REVIEW BYPASS IS THE ORGANISATION'S TO ALLOW (CRS v5 beta): asked for without that
    # permission it is refused here, in the same request, rather than silently dropped later
    if body.repair_auto_accept and body.repair_goal != "off":
        from meshpipeline.application import repair_settings
        from meshpipeline.persistence.session import get_db as _get_db
        async with _get_db() as _db:
            allowed = await repair_settings.bypass_allowed(_db, organization_id=organization_id)
        if not allowed:
            raise HTTPException(403, REPAIR_BYPASS_NOT_ALLOWED)
    if body.repair_goal == "off" and body.repair_auto_accept:
        body = body.model_copy(update={"repair_auto_accept": False})   # nothing to accept
    # TWO OPENINGS WITH ONE NAME ARE NAMED APART, not refused: the check itself named five discarded
    # stickers "not_an_opening" and the stage then refused Proceed until the user renamed stickers
    # they were throwing away. Stickers marked not an opening never become patches, so their names
    # are not compared at all.
    from meshpipeline.application.geometry_confirmation import distinct_opening_names, renamed_openings_sentence

    # A BODY IN A FLOW HAS NO OPENINGS, whatever rows came with it: the check keeps the openings a part
    # read as a body would have if the fluid flowed through it (so a flip to "through" has some), and
    # a client that confirms "around" with them still in hand must not store them as the body's ports
    if body.flow == "external" and body.openings:
        body = body.model_copy(update={"openings": []})
    named_apart = distinct_opening_names(body.openings)
    renamed = renamed_openings_sentence(body.openings, named_apart)
    body = body.model_copy(update={"openings": named_apart})
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application.geometry_check import check_object_key

    # THE UNIT, SETTLED BEFORE ANYTHING IS DECLARED. A unit corrected in the box beside the sizes
    # counts as the user's, exactly as a chat answer does - a STEP file that says millimetres for
    # a blade drawn in metres is caught here. A form drawn while the numbers were read under
    # another scale is re-read in the unit that stands, so a user who proceeds before the naming
    # has re-read the facts never declares a size at the wrong scale. The unit is RECORDED below,
    # in the same transaction as the rest of the confirmation and after the stored copy, so a
    # confirmation that fails changes nothing at all.
    from meshpipeline.contracts.geometry_units import LengthUnit, scale_to_metres
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    from meshpipeline.persistence.session import get_db

    async with get_db() as db:
        # A UNIT THE CONVERTER FIXED (an ECXML model's millimetre geometry) is in force whatever
        # the box says, and recorded as the file's when the upload could not record it
        fixing = await gh.unit_fixing_format(db, session, owner_id, organization_id)
        interpretation = None
        if fixing is not None:
            interpretation = await gh.ensure_fixed_unit(db, session, owner_id, organization_id)
            await db.commit()
        if interpretation is None:
            interpretation = await gh.interpretation_payload(db, session, owner_id, organization_id)
    if fixing is not None and body.unit and body.unit != fixing.fixed_unit:
        raise HTTPException(409, UNIT_FIXED.format(unit=fixing.fixed_unit, reason=fixing.fixed_unit_reason))
    body = body.model_copy(update={"unit_fixed": fixing is not None,
                                   "unit_fixed_reason": fixing.fixed_unit_reason if fixing else ""})
    # A WHOLE THERMAL MODEL is the stored check's to say, never the form's
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK
    _stored_check = await asyncio.to_thread(_read_json, check_object_key(str(session_id), "scout.json")) or {}
    # AN FEA PART is the user's words' to say (application/purpose_map), never the form's: the
    # part itself is meshed, so there is no fluid, no opening and no flow to confirm
    from meshpipeline.application import fea_check
    _fea = fea_check.stage_route(_stored_check, session.messages) == fea_check.STAGE_FEA
    body = body.model_copy(update={
        "check_mode": THERMAL_CHECK if _stored_check.get("check_mode") == THERMAL_CHECK
        else fea_check.STAGE_FEA if _fea else ""})
    # SIMPLIFICATION ONLY WHERE IT IS OFFERED (simplify_offer): its check is a structural stiffness check, so a flow or
    # thermal run, or a deployment without it, never carries the tick in - whatever an API client sent
    _simplify_declined = ""
    _route = fea_check.STAGE_FEA if _fea else ""
    _format = (_stored_check.get("facts") or {}).get("source_format")
    if body.simplify and not simplify_offer(_route, {}, source_format=_format)["simplify_available"]:
        body = body.model_copy(update={"simplify": False, "simplify_held": [], "simplify_loaded": []})
        if _fea:
            # an FEA form showed the box and it was ticked, but the deployment no longer offers it - or the file is
            # one no simplification can rewrite (an API client: the form shows no box for it): said, never silent
            _simplify_declined = ("unavailable" if simplify_offer(_route, {})["simplify_available"] is False
                                  else "format")
        else:
            # a flow or thermal stage shows no box: a tick an API client sent is dropped and said - the check is a
            # structural one, never run for a fluid's mesh
            _simplify_declined = "not_structural"
    # ...and never on a file meshed exactly as uploaded (repair_goal "off": the run routes past simplification,
    # pipeline/graph.py route_after_engine_select) or a repair of the CAD only ("standalone": it ends with the repair
    # and meshes nothing, route_after_repair_attempt) - the declaration must not promise it, as the console does
    if body.simplify and body.repair_goal in ("off", "standalone"):
        body = body.model_copy(update={"simplify": False, "simplify_held": [], "simplify_loaded": []})
        _simplify_declined = "as_uploaded" if body.repair_goal == "off" else "repair_only"   # said, never silent
    if body.check_mode == fea_check.STAGE_FEA:
        facts = _stored_check.get("facts") or {}
        _live = fea_check.check_live(_stored_check)
        blocked, _kind, way_out = fea_check.blocker(facts, session.messages, live=_live)
        if blocked:
            # VERSION 1 MESHES ONE CLOSED SOLID AT A TIME: no guessing at how parts connect, and no
            # solid mesh of a surface - said with the way on, never a silent failure later
            raise HTTPException(409, f"{blocked} {way_out}".strip())
        # AN ASSEMBLY (several bodies): its parts are meshed together, joined as the user said -
        # bonded unless they picked contact; a single part has nothing to join
        asm = fea_check.assembly_view(facts)
        connection = ""
        if asm is not None:
            connection = fea_check.connection_answer(body.fea_connection) or fea_check.DEFAULT_CONNECTION
        gaps = list((asm or {}).get("gap_joins") or [])
        gap_on = fea_check.gap_joins_answer(body.fea_gap_joins) if body.fea_gap_joins is not None \
            else fea_check.DEFAULT_GAP_JOINS
        # PLAN-fea-19/20: the single pairs the user set, kept where they differ from the rule
        pair_changes = fea_check.pairs_answer(body.fea_pairs, asm, connection=connection or fea_check.DEFAULT_CONNECTION,
                                              gap_joins=gap_on) if asm else {}
        body = body.model_copy(update={
            "fea_connection": connection,
            "parts_summary": fea_check.parts_words(asm) if asm else "",
            "joints_summary": fea_check.joints_words(asm.get("interfaces")) if asm else "",
            "fea_pairs": pair_changes or None,
            "pairs_summary": fea_check.pairs_summary(pair_changes, asm),
            "fea_gap_joins": gap_on if gaps else None,
            "gap_summary": (("Joined across small gaps: " if gap_on else "Left open (small gaps not joined): ")
                            + "; ".join(g["words"].split(" - ")[0] for g in gaps[:8])
                            + (f" and {len(gaps) - 8} more" if len(gaps) > 8 else "") + ".") if gaps else ""})
        # PLAN-fea-22: the size the user picked, when the check offered a choice (the recommended one when unsent)
        plan = fea_check.plan_answer(body.fea_plan, facts)
        body = body.model_copy(update={"fea_plan": plan, "plan_summary": fea_check.plan_words(plan, facts)})
        # SHSTAGE-5: SHELL OR SOLID, SETTLED NOW - a shell only when the user's words asked for one (never the
        # form's: it has no pick), else a solid as before shell existed. The run never waits on the user after this.
        from meshpipeline.application import shell_check, surface_check
        # SURF-6: a surface file is a shell by what it is, at the thickness the user's words gave (None: not set)
        _view = surface_check.view(facts, session.messages, live=_live)
        if _view is None:
            try:
                await asyncio.to_thread(shell_check.start_if_asked, str(session_id), owner_id, facts=facts,
                                        messages=session.messages, interpretation=interpretation)
            except Exception as exc:  # noqa: BLE001 - not started: the run still makes a said shell
                logger.warning("geometry confirm: the shell check was not started (%s)", type(exc).__name__)
            _view = await asyncio.to_thread(shell_check.view_for, str(session_id), facts, session.messages)
        _settled = shell_check.settle(_view)
        # SHSTAGE-8: the shell's elements - the user's click is the last word for this run; a control left where it
        # started is no pick (the notes and settings decide as the run reads them)
        from meshpipeline.application import shell_elements
        _elements = {"pick": "", "by": "", "words": ""}
        if _settled["mesh_as"] == "shell":
            _started = shell_elements.start(session.messages, standard=await _meshing_standard_of(organization_id))
            _elements = shell_elements.settle(body.fea_shell_elements, _started)
        body = body.model_copy(update={"fea_mesh_as": _settled["mesh_as"],
                                       "fea_shell_thickness_mm": (_view or {}).get("thickness_mm")
                                       if (_view or {}).get("surface") else None,
                                       "fea_mesh_as_picked": (f"{_settled['picked']} ({_settled['by']})"
                                                              if _settled["picked"] else ""),
                                       "fea_shell_elements": _elements["pick"],
                                       "fea_shell_elements_by": _elements["by"],
                                       "mesh_as_summary": " ".join(w for w in (shell_check.declaration_words(_settled),
                                                                               _elements["words"]) if w)})
        # ...and never on a part meshed as a shell: simplification rewrites a closed solid and checks it as one, so a
        # surface would be refused as "did not leave a valid solid" after the time spent finding its features
        if body.simplify and body.fea_mesh_as in ("shell", "mixed"):
            body = body.model_copy(update={"simplify": False, "simplify_held": [], "simplify_loaded": []})
            _simplify_declined = "shell"   # the box was shown and ticked: the declaration says why it is not used
        proposed = _stored_check.get("proposal") or {}
        body = body.model_copy(update={
            "input_kind": "solid-body", "flow": None, "openings": [], "seed_point_mm": None,
            "flow_axis": None, "extents": None, "grounded": False,
            "size_mm": body.size_mm or proposed.get("size_mm"),
            "scale_to_m": body.scale_to_m or proposed.get("scale_to_m") or facts.get("scale_to_m"),
            "bodies": fea_check.body_count(facts),
            "clean_summary": fea_check.declared_clean(facts, session.messages)})
    elif body.check_mode == THERMAL_CHECK:
        # the panel sends only the detail level: a thermal model is always an assembly of solid
        # parts with the air among them, so its kind and flow are the server's to fill - and its
        # name and size are the file's, as the check read them
        proposed = _stored_check.get("proposal") or {}
        body = body.model_copy(update={
            "input_kind": "solid-assembly", "flow": "internal",
            "part": body.part or str(proposed.get("part") or "")[:80],
            "size_mm": body.size_mm or proposed.get("size_mm"),
            "scale_to_m": body.scale_to_m or proposed.get("scale_to_m")})
    elif body.input_kind is None or body.flow is None:
        raise HTTPException(422, "Say what the file is (input_kind) and whether the fluid flows "
                                 "through it or around it (flow).")
    if not body.check_mode and body.flow == "internal":
        # THE FLOW KIND BY RULE (INS-3): "through it" on a part with no inside to flow through, and
        # fewer than two openings on it, is asked about here - one plain question, with flowing
        # around it the one-click way out - never a job that can only fail
        from meshpipeline.application.geometry_confirmation import flow_question
        _facts = _stored_check.get("facts") or {}
        question = flow_question(_facts.get("inside"), body.openings, _facts.get("surface"))
        if question:
            raise HTTPException(409, question)
    # THE LEAKS (INS-8): the check's proposal unless the user changed the size or switched it off;
    # nothing when the check found none, or the fluid flows around the part
    from meshpipeline.application.geometry_confirmation import leak_closing_answer
    _leaks = (_stored_check.get("facts") or {}).get("leaks") if body.flow == "internal" and not body.check_mode else None
    _size, _said = leak_closing_answer(_leaks, body.close_leaks_mm)
    body = body.model_copy(update={"close_leaks_mm": _size, "leaks_summary": _said})
    if body.input_kind == "solid-assembly" and not body.regions:
        # an assembly's regions are the file's, as the check read them: named in the declaration
        facts = (_read_json(check_object_key(str(session_id), "scout.json")) or {}).get("facts") or {}
        names = [str(n) for n in facts.get("source_regions") or [] if str(n).strip()]
        if names:
            body = body.model_copy(update={"regions": names})
    # WHY THE OPENINGS ARE WHAT THEY ARE, when the file declares them - said only while the user
    # kept the file's roles, so the declaration never claims the file said what the user changed
    from meshpipeline.application.geometry_confirmation import declared_reason_kept
    _scout = (_read_json(check_object_key(str(session_id), "scout.json")) or {}).get("facts") or {}
    _why = declared_reason_kept(_scout, body.openings)
    if _why:
        body = body.model_copy(update={"openings_reason": _why})
    current = str(interpretation.get("unit")) if interpretation else None
    corrected = body.unit if body.unit and body.unit != current else None
    if corrected is None and interpretation is None:
        # the numbers on the form are the file's own, read as millimetres until somebody says
        # otherwise; a declaration in a unit nobody named would bind the ports at the wrong scale
        raise HTTPException(409, UNIT_FIRST)
    scale = scale_to_metres(LengthUnit(corrected)) if corrected else float(interpretation["scale_to_metres"])  # type: ignore[index]
    body = in_confirmed_unit(body, scale)
    # the declaration says which unit the file is in, so the intake is told the scale in words
    in_force = corrected or (str(interpretation["unit"]) if interpretation else None)
    if in_force and body.unit != in_force:
        body = body.model_copy(update={"unit": in_force})
    if body.up_axis is None:
        # a form that did not say which way is up (a console from before the Up control) confirms
        # what the check proposed, so the declaration and the views go by the same axis
        from meshpipeline.application.geometry_check import stored_up_axis
        body = body.model_copy(update={"up_axis": stored_up_axis(str(session_id), confirmed=False)})
    # THE REFERENCE LENGTH FOLLOWS THE CONFIRMED AXIS. A form that turned the flow axis but kept
    # the length the check measured along its guessed axis (a console from before the box
    # followed the axis, or an API caller) would size the far field on the wrong length.
    # Only the check's own guess is changed: the stored check says what it proposed.
    from meshpipeline.application.geometry_confirmation import reference_length_along_the_flow, stored_lengths

    reference_note = ""
    if body.flow == "external" and not body.reference_length_typed:
        stored_size, proposed = stored_lengths(_read_json(check_object_key(str(session_id), "scout.json")), scale)
        body, reference_note = reference_length_along_the_flow(body, stored_size, proposed)
    message = confirmation_message(body)
    if renamed:
        message = f"{message} {renamed}"             # never silent: the chat shows it
    if reference_note:
        message = f"{message} {reference_note}"      # said in the declaration, never silent
    # the intake reads the form's repair choice, its simplification choice and the marks - in the words a later change
    # of unit makes again from the stored record (geometry_confirmation.choice_sentences)
    from meshpipeline.application.geometry_confirmation import choice_sentences
    simplify_faces = await _marked_faces(str(session_id), body)
    _faces_kept = False             # the marks are ones the form could not show (made on a map since replaced)
    if not simplify_faces:
        simplify_faces = await _hidden_marks_kept(str(session_id), body)
        _faces_kept = bool(simplify_faces)
    _choices = choice_sentences({"repair_goal": body.repair_goal, "repair_auto_accept": body.repair_auto_accept,
                                 "simplify": body.simplify, "simplify_faces": simplify_faces,
                                 "simplify_faces_kept": _faces_kept, "simplify_declined": _simplify_declined})
    if _choices:
        message = f"{message} {_choices}"
    patches = patches_from(body)

    # The stored copy goes first. If the store is down the user sees an error and nothing has
    # changed, so pressing the button again is safe; and a second press replaces, never repeats.
    # The copy an earlier confirmation stored is kept in hand, to be put back if this one fails.
    store = get_object_store()
    key = check_object_key(str(session_id), "confirmed.json")
    earlier = _stored_bytes(store, key)
    # the copy says the scale its sizes are in - the unit in force, which every length above was
    # re-read into - so a later change of unit re-reads it from that, never from a guess
    record = {"confirmed_at": time.time(), "owner_id": owner_id, "message": message,
              "patches": patches, **body.model_dump(), "scale_to_m": float(scale),
              "simplify_faces": simplify_faces, "simplify_faces_kept": _faces_kept,
              "simplify_declined": _simplify_declined}
    ours = json.dumps(record).encode()
    _put_bytes(store, key, ours)

    try:
        async with get_db() as db:
            # the same tenant-scoped read every request-facing module uses; never the internal one
            session = await SessionRepository().get_for_owner(db, session_id, owner_id,
                                                              organization_id=organization_id)
            if session is None:
                raise HTTPException(404, "Session not found")
            if corrected:
                await gh.record_unit(db, session, owner_id, organization_id, corrected)
                logger.info("geometry check: the file's unit set to %s on the stage - session_id=%s",
                            corrected, session_id)
                # A run proposed under the old unit carried the old sizes: record_unit has the
                # intake authority withdraw it in this same transaction.
            session.input_kind = body.input_kind
            session.intake_patches = patches
            session.messages = with_declaration(session.messages, message)
            await db.commit()
    except BaseException:
        # THE STORED COPY GOES BACK: the session never took the declaration (nor the unit), so a
        # copy that stayed would make the next read report a confirmation that did not land, and
        # the console would stop waiting for one.
        _take_back(store, key, ours=ours, earlier=earlier, session_id=str(session_id))
        raise
    logger.info("geometry check confirmed - session_id=%s openings=%d", session_id, len(body.openings))
    # THE INTAKE PICKS UP FROM HERE. The hold left the conversation waiting on this button; one
    # ordinary chat turn, in the user's name, lets the intake ask what is still missing. A turn
    # that fails leaves the confirmation in place; the user's next message runs it again.
    nxt = None
    try:
        from meshpipeline.api.schemas.chat import ChatMessageIn
        from meshpipeline.api.v1.chat import chat_message
        turn = await chat_message(ChatMessageIn(session_id=session_id, content=CONTINUE_TEXT),
                                  owner_id=owner_id, organization_id=organization_id)
        nxt = turn.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001 - the confirmation stands; the next message resumes
        logger.warning("geometry check: the intake could not continue after confirm (%s: %s) - session_id=%s",
                       type(exc).__name__, exc, session_id)
    return {"ok": True, "message": message, "patches": patches, "continued_with": CONTINUE_TEXT, "next": nxt}
