# Responsibility: Change the unit a session's file is read in after it was settled - "the file is
# in metres", said in the chat once the sizes were confirmed as millimetres - and re-read every
# length that was derived under the old unit, so one unit holds everywhere after.
# Owns: the change itself (the user's unit recorded and bound), the re-read of what the user
# confirmed on the geometry check (the declaration the intake reads, the session's declared
# patches), the withdrawal of a proposed run whose numbers were the old unit's, and the plain
# sentence that tells the user what changed.
# Boundaries: it writes through the session repository it is handed, inside the caller's
# transaction, and reads the stored confirmation; the stored confirmation itself is never
# rewritten - it keeps the scale it was confirmed under, and every re-read starts from it, so two
# changes in a row never compound. It never writes the intake gate: it hands the gate it wants
# back, and the intake authority writes it. It asks nothing: the caller decided the user named a
# unit.
# Collaborates with: agents/intake/message.py (the chat), api/v1/geometry.py (the stage),
# application/geometry_confirmation.py (the words and patches), application/geometry_hold.py.
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass

from meshpipeline.contracts.geometry_units import LengthUnit, scale_to_metres
from meshpipeline.contracts.unit_plausibility import UNIT_WORDS, length_in, length_words

logger = logging.getLogger(__name__)

#: Why a proposed run was withdrawn, as the approval snapshot records it.
WITHDRAWN_REASON = "the file's unit changed after the run was proposed"


@dataclass(frozen=True)
class UnitChange:
    """What a change of unit did, for the reply and the log."""

    old_unit: str | None
    new_unit: str
    #: the part's longest side under the old unit and the new one, in metres, when it is known
    longest_old_m: float | None = None
    longest_new_m: float | None = None
    #: the reference length along the flow, re-read, in metres (a body in a flow only)
    reference_length_m: float | None = None
    #: the geometry check's confirmation was re-read in the new unit
    reread: bool = False
    #: ... but its sizes could not be (nothing says what unit they were in), so they were taken
    #: out and the intake asks for them in the new unit
    sizes_dropped: bool = False
    #: a run proposed under the old unit was withdrawn
    approval_withdrawn: bool = False
    #: the intake gate as it must now be written - the proposal withdrawn, an open unit question
    #: answered - or None when it stands as it was. Written by the intake authority, which alone
    #: writes the gate.
    gate: dict | None = None

    def reply(self) -> str:
        """What the chat says: the unit, the part's length in it, what was re-read, what stands."""
        new = LengthUnit(self.new_unit)
        said = f"The file is in {UNIT_WORDS[new]}"  # CHAT-new2: the fact, no filler
        if self.longest_new_m:
            said += f", so the part is {length_in(self.longest_new_m, new)} long"
            if self.longest_old_m and self.old_unit:
                said += f", not {length_in(self.longest_old_m, LengthUnit(self.old_unit))}"
        said += "."
        if self.sizes_dropped:
            said += (" I couldn't tell which unit the sizes you confirmed on the picture were read in, so I "
                     f"couldn't carry them over: tell me each opening's size and the reference length in "
                     f"{UNIT_WORDS[new]}. The names, roles and flow direction you confirmed stand.")
        elif self.reread:
            said += (f" I've re-read every size you confirmed on the picture in {UNIT_WORDS[new]}"
                     + (f" - the reference length is now {length_words(self.reference_length_m)}"
                        if self.reference_length_m else "")
                     + ". Everything else you confirmed stands.")
        if self.approval_withdrawn:
            said += (" The run I summarised used the old sizes, so I've withdrawn it; say go on and I'll "
                     "set it up again with these.")
        else:
            said += " Say go on when you're ready."
        return said


def withdraw_live_approval(gate: dict | None) -> tuple[dict, bool]:
    """The intake gate with a live run proposal withdrawn: its numbers were the old unit's, so it
    must never dispatch. Returns the gate and whether anything was withdrawn."""
    from meshpipeline.agents.intake import approval as ap

    out = dict(gate or {})
    if ap.is_live(out.get("approval")):
        out["approval"] = ap.invalidate(out.get("approval"), WITHDRAWN_REASON)
        return out, True
    return out, False


class UnitChangeError(RuntimeError):
    """The confirmed sizes could not be read, so the unit is not changed at all: a new unit bound
    over old sizes is exactly the mismatch this module exists to prevent."""


class UnitFixed(RuntimeError):
    """The upload's converter fixed the unit of its geometry (contracts/intake_formats
    `fixed_unit`), so no unit the user names changes it. "Metres" is true of an ECXML model's
    SOURCE; applied to its millimetre geometry it made a 180 mm box 180 m long."""

    def __init__(self, unit: LengthUnit, reason: str, longest_m: float | None = None):
        super().__init__(f"the unit is fixed at {unit.value}")
        self.unit, self.reason, self.longest_m = unit, reason, longest_m

    def reply(self) -> str:
        """What the chat says: nothing changed, why, and how long the part is as it stands."""
        said = f"This file's unit is fixed, so I changed nothing: {self.reason}."
        if self.longest_m:
            said += f" The sizes are already right: the part is {length_in(self.longest_m, self.unit)} long."
        return said + " Say go on when you're ready."


