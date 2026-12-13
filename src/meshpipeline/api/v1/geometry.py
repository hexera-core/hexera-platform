# Responsibility: Serve the geometry check to the console - what the scout proposed and the
# pictures it drew - and record what the user confirmed on it, in the session the intake reads.
# A check is served through the application's time box, so a step whose worker died reads as
# failed with a reason and a way on (a retry, or the chat), never as a spinner that never ends.
# Boundaries: transport. It reads and writes the check's stored objects and the session's declared
# fields; it judges nothing, draws nothing and calls no model.
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

import meshpipeline.settings.geometry_check as gcfg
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
    #: `opening` IS A ROLE A CUSTOMER MAY CONFIRM, and until now it was one the card could offer
    #: and nobody could send back. MEASURED on session 11091006 (2026-11-27): the geometry check
    #: offered mouth_1 and mouth_2 as `opening` - correctly, because this plate's two hose mouths
    #: open into coolant spaces that do not connect, so neither is an inlet or an outlet of
    #: anything - and pressing Proceed on that card returned HTTP 422, "Input should be 'inlet',
    #: 'outlet' or 'not_an_opening'". The product proposed a state its own API refused.
    #:
    #: THE TWO WORDS THAT WERE AVAILABLE BOTH SAY SOMETHING FALSE about such a mouth. `inlet` and
    #: `outlet` claim a flow path the surface does not have, which is what
    #: `fluid_passages.ports_on_one_passage` refuses a run for (job 44362085, four and a half
    #: minutes after Proceed). `not_an_opening` is "a hole or a face the fluid does not pass", and
    #: the fluid passes through both of these.
    #:
    #: IT IS NOT A NEW WORD. `cfmesh_conjugate/mouths.port_rows` already types every mouth
    #: `opening` as mouth_1, mouth_2 when nothing is declared, and says so: "the unassigned shape
    #: this customer's two mouths have already been shipped under as port_a and port_b".
    #: `contracts/patch_names` maps it, and `geometry_confirmation.patches_from` carries it through
    #: as `{"type": "opening"}`, which `plan.ports_from` reads as no port pair - the same None it
    #: returns for a declaration with no ports in it at all. Job 606af55e reached that path the
    #: only way that was possible before this, by declaring every sticker `not_an_opening` and
    #: shipping `patches: []`, and meshed this plate to 279,286,964 cells.
    role: Literal["inlet", "outlet", "opening", "not_an_opening"]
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
    #: How many solids the file holds, as the CHECK measured it - never the form's to send. It is
    #: what tells one channelled cold plate from a file of several parts, and the two are told
    #: different things about where their fluid is.
    solids: int | None = None
    #: WHETHER THE COOLANT WAS FOUND INSIDE THE SOLIDS, as the check measured it - never the
    #: form's to send. This, and not the solids count, is what tells a cooled solid from a file of
    #: parts standing in air: a brazed or diffusion-bonded cold plate is base plus lid, which is
    #: TWO solids and the commonest way one is made, and counting solids told its owner about
    #: "the fluid around them" - the opposite of their part.
    coolant_inside: bool | None = None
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
        payload["fea"] = await asyncio.to_thread(fea_check.fea_view, payload.get("facts"))
    if payload.get("check_mode") != THERMAL_CHECK:
        # the generic form's fields; a thermal model is served as its `thermal` view instead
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
    # THE LIVE LINE the chat shows while the part is checked: the step running now, the steps
    # done with their times, a note when one runs long, and the way on when one fails - held to
    # this check's own limits (sized to its file)
    payload["progress"] = progress_view(reported, requested, progress,
                                        scout_limit_s=limits_of(stored)[0],
                                        naming_limit_s=limits_of(requested, RETRY_NAMING)[0],
                                        confirmed=confirmed is not None,
                                        fea=payload.get("route") == fea_check.STAGE_FEA)
    return payload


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


UNIT_FIXED = ("This file's unit is fixed at {unit}: {reason}. Leave the unit box as it is - the sizes "
              "are already right.")


