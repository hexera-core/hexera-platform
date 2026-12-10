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

KINDS = ("finer", "coarser", "size", "quality", "layers", "look")
#: the screen's buttons as they arrive (flag.ask)
BUTTONS = KINDS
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
    r"\b(?:quality|distort\w*|clump\w*|bunch\w*|crowd\w*|cramp\w*|squash\w*|squish\w*|squeez\w*|pinch\w*|"
    r"bad[\s-]*(?:cells?|elements?|shapes?)|ugly|messy|tangled|irregular|uneven|"
    r"spread\w*(?:\s+\w+)?\s+out|disperse\w*|even\w*\s+(?:\w+\s+)?out|smooth\w*|relax\w*|untangl\w*|"
    r"fix\s+(?:the\s+)?(?:cells?|elements?|mesh)|improve)\b", re.I)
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
    src = "both" if (w and b) else ("button" if b else "words")
    asks: list[MarkAsk] = []
    lay = _layer_ask(w) if w else None
    if lay is not None or b == "layers":
        asks.append(MarkAsk(kind="layers", words=w, source=src, **(lay or {"layers_more": MORE_LAYERS})))
    met = _metric(w) if w else ""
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
    if not asks:
        # a button "look", or words that name no change ("this looks bad", "hmm"): look there and fix what is past a
        # limit (VER-mark4) - never nothing, never "finer" in their place
        asks.append(MarkAsk(kind="look", words=w, source=src))
    first, rest = asks[0], asks[1:]
    if rest:
        first = MarkAsk(**{**asdict(first), "also": tuple(a.as_dict() for a in rest)})
    return first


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
    return "a closer look"


__all__ = ["BUTTONS", "KINDS", "METRICS", "MORE_LAYERS", "RULE_EACH_OWN", "RULE_KINDS", "RULE_OWN_ASK",
           "RULE_WORDS_CHANGE", "STEP", "STEP_BIT", "STEP_MUCH", "THINNER_FIRST", "MarkAsk", "any_ask", "asks_of",
           "for_flags", "plain", "read"]
