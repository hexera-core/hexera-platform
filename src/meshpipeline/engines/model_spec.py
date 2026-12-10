# Responsibility: The ADAPTER between the intake's structured model spec (free text + clicks made into a dict,
# built on feat/intake-model-spec) and the deck builder (engines/model_deck.py): every key the intake writes is read
# HERE and only here, through KEYS, so a key the intake renames is a one-line change in KEYS.
# Boundaries: pure; no geometry, no files. Unknown keys are kept in `extra` and said, never an error.
# Collaborates with: engines/model_deck.py (the one reader of ModelSpec), the intake's model spec (provisional keys).
"""THE MODEL SPEC, AS THE DECK BUILDER READS IT.

The intake's keys (contracts/model_spec.py on feat/intake-model-spec, version 1):
  analysis: ["modal", "static"]
  bodies.<id>: {treatment: shell | solid | solid_hex | leave_out, thickness_mm, material, element_order, size_mm}
  connections: [{kind: bolt | bonded | contact, between: [a, b], at: holes, element: CBUSH | RBE2, stiffness,
                 spider: RBE2 | RBE3}]
  constraints: [{kind: spc, at: bolts_of:<feature> | central_node_of:<feature> | <face>, dofs: "123456",
                 via: rbe2 | null}]
  loads: [{kind: grav, g: 1.0, axes: [x, y, z], separate_subcases: true}]
  options: {modes: 20, freq_max_hz: 2000.0}
  places.<Feature_k>: {name, part, count, diameter_mm, ring, ring_diameter_mm, centre_mm, centres_mm, faces}
  bodies.<id>.name: the body's plain name (said back in the record)
A body id is a body's name (the CAD product name, or the name the caller gives) or Part_k (the k-th solid, 1-based).
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: the intake's key for each thing the deck builder reads: rename a key here, nowhere else
KEYS = {
    "analysis": "analysis",
    "bodies": "bodies",
    "treatment": "treatment",
    "thickness": "thickness_mm",
    "material": "material",
    "order": "element_order",
    "size": "size_mm",
    "connections": "connections",
    "kind": "kind",
    "between": "between",
    "at": "at",
    "element": "element",
    "stiffness": "stiffness",
    "spider": "spider",
    "constraints": "constraints",
    "dofs": "dofs",
    "via": "via",
    "loads": "loads",
    "g": "g",
    "axes": "axes",
    "separate": "separate_subcases",
    "options": "options",
    "modes": "modes",
    "fmax": "freq_max_hz",
    "places": "places",
    "name": "name",
}
#: the treatment words the intake may send, and what the builder does with each
TREATMENTS = {"shell": "shell", "solid": "solid", "solid_hex": "solid_hex", "hex": "solid_hex",
              "leave_out": "leave_out", "omit": "leave_out", "none": "leave_out"}


@dataclass
class BodySpec:
    treatment: str | None = None          # shell | solid | solid_hex | leave_out; None: the builder decides
    thickness_mm: float | None = None
    material: str | None = None
    element_order: int | None = None
    size_mm: float | None = None
    name: str = ""


@dataclass
class Connection:
    kind: str = "bolt"                    # bolt | bonded | contact
    between: tuple[str, ...] = ()
    at: str = "holes"
    element: str = "CBUSH"
    stiffness: dict | None = None         # K1..K6 (N/mm, N.mm/rad) or a list of six
    spider: str = "RBE2"


@dataclass
class Constraint:
    kind: str = "spc"
    at: str = ""                          # bolts_of:<feature> | central_node_of:<feature> | <face>
    dofs: str = "123456"
    via: str | None = None                # rbe2 | None


@dataclass
class Load:
    kind: str = "grav"
    g: float = 1.0
    axes: tuple[str, ...] = ("x", "y", "z")
    separate: bool = True


@dataclass
class ModelSpec:
    analysis: tuple[str, ...] = ("modal", "static")
    bodies: dict[str, BodySpec] = field(default_factory=dict)
    connections: list[Connection] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    loads: list[Load] = field(default_factory=list)
    modes: int | None = None                           # options.modes: SOL 103 / *FREQUENCY mode count
    fmax_hz: float | None = None                       # options.freq_max_hz: the modes up to this frequency
    wall_elements: int | None = None                   # options.wall_elements: at least this many through a wall
    places: dict = field(default_factory=dict)         # hole groups by id: {part, centre_mm, ring_diameter_mm, ...}
    extra: dict = field(default_factory=dict)          # keys the builder does not read, kept and said

    def body(self, name: str) -> BodySpec:
        return self.bodies.get(name) or BodySpec()


def _get(d: dict, key: str, default=None):
    return d.get(KEYS[key], default) if isinstance(d, dict) else default


def _num(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def read_spec(raw: dict | None) -> ModelSpec:
    """The intake's model spec as a ModelSpec. Missing parts take the builder's defaults; nothing raises."""
    raw = raw if isinstance(raw, dict) else {}
    known = {KEYS[k] for k in ("analysis", "bodies", "connections", "constraints", "loads", "options", "places")}
    spec = ModelSpec(extra={k: v for k, v in raw.items() if k not in known})
    an = _get(raw, "analysis")
    if isinstance(an, (list, tuple)) and an:
        spec.analysis = tuple(str(a).lower() for a in an)
    elif isinstance(an, str) and an:
        spec.analysis = (an.lower(),)
    elif isinstance(an, (list, tuple)) and _get(raw, "loads"):
        # nothing said of the analysis but loads were: the static run they ask for, and the modes
        spec.analysis = ("modal", "static")
    loads = _get(raw, "loads")
    if isinstance(loads, list) and any(isinstance(ld, dict) and str(ld.get("kind") or "").lower() == "grav"
                                       for ld in loads) and "static" not in spec.analysis:
        # gravity asked ("modal ... + 1g GRAV each axis"): its cases are static ones - the SOL 101 deck too
        spec.analysis = (*spec.analysis, "static")
    opt = _get(raw, "options") or {}
    if isinstance(opt, dict):
        md_ = _num(_get(opt, "modes"))
        spec.modes = int(md_) if md_ and md_ >= 1 else None
        spec.fmax_hz = _num(_get(opt, "fmax"))
        we = _num(opt.get("wall_elements"))
        spec.wall_elements = int(we) if we and 1 <= we <= 50 else None
    pl = _get(raw, "places") or {}
    spec.places = {str(k): dict(v) for k, v in pl.items() if isinstance(v, dict)} if isinstance(pl, dict) else {}
    for name, b in (_get(raw, "bodies") or {}).items():
        b = b if isinstance(b, dict) else {}
        tr = _get(b, "treatment")
        order = _num(_get(b, "order"))
        spec.bodies[str(name)] = BodySpec(
            treatment=TREATMENTS.get(str(tr).lower()) if tr is not None else None,
            thickness_mm=_num(_get(b, "thickness")), material=_get(b, "material"),
            element_order=int(order) if order else None, size_mm=_num(_get(b, "size")),
            name=str(_get(b, "name") or ""))
    for c in _get(raw, "connections") or []:
        if not isinstance(c, dict):
            continue
        spec.connections.append(Connection(
            kind=str(_get(c, "kind", "bolt")).lower(), between=tuple(str(x) for x in (_get(c, "between") or [])),
            at=str(_get(c, "at", "holes")), element=str(_get(c, "element", "CBUSH")).upper(),
            stiffness=_get(c, "stiffness"), spider=str(_get(c, "spider", "RBE2") or "RBE2").upper()))
    for c in _get(raw, "constraints") or []:
        if not isinstance(c, dict):
            continue
        via = _get(c, "via")
        spec.constraints.append(Constraint(kind=str(_get(c, "kind", "spc")).lower(), at=str(_get(c, "at", "")),
                                           dofs=str(_get(c, "dofs", "123456")),
                                           via=str(via).lower() if via else None))
    for ld in _get(raw, "loads") or []:
        if not isinstance(ld, dict):
            continue
        spec.loads.append(Load(kind=str(_get(ld, "kind", "grav")).lower(), g=_num(_get(ld, "g", 1.0)) or 1.0,
                               axes=tuple(str(a).lower() for a in (_get(ld, "axes") or ("x", "y", "z"))),
                               separate=bool(_get(ld, "separate", True))))
    return spec


def target(at: str) -> tuple[str, str]:
    """A constraint's `at` as (how, feature): ("bolts_of", "bottom.bolt_circle"), ("central_node_of", ...), or
    ("face", <name>) for anything else."""
    for how in ("bolts_of", "central_node_of"):
        if at.startswith(how + ":"):
            return how, at.split(":", 1)[1].strip()
    return "face", at


__all__ = ["KEYS", "TREATMENTS", "BodySpec", "Connection", "Constraint", "Load", "ModelSpec", "read_spec", "target"]
