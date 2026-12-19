# Responsibility: Own the user's own notes for a run: the one optional question, the notes kept word for word, how every AI step is shown them, and who on every route reads them.
# Owns: the question's wording, how an answer and a quoted message become a note, the notes file every workspace gets, the one-line remarks a step may leave for the result, and the consumer registry the parity test holds every route to.
# Boundaries: pure over plain data and the workspace's own files. Notes are GUIDANCE for how to mesh, never acceptance criteria: nothing here checks, gates or fails anything (NOTE-3), and a note is never rewritten.
# Collaborates with: agents/intake (asks once, captures), agents/builder (user_notes.txt, the builder's prompt), engines/snappy/planner.py and engines/fea_ai.py (read them), agents/reviewer (context only), application/final_result.py (the "From your notes" lines).
"""THE USER'S OWN NOTES (docs/RULES.md NOTE-1..3).

A customer often knows things about their simulation that help the mesh: a region that needs finer
cells, a layer count, an element type, the solver they will use - or a whole pasted spec sheet. The
intake's summary (request_txt) is a model's rewrite and can squash a number or drop a condition, so
the user's words are also kept exactly as typed:

    note = {"id": "n1", "text": <verbatim>, "source": "chat" | "console", "turn": <user turn | None>,
            "at": <ISO time captured>}

Every AI step on every route is shown them as guidance for how to mesh (NOTE-2). They are not
acceptance criteria: the reviewer reads them as context and never fails a mesh over one, and
nothing a note asks for can fail a run (NOTE-3) - what cannot be done is simply left, and a step
may say so in one plain line on the result ("From your notes: ...").
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The rules this module is the code of (docs/RULES.md, NOTE family).
RULE_VERBATIM = "NOTE-1"      # asked once; the user's words kept as typed
RULE_EVERY_ROUTE = "NOTE-2"   # every route's AI steps read them, as guidance
RULE_NEVER_FAILS = "NOTE-3"   # a note is never a check: it fails no review and no run

#: THE OLD NOTES QUESTION. The notes are the plan card's box on every route now (agents/intake/flow
#: PLAN) - never a chat question, which asked FEA users about "cells" and "a layer count". Only a
#: whole thermal model (ECXML) still asks it, once; every conversation stored with it still reads.
QUESTION = ("Anything specific about this simulation we should know? For example, a region that "
            "needs finer cells, a layer count, an element type, or a solver you'll use. You can "
            "paste a spec. Say 'no' to skip.")

SOURCE_CHAT = "chat"
SOURCE_CONSOLE = "console"
#: the team's meshing standard (engines/meshing_standard): read by the notes' reader as a note of its own, never
#: stored among a run's notes
SOURCE_SETTINGS = "settings"
#: STD-6: the standard's lines that are no setting (design intent, context), handed to a run's AI steps as guidance
#: BEFORE the run's own notes (engines/meshing_standard.guidance_notes); never stored among a run's notes, and never
#: shown to the standard's own reader (its question stays the one kept with the reading)
SOURCE_TEAM = "team_settings"

#: The file every attempt's workspace gets (verbatim notes, for any step that reads the workspace)
NOTES_FILE = "user_notes.txt"
#: The one-line remarks steps leave for the result ("From your notes: ...")
REMARKS_FILE = "user_notes_remarks.json"

#: TEXT THE APPLICATION WRITES, never the user's own words, though a conversation may carry it as a user turn: the
#: geometry check's declaration and drawing marks (application/geometry_confirmation CONFIRMED_MARK and DRAWING_MARK;
#: a test holds them equal). A message or note that begins with one is never kept as a note, never read as one.
SYSTEM_LEADS = ("GEOMETRY CHECK (confirmed by the user):", "GEOMETRY CHECK (drawing your part):")

#: The most of one note kept (a pasted spec sheet fits many times over)
MAX_NOTE_CHARS = 20_000
#: The most of the notes one prompt is shown; the rest stays in user_notes.txt
PROMPT_CHARS = 8_000
#: The most of one remark kept for the result
MAX_REMARK_CHARS = 400


# #
# THE CONSUMERS (NOTE-2) - who reads the notes, on every route. The parity test
# (tests/unit/hygiene/test_user_notes_every_route.py) fails when a route of the purpose map or an
# implemented engine has no entry here, or when a consumer named here reads the notes nowhere
# (each read names its consumer: `consumer="..."`).
# #

CONSUMERS: dict[str, str] = {
    "intake": "agents/intake: asks the question once, keeps the user's words, and sets a note "
              "that fits a declared field (engine_params, mesh_fidelity, patches, extents) there",
    "builder_workspace": "agents/builder/workspace.py: user_notes.txt in every attempt's "
                         "workspace, model loop or deterministic driver",
    "builder_model": "agents/builder/attempt.py: the model-led builder's first message carries them",
    "snappy_planner": "engines/snappy/planner.py: the plan's request carries them",
    "fea_ai": "engines/fea_ai.py: the FEA judgement calls are shown them",
    "fea_part_sizes": "engines/fea_part_sizes.py: the phrases about particular parts are tied to the parts by the "
                      "vision model (cad/part_words), and the sizes they ask for applied part by part",
    "mesh_requirements": "engines/mesh_requirements.py: what a note asks of the mesh - sizes, the element kind, "
                         "quality limits, a cell count, boundary layers, sizes in a named place - read into one "
                         "checked set (NOTE-7, NOTE-10), applied by the shell and solid FEA meshes and by every CFD "
                         "engine (engines/cfd_requirements.py), and told asked against delivered",
    "snappy_part_levels": "engines/snappy/part_levels.py: the same reading on the flow route; each part's size "
                          "becomes its own snappyHexMesh level against the background cell",
    "reviewer": "agents/reviewer/visual.py: shown as context, never as criteria",
    "delivery": "application/final_result.py: a step's 'From your notes' line on the result",
    "chat": "agents/intake/chat_facts.py: every chat answer, before and after the run, is given "
            "them - a question about what the mesh will do is answered with what the notes ask",
}
#: Every route reads the notes through these.
COMMON_CONSUMERS = ("intake", "builder_workspace", "reviewer", "delivery", "chat")
#: Each route of application/purpose_map.ROUTES, and the AI steps that read the notes on it.
ROUTE_CONSUMERS: dict[str, tuple[str, ...]] = {
    "flow": (*COMMON_CONSUMERS, "builder_model", "snappy_planner", "snappy_part_levels", "mesh_requirements"),
    "fea": (*COMMON_CONSUMERS, "fea_ai", "fea_part_sizes", "mesh_requirements", "builder_model"),
    # an ECXML model is built by snapgrid's deterministic driver: no AI step in the build, so the
    # intake sets what fits a field and the reviewer reads them beside the result
    "electronics": (*COMMON_CONSUMERS, "mesh_requirements"),
}
#: Each implemented engine (engines/registry.engine_names), and the build step that reads them.
ENGINE_CONSUMERS: dict[str, tuple[str, ...]] = {
    "cfmesh": ("builder_model", "mesh_requirements"),
    "gmsh": ("builder_model", "fea_ai", "fea_part_sizes", "mesh_requirements"),
    # Netgen is built by its deterministic plan (engines/netgen/plan.py): no AI step in the build; the plan reads the
    # requirements from the notes through engines/cfd_requirements (CFDREQ-1)
    "netgen": ("intake", "mesh_requirements"),
    # the body-fitted route is built by its deterministic plan (engines/bodyfit/plan.py) the same way (CFDREQ-55)
    "bodyfit": ("intake", "mesh_requirements"),
    "snapgrid": ("intake", "mesh_requirements"),
    "snappy": ("snappy_planner", "snappy_part_levels", "mesh_requirements"),
    "snappy_multiregion": ("builder_model", "mesh_requirements"),
    "vmtk": ("builder_model", "mesh_requirements"),
}


def _reader(consumer: str) -> None:
    """Every read names its consumer (CONSUMERS) - the parity test finds each reader by it."""
    if consumer not in CONSUMERS:
        raise KeyError(f"{consumer!r} is not a declared user-notes consumer")


# #
# capture (NOTE-1)
# #

def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


#: THE TURN THE APPLICATION SENDS IN THE USER'S NAME when the stage's Proceed hands the conversation
#: back to the intake (application/geometry_hold.CONTINUE_TEXT; a test holds them equal). It is a
#: button press, never the user's words: never a note, never shown as theirs.
SYSTEM_TURNS = ("I confirmed the geometry check. Go on.",)


def system_written(text: Any) -> bool:
    """Whether a text is the application's own (SYSTEM_LEADS, SYSTEM_TURNS), never the user's words."""
    t = str(text or "").lstrip()
    return any(t.startswith(lead) for lead in SYSTEM_LEADS) or t.strip() in SYSTEM_TURNS


def without_lead(text: Any) -> str:
    """`text` with the application's own leads taken off its start (SYSTEM_LEADS: "GEOMETRY CHECK (drawing your part):"
    and the like), its first letter then upper case - what Opus reads, what it says and what a person sees (19 Dec: a
    reply began with the mark). The stored copy keeps the mark: the intake reads it. Pure."""
    t = str(text or "")
    cut = t.lstrip()
    while True:
        lead = next((lead for lead in SYSTEM_LEADS if cut.startswith(lead)), "")
        if not lead:
            break
        cut = cut[len(lead):].lstrip()
    if cut == t.lstrip():
        return t
    return cut[:1].upper() + cut[1:]


def _own(messages: Iterable[Any]) -> list[dict]:
    """The conversation as the user and the assistant said it - the application's synthetic
    nudges, and any user turn the application wrote (SYSTEM_LEADS), left out."""
    return [m for m in messages or [] if isinstance(m, dict) and not m.get("_synthetic")
            and m.get("role") in ("user", "assistant")
            and not (m.get("role") == "user" and system_written(m.get("content")))]


def asked(messages: Iterable[Any]) -> bool:
    """Whether the application already asked its question in this conversation."""
    return any(m.get("role") == "assistant" and str(m.get("content") or "").strip() == QUESTION
               for m in _own(messages))


def answer(messages: Iterable[Any]) -> tuple[int, str] | None:
    """(user turn, the user's words) answering the question - the first user message after it -
    or None when it was not asked or not answered yet."""
    turn, seen = 0, False
    for m in _own(messages):
        if m.get("role") == "user":
            turn += 1
            if seen:
                return turn, str(m.get("content") or "")
        elif str(m.get("content") or "").strip() == QUESTION:
            seen = True
    return None


def answers_now(messages: Iterable[Any]) -> bool:
    """Whether the user's latest message answers the question (the question is the last thing
    the assistant said)."""
    own = _own(messages)
    return (len(own) >= 2 and own[-1].get("role") == "user"
            and str(own[-2].get("content") or "").strip() == QUESTION)


#: "No" in the words people use for it - the whole message, nothing else in it.
_SKIP = re.compile(
    r"^(?:no|nope|nah|none|nothing|n/?a|skip|not really|all good|no notes?|nothing specific|"
    r"nothing else|no thanks?|no thank you|that'?s all|that'?s it|no that'?s (?:all|it)|"
    r"nothing thanks?|none thanks?|no (?:go ahead|proceed|continue|carry on|all good)|"
    r"no nothing(?: specific| else)?|go ahead|go on|carry on|proceed|continue|ok|okay|fine)"
    r"[.! ]*$")


def is_skip(text: Any) -> bool:
    """Whether an answer to the question says there is nothing to add."""
    t = re.sub(r"[\s,]+", " ", str(text or "").casefold().replace("’", "'")).strip()
    return bool(t) and bool(_SKIP.match(t))


#: WHAT A NOTE MAY CARRY BESIDE ITS WORDS: the files the user attached and the faces they picked on the model. Each
#: is a list of plain rows, kept only with the keys below (never a picture's bytes or a data URL: those are built
#: from the stored file when a model is called), and only when the note has one - a note without them is as before.
#: An attached text file (PDF, .txt, .md, .csv) also keeps its read TEXT on the row, so every reader sees it as the
#: user's own words and a number written only in the file passes the quote rule (NOTE-7, NOTE-16). That text never
#: goes back to the browser: shown() takes it off.
ATTACHMENT_KEYS = ("id", "kind", "name", "mime", "bytes", "pages", "chars", "cut", "width", "height", "text")
FACE_KEYS = ("id", "label", "sig")
#: the most of one file's text a row keeps (application/chat_attachments.MAX_CHARS, held equal by a test)
ATTACHED_TEXT_MAX = 40_000


def _rows(raw: Any, keys: Sequence[str]) -> list[dict]:
    rows = [{k: r[k] for k in keys if k in r} for r in raw or () if isinstance(r, Mapping) and str(r.get("id") or "")]
    for r in rows:
        if "text" in r:
            r["text"] = str(r["text"] or "")[:ATTACHED_TEXT_MAX]
            if not r["text"]:
                del r["text"]
    return rows


def carried(note: Any) -> dict:
    """The attachments and faces a stored note or message carries, cleaned ({} with none)."""
    if not isinstance(note, Mapping):
        return {}
    out = {}
    for key, keys in (("attachments", ATTACHMENT_KEYS), ("faces", FACE_KEYS)):
        rows = _rows(note.get(key), keys)
        if rows:
            out[key] = rows
    return out


def shown(note: Any) -> dict:
    """What a note or message carries, as the BROWSER may see it: carried() without an attached file's read text
    (the file itself opens from its own route)."""
    out = carried(note)
    if out.get("attachments"):
        out["attachments"] = [{k: v for k, v in a.items() if k != "text"} for a in out["attachments"]]
    return out


#: which of the app's marks a message began with, as the browser is told it (`check_mark`): the part check confirmed
#: (its declaration, drawn as the short "Confirmed" card) or the part still drawn
CHECK_MARKS: dict[str, str] = {SYSTEM_LEADS[0]: "confirmed", SYSTEM_LEADS[1]: "drawing"}


def check_mark(text: Any) -> str:
    """"confirmed" | "drawing" for a text that begins with that app mark, else "". Pure."""
    t = str(text or "").lstrip()
    return next((name for lead, name in CHECK_MARKS.items() if t.startswith(lead)), "")


def for_browser(message: Any) -> Any:
    """One stored chat message as the browser receives it: an attachment row loses its read text, the rest is
    as stored. An assistant message the app marked comes without its mark, and says which it was (`check_mark`):
    the page draws a confirmed check's declaration as its short card from that, never from words in the text."""
    if isinstance(message, Mapping) and message.get("role") == "assistant" \
            and without_lead(message.get("content")) != str(message.get("content") or ""):
        message = {**message, "content": without_lead(message.get("content")),     # (the app's mark is not words)
                   "check_mark": check_mark(message.get("content"))}
    if not isinstance(message, Mapping) or not message.get("attachments"):
        return message
    return {**message, **shown(message)}


