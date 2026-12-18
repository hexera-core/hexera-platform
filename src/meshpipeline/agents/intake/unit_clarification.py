# Responsibility: Ask, once, what physical unit an ambiguous geometry is in - and remember the answer.
# Boundaries: STL and VTK carry no unit, so the question is asked once per session rather than
# defaulted. When the part has been measured the question proposes millimetres and shows the
# part's size in every candidate unit, so "ok" is an answer the user can check against what they
# know of their part. A reply that names no unit is an ordinary turn, not a refusal: the run
# itself cannot start without the unit (application/dispatch_contract refuses the pair), and the
# approval asks once more before it.
from __future__ import annotations

import re

from meshpipeline.contracts.geometry_units import (
    LengthUnit,
    UnitResolutionError,
    parse_unit,
    scale_to_metres,
)
from meshpipeline.contracts.unit_plausibility import (
    UNIT_WORDS,
    expected_from_words,
    length_words,
    proposed_unit,
    suggest,
)

#: Asked once, when a session's geometry has no confirmed scale and the part was not measured.
QUESTION = (
    "Before meshing I need to know what one unit in your geometry means, because this file does "
    "not state it. Are the coordinates in millimetres, centimetres, metres, or inches?"
)

#: The unit the question proposes for a file that carries none, once the part is measured: what
#: nearly every CAD file is drawn in - unless that makes the part implausible (a 1.04-unit Ahmed
#: body is a 1.04 m car, not a 1 mm one; see `proposal_for`). A proposal the user confirms with
#: the sizes in front of them - never a default that is taken in silence.
PROPOSED = LengthUnit.millimetre

_UNIT_WORDS = UNIT_WORDS
_CANDIDATES = (LengthUnit.millimetre, LengthUnit.centimetre, LengthUnit.metre, LengthUnit.inch)

#: A unit named anywhere in a sentence: "the coordinates are in millimetres", "mm I think". The
#: bare "m" and "in" are too common as words to count here; as the whole answer parse_unit
#: reads them.
_UNIT_WORD = r"(?:millimet(?:er|re)s?|mm|centimet(?:er|re)s?|cm|met(?:er|re)s?|inch(?:es)?)"
_UNIT_ANYWHERE = re.compile(r"\b(" + _UNIT_WORD + r")\b")
#: A number right before the unit word makes it a size ("about 2 metres long"), not the file's
#: unit - the one thing this question must never take from a sentence about size.
_SIZE_BEFORE = re.compile(r"\d\s*" + _UNIT_WORD + r"\b")
#: A negation right before it names the unit the user rejects ("not millimetres", "it isn't in
#: inches"), never the one the file is in.
_NEGATED_BEFORE = re.compile(r"\b(?:not|no|isn'?t|aren'?t|never|nor|rather than|instead of)\s+(?:in\s+|the\s+)?"
                             + _UNIT_WORD + r"\b")

#: What confirms a proposed unit: the whole message, nothing else in it. A sentence that merely
#: contains "yes" is not an answer to a question about scale.
#: A unit word typed with one slip ("metrees", "metrse", "milimetres", "inchs") is that unit. Only
#: the long spellings are repaired: "mm", "cm", "m" and "in" are too short to tell a slip from
#: another word.
_UNIT_SPELLINGS = ("millimetres", "millimeters", "millimetre", "millimeter", "centimetres", "centimeters",
                   "centimetre", "centimeter", "metres", "meters", "metre", "meter", "inches", "inch")
_LONG_WORD = re.compile(r"[a-z]{4,}")


#: Real words one slip from a unit spelling, never read as one.
_NOT_UNITS = frozenset({"inched", "matters", "meteors", "centres", "centred", "metes", "meres", "mites"})


def _respelled(low: str) -> str:
    """The text with each word one slip from a unit spelling written as that spelling."""
    from meshpipeline.agents.intake.consent import one_slip

    def slip(w: str, u: str) -> bool:
        # a letter too many only when it doubles one ("metrees"): "meteor" is not "meter"
        if len(w) == len(u) + 1:
            return any(w[:i] + w[i + 1:] == u and w[i] == w[i - 1] for i in range(1, len(w)))
        # two neighbours swapped ("metrse") at any length; a letter dropped or changed only in a
        # word of six letters or more - "mere", "metro" and "inched" are words, not slips
        if len(w) == len(u) and sorted(w) == sorted(u):
            return one_slip(w, u)
        if len(w) == len(u) - 1:                      # a letter dropped: "inchs", "metrs", not "mere"
            return len(w) >= 5 and one_slip(w, u) and w not in _NOT_UNITS
        return len(w) >= 6 and one_slip(w, u) and w not in _NOT_UNITS     # one changed: not "metro"

    def fix(m: re.Match) -> str:
        w = m.group(0)
        if w in _UNIT_SPELLINGS:
            return w
        hits = [u for u in _UNIT_SPELLINGS if len(u) >= 5 and slip(w, u)]
        return hits[0] if hits else w
    return _LONG_WORD.sub(fix, low)


