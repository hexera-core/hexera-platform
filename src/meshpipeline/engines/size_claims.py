# Responsibility: A size bound the engineer states about a mesh that exists ("less than 1.5 mm everywhere", "sizes only
# reach about 2-3 mm") checked against that mesh's measured smallest and largest element; and no internal build id
# ("b6") in what the user reads.
# Boundaries: the ENGINEER'S OWN TEXT only (its reply or report), never the user's words - which is why it lives
# outside engineer/, where no code may pattern-match (tests/unit/engineer/test_engineer_rules.py) - and only a claim
# over the whole mesh: a median, "most", a plan or a target is not checked here (engineer/numbers checks every
# number is in the record; this checks a bound is true).
# Collaborates with: engineer/session.py (the reply and the report, before the user reads them).
from __future__ import annotations

import re

#: an upper bound on sizes, the number after it (and a range's top: "about 2-3 mm")
_UPPER = (r"less than|smaller than|under|below|at most|no (?:more|bigger|larger) than|never (?:more|bigger|larger) "
          r"than|never (?:above|over)|up to|only (?:reach(?:es|ed)?|get(?:s)? to|go(?:es)? up to)")
#: a lower bound
_LOWER = r"more than|bigger than|larger than|at least|over|above|never (?:smaller|finer|less) than"
_NUM = r"(?:about |around |roughly |some )?(?P<a>\d+(?:\.\d+)?)(?:\s*(?:–|-|to)\s*(?P<b>\d+(?:\.\d+)?))?\s*mm\b"
_BOUND = re.compile(rf"\b(?:(?P<up>{_UPPER})|(?P<low>{_LOWER}))\s+{_NUM}", re.I)
#: the claim is over the whole mesh
_ALL = re.compile(r"\b(everywhere|every element|all (?:the )?elements|all (?:the )?sizes|sizes|element sizes|"
                  r"elements are|nowhere)\b", re.I)
#: ...not a part of it, a typical size, or a plan or a setting (read in the words before the bound only)
_PART = re.compile(r"\b(median|most|nearly|almost|typical|typically|average|mean|open|set|setting|cap|capped|target|"
                   r"aim|aiming|plan|planned|goal|asked|want|will|would|I'll|should|holes?|edges?|faces?|tips?|"
                   r"around the|near|at the|in the|on the)\b", re.I)
_CLAUSE = re.compile(r"(?<=[.;!?])\s+|,\s+but\s+|\s+-\s+")
#: an internal build id ("b6", "b12"): never in what the user reads
BUILD_ID = re.compile(r"\bb(\d{1,3})\b")
#: within this share a bound reads as met (sizes are said rounded)
SLACK = 0.03


def misses(text: str, *, size_min: float | None, size_max: float | None) -> list[str]:
    """Each whole-mesh size bound in `text` the measured sizes break: "'less than 1.5 mm everywhere': the largest
    element is 2.32 mm". [] when there is none or no measured size to hold it to."""
    out: list[str] = []
    for clause in _CLAUSE.split(str(text or "")):
        if not _ALL.search(clause):
            continue
        for m in _BOUND.finditer(clause):
            if _PART.search(clause[:m.start()]):
                continue
            a = float(m.group("a"))
            b = float(m.group("b")) if m.group("b") else a
            said = clause[m.start():m.end()].strip()
            if m.group("up") and size_max is not None and size_max > max(a, b) * (1 + SLACK):
                out.append(f"'{said}': the largest element measures {size_max:g} mm")
            elif m.group("low") and size_min is not None and size_min < min(a, b) * (1 - SLACK):
                out.append(f"'{said}': the smallest element measures {size_min:g} mm")
    return out


#: "the largest elements ... are about 0.919 mm" - a figure for the mesh's own largest (or smallest) element
_EXTREME = re.compile(r"\b(?P<w>largest|biggest|coarsest|smallest|finest)\s+(?:elements?|sizes?|cells?)"
                      r"(?P<mid>[^.;!?]{0,80}?)\b(?:is|are|reach(?:es)?|measures?|at|of)\s+(?:about |around |roughly |~\s*)?"
                      r"(?P<a>\d+(?:\.\d+)?)(?:\s*(?:–|-|to)\s*(?P<b>\d+(?:\.\d+)?))?\s*mm\b", re.I)