#: NOTE-22: a click sent alone after we asked "which one?" answers the words still waiting for it
RULE_CLICK_ANSWERS = "NOTE-22"
#: the most of the earlier words one click answers that a note keeps
MAX_ANSWERS_CHARS = 300


def _answers(raw: Any) -> dict:
    words = " ".join(str(raw or "").split())[:MAX_ANSWERS_CHARS]
    return {"answers": words} if words else {}


#: VER-9: a note written by "Request a change" on a delivered mesh carries the finished run it was asked on
#: (`change_of`): its "finer" / "coarser" is against the size that run had at the marked faces (PLAN-fea-36)
RULE_CHANGE_OF = "VER-9"


def _change_of(raw: Any) -> dict:
    job = str(raw or "").strip()[:64]
    return {"change_of": job} if job else {}


#: VER-mark1: a note made from ONE MARK on a delivered mesh carries the mark: where it is (its centre and radius in the
#: delivered mesh's metres, its normal), which mark it is, and what it asks (application/mark_asks) - so each mark's
#: ask stays on its own faces and the run can act on the spot itself (engines/mark_rework)
RULE_MARK = "VER-mark1"
#: ("words": the mark's own words name no change the word rules read - the run's reader reads them, VER-any1)
#: ("even" / "smooth": evened with the cells round it, a gentler change of size - VER-any7 / VER-any8)
_MARK_KINDS = ("finer", "coarser", "size", "quality", "layers", "look", "even", "smooth", "words")


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _ask(raw: Any) -> dict | None:
    if not isinstance(raw, Mapping) or str(raw.get("kind") or "") not in _MARK_KINDS:
        return None
    out: dict[str, Any] = {"kind": str(raw["kind"])}
    for k in ("factor", "size_mm", "first_mm", "first_factor"):
        v = _num(raw.get(k))
        if v is not None and v > 0:
            out[k] = v
    for k in ("layers", "layers_more"):
        v = _num(raw.get(k))
        if v is not None and v == int(v) and abs(v) <= 60:
            out[k] = int(v)
    for k in ("metric", "words", "source", "by", "understood", "intent"):
        if raw.get(k):
            out[k] = str(raw[k])[:MAX_NOTE_CHARS if k in ("words", "understood") else 40]
    if raw.get("cannot"):
        out["cannot"] = True
    also = [a for a in (_ask(x) for x in raw.get("also") or ()) if a is not None][:4]
    if also:
        out["also"] = also
    return out