_ASSENT = frozenset({"ok", "okay", "yes", "yep", "yeah", "sure", "fine", "correct", "right",
                     "that's right", "thats right", "go on", "go ahead", "confirmed", "confirm",
                     "yes please", "ok go", "sounds right", "looks right", "agreed", "y"})


_length_words = length_words

#: "I don't know the unit" in the words people use for it, beyond the general deferrals
#: (turn.defers_to_default): "not sure", "best guess". Only ever read as an answer to the unit
#: question, never as a deferral of anything else.
_UNIT_UNKNOWN = re.compile(r"\b(?:not\s+sure|unsure|no\s+clue|not\s+known|unknown|(?:best|your|a)\s+guess|"
                           r"guess\s+(?:it|from|the|one)|can'?t\s+(?:say|tell)|cannot\s+(?:say|tell))\b")

#: Said when the user leaves the unit to us before the part is measured (`unit_to_stage`): the
#: stage shows the part's length and proposes a unit from it, and its Proceed records the unit -
#: the way an FEA part's unit is settled. Asked again in the chat instead, the user who did not
#: know had no way on: the check waited for the unit, and the unit waited for the check.
ON_STAGE = ("The file does not say its unit, so I'll propose one from the part's size: it is shown "
            "beside the part with its length - check it there and change the unit if it is wrong.")


def leaves_unit_to_us(message: str) -> bool:
    """Whether a reply to the unit question leaves the unit to us ("I don't know", "not sure -
    use your best guess", "you choose") and names no unit, rejects none and asks nothing."""
    from meshpipeline.agents.intake import turn as _turn

    text = str(message or "")
    if "?" in text or mentions_unit(text):
        return False
    return _turn.defers_to_default(text) or bool(_UNIT_UNKNOWN.search(text.lower()))


def size_hint(size_mm) -> str:
    """The part's longest side in each candidate unit, for the user to tell which one their file
    is in: "Its longest side would be 1.05 m if millimetres, 10.5 m if centimetres, ...\"."""
    longest = max(float(v) for v in size_mm)
    return "Its longest side would be " + ", ".join(
        f"{_length_words(longest * scale_to_metres(u))} if {_UNIT_WORDS[u]}" for u in _CANDIDATES) + "."


def mentions_unit(message: str) -> bool:
    """Whether the message names any unit at all - to take, to reject or to doubt."""
    low = _respelled(str(message or "").lower())
    return bool(_UNIT_ANYWHERE.search(low))


def believable(size_mm, unit: LengthUnit, words: str = "") -> bool:
    """Whether the part is believable in `unit`: nothing measured yet (there is nothing to doubt it
    with), or the size under it raises no other reading - the rule the stage uses for a unit the
    file declares, with what the user says the part is speaking first."""
    if not size_mm:
        return True
    return suggest(max(float(v) for v in size_mm), unit, declared=True,
                   expected=expected_from_words(words)) is None


def proposal_for(size_mm, words: str = "", inference: dict | None = None) -> LengthUnit:
    """The unit the question proposes for a measured part: the check's reading of what the part
    is (`inference`: its shape and flow - a 4.7-unit car-like body on the ground is 4.7 m - and
    the naming's estimate), when there is one; else millimetres, unless that makes it implausible
    - by size alone (a 1.04-unit car read as 1 mm) or by what the user said it is (a "city block"
    229 mm long) - and another unit does not."""
    if inference:
        try:
            return LengthUnit(str(inference.get("unit")))
        except ValueError:
            pass
    if not size_mm:
        return PROPOSED
    return proposed_unit(max(float(v) for v in size_mm), expected_from_words(words))


#: What the question adds after the reading, by how sure the reading is.
_SURE = {"high": "", "medium": " I am fairly, not fully, sure of that.",
         "low": " The shape alone does not settle it, so please check."}