#: ...unless it is said of one place: "the largest elements on the holes are 0.6 mm" (a place set off by commas,
#: "the largest elements, in the hub, are ...", says where the mesh's largest are, so it is checked)
_PLACE = re.compile(r"\b(?:on|at|near|around|in|inside|along|across|of|between)\s+(?:the\s+|its\s+|each\s+)?\w+", re.I)
#: a mesh said by its number ("mesh 8", "Mesh 3")
MESH_NO = re.compile(r"\bmesh\s+(\d{1,3})\b", re.I)


def extreme_misses(text: str, *, size_min: float | None, size_max: float | None) -> list[str]:
    """Each figure said for the mesh's largest or smallest element that is not the measured one (live run 3, 15 Dec:
    "the largest elements ... are about 0.919 mm" - the 90th percentile - with a measured largest of 1.365 mm)."""
    out: list[str] = []
    for m in _EXTREME.finditer(str(text or "")):
        if _PLACE.search(re.sub(r",[^,]*,", " ", m.group("mid") or "")):
            continue
        big = m.group("w").lower() in ("largest", "biggest", "coarsest")
        real = size_max if big else size_min
        if real is None:
            continue
        a = float(m.group("a"))
        b = float(m.group("b")) if m.group("b") else a
        if not (min(a, b) * (1 - SLACK) <= real <= max(a, b) * (1 + SLACK)):
            out.append(f"'{m.group(0).strip()}': the {'largest' if big else 'smallest'} element measures {real:g} mm "
                       f"({'the max' if big else 'the min'} of the sizes; p90 / p10 are not it)")
    return out


#: a build of the part said by its Builds-list number ("#4", "build 5", "builds #4")
BUILD_NO = re.compile(r"(?:#\s?|\bbuilds?\s+#?)(\d{1,4})\b", re.I)


def build_numbers(text: str) -> list[int]:
    """The part's builds said in `text` by number ("#4", "build 5", "mesh 6"), in order, once each."""
    found = [int(m.group(1)) for m in BUILD_NO.finditer(str(text or ""))] + mesh_numbers(text)
    return list(dict.fromkeys(found))


def misses_of_any(text: str, ranges: list[dict[str, float | None]]) -> list[str]:
    """The whole-mesh size bounds and largest / smallest figures in `text` that are true of none of the meshes it may
    be about (`ranges`: each {size_min, size_max} - the delivered mesh, and each build of the part the text names):
    a claim true of one of them stands (live 18 Dec: a family's members are said in one reply). Each miss as the first
    mesh's words; [] with no meshes."""
    per = [{m.split("':", 1)[0]: m for m in misses(text, **r) + extreme_misses(text, **r)} for r in ranges]
    first: dict[str, str] = {}
    for got in per:
        for claim, m in got.items():
            first.setdefault(claim, m)
    return [m for claim, m in first.items() if all(claim in got for got in per)]


def mesh_numbers(text: str) -> list[int]:
    """The mesh numbers said in `text` ("mesh 8" -> 8), in order, once each."""
    return list(dict.fromkeys(int(m.group(1)) for m in MESH_NO.finditer(str(text or ""))))


#: a face, edge or part id of the engineer's scene ("F23", "E12", "P1"): never in what the user reads (live run 4)
PLACE_ID = re.compile(r"\b([FEP])(\d{1,5})\b")
_PLACE_WORD = {"F": "face", "E": "edge", "P": "part"}


def place_ids(text: str) -> list[str]:
    """The scene's face, edge and part ids in `text`, in order, once each."""
    return list(dict.fromkeys(m.group(0) for m in PLACE_ID.finditer(str(text or ""))))


def without_place_ids(text: str) -> str:
    """The last resort once the engineer was told: "F23" said as "face 23", as the part panel names faces."""
    return PLACE_ID.sub(lambda m: f"{_PLACE_WORD[m.group(1)]} {m.group(2)}", str(text or ""))


def build_ids(text: str) -> list[str]:
    """The internal build ids in `text` ("b6"), in order, once each."""
    return list(dict.fromkeys(m.group(0) for m in BUILD_ID.finditer(str(text or ""))))