def _mark(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        return {}
    c = raw.get("center_m")
    centre = [_num(v) for v in c][:3] if isinstance(c, (list, tuple)) and len(c) >= 3 else None
    if centre is None or any(v is None for v in centre):
        return {}
    out: dict[str, Any] = {"ordinal": int(_num(raw.get("ordinal")) or 0), "center_m": centre,
                           "radius_m": max(0.0, _num(raw.get("radius_m")) or 0.0)}
    n = raw.get("normal")
    if isinstance(n, (list, tuple)) and len(n) >= 3 and all(_num(v) is not None for v in n[:3]):
        out["normal"] = [float(v) for v in n[:3]]
    ask = _ask(raw.get("ask"))
    if ask:
        out["ask"] = ask
    if raw.get("picked"):
        out["picked"] = True
    return {"mark": out}


def mark_of(note: Any) -> dict | None:
    """VER-mark1: the mark a note was made from ({ordinal, center_m, radius_m, normal?, ask?}), or None."""
    return (_mark(note.get("mark")).get("mark") if isinstance(note, Mapping) else None) or None


#: NOTE-60: THE CELL COUNTS OUR MESSAGE JUST BEFORE A NOTE NAMED (dev, 11 Dec: we proposed "about 800,000 elements",
#: he answered "okay, so tagret 800 cells", which was read alone as 800 cells and dropped while the chat said 800k
#: was kept). Kept beside the note, never in its words; the count reader may read a short count by them
RULE_COUNTS_BEFORE = "NOTE-60"
_COUNT_SAID = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k|thousand|m|mio|million)?[\s-]*"
                         r"(?:tet(?:rahedral)?\s+|hex(?:ahedral)?\s+|solid\s+|mesh\s+)?(?:elements?|cells?)\b", re.I)