def question_for(size_mm, proposal: LengthUnit | None = None, inference: dict | None = None) -> str:
    """The unit question. With the part's measured size in hand it proposes a unit - the check's
    reading of what the part is when it has one ("This reads as a car-like body on the ground,
    4.7 m long - metres?"), else millimetres unless the size says otherwise - and shows how long
    the part would be in each unit, so the user can tell at a glance which one their file is in
    and a plain "ok" confirms the proposal. Never a default taken in silence. Without a size it
    is the plain question: nothing is proposed that the user cannot check."""
    if not size_mm:
        return QUESTION
    take = proposal or PROPOSED
    reading = ""
    if inference and str(inference.get("unit")) == take.value and inference.get("words"):
        reading = f"{inference['words']}{_SURE.get(str(inference.get('confidence')), '')} "
    return ("This file does not say what one unit of its coordinates means, and I need to know "
            f"before meshing. {reading}{size_hint(size_mm)} I'll take {_UNIT_WORDS[take]} - say ok, or "
            "name the unit: millimetres, centimetres, metres, or inches.")


def before_run(size_mm, proposal: LengthUnit | None, inference: dict | None = None) -> str:
    """The question once more, when the user approves a run while it is still open - with the
    proposal when the part was measured, and why it cannot wait."""
    body = question_for(size_mm, proposal, inference)
    if not size_mm and proposal is not None:
        body += f" Or say ok to take {_UNIT_WORDS[proposal]}."
    return "One thing before I start the run. " + body


def holding(size_mm, proposal: LengthUnit | None = None, inference: dict | None = None) -> str:
    """The question when the unit is the ONE thing the part check waits for (session f7da0adf: "Proceed" was answered
    "I'm still drawing your part"): what is holding things up, then the question with the part's sizes."""
    if not size_mm:
        return ("Your part is measured. I only need one thing before I go on: what unit is the file in - millimetres, "
                "centimetres, metres, or inches?")
    take = proposal or PROPOSED
    reading = f"{inference['words']} " if inference and str(inference.get("unit")) == take.value \
        and inference.get("words") else ""
    return ("Your part is measured. I only need one thing before I go on: what unit the file is in, because it does not "
            f"say. {reading}{size_hint(size_mm)} Say ok for {_UNIT_WORDS[take]}, or name the unit.")


def holds_check(intake_gate) -> bool:
    """Whether the question was asked because the part check waits for nothing but the unit."""
    return bool(((intake_gate or {}).get("unit_question") or {}).get("holds"))


def noted(unit: LengthUnit) -> str:
    return f"The file is in {_UNIT_WORDS[unit]}."  # CHAT-new2: the fact, no filler


def needs_confirmation(session) -> bool:
    return bool(getattr(session, "geometry_source_id", None)) and not getattr(
        session, "geometry_interpretation_id", None)


def already_asked(intake_gate) -> bool:
    return bool((intake_gate or {}).get("unit_question"))


def proposed(intake_gate) -> LengthUnit | None:
    """The unit the question proposed, when it did; a plain "ok" confirms only that."""
    value = ((intake_gate or {}).get("unit_question") or {}).get("proposed")
    try:
        return LengthUnit(value) if value else None
    except ValueError:
        return None


def classify(message: str, proposal: LengthUnit | None = None) -> LengthUnit | None:
    """The unit the message names, or the proposed one when the message is a plain assent to
    it. A bare unit word is the answer, as before; so is a unit named anywhere in the sentence
    ("the coordinates are in millimetres", "yes, mm", "mm I think") when it is the only one
    named, no number sits before it - "about 2 metres long" states a size, not the file's
    scale - and no negation does: "not millimetres" rejects one. Anything else names nothing."""
    text = str(message or "").strip()
    try:
        return parse_unit(text)
    except UnitResolutionError:
        pass
    low = _respelled(text.lower())
    try:
        return parse_unit(low)                  # a bare unit word typed with a slip: "metrse"
    except UnitResolutionError:
        pass
    named = {parse_unit(word) for word in _UNIT_ANYWHERE.findall(low)}
    if len(named) == 1 and not _SIZE_BEFORE.search(low) and not _NEGATED_BEFORE.search(low):
        return named.pop()
    if proposal is not None and " ".join(low.replace(",", " ").split()).strip(" .!") in _ASSENT:
        return proposal
    return None


#: A sentence that says what unit the FILE is in, unasked: "the file is in metres", "it's in
#: inches", "the units are mm", "the model was drawn in cm". The subject has to be the file, its
#: numbers or "it"; a speed ("metres per second") and a size ("117 metres long") are not a unit.
#: "The file uses metres" says it as plainly as "the file is in metres".
_SUBJECT = (r"(?:file|geometry|model|cad|step|stl|obj|vtp|iges|part|drawing|coordinates?|numbers|"
            r"dimensions|sizes|units?|scale|it|everything|this|that|they)")