STILL_RUNNING = ("This geometry check is still running. It can be run again once it reports failed - "
                 "which it does by itself when its time is up.")


#: WHY A FLOW FORM CANNOT BE ANSWERED YET. The part is shown from its quick drawing before it is
#: measured (geometry_check._Preview) - deliberately, so the stage opens in seconds - and that
#: drawing carries no openings and no reading of what the part is. A confirmation built from it is
#: written into the conversation as the USER'S declaration and read back by
#: geometry_confirmation.declared_case to pick the purpose, so on a cold plate it says "the fluid
#: flows around it. No openings: the fluid flows around the whole body." over the top of what the
#: customer said themselves in their first message. Measured on ColdPlateAssembly_CLEAN.step and
#: recorded in devlog_layers.md on 2026-11-14.
PREVIEW_FIRST = ("Your part is still being measured - what is on the stage is the quick drawing, "
                 "which has no openings on it yet. Give it a moment: the openings and the clean "
                 "check land by themselves and the form fills in. Nothing is lost by waiting.")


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
    # A KEPT PREVIEW IS RUN AGAIN TOO, and leaving it out broke the promise three lines up. The time
    # box turns a lost worker into a failed check for a PENDING record, but a record that had got as
    # far as the preview is turned into a KEPT preview instead - still `scouted`, deliberately, since
    # the quick drawing is an answer the user can proceed on. Only a failed check was run again, so
    # for a kept preview "never refused for good" was false: its status never changes again and the
    # retry was shut for ever. Its scout is not a worker still at work either - a preview is only
    # kept once that worker has died or run out of time - so there is nothing left to race.
    _kept = gc.preview_was_kept(reported)
    step = gc.retry_step(reported) if reported.get("status") == gc.STATUS_FAILED or _kept else None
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