_SAID_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mio": 1e6, "million": 1e6}
MAX_COUNTS_BEFORE = 6


def counts_said(text: Any) -> list[float]:
    """The cell or element counts a text names ("about 800,000 elements", "800k elements", "1.2 million cells"), each
    once, in order; counts under a thousand are no mesh size and are left out."""
    out: list[float] = []
    for m in _COUNT_SAID.finditer(str(text or "")):
        try:
            v = float(m.group(1).replace(",", "")) * _SAID_MULT.get((m.group(2) or "").lower(), 1.0)
        except ValueError:
            continue
        if v >= 1000 and v not in out:
            out.append(v)
    return out[:MAX_COUNTS_BEFORE]


def _counts_before(raw: Any) -> dict:
    got = [float(v) for v in (raw or ()) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 1000]
    return {"counts_before": got[:MAX_COUNTS_BEFORE]} if got else {}


def make(text: str, *, source: str, turn: int | None = None, at: str = "",
         attachments: Iterable[Any] = (), faces: Iterable[Any] = (), answers: str = "", change_of: str = "",
         mark: Mapping | None = None, counts_before: Iterable[float] = ()) -> dict:
    """One note: the user's words exactly as typed (only cut past MAX_NOTE_CHARS), with the files they attached and
    the faces they picked when it has them (a note of a picture alone has no words). `answers` (NOTE-22): the user's
    earlier words a click sent alone answers ("make it finer in this hole"), kept beside the words, never in them."""
    return {"text": str(text or "")[:MAX_NOTE_CHARS], "source": source,
            "turn": int(turn) if turn is not None else None, "at": at or _now(),
            **carried({"attachments": list(attachments or ()), "faces": list(faces or ())}), **_answers(answers),
            **_change_of(change_of), **_mark(mark), **_counts_before(counts_before)}


def said(note: Any) -> str:
    """NOTE-22: the words a note stands for - its own words, then the earlier words its click answers - the words
    the picked faces are bound to (engines/mesh_requirements.picked_for) and its rows are found by."""
    if not isinstance(note, Mapping):
        return ""
    text, answers = str(note.get("text") or ""), str(note.get("answers") or "")
    return f"{text} {answers}".strip() if answers else text