#: docs/RULES.md id: a unit typed in the chat never re-reads a file that states its own unit
TYPED_UNIT_RULE = "UNIT-6"


class FileUnitKept(RuntimeError):
    """UNIT-6: the file states its own unit (well-formed, read by the parser) and the user typed another one without
    saying the file is wrong. "Units are mm" on an inch file is the unit the person works in, not a correction of
    the file: read as one, it re-read an inch propeller's numbers as millimetres - confirmed 443 mm on the
    stage, meshed at 56 mm. Nothing is changed; the reply says both sizes in one sentence."""

    def __init__(self, file_unit: LengthUnit, said_unit: LengthUnit, longest_file_units: float | None = None):
        super().__init__(f"the file states {file_unit.value}; {said_unit.value} was typed")
        self.file_unit, self.said_unit, self.longest_file_units = file_unit, said_unit, longest_file_units

    def gate(self, gate: dict | None) -> dict:
        """The intake gate with the typed unit kept as the user's own unit (UNIT-6), for what is said with sizes."""
        out = dict(gate or {})
        out["unit_said"] = {"unit": self.said_unit.value, "file_unit": self.file_unit.value, "rule": TYPED_UNIT_RULE}
        return out

    def reply(self) -> str:
        f_words, s_words = UNIT_WORDS[self.file_unit], UNIT_WORDS[self.said_unit]
        if self.longest_file_units:
            as_file = length_words(self.longest_file_units * scale_to_metres(self.file_unit))
            as_said = length_words(self.longest_file_units * scale_to_metres(self.said_unit))
            said = (f"Your file states its unit as {f_words}, so the part is {as_file} long; read as {s_words} its "
                    f"numbers would make it {as_said}. I kept the file's {f_words}, so the mesh is built at {as_file}.")
        else:
            said = (f"Your file states its unit as {f_words}, so I kept it: the part is meshed at the size shown on the "
                    f"check, not with its numbers read as {s_words}.")
        return (said + f" If the file itself is wrong, say \"the file is in {s_words}, not {f_words}\" or change the "
                "unit beside the size on the check.")


def typed_unit_kept(current: dict | None, unit: LengthUnit, message: str, where: str) -> LengthUnit | None:
    """UNIT-6: the file's own unit, when a unit typed in the chat must not re-read it - the session holds the unit
    the file states (basis file_declared), the typed one differs, and the message does not plainly say the file's
    unit is wrong. None when the typed unit may be taken: a file with no trustworthy unit (an STL, a unit-less
    STEP, a unit the scout guessed or the user set before), the stage's own unit box, or a plain correction."""
    from meshpipeline.agents.intake.unit_clarification import says_file_unit_wrong
    from meshpipeline.contracts.geometry_units import ResolutionBasis

    if where != "chat" or not current or str(current.get("basis")) != ResolutionBasis.file_declared.value:
        return None
    try:
        file_unit = LengthUnit(str(current.get("unit")))
    except ValueError:
        return None
    if file_unit is unit or says_file_unit_wrong(message, file_unit):
        return None
    return file_unit


def _confirmed_scale(record: dict) -> float | None:
    """The scale a stored confirmation's sizes are in: its own `scale_to_m`, else the scale of
    the unit it records. Never the session's current unit - after an earlier change that is not
    the unit the stored numbers were confirmed in."""
    try:
        if record.get("scale_to_m"):
            return float(record["scale_to_m"])
        if record.get("unit"):
            return scale_to_metres(LengthUnit(str(record["unit"])))
    except (TypeError, ValueError):
        return None
    return None


def _stored(session_id: str, name: str, *, strict: bool = False) -> dict | None:
    """A stored object of the check, or None when there is none. `strict`: a store that cannot
    be read raises instead of reading as "nothing stored" - for the confirmation, whose sizes
    must follow the unit or the unit must not change."""
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        return json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, name)))
    except ObjectNotFound:
        return None
    except Exception as exc:  # noqa: BLE001 - said, then raised or read as nothing
        logger.warning("unit change: could not read %s for %s (%s)", name, session_id, exc)
        if strict:
            raise UnitChangeError(f"the confirmed geometry check could not be read ({type(exc).__name__})") from exc
        return None


def _longest_file_units(session_id: str) -> float | None:
    """The part's longest side in the file's own numbers, from the scout's measurement."""
    facts = (_stored(session_id, "scout.json") or {}).get("facts") or {}
    size, scale = facts.get("size_mm"), facts.get("scale_to_m")
    try:
        if size and len(size) == 3 and scale:
            return max(float(v) for v in size) * 0.001 / float(scale)
    except (TypeError, ValueError):
        return None
    return None