def short_reason(text: str, limit: int = 110) -> str:
    """The engineer's reason for a rebuild as one short status line: its first sentence, build ids said as meshes,
    cut at a word."""
    t = without_build_ids(" ".join(str(text or "").split()))
    t = re.split(r"(?<=[.;!?])\s", t, maxsplit=1)[0].rstrip(".;!? ")
    if len(t) > limit:
        # cut where a clause ends when one does past the middle ("...only just does"), else at a word with "…"
        # (live run 3, 15 Dec: "...against a bar of 2.35-3.91 and a target of")
        head = t[:limit]
        stop = max(head.rfind(": "), head.rfind("; "), head.rfind(", "), head.rfind(" - "))
        t = head[:stop].rstrip(",;: ") if stop >= limit // 2 else head.rsplit(" ", 1)[0].rstrip(",;: ") + "…"
    return t[:1].lower() + t[1:] if t[:2] != t[:2].upper() else t


def ids_as_words(text: str, lines: list) -> str:
    """A status line with each acceptance line's id ("A1", "N2") said as the start of that line's own words, in
    quotes: the ids are the engineer's labels and the user never sees them (live run 3, 15 Dec: "every line passes,
    but A1 only just does")."""
    says = {str(ln.get("id")): str(ln.get("says") or "") for ln in lines if isinstance(ln, dict) and ln.get("id")}
    says = {k: v for k, v in says.items() if v}
    if not says:
        return text

    def word(m: re.Match) -> str:
        s = says[m.group(0)].split(" (")[0].split(":")[0].strip()
        s = s if len(s) <= 40 else s[:40].rsplit(" ", 1)[0] + "…"
        return "“" + (s[:1].lower() + s[1:] if s[:2] != s[:2].upper() else s) + "”"
    keys = sorted(says, key=len, reverse=True)
    return re.sub(r"\b(?:" + "|".join(re.escape(k) for k in keys) + r")\b", word, str(text or ""))


def plain_status(text: str, lines: list) -> str:
    """A status line in the user's words (live run 4, 16 Dec: '“plate kept”: the largest element is 2.019 mm against a
    limit of 2.0 mm'): the check lines' ids and labels left out (with the colon or brackets around them), and every
    number said to three significant figures as the panel says it."""
    from meshpipeline.contracts.narration import three_figures
    ids = sorted({str(ln.get("id")) for ln in lines if isinstance(ln, dict) and ln.get("id")}, key=len, reverse=True)
    out = str(text or "")
    if ids:
        alt = "|".join(re.escape(k) for k in ids)
        out = re.sub(r"\b(?:the\s+|a\s+)?(?:checklist\s+line|check\s+line|check|line)\s+(?:" + alt + r")\b",
                     "a check", out, flags=re.IGNORECASE)
        out = re.sub(r"\(\s*(?:" + alt + r")(?:\s*[,/&]\s*(?:" + alt + r"))*\s*\)", "", out)
        out = re.sub(r"\b(?:" + alt + r")(?:\s*(?:,|and|&|/)\s*(?:" + alt + r"))*\b\s*[:\-–]\s*", "", out)
        out = re.sub(r"\b(?:" + alt + r")\b", "a check", out)

    def num(m: re.Match) -> str:
        s = m.group(0)
        digits = len(s.replace(".", "").lstrip("0"))
        return three_figures(float(s)) if digits > 3 and "." in s else s
    out = re.sub(r"(?<![\w.])\d+\.\d+(?![\w.])", num, out)
    out = without_place_ids(out)
    out = re.sub(r"\s+([,.;)])", r"\1", re.sub(r"\s{2,}", " ", out)).strip(" ;,")
    return out[:1].lower() + out[1:] if out[:2] != out[:2].upper() else out


def without_build_ids(text: str, names: dict[str, str] | None = None) -> str:
    """The text with each build id said as the user knows the mesh (`names`: "b8" -> "mesh 4", the 4th they were
    given; a build they never got -> "a try that was not delivered"); with no names, "b6" -> "mesh 6". The last
    resort once the engineer was told."""
    if names is None:
        return BUILD_ID.sub(lambda m: f"mesh {m.group(1)}", str(text or ""))
    return BUILD_ID.sub(lambda m: names.get(m.group(0), "a try that was not delivered"), str(text or ""))