def clicked(text: Any, asked: Any, offered: Callable[[str], Iterable[Mapping]] | None) -> bool:
    """Whether a user message is a click on a button the application offered under its message just before
    (`offered(asked)`: the buttons under that message, application/purpose_map.choices_for) - the button's own words,
    sent for the user. Such a message chooses among what WE offered; it is never the user's own note (NOTE-1)."""
    if offered is None:
        return False
    said = _norm(text)
    if not said:
        return False
    try:
        choices = list(offered(str(asked or "")) or ())
    except Exception:  # noqa: BLE001 - a question we cannot read offered no button
        logger.debug("user notes: the offered choices could not be read", exc_info=True)
        return False
    return any(said in (_norm(c.get("send")), _norm(c.get("label"))) for c in choices if isinstance(c, Mapping))


#: NOTE-45 (11 Dec, fault 6): a first message typed before any route ("FEA, 5 mm overall", "FEA, 0.5 mm here" with a
#: face picked, "I want this solid, everything else a shell" with the Block picked) is read twice - for the route, and
#: then as the user's own note for the plan, exactly as if typed at the plan step. Nothing typed is dropped
RULE_FIRST_MESSAGE = "NOTE-45"
#: a size or count in the words: "5 mm", "0.5mm", "300k elements", "2 M cells"
_ASKS_SIZE = re.compile(r"\d\s*(?:mm|cm|m|µm|um|in|inch(?:es)?|millimet\w*|k|m)?\s*(?:elements?|cells?|nodes?)\b|"
                        r"\d(?:\.\d+)?\s*(?:mm|cm|µm|um|millimet\w*)\b", re.I)


def capture(messages: Iterable[Any], quotes: Sequence[Any] = (), *, consumer: str = "intake",
            offered: Callable[[str], Iterable[Mapping]] | None = None,
            route_question: Callable[[str], bool] | None = None,
            asks_more: Callable[[str], bool] | None = None,
            kind_of: Callable[[str], str] | None = None) -> tuple[list[dict], list[str]]:
    """The conversation's notes, and the quotes that matched no message of the user's. `kind_of`: what a message is
    (contracts/said_kind: the model's reading; the remembered or code reading when not given) - a question or small
    talk is never a note (NOTE-53).

    Two ways in, both the user's WHOLE message verbatim: the answer to the question (unless it
    says no), and every message the intake quoted as saying something specific. A quote that
    matches nothing the user wrote is not the user's words, so it is not kept - it is returned.
    A CLICK ON A BUTTON WE OFFERED (`offered`, see clicked) is never a note: the founder's "Keep
    8.0 M" was kept as one and read as his cell count over the 3 M he typed after it (14 Nov).
    NOR IS AN ANSWER TO A ROUTE QUESTION (`route_question`: what the mesh is for, the analysis, through or around)
    with no number in it: "FEA shell mesh" was kept as a note and the solid AI remarked on it on a shell run with
    nothing typed (round 4, L1). BUT AN ANSWER THAT ALSO ASKS SOMETHING OF THE MESH (`asks_more`, NOTE-29) is kept whole:
    "Structural FEA mesh of this propeller for Nastran. Fine elements at the leading and trailing edges and the blade
    roots", typed as the answer to "What are you meshing this for?", was dropped and its ask never reached the plan."""
    _reader(consumer)
    turns, turn, asked_before, clicks, with_files = [], 0, "", set(), {}
    route_asks: dict[int, str] = {}
    before: dict[int, list[float]] = {}
    for m in _own(messages):
        if m.get("role") == "user":
            turn += 1
            text = str(m.get("content") or "")
            turns.append((turn, text))
            if asked_before:
                before[turn] = counts_said(asked_before)          # NOTE-60
            if carried(m):
                with_files[turn] = m
            route = route_question is not None and route_question(asked_before)
            more = route and asks_more is not None and asks_more(text)
            if turn == 1 and not route and asks_more is not None and (asks_more(text) or _ASKS_SIZE.search(text)):
                # NOTE-45: THE FIRST MESSAGE, typed before any route is set, sets the route AND keeps what it asks of the
                # mesh, whether or not the intake quoted it ("FEA, 5 mm overall" was used for the route only)
                more = True
            if more:
                # NOTE-29: kept whether or not the intake quoted it - the ask rode in on the route's answer
                route_asks[turn] = text
            if clicked(text, asked_before, offered) or (route and not any(ch.isdigit() for ch in text) and not more):
                clicks.add(turn)
        else:
            asked_before = str(m.get("content") or "")
    picked: dict[int, str] = dict(route_asks)
    got = answer(messages)
    if got is not None and got[1].strip() and not is_skip(got[1]) and got[0] not in clicks:
        picked[got[0]] = got[1]
    unmatched: list[str] = []
    for q in quotes or ():
        quote = _norm(q)
        if not quote:
            continue
        hit = next(((t, text) for t, text in turns if quote in _norm(text)), None)
        if hit is None:
            unmatched.append(str(q))
        elif not is_skip(hit[1]) and hit[0] not in clicks:
            picked[hit[0]] = hit[1]
    # A MESSAGE THAT CARRIES FILES OR PICKED FACES is always kept (NOTE-16): what the user attached or picked is
    # what they asked about, and the readers see it only as a note
    for t, m in with_files.items():
        if t not in clicks:
            picked.setdefault(t, str(m.get("content") or ""))
    # NOTE-53: A QUESTION OR SMALL TALK IS NEVER KEPT AS AN ASK, on any way in (the route's answer, the first message,
    # the intake's quotes, a pick): "how does a tet mesh differ from a hex mesh?" was kept and run as a hex solid
    # (dev, 11 Dec, fault 8). A document attached to it is still the user's information, and stays.
    from meshpipeline.contracts import said_kind as SK
    read = kind_of or SK.of
    asked_only = {t for t, text in picked.items()
                  if not SK.asks(read(text)) and not (carried(with_files.get(t)).get("attachments"))}
    return [make(text, source=SOURCE_CHAT, turn=t, counts_before=before.get(t, ()), **carried(with_files.get(t)))
            for t, text in sorted(picked.items()) if t not in asked_only], unmatched