_FILLER = r"(?:all|actually|really|definitely|drawn|modell?ed|exported|saved|given|written|made)"
_STATES = re.compile(r"\b" + _SUBJECT + r"(?:'s|'re|\s+(?:is|are|was|were|uses|used))?\s+(?:" + _FILLER + r"\s+)*"
                     r"(?:in\s+)?(?:the\s+)?(" + _UNIT_WORD + r")\b(?!\s*(?:per\b|/))")
_WORD = re.compile(r"[a-z0-9']+")
_UNIT_ONLY = re.compile(_UNIT_WORD)
#: A message that opens like a question ("is the file in metres", "what if it's inches").
_ASKS = re.compile(r"^\W*(?:is|are|was|were|am|do|does|did|can|could|should|would|will|shall|may|might|has|"
                   r"have|what|which|how|why|where|when|who|isn'?t|aren'?t|wasn'?t|doesn'?t|don'?t)\b")
#: A message that doubts rather than says ("not sure if it's in metres", "maybe inches"), or
#: opens on a condition ("if it's in metres, use snappy"). An "if" later in a statement ("the
#: file is in metres if that helps") is not a doubt about the unit.
_UNSURE = re.compile(r"^\W*if\b|\b(?:not sure|unsure|maybe|perhaps|probably not|might be|could be|whether|"
                     r"wonder|don'?t know|no idea)\b"
                     # a statement that asks to be checked is tentative, wherever it sits: "... if
                     # that's correct", "... if I'm not mistaken", "I guess ..."
                     r"|\bif\s+(?:that'?s|that\s+is|this\s+is|it'?s|it\s+is)\s+(?:correct|right|ok|okay|true|"
                     r"the\s+case|possible|fine|allowed)\b"
                     r"|\bif\s+i'?m\s+(?:not\s+)?(?:mistaken|right|correct|wrong|remembering)\b"
                     r"|\bif\s+i\s+(?:remember|recall)\b|\bi\s+(?:guess|suppose)\b")
#: The little words a reply that is only a unit may carry around it.
_REPLY_FILLER = frozenset({"no", "nope", "not", "sorry", "oh", "ah", "actually", "really", "it", "it's", "its",
                           "is", "in", "the", "all", "they're", "theyre", "are", "that's", "thats", "wait",
                           "i", "mean", "meant", "rather", "than", "instead", "of", "definitely", "yes", "ok"})


def stated_unit(message: str) -> LengthUnit | None:
    """The unit the user says the file is in, when nobody asked: after the unit was settled, a
    later "the file is in metres" is a change of unit, not a size. A bare unit or a short reply
    naming exactly one ("metres, not millimetres") counts too. A question ("is it in metres?"),
    a negation, a speed or a size names nothing."""
    text = str(message or "").strip()
    low = _respelled(text.lower())
    # A QUESTION OR A DOUBT CHANGES NOTHING, with or without its question mark: "is the file in
    # metres", "not sure if it's in metres" - this reply records a unit and re-reads every size.
    if not text or "?" in text or _ASKS.match(low) or _UNSURE.search(low):
        return None
    try:
        return parse_unit(low)
    except UnitResolutionError:
        pass
    rejected = {parse_unit(w) for w in re.findall(r"\b(?:not|no|isn'?t|aren'?t|never|rather than|instead of)\s+"
                                                  r"(?:in\s+|the\s+)?(" + _UNIT_WORD + r")\b", low)}
    stated = {parse_unit(m.group(1)) for m in _STATES.finditer(low)} - rejected
    if len(stated) == 1:
        return stated.pop()
    if stated:
        return None
    # A SHORT REPLY THAT IS ONLY A UNIT - "no, metres", "metres, not mm", "actually inches": every
    # word a unit or a little word around one. "use snappy with mm" is about something else.
    rest = [w for w in _WORD.findall(low) if w not in _REPLY_FILLER and not _UNIT_ONLY.fullmatch(w)]
    named = {parse_unit(w) for w in _UNIT_ANYWHERE.findall(low)} - rejected
    if not rest and len(named) == 1 and not re.search(r"\b" + _UNIT_WORD + r"\s*(?:per\b|/)", low):
        return named.pop()
    return None


