# Responsibility: Hold the ONE vocabulary intake speaks, and convert it to the keys the system routes on.
# Owns: the choices offered to the model, and the normalization of a tool call's arguments.
# Boundaries: translation only - it holds no words of its own and decides nothing about intent.
# Collaborates with: contracts/display_names.py, and engines/registry.py and purposes.py.
from __future__ import annotations

from typing import Final

#: The argument names this module owns, mapped to the vocabulary each draws from. A tool argument
#: not named here is passed through untouched - boundary roles ("wall", "inlet") are already the
#: words a user would use and need no translation; dimensionality ("2D"/"3D") only has its spelling
#: settled ("3d" is "3D", dimensionality_key).
PURPOSE: Final = "purpose"
INPUT_KIND: Final = "input_kind"
#: Values are the vocabulary names in contracts/display_names.VOCABULARIES.
ENGINE: Final = "mesh_engine"

#: Tool arguments that carry an engine, under the several names the schemas use for it.
_ENGINE_ARGS: Final = ("engine", "mesh_engine", "selected_engine")


def _named(vocabulary: str, keys) -> dict[str, str]:
    from meshpipeline.contracts.display_names import display_name
    return {display_name(vocabulary, k): k for k in keys}


def _purposes() -> dict[str, str]:
    from meshpipeline.engines.purposes import purpose_keys
    return _named(PURPOSE, purpose_keys())


def _input_kinds() -> dict[str, str]:
    from meshpipeline.engines.purposes import INPUT_KINDS
    return _named(INPUT_KIND, INPUT_KINDS)


def _engines() -> dict[str, str]:
    from meshpipeline.engines.registry import engine_names
    return _named(ENGINE, engine_names())


def purpose_choices() -> tuple[str, ...]:
    return tuple(_purposes())


def input_kind_choices() -> tuple[str, ...]:
    return tuple(_input_kinds())


def engine_choices() -> tuple[str, ...]:
    return tuple(_engines())


#: Short names a model writes for a purpose that are neither its key nor its display name, folded
#: (lower case, letters and digits only).
_PURPOSE_ALIASES: Final = {"fea": "structural", "cht": "conjugate_heat_transfer",
                           "externalflow": "external_cfd", "internalflow": "internal_cfd"}