def clean(raw: Any) -> list[dict]:
    """Stored notes as notes: anything that is not one is left out, and the ids are numbered."""
    out = []
    for n in raw or ():
        if isinstance(n, Mapping) and (str(n.get("text") or "").strip() or carried(n) or _mark(n.get("mark"))):
            out.append({"text": str(n.get("text") or "")[:MAX_NOTE_CHARS],
                        "source": str(n.get("source") or SOURCE_CHAT),
                        "turn": n.get("turn") if isinstance(n.get("turn"), int) else None,
                        "at": str(n.get("at") or ""), **carried(n), **_answers(n.get("answers")),
                        **_change_of(n.get("change_of")), **_mark(n.get("mark")),
                        **_counts_before(n.get("counts_before"))})
    return [{"id": f"n{i}", **n} for i, n in enumerate(out, start=1)]


def merge(existing: Any, new: Any) -> list[dict]:
    """The notes so far, then each new one not already among them. A note is never dropped and
    never reworded; the first capture keeps its time."""
    out, seen = [], set()
    for n in [*clean(existing), *clean(new)]:
        key = (n["source"], n["turn"] if n["source"] == SOURCE_CHAT else None, _norm(n["text"]),
               tuple(str(a["id"]) for a in n.get("attachments") or ()),
               tuple(str(f["id"]) for f in n.get("faces") or ()),
               # VER-mark3: two marks are two notes, even with the same words on the same faces
               ((n.get("mark") or {}).get("ordinal"), n.get("change_of")) if n.get("mark") else None)
        if key not in seen:
            seen.add(key)
            out.append(n)
    return clean(out)


def without(existing: Any, note_id: str, text: str = "") -> tuple[list[dict], bool]:
    """PLAN-fea-46: THE USER TAKES ONE NOTE BACK (the stage's Undo of an offer they pressed) - the notes without the
    one with this id, and whether it was there. With `text`, the note must still say it (ids are numbered by place,
    so a note added meanwhile never makes another one go). Every other note is kept as it was, word for word. Pure."""
    notes = clean(existing)
    want = " ".join(str(text or "").split())
    for n in notes:
        if n["id"] == str(note_id) and (not want or " ".join(n["text"].split()) == want):
            return clean([{k: v for k, v in m.items() if k != "id"} for m in notes if m is not n]), True
    return notes, False


# #
# reading them (NOTE-2)
# #

def _where(note: Mapping) -> str:
    if note.get("source") == SOURCE_CONSOLE:
        return "typed in the notes box"
    if note.get("source") == SOURCE_SETTINGS:
        return "the team's meshing standard, from settings"
    if note.get("source") == SOURCE_TEAM:
        return ("your team's saved meshing settings - guidance for every run; where this run's own notes below say "
                "otherwise, the run's notes win")
    return f"said in the chat, message {note['turn']}" if note.get("turn") else "said in the chat"


def own_notes(notes: Any) -> list[dict]:
    """The notes that are the user's own words: what they typed in the notes box and their own chat messages as
    kept - never a text the application wrote (SYSTEM_LEADS). Numbered as clean() numbers them."""
    return clean([n for n in clean(notes) if not system_written(n.get("text"))])


def _carried_lines(note: Mapping) -> str:
    """Under a note's words: the files attached with it and the faces picked with it, by the names the user sees."""
    lines = [f"[attached: {a.get('name') or a['id']}]" + (
        f"\n(the file's text - the user's own words)\n<<<\n{a['text']}\n>>>" if a.get("text") else "")
        for a in note.get("attachments") or ()]
    faces = [f"{f['id']} ({f['label']})" if f.get("label") else str(f["id"]) for f in note.get("faces") or ()]
    if faces:
        lines.append("[picked on the model: " + ", ".join(faces) + "]")
    if note.get("answers"):
        # NOTE-22: the click answers the user's earlier words, which are for these faces
        lines.append(f"[this click answers the user's earlier words: “{note['answers']}”]")
    if note.get("counts_before"):
        # NOTE-60: the counts our message just before named - context for a short count, never the user's words
        lines.append(COUNTS_BEFORE_MARK + ", ".join(f"{int(v):,}" for v in note["counts_before"]) + "]")
    return "".join("\n" + line for line in lines)


#: NOTE-60: how a note's context line opens (engines/mesh_requirements reads the counts back from it)
COUNTS_BEFORE_MARK = "[our message just before this one named these cell counts (not the user's words): "


