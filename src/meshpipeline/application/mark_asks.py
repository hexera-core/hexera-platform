# Responsibility: Read what a person asks AT ONE MARK on a delivered mesh - finer, coarser, a size, a quality measure fixed there, layers there, or only "look here" - from the mark's own button, its own words, or the request's shared words, into one closed, typed ask per mark.
# Boundaries: pure rules over the words and the button; no model, no file, no engine. It decides nothing about HOW a route meets the ask (engines/mark_rework and the engines' face sizing do); it only says what was asked, where, in the person's own words.
# Collaborates with: application/change_request (ties each mark to its CAD faces and makes one note per mark), api/v1/simulation (the dispute route), contracts/user_notes (the note carries `mark`), engines/mark_rework (acts on the asks), engines/mesh_requirements.bind_picks (scopes a mark's words to the mark).
"""ONE ASK PER MARK (docs/RULES.md VER-mark1..VER-mark4).

VER-mark1  Each mark carries its own ask, to its own faces. The ask comes from the mark's button (the screen's one-click
        "Finer here", "Coarser here", "Fix the quality here", "Layers here", "Look again here"), then the mark's own
        words, then - for a mark with no words of its own - the request's shared words. Words beat the button when they
        say more (a button "Finer" with "3 mm" is 3 mm; with "coarser" typed, coarser).
VER-mark2  A mark's own words alone are a change request: a mark with an ask starts a new run with that ask there, never
        a second look that ignores the words.
VER-mark3  Two marks with two different asks are two asks: each on its own faces, never merged.
VER-mark4  The kinds: finer (factor < 1), coarser (factor > 1), size (mm), quality (a named measure, or the worst one
        there), layers (a count, a first-layer height, or "thinner first layer"), look (no change named: look at the
        spot, fix what is past a limit there, say what was measured).
VER-mark4  Nothing here is about a part: the words and the button only.
VER-any1   Words that name no change these rules know ("make this part a shell", "leave out the bolts", "modal") are
        kept as the mark's own ask of kind "words", read by the run's own reader - never a silent "look". Only words that
        plainly doubt the mesh or ask a question about it ("this looks wrong", "look again", "is this ok?") are a look.
VER-any7   "Make it even with the cells around it", "it's clumped up here", "too dense here, match the rest": kind "even"
        - the marked area re-laid at the size measured just round it, graded into the mesh kept round it.
VER-any8   "Make the mesh smoother here", "the size jumps here": kind "smooth" - a gentler change of size through the
        marked area. Cell words ("bad cells here", "clean this up", "fix the quality metrics here") are a quality ask,
        never a look. These rules are the fast path and the fallback: the run's model reads a mark's words for what they
        mean (application/mark_intent) when it can.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

RULE_OWN_ASK = "VER-mark1"
RULE_WORDS_CHANGE = "VER-mark2"
RULE_EACH_OWN = "VER-mark3"
RULE_KINDS = "VER-mark4"
#: VER-any1: words these rules do not read are the mark's ask, for the run's reader; only a plain doubt is a look
RULE_ANY_WORDS = "VER-any1"

#: the screen's buttons as they arrive (flag.ask)
BUTTONS = ("finer", "coarser", "size", "quality", "layers", "look")
#: "even" (VER-any7): the marked area re-laid at the size measured just round it, graded into the mesh kept round it;
#: "smooth" (VER-any8): a gentler change of size through the marked area;
#: "words": the mark's own words name no change these rules know - kept word for word for the run's reader (VER-any1)
KINDS = (*BUTTONS, "even", "smooth", "words")
RULE_EVEN = "VER-any7"
RULE_SMOOTH = "VER-any8"
#: a plain "finer" halves the size there; "a lot finer" a third; "a bit finer" three quarters (coarser: the inverse)
STEP = 0.5
STEP_MUCH = 1.0 / 3.0
STEP_BIT = 0.75
#: "more layers" with no count: this many more than the stack had there
MORE_LAYERS = 2
#: "thinner first layer" with no number: this share of the first layer it had there
THINNER_FIRST = 0.5

#: the quality measures a person may name, as the routes measure them (engines/mark_rework)
METRICS = {
    "skewness": r"skew(?:ness|ed)?",
    "non_orthogonality": r"non[\s-]*ortho(?:gonal(?:ity)?)?|orthogonality",
    "aspect_ratio": r"aspect(?:[\s-]*ratio)?|stretched|elongated|slivers?",
    "jacobian": r"jacobians?|inverted|negative[\s-]*volume|det(?:erminant)?",
    "warpage": r"warp(?:age|ed|ing)?",
}

_UNITS_MM = {"mm": 1.0, "millimet": 1.0, "cm": 10.0, "centimet": 10.0, "m": 1000.0, "met": 1000.0, "um": 1e-3,
             "µm": 1e-3, "micron": 1e-3, "in": 25.4, "inch": 25.4, '"': 25.4}
_NUM = r"(\d+(?:[.,]\d+)?)"
_SIZE = re.compile(_NUM + r"\s*(mm|millimet\w*|cm|centimet\w*|µm|um|micron\w*|inch(?:es)?|in\b|m\b|met(?:er|re)s?\b)",
                   re.I)
_LAYER_WORDS = re.compile(r"\b(?:layers?|inflation|prism(?:s|atic)?|boundary[\s-]*layers?|first[\s-]*(?:cell|layer)|"
                          r"y\s*\+|y[\s-]*plus|wall[\s-]*cells?)\b", re.I)
_FIRST = re.compile(r"\bfirst[\s-]*(?:cell|layer)\b|\by\s*\+|\by[\s-]*plus\b", re.I)
_THINNER = re.compile(r"\b(?:thinner|smaller|lower|finer|reduce|halve)\b", re.I)
_THICKER = re.compile(r"\b(?:thicker|bigger|larger|higher)\b", re.I)
_LAYER_COUNT = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:more\s+)?(?:\w+\s+)?"
                          r"(?:layers?|prisms?)\b", re.I)
_MORE = re.compile(r"\b(?:more|add|extra|additional|increase)\b", re.I)
_FEWER = re.compile(r"\b(?:fewer|less|remove|drop|reduce)\b", re.I)
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10}

_QUALITY = re.compile(
    r"\b(?:quality|distort\w*|squash\w*|squish\w*|squeez\w*|pinch\w*|"
    r"bad[\s-]*(?:cells?|elements?|shapes?)|ugly|messy|tangled|irregular|relax\w*|untangl\w*|"
    r"fix\s+(?:the\s+)?(?:cells?|elements?|mesh|metrics?|shapes?)|improve|clean\w*\s+(?:\w+\s+)?up|tidy\w*)\b", re.I)
#: VER-any7: the marked area re-laid at the size measured just round it ("make it even with the cells around it",
#: "it's clumped up here", "too dense here, match the rest")
_EVEN = re.compile(
    r"\b(?:even\w*\s+(?:\w+\s+){0,3}(?:with|to|like)\s+(?:\w+\s+){0,3}(?:around|round|surround\w*|neighbou?r\w*|"
    r"rest|nearby)|even\w*\s+(?:\w+\s+)?out|uneven|clump\w*|bunch\w*|crowd\w*|cramp\w*|"
    r"too\s+(?:dense|crowded|tight|packed|many\s+(?:\w+\s+)?(?:cells?|elements?))|"
    r"match\w*\s+(?:\w+\s+){0,3}(?:rest|around|surround\w*|neighbou?r\w*|nearby|elsewhere)|"
    r"same\s+(?:\w+\s+)?as\s+(?:\w+\s+){0,3}(?:rest|around|surround\w*|neighbou?r\w*|nearby|elsewhere)|"
    r"spread\w*(?:\s+\w+)?\s+out|disperse\w*|blend\w*\s+(?:\w+\s+)?in)\b", re.I)
#: VER-any8: a gentler change of size through the marked area ("make the mesh smoother here", "the size jumps here")
_SMOOTH = re.compile(
    r"\b(?:smooth\w*|(?:size|sizes|cells?|elements?)\s+(?:\w+\s+)?jumps?|jumps?\s+in\s+(?:the\s+)?size|"
    r"gradual\w*|abrupt\w*|sudden\w*|transition\w*|grad(?:e|ing|ation)\s+(?:\w+\s+)?(?:gentl\w*|better|"
    r"smooth\w*|more|softer))\b", re.I)
_FINER = re.compile(r"\b(?:finer|fine[r]?\s+mesh|refine\w*|denser|dense|smaller\s+(?:cells?|elements?|mesh)|"
                    r"more\s+(?:cells?|elements?|resolution|detail|density)|higher\s+resolution|resolve\w*|"
                    r"increase\s+(?:the\s+)?(?:resolution|density|cells?|elements?))\b", re.I)
_COARSER = re.compile(r"\b(?:coarser|coarsen\w*|coarse|less\s+fine|not\s+(?:as|so)\s+fine|too\s+fine|less\s+dense|"
                      r"bigger\s+(?:cells?|elements?)|larger\s+(?:cells?|elements?)|fewer\s+(?:cells?|elements?)|"
                      r"lower\s+resolution|reduce\s+(?:the\s+)?(?:resolution|density|cells?|elements?|count)|"
                      r"less\s+(?:cells?|elements?|resolution|refinement)|over[\s-]*refined)\b", re.I)
_MUCH = re.compile(r"\b(?:a\s+lot|lots|much|way|very|far|significantly|really|heavily|considerably)\b", re.I)
_BIT = re.compile(r"\b(?:a\s+(?:little\s+)?bit|slightly|a\s+little|somewhat|a\s+touch|marginally|little)\b", re.I)
#: words that say the WHOLE mesh, not the mark: left to the notes' reader as a whole-mesh requirement
_WHOLE = re.compile(r"\b(?:everywhere|whole\s+(?:mesh|part|model|thing)|entire\s+(?:mesh|part|model)|overall|"
                    r"globally|all\s+over)\b", re.I)


#: VER-any1: words that only DOUBT the mesh or ask for a second look of it
_DOUBT = re.compile(
    r"\b(?:look(?:ing)? (?:at (?:it|this|that) )?again|take (?:another|a second|a closer) look|have a(?:nother)? look|"
    r"re-?check|check (?:it|this|that|again)|re-?review|review (?:it|this|that|again)|inspect|verify|"
    r"double[- ]check|is (?:this|it|that) (?:ok|okay|right|fine|good|correct)|"
    r"(?:looks?|seems?|is|feels?) (?:\w+ )?(?:bad|wrong|off|odd|weird|strange|broken|suspicious|funny|not right)|"
    r"i (?:think|doubt|suspect|wonder|guess)|not sure)\b", re.I)
#: what is left of plain doubt words once the doubt itself is taken out: no ask in it (VER-any1)
_DOUBT_FILLER = frozenset("""
a an the this that these those it its it's here there me my i you we us our your please pls again too also just
is are was were be been being am looks look looking seems seem seemed feels feel bit kind sort of so very really
quite pretty somewhat little mesh meshes element elements cell cells area spot region place part face bit hmm hm um
uh er ok okay oh well yeah yes no thanks thank cheers anyway at in on to for with what why how
bad wrong off odd weird strange broken suspicious funny right good fine correct ugly poor not sure
gap gaps hole holes missing spike spikes sliver slivers flipped inverted distorted twisted jagged overlap overlapping
crack cracks leak leaks problem problems issue issues error errors artifact artifacts artefact glitch defect defects
there's here's check checked checking recheck review inspect
""".split())
#: (the last rows: a defect pointed at - "gap here", "a spike there" - is a doubt of the mesh: the second look finds
#: what is past a limit there and fixes it; nothing in them says what to change)
#: a question put as a request ("can you make it hex?", "could we get second order?") asks for a change
_REQUEST_Q = re.compile(r"^\s*(?:(?:can|could|would|will) (?:you|we|i|u)\b|please\b|pls\b|kindly\b|"
                        r"(?:i|we)(?:'d| would) like\b|is it possible\b|(?:what|how) about\b)", re.I)
_QUESTION_WORD = re.compile(r"^\s*(?:why|what|how|where|which|when|who|is|are|was|were|does|do|did|has|have|isn'?t|"
                            r"aren'?t|doesn'?t)\b", re.I)


def plainly_doubt(words: Any) -> bool:
    """VER-any1: whether the words only doubt the mesh, ask for a second look, or ask a question about it ("this looks
    wrong", "look again here", "is this ok?", "why is it so coarse here?") - every clause of them; False for no words,
    and for words with anything else in them ("I think this should be a shell", "looks off, make it hex"). A clause
    holding a number states something to set ("would 2 mm do?")."""
    w = _words(words)
    if not w:
        return False
    for clause in re.split(r"[.?!;,\n]+|\s+(?:and|but|also)\s+", w):
        c = clause.strip()
        if not c:
            continue
        if re.search(r"\d", c):
            return False
        polite = _REQUEST_Q.match(c)
        if polite:
            c = c[polite.end():]            # "please check", "can you make it hex?": what is asked decides
        elif _QUESTION_WORD.search(c):
            continue
        low = c.lower()
        m = _DOUBT.search(low)
        if m and not low[m.start():].startswith(("i ", "not sure")):
            low = low[m.start():]           # "the wake looks wrong": what looks wrong asks nothing
        left = _DOUBT.sub(" ", low)
        if any(t not in _DOUBT_FILLER for t in re.findall(r"[a-z]+(?:'[a-z]+)?", left)):
            return False
    return True


@dataclass(frozen=True)
class MarkAsk:
    """What one mark asks, typed. `kind` one of KINDS; `factor` the size there over what the last mesh had (finer /
    coarser), `size_mm` a size asked, `metric` the quality measure named ("" = the worst one there), `layers` the count
    asked or the count to add (`layers_more`), `first_mm` / `first_factor` the first layer asked, `words` the person's
    own words (the mark's, else the shared ones), `source` where the ask was read from ("button", "words", "both")."""

    kind: str
    words: str = ""
    factor: float | None = None
    size_mm: float | None = None
    metric: str = ""
    layers: int | None = None
    layers_more: int | None = None
    first_mm: float | None = None
    first_factor: float | None = None
    source: str = "words"
    also: tuple[dict, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in asdict(self).items() if v not in (None, "", ())}
        if self.also:
            d["also"] = [dict(a) for a in self.also]
        return d


def _words(text: Any) -> str:
    return " ".join(str(text or "").split())


def _mm(value: str, unit: str) -> float | None:
    try:
        v = float(value.replace(",", "."))
    except ValueError:
        return None
    u = unit.lower().rstrip("s")
    for key, k in _UNITS_MM.items():
        if u == key or u.startswith(key) and key not in ("m", "in"):
            return v * k
    return None


def _size(words: str) -> float | None:
    m = _SIZE.search(words)
    return _mm(m.group(1), m.group(2)) if m else None


def _step(words: str, finer: bool) -> float:
    f = STEP_MUCH if _MUCH.search(words) else STEP_BIT if _BIT.search(words) else STEP
    return f if finer else 1.0 / f


def _metric(words: str) -> str:
    for key, pat in METRICS.items():
        if re.search(r"\b(?:" + pat + r")\b", words, re.I):
            return key
    return ""


def _layer_ask(words: str) -> dict | None:
    if not _LAYER_WORDS.search(words):
        return None
    out: dict[str, Any] = {}
    if _FIRST.search(words):
        mm = _size(words)
        if mm is not None:
            out["first_mm"] = mm
        elif _THICKER.search(words):
            out["first_factor"] = 1.0 / THINNER_FIRST
        else:
            out["first_factor"] = THINNER_FIRST if (_THINNER.search(words) or not _MORE.search(words)) else None
    m = _LAYER_COUNT.search(words)
    if m:
        n = m.group(1).lower()
        n = int(n) if n.isdigit() else _WORDNUM.get(n)
        if n is not None:
            if re.search(r"\bmore\b", m.group(0), re.I) or (_MORE.search(words) and not re.search(r"\b(?:total|in all)\b",
                                                                                                    words, re.I)
                                                            and re.search(r"\badd\b", words, re.I)):
                out["layers_more"] = n
            else:
                out["layers"] = n
    elif _MORE.search(words) and not _FIRST.search(words):
        out["layers_more"] = MORE_LAYERS
    elif _FEWER.search(words) and not _FIRST.search(words):
        out["layers_more"] = -MORE_LAYERS
    if "first_factor" in out and out["first_factor"] is None:
        out.pop("first_factor")
    return out or {"layers_more": MORE_LAYERS}


def read(words: Any, button: Any = "", size_mm: Any = None) -> MarkAsk | None:
    """The ask of one mark from its button, its words and a size the screen sent (VER-mark1, VER-mark4). None when nothing
    is asked there (no button, no words, or words about the whole mesh only)."""
    w = _words(words)
    b = str(button or "").strip().lower()
    b = b if b in BUTTONS else ""
    try:
        typed = float(size_mm) if size_mm not in (None, "") else None
    except (TypeError, ValueError):
        typed = None
    if typed is not None and not typed > 0:
        typed = None
    if not w and not b:
        return None
    if w and _WHOLE.search(w) and not b and not re.search(r"\b(?:here|there|this|that|these|those|marked)\b", w, re.I):
        return None
    even = bool(w and _EVEN.search(w)) and b in ("", "quality", "look")
    smooth = bool(w and _SMOOTH.search(w)) and not even and b in ("", "quality", "look")
    if w and not b and typed is None and plainly_doubt(w) and not (even or smooth or _QUALITY.search(w)):
        # VER-any1: a doubt or a question about the mesh there ("why is it so coarse here?") asks no change: a look
        return MarkAsk(kind="look", words=w, source="words")
    src = "both" if (w and b) else ("button" if b else "words")
    asks: list[MarkAsk] = []
    lay = _layer_ask(w) if w else None
    if lay is not None or b == "layers":
        asks.append(MarkAsk(kind="layers", words=w, source=src, **(lay or {"layers_more": MORE_LAYERS})))
    met = _metric(w) if w else ""
    if lay is None and typed is None and (even or smooth) and not (w and _size(w) is not None):
        # VER-any7 / VER-any8: evened with the cells round it, or a gentler change of size - no factor: the size comes
        # from the mesh round the mark; a named measure rides along as a quality ask
        asks.append(MarkAsk(kind="even" if even else "smooth", words=w, source=src))
        if met:
            asks.append(MarkAsk(kind="quality", words=w, metric=met, source=src))
        first, rest = asks[0], asks[1:]
        return MarkAsk(**{**asdict(first), "also": tuple(a.as_dict() for a in rest)}) if rest else first
    if (w and (met or _QUALITY.search(w)) and lay is None) or b == "quality":
        asks.append(MarkAsk(kind="quality", words=w, metric=met, source=src))
    size = typed if typed is not None else (_size(w) if w and lay is None else None)
    finer = bool(w and _FINER.search(w)) or (b == "finer" and not (w and _COARSER.search(w)))
    coarser = bool(w and _COARSER.search(w)) or (b == "coarser" and not (w and _FINER.search(w)))
    if lay is None and (size is not None or b == "size"):
        asks.append(MarkAsk(kind="size", words=w, size_mm=size, source=src) if size is not None else
                    MarkAsk(kind="finer", words=w, factor=STEP, source=src))
    elif lay is None and coarser and not finer:
        asks.append(MarkAsk(kind="coarser", words=w, factor=_step(w, False), source=src))
    elif lay is None and finer and not (coarser and b == "coarser"):
        asks.append(MarkAsk(kind="finer", words=w, factor=_step(w, True), source=src))
    if not asks and w and not plainly_doubt(w):
        # VER-any1: words these rules do not read ("make this part a shell", "leave out the bolts") - kept as the mark's
        # own ask for the run's reader, never a silent look
        asks.append(MarkAsk(kind="words", words=w, source=src))
    if not asks:
        # a button "look", or no words: look there and fix what is past a limit (VER-mark4) - never nothing, never
        # "finer" in their place
        asks.append(MarkAsk(kind="look", words=w, source=src))
    first, rest = asks[0], asks[1:]
    if rest:
        first = MarkAsk(**{**asdict(first), "also": tuple(a.as_dict() for a in rest)})
    return first


_LEFT_FILLER = frozenset("a an the this that these those it its it's here there me my please pls make get them they "
                         "cells cell elements element mesh area spot bit little more less up out with and so too very "
                         "really has have is are look looks".split())


def without_cell_words(words: Any) -> str:
    """The words with what they say of the cells taken out (better shapes, evened out, smoother - VER-any7 / VER-any8):
    what is left may still ask something else ("fix the cells here and make it a shell" -> "... make it a shell").
    "" when nothing but filler is left. (The intake's fixed rules read "fix" as a fixed support.)"""
    w = _words(words)
    for pat in (_QUALITY, _EVEN, _SMOOTH, _DOUBT):
        w = pat.sub(" ", w)
    w = re.sub(r"\bfix(?:ed|es|ing)?\s+(?:the\s+)?(?:quality|metrics?|shapes?)\b", " ", w, flags=re.I)
    left = [t for t in re.findall(r"[a-z]+(?:'[a-z]+)?", w.lower()) if t not in _LEFT_FILLER and t not in _DOUBT_FILLER]
    return " ".join(w.split()) if left else ""


def whole_scale(words: Any) -> float | None:
    """VER-mark16: the size step a note with no mark asks of the WHOLE mesh ("make the mesh a bit finer overall",
    "coarser everywhere") - the share of the size the last mesh had (STEP, STEP_BIT or STEP_MUCH, or its inverse);
    None when the words name a size, layers, a quality measure, both finer and coarser, or neither."""
    w = _words(words)
    if not w or _size(w) is not None or _FIRST.search(w) or _LAYER_COUNT.search(w) or _metric(w):
        return None
    finer, coarser = bool(_FINER.search(w)), bool(_COARSER.search(w))
    if finer == coarser:
        return None
    return _step(w, finer)


def asks_of(ask: MarkAsk | Mapping | None) -> list[dict]:
    """Every ask of one mark, the first and its `also`, as plain dicts."""
    if ask is None:
        return []
    d = ask.as_dict() if isinstance(ask, MarkAsk) else dict(ask)
    also = list(d.pop("also", None) or ())
    return [d, *[dict(a) for a in also]]


def for_flags(flags: list[Mapping], comment: Any) -> list[MarkAsk | None]:
    """Each flag's ask (VER-mark1): its button and own words; a flag with neither takes the shared words; a bare mark (no
    button, no words anywhere) asks for a look there - never a change nobody named."""
    shared = _words(comment)
    out: list[MarkAsk | None] = []
    for f in flags or ():
        own = _words(f.get("note"))
        button = f.get("ask") or ""
        words = own or ("" if button else shared)
        if not words and not button:
            out.append(MarkAsk(kind="look", source="button"))
            continue
        out.append(read(words, button, f.get("size_mm")))
    return out


def uses_shared(flags: list[Mapping]) -> bool:
    """Whether the request's shared words were read as some mark's ask (a mark with no words or button of its own)."""
    return any(not _words(f.get("note")) and not f.get("ask") for f in flags or ())


def any_ask(asks: list[MarkAsk | None]) -> bool:
    """VER-mark2: a mark with an ask makes the request a change."""
    return any(a is not None for a in asks or ())


def plain(ask: Mapping | MarkAsk | None) -> str:
    """The ask in a few plain words, for the result and the reply ("finer, about half the size", "fix the skewness")."""
    if ask is None:
        return ""
    d = ask.as_dict() if isinstance(ask, MarkAsk) else dict(ask)
    k = d.get("kind")
    if k == "size":
        return f"cells of {float(d['size_mm']):g} mm"
    if k in ("finer", "coarser"):
        f = float(d.get("factor") or (STEP if k == "finer" else 1 / STEP))
        return f"{k}, about {f:.2g} times the size it had" if abs(f - 0.5) > 1e-6 and abs(f - 2.0) > 1e-6 else \
            f"{k}, about {'half' if k == 'finer' else 'twice'} the size it had"
    if k == "quality":
        return "better cell shapes" + (f" ({d['metric'].replace('_', ' ')})" if d.get("metric") else "")
    if k == "layers":
        parts = []
        if d.get("layers"):
            parts.append(f"{d['layers']} layers")
        if d.get("layers_more"):
            n = int(d["layers_more"])
            parts.append(f"{abs(n)} {'more' if n > 0 else 'fewer'} layers")
        if d.get("first_mm"):
            parts.append(f"a first layer of {float(d['first_mm']):g} mm")
        elif d.get("first_factor"):
            parts.append("a thinner first layer" if float(d["first_factor"]) < 1 else "a thicker first layer")
        return " and ".join(parts) or "layers"
    if k == "even":
        return "the cells evened out with those round them"
    if k == "smooth":
        return "a smoother change of size there"
    if k == "words":
        w = _words(d.get("words"))
        return f'"{w[:80]}{"..." if len(w) > 80 else ""}"' if w else "what you wrote"
    return "a closer look"


__all__ = ["BUTTONS", "KINDS", "METRICS", "MORE_LAYERS", "RULE_ANY_WORDS", "RULE_EACH_OWN", "RULE_EVEN", "RULE_KINDS",
           "RULE_SMOOTH",
           "RULE_OWN_ASK", "RULE_WORDS_CHANGE", "STEP", "STEP_BIT", "STEP_MUCH", "THINNER_FIRST", "MarkAsk", "any_ask",
           "asks_of", "for_flags", "plain", "plainly_doubt", "read"]