#: UNIT-6: words that say the FILE's own unit is wrong ("the file says inches but it is mm", "the unit in the file
#: is wrong", "it was exported with the wrong unit") - not merely what unit the user works in.
_FILE_WRONG = re.compile(r"\b(?:wrong|incorrect|mis-?labell?ed)\b"
                         r"|\b(?:says?|states?|declares?|claims?|is\s+marked|is\s+labell?ed)\b[^.?!]*\bbut\b")


#: UNIT-6: a sentence whose subject is the FILE itself (its geometry, its numbers, "it") and says what unit it is in:
#: "the file is in metres", "the model was drawn in inches", "the coordinates are in mm". Not "units are mm", "the
#: sizes are in mm" or "use mm": those name the unit the person works in.
_FILE_SUBJECT = (r"(?:file|geometry|model|cad|step|stl|obj|vtp|iges|part|drawing|coordinates?|numbers|it|everything|"
                 r"this|that|they)")
_FILE_STATES = re.compile(r"\b" + _FILE_SUBJECT + r"(?:'s|'re|\s+(?:is|are|was|were|uses|used))?\s+(?:"
                          + _FILLER + r"\s+)*(?:in\s+)?(?:the\s+)?(" + _UNIT_WORD + r")\b(?!\s*(?:per\b|/))")


def says_file_unit_wrong(message: str, file_unit: LengthUnit) -> bool:
    """UNIT-6: whether the message plainly says the file's own unit is not the one it states, so a unit it names
    re-reads the file: it says what unit the FILE is in ("the file is in metres", "the model was drawn in inches"),
    rejects the file's unit by name ("mm, not inches", "it isn't inches"), or says the file's unit is wrong or that
    the file states one unit but is another. "Units are mm" never does: on a file that states its unit, that is the
    unit the person works in, not a correction of the file."""
    low = _respelled(str(message or "").lower())
    if not low.strip():
        return False
    rejected = {parse_unit(w) for w in re.findall(r"\b(?:not|no|isn'?t|aren'?t|never|rather than|instead of)\s+"
                                                  r"(?:in\s+|the\s+)?(" + _UNIT_WORD + r")\b", low)}
    if file_unit in rejected:
        return True
    if any(parse_unit(m.group(1)) is not file_unit for m in _FILE_STATES.finditer(low)):
        return True
    return bool(_FILE_WRONG.search(low)) and mentions_unit(low)


#: The words a sentence that only says what unit the file is in is made of, besides the unit.
_UNIT_SENTENCE_WORDS = _REPLY_FILLER | frozenset({
    "file", "geometry", "model", "cad", "step", "part", "drawing", "coordinate", "coordinates",
    "numbers", "dimensions", "sizes", "unit", "units", "scale", "everything", "this", "that",
    "they", "was", "were", "uses", "used", "drawn", "modelled", "modeled", "exported", "saved",
    "given", "written", "made", "ecxml", "a", "an", "please", "just", "think", "says", "say",
    # courtesy carries no request: "the file is in metres, thanks"
    "thanks", "thank", "you", "cheers", "fyi", "btw", "hi", "hello"})


def only_states_unit(message: str) -> bool:
    """Whether the message says what unit the file is in and nothing else ("metres", "the file
    is in metres, not mm"). "The file is in metres, and make the mesh finer" asks for more: a
    turn that answers only the unit must not swallow the rest."""
    low = _respelled(str(message or "").lower())
    rest = [w for w in _WORD.findall(low)
            if w not in _UNIT_SENTENCE_WORDS and not _UNIT_ONLY.fullmatch(w)]
    return not rest and bool(_UNIT_ANYWHERE.search(low))


def asked(intake_gate, proposal: LengthUnit | None = None, *, holds: bool = False) -> dict:
    gate = dict(intake_gate or {})
    gate["unit_question"] = {"asked": True, **({"proposed": proposal.value} if proposal else {}),
                             **({"holds": True} if holds else {})}
    return gate


def answered(intake_gate) -> dict:
    gate = dict(intake_gate or {})
    gate.pop("unit_question", None)
    return gate


async def record(db, *, owner_id: str, geometry_source_id, unit: LengthUnit,
                 organization_id: str = ""):
    from meshpipeline.contracts.geometry_units import ResolutionBasis
    from meshpipeline.persistence.repositories.geometry_interpretation_repository import (
        GeometryInterpretationRepository,
    )
    return await GeometryInterpretationRepository().record(
        db, owner_id=owner_id, geometry_source_id=geometry_source_id, unit=unit,
        basis=ResolutionBasis.user_confirmed, evidence="confirmed in conversation",
        organization_id=organization_id)