def render(notes: Any, *, limit: int | None = None) -> str:
    """The notes as a model reads them: each verbatim between markers. `limit` cuts the text (the
    full notes stay in user_notes.txt)."""
    rows = clean(notes)
    if not rows:
        return ""
    text = "\n\n".join(f"[{n['id']}] ({_where(n)})\n<<<\n{n['text']}\n>>>{_carried_lines(n)}" for n in rows)
    if limit is not None and len(text) > limit:
        text = text[:limit] + f"\n... (cut here; the full notes are in {NOTES_FILE})"
    return text


#: How every step is told to use them - the same words everywhere.
GUIDANCE = (
    "Use them as GUIDANCE for how to mesh: where something in them fits a setting you control "
    "(a region to refine, a layer count, an element type, a size or budget), use it within that "
    "setting's limits. They are not acceptance criteria. Loads, supports, materials, time "
    "histories and the outputs they want are solver settings - nothing to do in the mesh. What "
    "you cannot do (for example removing holes from the CAD) you leave and carry on: a note never "
    "stops or fails the mesh. Never invent a value the user did not give.")


def prompt_block(notes: Any, *, consumer: str, limit: int = PROMPT_CHARS) -> str:
    """The notes block a step's prompt carries ('' with no notes)."""
    _reader(consumer)
    text = render(notes, limit=limit)
    if not text:
        return ""
    return ("THE USER'S OWN NOTES - word for word, as they typed them:\n" + text + "\n\n"
            + GUIDANCE)


def write_file(workspace: Any, notes: Any, *, consumer: str = "builder_workspace") -> bool:
    """Write user_notes.txt into the workspace (removed when there are none, so a carried file
    never speaks for another run). True when written."""
    _reader(consumer)
    path = Path(workspace) / NOTES_FILE
    text = render(notes)
    try:
        if text:
            path.write_text("THE USER'S OWN NOTES - word for word, never reworded.\n\n" + text
                            + "\n\n" + GUIDANCE + "\n", encoding="utf-8")
            return True
        if path.exists():
            path.unlink()
    except OSError:
        logger.warning("user notes: could not write %s", path, exc_info=True)
    return False


def context_block(notes: Any, *, consumer: str, limit: int = PROMPT_CHARS) -> str:
    """The notes for a step that JUDGES (the reviewer): context about what the user cares about,
    stated as never a criterion (NOTE-3). '' with no notes."""
    _reader(consumer)
    text = render(notes, limit=limit)
    if not text:
        return ""
    return ("THE USER'S OWN NOTES (CONTEXT ONLY - not acceptance criteria). Word for word, what the "
            "user told us about their simulation; the builder used them as guidance:\n" + text
            + "\n\nRead them to understand what matters to this user. Never fail an axis, ask for a "
              "rebuild or call the mesh the wrong problem because something in a note was not done - "
              "a note is never a requirement you judge against. You may mention one in a finding as "
              "context.")


def chat_block(notes: Any, *, consumer: str = "chat", limit: int = PROMPT_CHARS) -> str:
    """The notes for the step that TALKS to the user about their run (the chat, before and after
    it): what they asked for, which every step that builds the mesh is given. '' with no notes.
    The knuckle of the 2 Nov dry run had a note asking for its bolt holes and fillets, and the chat
    answered that the requirements "do not specify" them - it had never been shown the note."""
    _reader(consumer)
    text = render(notes, limit=limit)
    if not text:
        return ""
    return ("THE USER'S OWN NOTES - word for word, as they typed them. They are part of what the user "
            "asked for, and every step that builds the mesh is given them as guidance:\n" + text
            + "\n\nWhen the user asks what the mesh will do about something a note mentions (a region "
              "to refine, a layer count, a hole, a fillet), say what the note asks and that the steps "
              "that build the mesh are given it; never say the requirements do not mention it. A note "
              "is guidance, not a promise: do not claim a size or a count the note does not give.")


def workspace_block(workspace: Any, *, consumer: str, limit: int = PROMPT_CHARS) -> str:
    """The notes block for a step that holds only the attempt's workspace: user_notes.txt as
    written there ('' when the run has no notes)."""
    _reader(consumer)
    try:
        text = (Path(workspace) / NOTES_FILE).read_text(encoding="utf-8").strip() if workspace else ""
    except OSError:
        return ""
    if len(text) > limit:
        text = text[:limit] + f"\n... (cut here; the full notes are in {NOTES_FILE})"
    return text


# #
# the result's line (best effort, never a check)
# #

#: The optional field a step answers with: one plain line, read as written.
REMARK_DESCRIPTION = (
    "OPTIONAL, only when the user left notes: ONE short plain-English line for the user on what "
    "you did with them, e.g. 'used 10 prism layers on the hull; the small side holes stay (this "
    "mesher does not remove features)'. Leave it out if you did nothing with them.")