@router.post("/{session_id}/check/confirm")
async def confirm_check(session_id: uuid.UUID, body: ConfirmIn, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    """Record what the user confirmed: the session's declared input kind and patches, a message
    in the conversation the intake treats as declared, and a copy in the check's folder."""
    if not gcfg.GEOMETRY_CHECK_ENABLED:
        raise HTTPException(404, "The geometry check is not enabled on this deployment")
    session = await _owned_session(session_id, owner_id, organization_id)
    if session.job_id is not None:
        raise HTTPException(409, "This session has already been dispatched")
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
    # THE STANDING RESULT, NOT THE RAW RECORD, and this route was the only one of the three that
    # got it wrong. A scout that dies mid-step does not rewrite scout.json - `kept_preview` is PURE
    # and returns a copy - so the transition to a KEPT preview exists only in `time_boxed`'s view.
    # The check GET (above) and the retry both read through it; this one read the file raw, so it
    # saw `preview: running` for ever and `reading_still_to_land` kept raising PREVIEW_FIRST,
    # whose own comment twelve lines down says "A KEPT preview is not refused either".
    #
    # MEASURED, as a customer, on ColdPlateAssembly_CLEAN.step: the geometry worker lost MinIO to a
    # startup race, the check reported `scouted` with its own note "The full check did not finish
    # (the worker drawing your part stopped) ... press Proceed", and then BOTH ways on were shut -
    # Proceed with "Nothing is lost by waiting" (which was false: the hard limit is 2,153 s) and
    # retry with "once it reports failed". A kept preview is never reported failed, by design, so
    # Proceed was the only way on and it was the one that was blocked. The customer's first action
    # on the product deadlocked for 36 minutes.
    _raw_check = await asyncio.to_thread(_read_json, check_object_key(str(session_id), "scout.json")) or {}
    from meshpipeline.application import geometry_check as _gc
    from meshpipeline.application.geometry_progress import read_progress as _read_progress
    try:
        _requested = await asyncio.to_thread(_gc.naming_requested, str(session_id))
    except Exception:  # noqa: BLE001 - as the read treats it: not asked yet
        _requested = None
    _progress = await asyncio.to_thread(_read_progress, str(session_id))
    _stored_check = _gc.time_boxed(_raw_check, _requested, progress=_progress) or _raw_check
    # AN FEA PART is the user's words' to say (application/purpose_map), never the form's: the
    # part itself is meshed, so there is no fluid, no opening and no flow to confirm
    from meshpipeline.application import fea_check
    _fea = fea_check.stage_route(_stored_check, session.messages) == fea_check.STAGE_FEA
    body = body.model_copy(update={
        "check_mode": THERMAL_CHECK if _stored_check.get("check_mode") == THERMAL_CHECK
        else fea_check.STAGE_FEA if _fea else ""})
    # THE FLOW FORM CANNOT BE ANSWERED FROM THE QUICK DRAWING (PREVIEW_FIRST). Of the three forms
    # this route takes, only this one gets its kind and its flow from what the user pressed - and
    # those are exactly the two things the preview has not measured, so the declaration it writes
    # contradicts the part and, through declared_case, the user's own first message. An FEA part's
    # kind and flow are its words' to say and not the form's (above), and a whole thermal model is
    # read from its own file and never previewed at all, so neither is refused.
    #
    # Nothing has been written yet: the stored copy, the session's kind and patches and the
    # declaration all go out together further down. A KEPT preview is not refused either - there
    # the full reading is not coming and the quick drawing is the answer the product offers, and
    # asks the user for exactly this (geometry_check.reading_still_to_land, kept_preview).
    from meshpipeline.application.geometry_check import reading_still_to_land
    if not body.check_mode and reading_still_to_land(_stored_check):
        raise HTTPException(409, PREVIEW_FIRST)
    if body.check_mode == fea_check.STAGE_FEA:
        facts = _stored_check.get("facts") or {}
        blocked, _kind, way_out = fea_check.blocker(facts)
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
        body = body.model_copy(update={"fea_connection": connection,
                                       "parts_summary": fea_check.parts_words(asm) if asm else ""})
        proposed = _stored_check.get("proposal") or {}
        body = body.model_copy(update={
            "input_kind": "solid-body", "flow": None, "openings": [], "seed_point_mm": None,
            "flow_axis": None, "extents": None, "grounded": False,
            "size_mm": body.size_mm or proposed.get("size_mm"),
            "scale_to_m": body.scale_to_m or proposed.get("scale_to_m") or facts.get("scale_to_m"),
            "bodies": fea_check.body_count(facts),
            "clean_summary": fea_check.clean_words(facts)[1]})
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
    if body.input_kind == "solid-assembly":
        # An assembly's regions are the file's, as the check read them: named in the declaration.
        # HOW MANY SOLIDS IT HAS COMES FROM THE SAME PLACE, and must, because the kind covers two
        # shapes of file and the wording differs: one channelled solid has its coolant INSIDE it,
        # a file of several parts has the fluid AROUND them. The form does not send a solids count
        # - it has no such field - so without this the confirmation fell back to 0, both branches
        # failed their test, and a cold plate's owner was told about "the fluid around them".
        #
        # THE REGIONS GUARD MOVED INSIDE rather than being dropped. `and not body.regions` on the
        # outside was right about the regions and too narrow for everything else: a file that names
        # its regions still needs its solids count and whether its coolant is inside, and the
        # regions themselves are already guarded two lines down.
        facts = (_read_json(check_object_key(str(session_id), "scout.json")) or {}).get("facts") or {}
        update: dict = {}
        if not body.regions:
            names = [str(n) for n in facts.get("source_regions") or [] if str(n).strip()]
            if names:
                update["regions"] = names
        if body.solids is None and facts.get("solids") is not None:
            update["solids"] = int(facts["solids"] or 0)
        if body.coolant_inside is None:
            # the extraction's own answer (cad/fluid_volume_check.fold -> facts["fluid_volume"]):
            # the space inside the parts was found and reaches the outside
            update["coolant_inside"] = bool((facts.get("fluid_volume") or {}).get("found"))
        if update:
            body = body.model_copy(update=update)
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
              "patches": patches, **body.model_dump(), "scale_to_m": float(scale)}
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
