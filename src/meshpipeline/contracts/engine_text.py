# Responsibility: Turn a mesher's own words - its error, its stop, a tool's name - into plain words a user may read.
# Owns: the table of known mesher errors and what each means in plain words, and the one function every engine reason
# passes on its way to a user-facing field (refusal and step-aside reasons, failure notes, chat replies).
# Boundaries: words only. It reads its argument and contracts/display_names; it decides nothing about the run.
# Collaborates with: contracts/failure_cause.clean_reason, pipeline/engine_fallback (step-aside reasons),
# agents/builder/agent (staging notes), api/schemas/chat and persistence's session repository (chat replies).
"""WORD-tmp9 (the owner's rule, 4 Dec): no tool name anywhere a user reads, and no mesher's error text either. A real
stop on 4 Dec reached the run box as "gmsh stopped: Exception: PLC Error: Two facets intersect at point (...)": it
now reads "the wall mesh crossed itself at one spot". A known error is said by what it means; a tool's name becomes
the plain name of what it builds; a line still made of code (an exception's class, a stack, a C++ name) becomes one
plain sentence that says the mesher stopped on an error of its own."""
from __future__ import annotations

import re

from meshpipeline.contracts.display_names import MESH_ENGINES, NAMED_ENGINES, TOOL_NAMES

RULE = "WORD-tmp9"

#: Said when a mesher's text is code through and through and matches nothing known.
OWN_ERROR = "the mesher stopped on an error of its own"

#: KNOWN MESHER ERRORS, by what they mean. Measured on the lab's failure rows (devtools/validation/corpora and the
#: v3_eval rows): "Invalid boundary mesh (overlapping facets)" 6,492 times, "PLC Error: A segment and a facet
#: intersect" 2,628, "PLC Error: Two facets intersect" 77, "Could not recover boundary mesh" 68, a trimmed surface's
#: "U parameters out of range" 9. First match wins.
_KNOWN: tuple[tuple[re.Pattern, str], ...] = tuple((re.compile(rx, re.I), words) for rx, words in (
    # only a mesher's own phrases: a sentence of ours that tells of a crossing, with where it is and what to do, is
    # never shortened into one of these
    (r"PLC Error", "the wall mesh crossed itself at {spots}"),
    (r"Invalid boundary mesh \(overlapping facets\)", "the wall mesh overlapped itself where two faces meet"),
    (r"Could not recover (?:the )?boundary mesh", "the volume fill could not keep the wall mesh as its boundary"),
    (r"\b[UV] parameters out of range", "a curved face of the CAD could not be read where it is trimmed"),
    (r"\bMemoryError\b|\bbad_alloc\b|Cannot allocate memory", "it ran out of memory"),
    (r"Segmentation fault|SIGSEGV|core dumped", "the mesher crashed"),
    (r"\bTimeout(?:Error|Expired)\b", "it ran out of time"),
    (r"No elements in volume", "it made no cells"),
))
_POINT = re.compile(r"at point\s*\(", re.I)

#: An engine's tool name and the engine it is (the rest of TOOL_NAMES are steps inside a mesher: said as "the mesher").
_ENGINE_OF: dict[str, str] = {
    "snappyhexmesh multi-region": "snappy_multiregion", "snappyhexmesh": "snappy", "snappy hex mesh": "snappy",
    "snappy": "snappy", "cfmesh": "cfmesh", "cartesianmesh": "cfmesh", "gmsh": "gmsh", "netgen": "netgen",
    "vmtk": "vmtk", "snap-grid": "snapgrid",
}
#: Steps and libraries inside a mesher that a sentence may name: said as what they do.
_INSIDE: dict[str, str] = {
    "ftetwild": "the last-resort fill", "tetwild": "the last-resort fill", "tetgen": "the tetrahedral fill",
    "mmg": "the mesh improvement", "splitmeshregions": "the region split", "hxt": "the tetrahedral fill",
    "delaunay": "the tetrahedral fill", "meshadapt": "the surface mesher",           # never "frontal": an area
    "salome": "the mesher", "blockmesh": "the background mesh", "checkmesh": "the mesh check",
    "decomposepar": "the split across processors", "reconstructparmesh": "the join across processors",
    "surfacefeatureextract": "the edge finder", "castellatedmesh": "the cell refinement",
}
_NAMES = sorted({*(_ENGINE_OF), *(_INSIDE), *(t.lower() for t in TOOL_NAMES)}, key=len, reverse=True)
_TOOL = re.compile(r"(?<![\w-])(" + "|".join(re.escape(n) for n in _NAMES) + r")(?:'s)?(?![\w-])", re.I)
#: "<tool> stopped: ..." / "[GMSH] ..." - a mesher's own prefix on its message
_PREFIX = re.compile(r"^\s*(?:\[[A-Za-z_ ]+\]\s*)*(?:(?:" + "|".join(re.escape(n) for n in _NAMES) +
                     r")\s+(?:stopped|failed|crashed|error)\s*:?\s*)?", re.I)