def _fold(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def to_key(vocabulary: str, value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return raw
    table = {PURPOSE: _purposes, INPUT_KIND: _input_kinds, ENGINE: _engines}[vocabulary]()
    if raw in table:
        return table[raw]
    lowered = {name.lower(): key for name, key in table.items()}
    if raw.lower() in lowered:
        return lowered[raw.lower()]
    # THE SAME WORD IN ANOTHER SPELLING: "fluid domain", "fluid_domain", "External-CFD",
    # "snappy hex mesh" name one value each, and refusing them as "not a recognised value" only
    # cost the user a turn. Keys and display names are folded alike; no two values fold the same.
    folded = {_fold(k): k for k in table.values()}
    folded.update({_fold(name): key for name, key in table.items()})
    if vocabulary == PURPOSE:
        folded.update(_PURPOSE_ALIASES)
    if vocabulary == ENGINE:                      # an engine's older names ("CAD-fitted" for hex core)
        from meshpipeline.contracts.display_names import MESH_ENGINE_ALIASES
        folded.update({_fold(a): key for key, names in MESH_ENGINE_ALIASES.items() for a in names
                       if key in table.values()})
    return folded.get(_fold(raw), raw)            # already a key, or unknown - validation decides


def dimensionality_key(value):
    """"3d", "3-D", "3D mesh"... as the "3D" the gate reads (likewise 2D); anything else as written."""
    if value is None or not isinstance(value, str):
        return value
    folded = _fold(value).removesuffix("mesh").removesuffix("al")
    for want, words in (("3D", ("3d", "3", "threed", "threedimension", "3dimension")),
                        ("2D", ("2d", "2", "twod", "twodimension", "2dimension"))):
        if folded in words:
            return want
    return value.strip()


def to_display(vocabulary: str, value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return raw
    table = {PURPOSE: _purposes, INPUT_KIND: _input_kinds, ENGINE: _engines}[vocabulary]()
    for name, key in table.items():
        if key == raw:
            return name
    return raw                                     # already a display name, or unknown


def humanize(text: str) -> str:
    # The counterpart to to_display for prose. Messages are written with the keys the system routes
    # on, and a key is not a word anyone chose to show a user - "external_cfd" is a routing value,
    # "External CFD" is the name for it. Longest first, and bounded by non-word characters, so
    # "snappy" inside "snappy_multiregion" is left alone.
    import re

    from meshpipeline.contracts.display_names import VOCABULARIES
    out = str(text or "")
    if not out:
        return out
    pairs = [(k, v) for table in VOCABULARIES.values() for k, v in table.items()]

    def _named(name: str):
        # WORD-tmp9: a plain name ("cube mesh") that opens a sentence after another takes its capital there (the
        # text's own start is left as written: it may be a piece set into a sentence)
        def sub(m: re.Match) -> str:
            before = m.string[:m.start()].rstrip(" ")
            opens = bool(before) and before[-1] in ".!?\n"
            return name[:1].upper() + name[1:] if opens and name[:1].islower() else name
        return sub
    for key, name in sorted(pairs, key=lambda kv: len(kv[0]), reverse=True):
        out = re.sub(rf"(?<![\w-]){re.escape(key)}(?![\w-])", _named(name), out)
    return out


def vocabulary_of(field: str) -> str:
    # Which vocabulary a declared field's value is named in, or "" when it needs no translation.
    # Read from the constants above rather than a second table, so a field name and the vocabulary
    # it draws from cannot drift apart.
    name = str(field or "").strip()
    if name in (PURPOSE, INPUT_KIND):
        return name
    if name in _ENGINE_ARGS:
        return ENGINE
    return ""


def display_of_field(field: str, value) -> str:
    vocabulary = vocabulary_of(field)
    return to_display(vocabulary, value) if vocabulary else str(value or "").strip()


def engines_named_in(text: str, selected: str = "") -> list[str]:
    # Which engines a piece of text names, by registry key, ignoring the selected one.
    #
    # Longest spelling first, consuming each match, because one engine's name can contain
    # another's: "snappyHexMesh multi-region" holds "snappyHexMesh". Matching short-first would
    # read a correct mention of the multi-region engine as a mention of snappyHexMesh, and a
    # mention of multi-region while snappyHexMesh is selected as nothing at all. They are separate
    # engines - one meshes external CFD from a body surface and the other cannot, and only the
    # other does conjugate heat transfer - so confusing them is not a naming quibble.
    import re

    from meshpipeline.engines.registry import engine_names

    scan = str(text or "").lower()
    spellings: list[tuple[str, str]] = []
    for key in engine_names():
        spellings.extend((s.lower(), key) for s in engine_spellings(key))
    found: set[str] = set()
    for spelling, key in sorted(spellings, key=lambda sk: len(sk[0]), reverse=True):
        if not spelling:
            continue
        if spelling in _DESCRIPTIVE:
            # "body-fitted" names hex core only as a name: before "mesher"/"engine"/"route"/"one", or ending
            # the clause ("use body-fitted", "the body-fitted mesher") - never describing something ("a
            # body-fitted mesh", "a body-fitted internal fluid mesh", "body-fitted layers")
            pattern = (rf"(?<![\w-]){re.escape(spelling)}"
                       rf"(?=\s+(?:mesher|engine|route|one)\b|\s*(?:[.,;:!?)]|$))")
            if re.search(pattern, scan):
                found.add(key)
                scan = re.sub(pattern, " ", scan)
            # WORD-tmp9: a longer plain name describing something is used up too, so a shorter one inside it
            # ("cube mesh" in "cube mesh, one per part cannot...") is not read as another engine
            scan = re.sub(rf"(?<![\w-]){re.escape(spelling)}(?![\w-])", " ", scan)
            continue
        if spelling in scan:
            found.add(key)
            scan = scan.replace(spelling, " ")
    return sorted(found - {selected})


#: An alias that is also a plain description (display_names.MESH_ENGINE_ALIASES): read with care.
#: WORD-tmp9: the engines' plain names ("cube mesh", "tube mesh") are descriptions too - "a cube mesh around the car"
#: names no engine; "use the cube mesh mesher" or "use cube mesh." does. The two coined ones, "snapped cube mesh" and
#: "even-layer cube mesh", describe nothing else and are always a name.
_DESCRIPTIVE: Final = frozenset({"body-fitted", "body fitted", "cube mesh",
                                 "cube mesh, one per region", "cube mesh, one per part", "tube mesh",
                                 "tetrahedral or shell mesh", "tetrahedral mesh with wall layers"})


def engine_spellings(key: str) -> tuple[str, ...]:
    """Every way a user may write engine `key`: the key, the name they read, and its older names
    (contracts/display_names.MESH_ENGINE_ALIASES) - "hex core", "hexcore", "CAD-fitted", "bodyfit"..."""
    from meshpipeline.contracts.display_names import MESH_ENGINE_ALIASES
    return tuple(dict.fromkeys((key, to_display(ENGINE, key), *MESH_ENGINE_ALIASES.get(key, ()))))


def normalize_tool_args(args: dict) -> dict:
    if not isinstance(args, dict):
        return args
    out = dict(args)
    for name in (PURPOSE, INPUT_KIND):
        if out.get(name):
            out[name] = to_key(name, out[name])
    for name in _ENGINE_ARGS:
        if out.get(name):
            out[name] = to_key(ENGINE, out[name])
    if out.get("dimensionality"):
        out["dimensionality"] = dimensionality_key(out["dimensionality"])
    return out


def choices_text(vocabulary: str) -> str:
    return ", ".join({PURPOSE: purpose_choices, INPUT_KIND: input_kind_choices,
                      ENGINE: engine_choices}[vocabulary]())