async def change_unit(db, session, *, owner_id: str, organization_id: str, unit: LengthUnit,
                      session_repo, where: str = "chat", message: str = "") -> UnitChange | None:
    """Record `unit` as the user's for this session's file and re-read everything derived under
    the one it replaces. None when no length changes: the session has no file, or already holds
    that unit (recorded as the user's word when it was only the file's declaration). Raises
    FileUnitKept when the unit was typed in the chat (`message`) over a unit the file itself states
    (UNIT-6): nothing is changed."""
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application.geometry_confirmation import (
        replace_declaration,
        reread_record,
        sizeless_record,
    )
    from meshpipeline.contracts.geometry_units import ResolutionBasis
    from meshpipeline.persistence.repositories.geometry_interpretation_repository import (
        GeometryInterpretationRepository,
    )

    if not getattr(session, "geometry_source_id", None):
        return None
    # A UNIT THE CONVERTER FIXED IS NOT THE USER'S TO CHANGE: the geometry every engine reads was
    # written in it, whatever unit the uploaded source states. Refused before anything is read
    # or written.
    fixing = await gh.unit_fixing_format(db, session, owner_id, organization_id)
    if fixing is not None and unit.value != fixing.fixed_unit:
        fixed = LengthUnit(fixing.fixed_unit)
        longest = _longest_file_units(str(session.id))
        raise UnitFixed(fixed, fixing.fixed_unit_reason,
                        longest * scale_to_metres(fixed) if longest else None)
    current = await gh.interpretation_payload(db, session, owner_id, organization_id)
    kept = typed_unit_kept(current, unit, message, where)
    if kept is not None:
        raise FileUnitKept(kept, unit, _longest_file_units(str(session.id)))
    old_unit = str(current["unit"]) if current else None
    if old_unit == unit.value and current and str(current.get("basis")) == ResolutionBasis.user_confirmed.value:
        return None
    sid = str(session.id)
    new_scale = scale_to_metres(unit)
    old_scale = float(current["scale_to_metres"]) if current else None
    # THE CONFIRMED SIZES ARE READ AND RE-READ BEFORE ANYTHING IS WRITTEN: a store that cannot be
    # read stops the change here (UnitChangeError), so the unit is never bound over sizes left in
    # the old one. The stored confirmation is never rewritten, so its scale is always the one it
    # was confirmed under. One that records no scale and no unit (made by an older console) has
    # sizes nobody can re-read: they are taken out, and the intake asks for them in the new unit.
    again = None
    if old_unit != unit.value:
        confirmed = _stored(sid, "confirmed.json", strict=True)
        if confirmed is not None:
            again = (reread_record(confirmed, scale_to_metres=new_scale, unit=unit.value,
                                   confirmed_scale=_confirmed_scale(confirmed))
                     or sizeless_record(confirmed, scale_to_metres=new_scale, unit=unit.value))
    recorded = await GeometryInterpretationRepository().record(
        db, owner_id=owner_id, geometry_source_id=session.geometry_source_id, unit=unit,
        basis=ResolutionBasis.user_confirmed,
        evidence=f"{'confirmed' if old_unit == unit.value else 'changed'} by the user in the {where}",
        organization_id=organization_id)
    await session_repo.bind_geometry_interpretation(db, session.id, uuid.UUID(recorded.interpretation_id))
    if old_unit == unit.value:
        # the file's own declaration, now the user's word too: nothing to re-read, and the stage
        # stops offering the other reading - but the conversation goes on as an ordinary turn
        logger.info("unit change: %s confirmed by the user in the %s - session=%s", unit.value, where, session.id)
        return None

    longest_file = _longest_file_units(sid)
    reread = False
    sizes_dropped = bool(again and (again.get("reread") or {}).get("sizes_dropped"))
    reference_m = None
    if again is not None:
        await session_repo.set_intake_patches(db, session.id, again["patches"])
        await session_repo.set_messages(db, session.id,
                                        replace_declaration(list(session.messages or []), again["message"]))
        reread = True
        if again.get("reference_length_mm"):
            reference_m = float(again["reference_length_mm"]) / 1000.0

    gate, withdrawn = withdraw_live_approval(getattr(session, "intake_gate", None))
    rewrite = withdrawn or bool(gate.get("unit_question"))
    gate.pop("unit_question", None)                 # an open unit question is answered by this

    change = UnitChange(
        old_unit=old_unit, new_unit=unit.value,
        longest_old_m=longest_file * old_scale if longest_file and old_scale else None,
        longest_new_m=longest_file * new_scale if longest_file else None,
        reference_length_m=reference_m, reread=reread, sizes_dropped=sizes_dropped,
        approval_withdrawn=withdrawn, gate=gate if rewrite else None)
    logger.info("unit change: %s -> %s in the %s - session=%s reread=%s sizes_dropped=%s withdrawn=%s",
                old_unit, unit.value, where, sid, reread, sizes_dropped, withdrawn)
    return change


__all__ = ["TYPED_UNIT_RULE", "WITHDRAWN_REASON", "FileUnitKept", "UnitChange", "UnitChangeError", "UnitFixed",
           "change_unit", "typed_unit_kept",
           "withdraw_live_approval"]