#: Still code after the above: an exception's class, a stack, a C++ or Python name, an address.
_CODE = re.compile(r"\b[A-Z]\w*(?:Error|Exception)\b|Traceback|File \"|\w::\w|\b0x[0-9a-f]{4,}\b|\b\w+\(\)|"
                   r"\berrno\b|\[Errno|\b[\w-]+\.(?:inp|msh|json|py|log|dict|vtu|vtk|foam|so|cpp|h)\b")
_EXC_PREFIX = re.compile(r"\b(?:[A-Z]\w*(?:Error|Exception)|Exception)\s*:\s*")


def _spots(text: str) -> str:
    n = len(_POINT.findall(text))
    return "one spot" if n <= 1 else f"{n} spots"


def known(text: str) -> str:
    """The plain meaning of a known mesher error in `text`, or ''."""
    for rx, words in _KNOWN:
        if rx.search(text):
            return words.format(spots=_spots(text))
    return ""


#: Words before a name that already say which one: no article is added after them.
_DETERMINERS = frozenset({"a", "an", "the", "this", "that", "these", "those", "its", "their", "your", "our", "my",
                          "his", "her", "each", "every", "one", "any", "no", "another", "which", "what", "whose",
                          "same", "other"})


def _engine_words(name: str) -> tuple[str, bool]:
    """(the plain words for a tool's name, whether they are a description that takes an article)."""
    key = _ENGINE_OF.get(name.lower())
    if key and key in MESH_ENGINES:
        return MESH_ENGINES[key], key not in NAMED_ENGINES
    return _INSIDE.get(name.lower(), "the mesher"), False


def _with_article(words: str, article: str) -> str:
    if not article:
        return words
    art = article if article != "a" else ("an" if words[:1].lower() in "aeiou" else "a")
    return f"{art} {words}"


def engine_words(name: object, *, article: str = "") -> str:
    """One engine named inside a sentence, as the user reads it: its key, its tool's name or its plain name in -
    its plain name out ("snappy", "snappyHexMesh" -> "snapped cube mesh"; with `article` "the": "the snapped cube
    mesh"; "hex core" never takes one); anything else as written, with no tool's name."""
    raw = str(name or "").strip()
    if raw in MESH_ENGINES:
        return _with_article(MESH_ENGINES[raw], article if raw not in NAMED_ENGINES else "")
    plain = {v.lower(): k for k, v in MESH_ENGINES.items()}.get(raw.lower())
    if plain is not None:
        # a record that kept the plain name ("snapped cube mesh") reads like the key it is
        return _with_article(MESH_ENGINES[plain], article if plain not in NAMED_ENGINES else "")
    if raw.lower() in _ENGINE_OF or raw.lower() in _INSIDE:
        words, takes = _engine_words(raw)
        return _with_article(words, article if takes else "")
    return without_tool_names(raw)


def without_tool_names(text: str) -> str:
    """`text` with every tool name replaced by the plain name of what it builds, grammatical where it stood as a
    proper noun: "I'd mesh this with snappyHexMesh. cfMesh would also work." -> "I'd mesh this with a snapped cube
    mesh. An even-layer cube mesh would also work." An article is added unless a word before already says which
    ("the cfMesh layers" -> "the even-layer cube mesh layers"); a possessive takes "the"; a sentence that opens with
    one opens with a capital; "cube mesh mesh" is said once."""
    def sub(m: re.Match) -> str:
        words, takes = _engine_words(m.group(1))
        possessive = m.group(0).lower().endswith("'s")
        before = m.string[:m.start()].rstrip(" \"'(")
        prev = re.search(r"([A-Za-z]+)$", before)
        if takes and not (prev and prev.group(1).lower() in _DETERMINERS):
            words = _with_article(words, "the" if possessive else "a")
        words += "'s" if possessive else ""
        if not before or before[-1] in ".!?\n":
            words = words[:1].upper() + words[1:]
        return words
    out = _TOOL.sub(sub, str(text or ""))
    out = re.sub(r"\b(mesh|fill)\s+\1\b", r"\1", out, flags=re.I)      # "a cube mesh mesh" -> "a cube mesh"
    out = re.sub(r"\b(the|a|an)\s+(?:the|a|an)\s+", r"\1 ", out, flags=re.I)   # "the the tetrahedral fill"
    return out


def plain_reason(text: object) -> str:
    """A mesher's reason as a user reads it: its known meaning, else its own words without tool names or an
    exception's class, else OWN_ERROR when what is left is still code. '' stays ''."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    meaning = known(raw)
    if meaning:
        return meaning
    body = _PREFIX.sub("", raw, count=1)
    body = _EXC_PREFIX.sub("", body).strip(" :")
    if not body or _CODE.search(body):
        return OWN_ERROR
    return without_tool_names(body)


def has_tool_name(text: object) -> bool:
    """Whether `text` names a tool (the hygiene tests' check)."""
    return bool(_TOOL.search(str(text or "")))


__all__ = ["OWN_ERROR", "RULE", "engine_words", "has_tool_name", "known", "plain_reason", "without_tool_names"]