def record_remark(workspace: Any, remark: Any, *, by: str, whole: bool = False, lines: bool = False) -> None:
    """Keep a step's one-line remark in the workspace (replacing that step's earlier one). Best
    effort: a remark that cannot be kept is lost, and nothing else is affected (NOTE-3). A remark is
    cut at MAX_REMARK_CHARS unless `whole` (the asked-against-built list: every ask is read). `lines`: a report
    written in lines (the AI mesh engineer's: paragraphs and bullets) keeps them - spaces are tidied inside each line,
    and a run of blank lines is one (live run 1, 15 Dec: its bullets read "36,016 nodes. - Plate: ...")."""
    import json
    if lines:
        rows = [" ".join(r.split()) for r in str(remark or "").replace("\r", "").split("\n")]
        text = "\n".join(r for i, r in enumerate(rows) if r or (i and rows[i - 1])).strip()
    else:
        text = " ".join(str(remark or "").split())
    text = text if whole else text[:MAX_REMARK_CHARS]
    if not workspace or not text:
        return
    path = Path(workspace) / REMARKS_FILE
    try:
        rows = [r for r in read_remarks(workspace, raw=True) if r.get("by") != by]
        path.write_text(json.dumps([*rows, {"by": by, "text": text}], indent=1), encoding="utf-8")
    except OSError:
        logger.warning("user notes: could not keep %s's remark", by, exc_info=True)


#: VER-mark24: what never reaches the user from a model's remark - the CAD's own ids ("Face_2", "ID_1", "Body_3") and
#: talk of internal ids ("no feature ID can be assigned", c3 10 Dec)
_INTERNAL = re.compile(r"\b(?:face|body|solid|shell|edge|part|id|zone|mid)_\d+\b|\bfeature id\b|\bzone id\b", re.I)


def says_internal_ids(text: Any) -> bool:
    """Whether a remark names the CAD's own ids or internal ids: such a model sentence is not shown (the rows and the
    rules' own lines say the same place in plain words)."""
    return bool(_INTERNAL.search(str(text or "")))


def drop_remark(workspace: Any, *, by: str) -> None:
    """Take a step's remark out of the workspace: the step's work was set aside, so its line would tell the user
    of something that was not made. Best effort, as record_remark; nothing kept by that step is no change."""
    import json
    if not workspace:
        return
    rows = read_remarks(workspace, raw=True)
    left = [r for r in rows if r.get("by") != by]
    if len(left) == len(rows):
        return
    try:
        (Path(workspace) / REMARKS_FILE).write_text(json.dumps(left, indent=1), encoding="utf-8")
    except OSError:
        logger.warning("user notes: could not drop %s's remark", by, exc_info=True)


def read_remarks(workspace: Any, *, raw: bool = False) -> list:
    """The remarks the steps left in this workspace: their lines, or (raw) the stored rows."""
    import json
    if not workspace:
        return []
    try:
        rows = json.loads((Path(workspace) / REMARKS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [r for r in rows if isinstance(r, dict) and str(r.get("text") or "").strip()] \
        if isinstance(rows, list) else []
    return rows if raw else [str(r["text"]) for r in rows]


def given_remark(engines: Sequence[str]) -> str:
    """The result's line when no step of the delivered attempt said what it did with the notes: that
    they went to every attempt - every engine the run tried, in order, as the user knows them - and
    that no step reported a change for them. Never a claim that something was done."""
    seen: list[str] = []
    for e in engines or ():
        name = str(e or "").strip()
        if name and name not in seen:
            seen.append(name)
    if len(seen) > 1:
        where = f"every attempt of this run ({', then '.join(seen)})"
        return f"they went to {where}; no step reported a specific change for them."
    # (c05, 10 Dec: "they went to every step that built this mesh with ...; no step reported ..." - plain words now)
    return "they were used to build this mesh; no separate change was reported for them."


#: RESULT-3: the lead of a remark whose asks all came from the plan the user accepted (the flow conditions' proposal),
#: never "From your notes" when no note was typed (application/pipeline_run._plan_led)
PLAN_LEAD = "From the plan you accepted:"


def result_lines(remarks: Sequence[Any], *, consumer: str = "delivery") -> list[str]:
    """The result's 'From your notes' lines, one per remark ([] with none). A remark that already says where it came
    from ("From your settings: ...", engines/meshing_standard.remark; "From the plan you accepted: ...") is kept as
    it is, and so is one that says our own defaults (NOTE-xx, mesh_requirements.defaults_said: "Our defaults, not
    typed by you: ...")."""
    _reader(consumer)
    return [str(r).strip() if str(r).strip().startswith(("From your ", PLAN_LEAD, "Our default"))
            else f"From your notes: {str(r).strip()}"
            for r in remarks or () if str(r).strip()]


__all__ = ["ATTACHED_TEXT_MAX", "ATTACHMENT_KEYS", "FACE_KEYS", "carried", "for_browser", "shown", "COMMON_CONSUMERS", "CONSUMERS", "ENGINE_CONSUMERS", "GUIDANCE", "NOTES_FILE",
           "QUESTION", "REMARKS_FILE", "REMARK_DESCRIPTION", "ROUTE_CONSUMERS", "RULE_EVERY_ROUTE",
           "RULE_NEVER_FAILS", "RULE_VERBATIM", "SOURCE_CHAT", "SOURCE_CONSOLE", "SOURCE_SETTINGS", "answer",
           "answers_now", "asked", "capture", "chat_block", "clean", "clicked", "context_block", "drop_remark", "is_skip", "make", "says_internal_ids",
           "merge", "own_notes", "MAX_ANSWERS_CHARS", "PLAN_LEAD", "RULE_CHANGE_OF", "RULE_CLICK_ANSWERS", "said",
           "prompt_block", "SYSTEM_LEADS", "system_written", "without_lead",
           "read_remarks", "record_remark", "render", "result_lines", "workspace_block",
           "write_file"]
