# Responsibility: Read what the user said the mesh is for and say which path it takes - CFD, FEA,
# electronics cooling, or FEA "heat in a solid part" - and, when the words do not say, the one
# short question that settles it. Also the FEA path's one required question ("What will you
# analyze?") and the reading of its answer.
# Owns: the cue words, the routing rule, the two purpose questions and their buttons, the FEA
# analysis types (V1 and "coming soon") and the hold line an FEA part is checked under.
# Boundaries: pure. It reads words and returns a reading; it stores nothing, asks no model and
# never changes what a user declared. An ECXML upload is routed by its format before any of this
# is read (contracts/intake_formats check_mode "thermal").
# Collaborates with: agents/intake/message.py (asks the question, holds for the check),
# application/geometry_check.py (an FEA part is not named by the picture model), api/v1/geometry.py
# (which stage the part opens on) and api/v1/chat.py (the buttons under a question).
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from meshpipeline.contracts.element_words import HEX_WORDS

#: THE PATHS. "flow": CFD through or around the part, the geometry check confirms which on its
#: stage. "fea": the part's own solid mesh for structural FEA. "electronics": electronics cooling
#: (an ECXML model's own flow; for any other file, a cooling case through the flow check).
ROUTE_FLOW, ROUTE_FEA, ROUTE_ELECTRONICS = "flow", "fea", "electronics"
ROUTES = (ROUTE_FLOW, ROUTE_FEA, ROUTE_ELECTRONICS)
#: THE TWO QUESTIONS, by what is unclear: "thermal" (cooling something, or heat in a solid part)
#: and "domain" (a flow, or the part's strength).
ASK_THERMAL, ASK_DOMAIN = "thermal", "domain"

#: The thermal question, in the approved wording (Documents/HEXERA_THERMAL_SPLIT_PROPOSAL.md).
THERMAL_QUESTION = ("Is this about cooling something with air or liquid, or about heat moving "
                    "through a solid part?")
#: The question for words that name neither a flow nor the part's strength (or both at once).
DOMAIN_QUESTION = ("Is this about a fluid flowing through or around the part (CFD), or about the "
                   "part's own strength, stress or vibration (FEA)?")
#: Each question's two buttons: (what the button says, what a click sends as the user's words).
#: The words sent are clear answers themselves, so a click reads exactly as typing them would.
THERMAL_CHOICES = (("Cooling with air or liquid", "Cooling with air or liquid"),
                   ("Heat moving through a solid part", "Heat moving through a solid part"))
DOMAIN_CHOICES = (("A fluid flow (CFD)", "A fluid flowing through or around the part (CFD)"),
                  ("Strength, stress or vibration (FEA)", "The part's strength, stress or vibration (FEA)"))
QUESTIONS = {ASK_THERMAL: THERMAL_QUESTION, ASK_DOMAIN: DOMAIN_QUESTION}
_CHOICES = {ASK_THERMAL: THERMAL_CHOICES, ASK_DOMAIN: DOMAIN_CHOICES}


@dataclass(frozen=True)
class PurposeReading:
    """What the words say. `route` is "" when they settle nothing; `ask` then says which question
    settles it. `heat_in_solid` marks the FEA path taken for heat in a solid part (V1: coming soon,
    meshed as for static stress). `topology` is "internal" / "external" when a flow's words say
    which, else "". `analysis` is the FEA analysis type the words name (ANALYSIS_KEYS), else ""."""

    route: str = ""
    ask: str = ""
    heat_in_solid: bool = False
    topology: str = ""
    analysis: str = ""
    #: the cue words that decided, for the log and the score table
    why: str = ""

    @property
    def settled(self) -> bool:
        return self.route in ROUTES


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts), re.IGNORECASE)


#: WORDS FOR THE PART'S OWN MECHANICS: what FEA answers.
_FEA = _rx(
    r"\bfea\b", r"\bfem\b", r"finite[- ]element", r"\bstructur", r"\bstress", r"\bstrain", r"\bdeform",
    r"\bdeflect", r"\bdisplacement", r"\bbuckl", r"\bfatigue", r"\bmodal\b", r"\bmode shapes?\b",
    r"natural freq", r"\beigen", r"\bresonan", r"\bvibrat", r"\bcrash", r"\bimpact\b", r"\bdrop[- ]test",
    r"\bvon[- ]?mises", r"\byield", r"\bbreak", r"\bbroken\b", r"\bcrack", r"\bfractur", r"\bfail",
    r"\bstrength\b", r"\bstrong\b", r"\bstiff", r"\bload(s|ed|ing)?\b", r"\bbend", r"\btorsion",
    r"\btorque\b", r"\btensile\b", r"\bcompressi", r"\bpreload", r"\bweld", r"safety factor",
    r"factor of safety", r"\babaqus\b", r"\bnastran\b", r"\bcalculix\b", r"\bls-?dyna\b",
    r"\boptistruct\b", r"code[_ ]aster", r"\bmechanical\b", r"\bsolid mechanics\b", r"\bburst",
    r"\bsurviv", r"\bwithstand", r"\bshock\b", r"harmonic response", r"\bcreep\b", r"\bplastic(ity)?\b",
    r"\belastic", r"\bcontact (analysis|pressure)", r"\btopology optimi[sz]", r"\b\d+(\.\d+)?\s?k?n\b",
    r"\bsag\b", r"how much (load|weight|force)", r"\bhold \d", r"\bthick enough\b", r"\bsol ?1\d\d\b",
    r"\bcrashworth",
    # SHSTAGE-1: the words of a shell model are FEA words too ("a CQUAD4 model for Femap")
    r"\bfemap\b", r"\bcquad4?\b", r"\bctria3?\b", r"\bpshell\b", r"\bmid-?surfaces?\b", r"\bplate model",
    r"\bshell (mesh|model|elements?)\b", r"\bshell ?(181|63|281)\b", r"\bplate[- ]elements?\b",
    r"\bmid-?planes?\b", r"\bthin[- ]shell model",
)
#: WORDS FOR A FLUID: what CFD answers.
_FLOW = _rx(
    r"\bcfd\b", r"\bfluid\b(?![- ]structure)", r"\bflow", r"\bairflow", r"\baero", r"\bdrag\b",
    r"\blift\b", r"\bdownforce", r"\bwind\b", r"pressure (drop|loss)", r"\bhead loss", r"\bturbulen",
    r"\bopenfoam\b", r"\bfluent\b", r"star-?ccm", r"\bcfx\b", r"\bvelocity", r"\b\d+\s?(m/s|km/h|mph)",
    r"\bmach\b", r"\breynolds", r"\by\+", r"\byplus", r"boundary layer", r"\binlet", r"\boutlet",
    r"\bnozzle", r"\bduct\b", r"\bmanifold", r"\bwater\b", r"\bgas\b", r"\bcombust", r"\bmixing\b",
    r"\bwake\b", r"\bswirl", r"\bhydrodynamic", r"\bcavitat", r"\bimpeller", r"\bventilat", r"\bhvac\b",
    r"\bslosh", r"\bwind tunnel", r"\bair (move|moves|around|over|through)", r"goes in .* out",
    r"\bblood\b", r"\bk-?(omega|epsilon)\b", r"\bpolyhedral\b",
)
#: Whether the words put the flow INSIDE the part or AROUND it is the flow-kind authority's reading
#: (application/flow_kind, FLOW-1), so the route and the stage read the user's words one way.

#: WORDS THAT PUT HEAT IN THE QUESTION. Any one of them and the thermal split decides.
_HEAT = _rx(r"\bthermal", r"\bheat", r"\bhot\b", r"\bwarm", r"\btemperature", r"\bcool", r"\boverheat",
            r"\bconduct", r"\bconvect", r"junction temp", r"\bdissipat", r"\bconjugate\b", r"\bcht\b",
            r"\bthermo", r"\bflotherm", r"\bicepak", r"\becxml\b")
#: ...cooling something: electronics cooling (the approved split's words).
_COOLING = _rx(r"\bcool", r"\bheat ?sinks?\b", r"\bfans?\b", r"\bchips?\b", r"\bpcbs?\b", r"circuit board",
               r"\bboards?\b", r"\belectronic", r"\benclosure", r"\bcpus?\b", r"\bgpus?\b", r"\bprocessor",
               r"\bserver", r"\brack\b", r"power (module|electronics)", r"\binverter", r"\bleds?\b",
               r"junction temp", r"thermal management", r"\becxml\b", r"\bflotherm", r"\bicepak",
               r"6sigma", r"\bconjugate\b", r"\bcht\b", r"\bconvect", r"\b\d+(\.\d+)?\s?w\b", r"\bairflow")
#: ...heat in a solid part: conduction, the temperature inside the part, thermal stress.
_SOLID_HEAT = _rx(
    r"\bconduct", r"thermal[- ]?(stress|strain|expansion|fatigue|structural|mechanical|deformation)",
    r"thermo[- ]?(mechanical|elastic|structural)",
    r"temperature (rise |field |distribution )?(in|inside|of|within|through|across) (the |this |a )?"
    r"(part|solid|block|body|wall|bracket|disc|disk|plate|component|beam|shaft)",
    r"heat (moving |flowing |going |travel\w* )?(through|in|inside|into) (the |this |a )?"
    r"(solid|part|wall|block|body)", r"\bin (the|this) solid\b", r"\bsolid part\b", r"\bexpansion",
)
#: A FLUID AS THE CAUSE, the part's mechanics as the question: "stress from the pressure of the
#: water". The flow is the load; the answer is FEA.
_FLOW_AS_LOAD = _rx(r"(stress|strain|deform\w*|displacement|deflect\w*|break\w*|crack\w*)\s+"
                    r"(\w+\s+){0,2}(from|due to|caused by|because of|under)\s+(the\s+)?"
                    r"(pressure|flow|water|air|wind|fluid)",
                    r"pressure load", r"\bload\w* on the walls")
#: PURPOSE-2: WORDS THAT ARE A PART'S NAME, ITS MATERIAL OR ITS MESH, NOT A QUESTION. Each also hits one side's list
#: above ("pipe bend" holds "bend", "water pump" holds "water"), so beside a real word of the OTHER side it is no
#: second purpose: "CFD mesh for water flowing through this pipe bend" is CFD, "stress analysis of the inlet
#: manifold" is FEA (dev-areen, 1 Dec: the bend made a tie and the user who wrote "CFD" was asked which). Alone,
#: such a word still reads as it always did ("a duct" is a flow).
_PART_WORDS_FEA = _rx(
    r"\b(the|this|that|a|an|each|every|one|pipe|tube|duct|elbow|hose|u|return|\d+\s?(°|deg\w*|degree))"
    r"[- ]bends?\b",
    r"\bwelded\b", r"\bshock (absorber|tube|wave)s?\b", r"\bcompressib\w*", r"\bcompression (fitting|ratio|stroke)",
    r"\btorque converter", r"\bstiffen(er|ers|ed)\b", r"\b(full|part|partial) load\b",
    r"\bbreak(er|ers|water|out|through)\b", r"\bfail[- ]?safe\b", r"\b(un)?structured (hex |hexa |tet |poly )?"
    r"(mesh|grid)", r"\bplastic\b(?! ?(ity|deformation|strain|analysis|zone|hinge|collapse))",
    r"\bmechanical (seal|pump|fan|room|ventilation|draft)s?\b")
_PART_WORDS_FLOW = _rx(
    r"\b(nozzle|duct|manifold|inlet|outlet|impeller)s?\b", r"\bwater (tank|pump|heater|jacket|bottle|meter)s?\b",
    r"\bgas (turbine|spring|tank|cylinder|bottle|meter|strut)s?\b", r"\bwind (turbine|tower)s?\b",
    r"\blift (bracket|arm|lug|gate|cylinder|truck|table)s?\b", r"\baero(space|plane|nautic\w*)\b",
    r"\bventilated (disc|disk|brake|rotor)s?\b", r"\bfluid[- ](filled|power|line|coupling)s?\b",
    r"\bwater\b", r"\bgas\b")
#: The discipline named outright: with a fluid as the load beside it ("CFD, and the stress from the flow") the
#: user asks for both, so the question is asked.
_NAMES_CFD = _rx(r"\bcfd\b", r"\bopenfoam\b", r"\bfluent\b", r"star-?ccm", r"\bcfx\b",
                 r"\bflow (analysis|simulation|study)\b")


def _question_words(rx: re.Pattern, part_words: re.Pattern, text: str) -> list[str]:
    """`rx`'s hits less those inside a part's name (_PART_WORDS_FEA / _PART_WORDS_FLOW)."""
    names = [m.span() for m in part_words.finditer(text)]
    return [m.group(0).strip().lower() for m in rx.finditer(text)
            if not any(a <= m.start() < b for a, b in names)]


#: Words that name BOTH physics as one question - a coupled problem.
_COUPLED = _rx(r"fluid[- ]structure", r"\bfsi\b", r"\bflutter", r"aero[- ]?elastic", r"multiphysics",
               r"\bstorm\b")

#: THE FEA ANALYSIS TYPES: (key, button label, in V1). The "coming soon" ones are shown greyed
#: and, if picked, the part is meshed as for static stress, with a plain note (design 3.2).
ANALYSES = (
    ("static", "Static stress", True),
    ("modal", "Vibration (modal)", True),
    ("buckling", "Buckling", True),
    ("thermal", "Thermal or thermal stress", False),
    ("nonlinear", "Nonlinear or contact", False),
    ("impact", "Impact or crash", False),
    ("fatigue", "Fatigue", False),
)
ANALYSIS_KEYS = tuple(k for k, _l, _v in ANALYSES)
V1_ANALYSES = tuple(k for k, _l, v1 in ANALYSES if v1)
ANALYSIS_LABELS = {k: label for k, label, _v in ANALYSES}
#: The FEA path's one required question (design 3.2, Areen's words).
ANALYSIS_QUESTION = "What will you analyze?"
#: A "coming soon" pick, said plainly: what it is, and what happens instead.
COMING_SOON = ("{label} is coming soon. For now I'll mesh the part as for static stress: the same "
               "solid mesh, with every face named, so you can set up the rest in your solver.")

#: Which analysis the words name, most specific first: buckling before stress, fatigue before a
#: crack, a thermal stress before a stress.
_ANALYSIS_RX = (
    ("buckling", _rx(r"\bbuckl")),
    ("modal", _rx(r"\bmodal\b", r"\bvibrat", r"natural freq", r"\bmode shapes?\b", r"\beigen", r"\bresonan",
                  r"harmonic response", r"\bsol ?103\b")),
    ("fatigue", _rx(r"\bfatigue", r"\bendurance")),
    ("impact", _rx(r"\bimpact", r"\bcrash", r"\bdrop[- ]?test", r"\bexplicit\b", r"\bls-?dyna\b", r"\bshock\b")),
    ("nonlinear", _rx(r"non-?linear", r"\bcontact\b", r"\bplastic", r"hyperelastic", r"\bpreload")),
    ("thermal", _rx(r"\bthermal", r"\bheat", r"\btemperature", r"\bconduct", r"\bthermo")),
    ("static", _rx(r"\bstatic", r"\bstress", r"\bstrength", r"\bstrong\b", r"\bdeflect", r"\bdeform",
                   r"\bdisplacement", r"\bload", r"\bstiff", r"\bbreak", r"\byield", r"von[- ]?mises",
                   r"safety factor", r"\bbend", r"\btorque", r"\bburst", r"\bstrain", r"\btensile")),
)


def _hits(rx: re.Pattern, text: str) -> list[str]:
    return [m.group(0).strip().lower() for m in rx.finditer(text)]


def analysis_of(text: str) -> str:
    """The FEA analysis type the words name, or "" (then the FEA path asks "What will you analyze?")."""
    said = str(text or "")
    for key, rx in _ANALYSIS_RX:
        if rx.search(said):
            return key
    return ""


#: SHSTAGE-1: HOW THE PART IS MESHED, when the user's words say it ("Mesh as" on the FEA stage). A shell
#: is the part's mid-surface meshed with plate elements; a solid is the part's volume meshed with
#: tetrahedra. Said words set the choice with no follow-up question; "" when the words do not say.
MESH_SHELL, MESH_SOLID = "shell", "solid"
#: MIXED-4: shell where thin, solid where thick - never read from words, offered or recommended (a shell is meshed only
#: when the user's words ask for one); kept for confirmations stored before it left the stage
MESH_MIXED = "mixed"
MESH_AS_SAID = (MESH_SHELL, MESH_SOLID)
#: Words for a shell model (an FEA engineer's: "2D elements", Femap's CQUAD4, a plate model).
#: Only words that ASK for elements or a mesh type count: "a thin plate part" or "a thin sheet metal bracket" describe
#: the part and say nothing about how to mesh it.
_SHELL_WORDS = _rx(
    r"\bshells?\b(?![- ]and[- ]tube)(?! side)", r"\bshelled\b", r"\b2-?d\b(?! (drawing|sketch|plane|axisym|section|profile))",
    r"\bmid[- ]?surfaces?\b", r"\bmid[- ]?planes?\b", r"\bplate[- ](model|elements?|mesh)\b", r"\bfemap shell",
    r"\bcquad4?\b", r"\bctria3?\b", r"\bpshell\b", r"\bshell ?(181|63|281|93|208|209)\b", r"\bs4r?\b",
    # Abaqus's 3-node shell, said as an element ("S3 elements", "S3/S4R"), never alone (an S3 bucket)
    r"\bs3r?\b(?=\s*(elements?\b|/\s*s4|,\s*s4|\s+(and|or)\s+s4))",
    # plates as the elements: "mesh it as plates", "model the deck with plates" - never "a bracket of two plates"
    r"\b(mesh\w*|model\w*|ideali[sz]\w*|represent\w*|treat\w*)\b(\s+[\w-]+){0,3}?\s+(as|with|using|by|into)\s+"
    r"(\w+\s+)?plates\b",
    r"\bsheet[- ]metal shell", r"\bthin[- ]shell")
#: Words for a solid model: tetrahedra or hexahedra through the volume. CHAT-N2: the hexahedral element's words are the
#: one shared set (contracts/element_words: "brick mesh" and "bricks" read as "hex mesh" does - an FEA solid model).
_SOLID_WORDS = _rx(
    r"\bsolid\b(?! (mechanics|part\b))(?!works)", r"\bsolid (mesh|model|elements?)\b",
    r"\b3-?d (mesh|elements?|tets?|tetra\w*|hex\w*|bricks?|solid)\b", r"\btets?\b", r"\btetra(s|hedral?|hedra|hedrons?)?\b",
    HEX_WORDS, r"\bc3d\d+\w*\b", r"\bctetra\b", r"\bsolid ?18[57]\b")
#: A word that takes the next one back ("no tets", "not a solid mesh"): the words are then left to
#: the paraphrase reading, never read as the word they deny.
_NEGATED = _rx(r"\b(no|not|without|never|don'?t|do not|instead of|rather than|avoid)\b(\s+\w+){0,3}?\s+"
               r"(shells?|2-?d|mid-?surfaces?|plates?|solids?|3-?d|tets?|tetra\w*|" + HEX_WORDS + r")\b")


@dataclass(frozen=True)
class MeshAsReading:
    """What the words say about meshing the part as a shell or a solid. `value` is "shell", "solid"
    or "" (nothing said); `by` is "table" (the fixed word table), "model" (a paraphrase the model
    read, checked against the allowed values) or ""; `unsure` marks words the table could not read
    alone (both kinds, or a word taken back) - the only words handed to the model."""

    value: str = ""
    by: str = ""
    why: str = ""
    unsure: bool = False


#: NOTE-spec7: A SHELL ASKED WITH SOME OF THE PART KEPT SOLID IS A SHELL. The house rule (22 Nov): a shell is
#: asked, what can be shelled is shell and the thick regions (or the bodies the words name) stay solid in the same
#: mesh. "Shell every panel, keep thick regions solid" named both kinds, so the table left it to the model, whose
#: prompt answered "none" for both - and the customer got a 4.5 M-element solid with no word (9 Dec, satellite).
#: A solid word is such a qualifier when its clause keeps something solid (keep, stay, remain, leave), says where
#: (thick, the rest, except, what cannot be a shell), or binds it to a named body ("a hexa bottom plate", "CHEXA for
#: the fittings") with no shell word in the same clause.
RULE_SHELL_ASK = "NOTE-spec7"
_CLAUSES = re.compile(r"[.;,:\n()]|\s-\s|\b(?:and|but|while|with|whereas|then)\b", re.I)
_KEEP_SOLID = _rx(
    r"\b(keep|keeps|kept|keeping|leave|leaves|left|leaving|stay|stays|stayed|staying|remain|remains|remaining|"
    r"retain|retains|retained|retaining)\b",
    r"\b(thick|thicker|thickest|chunky|bulky|massive|stocky)\b",
    r"\b(the rest|everything else|all (the )?others?|all other|otherwise|elsewhere|anything else)\b",
    r"\b(except|apart from|other than|excluding|save for)\b",
    r"\b(can'?t|cannot|can not|could ?n[o']t|unable|impossible|not possible|too)\b")
#: bodies or regions a solid word may be bound to (never the whole part: "solid mesh of the part" is the part)
_BODY_NOUNS = _rx(
    r"\b(plates?|base|baseplate|bottom|top|lid|blocks?|brackets?|bolts?|screws?|fasteners?|nuts?|washers?|inserts?|"
    r"bosses|boss|lugs?|hubs?|shafts?|pins?|frames?|fittings?|flanges?|ribs?|cores?|castings?|mounts?|housings?|"
    r"regions?|areas?|sections?|features?|corners?|joints?|welds?|beams?|struts?|posts?|columns?|rails?|spacers?|"
    r"standoffs?|brackets?|interfaces?|clamps?)\b")
#: "what cannot be a shell" says where a shell stops, it takes no shell back
_CANNOT_BE_SHELL = re.compile(r"\b(can'?t|cannot|can not|could ?n[o']t|won'?t|will not)\s+(be\s+)?(made\s+)?(into\s+)?"
                              r"(an?\s+)?(shell\w*|mid-?surface\w*|plates?)\b", re.I)


def _kept_solid_clause(clause: str) -> bool:
    """Whether a clause's solid words keep something solid inside a shell ask (NOTE-spec7), never the whole part."""
    if _KEEP_SOLID.search(clause):
        return True
    return bool(_BODY_NOUNS.search(clause)) and not _SHELL_WORDS.search(clause)


def solid_is_kept(text: str) -> bool:
    """NOTE-spec7: every solid word in the words sits in a clause that keeps part of the model solid inside a shell
    ask ("keep thick regions solid", "the bottom plate as hex", "solid where thick") - the words ask for a shell."""
    said = " ".join(str(text or "").split())
    clauses = [c for c in _CLAUSES.split(said) if c and c.strip()]
    hit = [c for c in clauses if _SOLID_WORDS.search(c)]
    return bool(hit) and all(_kept_solid_clause(c) for c in hit) \
        and any(_SHELL_WORDS.search(c) and not _SOLID_WORDS.search(c) for c in clauses)


def mesh_as_of(text: str) -> MeshAsReading:
    """SHSTAGE-1: THE FIXED WORD TABLE. Shell words alone set Shell, solid words alone set Solid; a shell asked with
    some of the part kept solid is Shell (NOTE-spec7); both kinds otherwise, or a word taken back ("no tets"), leave
    it to the paraphrase reading (`unsure`)."""
    said = " ".join(str(text or "").split())
    if not said:
        return MeshAsReading()
    shell, solid = _hits(_SHELL_WORDS, said), _hits(_SOLID_WORDS, said)
    if _NEGATED.search(_CANNOT_BE_SHELL.sub(" ", said)):
        return MeshAsReading(why="taken back: " + ", ".join(_hits(_NEGATED, said)), unsure=True)
    if shell and not solid:
        return MeshAsReading(value=MESH_SHELL, by="table", why="shell words: " + ", ".join(shell))
    if solid and not shell:
        return MeshAsReading(value=MESH_SOLID, by="table", why="solid words: " + ", ".join(solid))
    if shell and solid and solid_is_kept(said):
        return MeshAsReading(value=MESH_SHELL, by="table",
                             why="a shell, with some kept solid: " + ", ".join(shell + solid))
    if shell and solid:
        return MeshAsReading(why="both: " + ", ".join(shell + solid), unsure=True)
    return MeshAsReading(why="no mesh-as words")


def mesh_as_answer(value) -> str:
    """A model's or a form's answer, checked against the allowed values: "shell", "solid", or ""."""
    v = str(value or "").strip().lower().strip(".\"' ")
    return v if v in MESH_AS_SAID else ""


def _topology(text: str) -> str:
    from meshpipeline.application.flow_kind import topology_of_words

    return topology_of_words(text)


def read_purpose(text: str) -> PurposeReading:
    """Where these words send the job. The rules, in order:
    1. Words that name both physics as one coupled problem (FSI, flutter) ask the domain question.
    2. Heat in the words: the thermal split. Cooling words go to electronics cooling; words for
       heat in a solid part (conduction, the temperature inside it, thermal stress) to the FEA
       path; both, or neither, ask the thermal question - except words plainly about a flow and
       nothing else (a hot gas flow is a flow).
    3. No heat: the part's mechanics go to FEA, a fluid to CFD; a fluid named as the load on the
       part ("stress from the pressure of the water") is FEA; both otherwise, or neither, ask the
       domain question."""
    said = " ".join(str(text or "").split())
    fea, flow = _hits(_FEA, said), _hits(_FLOW, said)
    if _COUPLED.search(said):
        return PurposeReading(ask=ASK_DOMAIN, why="coupled: " + ", ".join(_hits(_COUPLED, said)))
    # PURPOSE-2: a part's name on one side is no purpose beside a real word of the other side
    fea_q, flow_q = _question_words(_FEA, _PART_WORDS_FEA, said), _question_words(_FLOW, _PART_WORDS_FLOW, said)
    if _HEAT.search(said):
        cooling, solid = _hits(_COOLING, said), _hits(_SOLID_HEAT, said)
        fea = fea_q if (cooling or flow) else fea         # "cooling the plastic enclosure" is cooling
        if cooling and fea and not solid:
            # cooling AND the part's strength ("strength and cooling"): two jobs - which one?
            return PurposeReading(ask=ASK_DOMAIN, why="cooling and mechanics: " + ", ".join(cooling + fea))
        if cooling and not solid:
            return PurposeReading(route=ROUTE_ELECTRONICS, why="cooling: " + ", ".join(cooling))
        if solid and not cooling:
            return PurposeReading(route=ROUTE_FEA, heat_in_solid=True, analysis="thermal",
                                  why="heat in a solid: " + ", ".join(solid))
        if not cooling and not solid and flow and not fea:
            return PurposeReading(route=ROUTE_FLOW, topology=_topology(said),
                                  why="heat in a flow: " + ", ".join(flow))
        return PurposeReading(ask=ASK_THERMAL, why="heat, unclear: " + ", ".join(
            _hits(_HEAT, said) + cooling + solid + fea))
    if fea and flow:
        if _FLOW_AS_LOAD.search(said):
            if _NAMES_CFD.search(said):     # "CFD, and the stress from the flow": both asked for
                return PurposeReading(ask=ASK_DOMAIN, why="CFD named beside a fluid as the load: " + ", ".join(
                    _hits(_NAMES_CFD, said) + fea))
            return PurposeReading(route=ROUTE_FEA, analysis=analysis_of(said) or "static",
                                  why="a fluid as the load: " + ", ".join(fea))
        if fea_q and not flow_q:
            return PurposeReading(route=ROUTE_FEA, analysis=analysis_of(said),
                                  why="mechanics: " + ", ".join(fea_q) + " (part words: " + ", ".join(flow) + ")")
        if flow_q and not fea_q:
            return PurposeReading(route=ROUTE_FLOW, topology=_topology(said),
                                  why="flow: " + ", ".join(flow_q) + " (part words: " + ", ".join(fea) + ")")
        return PurposeReading(ask=ASK_DOMAIN, why="both: " + ", ".join(fea + flow))
    if fea:
        return PurposeReading(route=ROUTE_FEA, analysis=analysis_of(said), why="mechanics: " + ", ".join(fea))
    if flow:
        return PurposeReading(route=ROUTE_FLOW, topology=_topology(said), why="flow: " + ", ".join(flow))
    # RENDER FIRST (Areen, 10 Dec): the user never has to name the simulation. Words that build a structural model -
    # what is shell and what is solid ("this solid, everything else a shell"), bolts as springs, supports, gravity -
    # say FEA by themselves
    model = _hits(_SHELL_WORDS, said) + _hits(_SOLID_WORDS, said) + _hits(_MODEL_WORDS, said)
    if model:
        return PurposeReading(route=ROUTE_FEA, analysis=analysis_of(said), why="the model's make-up: " + ", ".join(model))
    return PurposeReading(ask=ASK_DOMAIN, why="no cue")


#: RENDER FIRST: words that build a structural model without naming FEA - its connections, supports and loads
_MODEL_WORDS = _rx(r"\bcbush", r"\brbe[23]\b", r"\bspc\b", r"\bgrav\b", r"\bgravity\b", r"\b\d+(\.\d+)?\s?g\b",
                   r"\bbolts? as\b", r"\bsprings?\b", r"\bclamp", r"\bfixed (at|on|here|there|support)", r"\bsupports?\b",
                   r"\bconstrain", r"\bboundary conditions?\b")


#: WORDS THAT NAME AN ANALYSIS OUTRIGHT - what a user writes to change the analysis once a stage has settled one
#: ("now a static stress analysis of the same part", "run CFD on it instead"). Narrower than the routing words above
#: on purpose: those read a first request, where "the pipe bend" or "water" helps; after the stage, a note like
#: "refine the bend" or "it sits in water" is no change of analysis (review on #465).
_NAMES_FEA = _rx(
    r"\bfea\b", r"\bfem\b", r"finite[- ]element", r"\bstructural\b", r"natural frequenc", r"\bmode shapes?\b",
    r"\bvon[- ]?mises\b", r"safety factor", r"factor of safety", r"\bnastran\b", r"\babaqus\b", r"\bcalculix\b",
    r"\bls-?dyna\b", r"\boptistruct\b", r"\bfemap\b",
    r"\b(static|stress|strain|modal|vibration|buckling|fatigue|crash|impact|drop[- ]test|thermal[- ]stress)\s+"
    r"(analysis|analyses|study|simulation|run|check|test|case|job)\b")
_NAMES_FLOW = _rx(
    r"\bcfd\b", r"\bairflow\b", r"\baerodynamics?\b", r"\bdrag\b", r"\bdownforce\b", r"pressure (drop|loss)",
    r"\bopenfoam\b", r"\bfluent\b", r"star-?ccm", r"\bcfx\b", r"\b(?:fluid|air|water|gas)\s+flows?\b",
    r"\bflows? (through|around|over|past)\b",
    r"\b(flow|aero\w*|fluid|cooling)\s+(analysis|analyses|study|simulation|run|case|job)\b")


def named_analysis(text: str) -> PurposeReading:
    """The analysis the words NAME outright (_NAMES_FEA, _NAMES_FLOW): route "fea" or "flow" (with the flow's
    topology when the words say it), or an unsettled reading when they name none, or both. A flow named beside
    any word of the part's mechanics ("the stress from the water flow", "the flow loads the wall") is the load
    on the part, never a change to CFD."""
    said = " ".join(str(text or "").split())
    fea, flow = _hits(_NAMES_FEA, said), _hits(_NAMES_FLOW, said)
    if fea and not flow:
        return PurposeReading(route=ROUTE_FEA, analysis=analysis_of(said), why="names: " + ", ".join(fea))
    if flow and (_question_words(_FEA, _PART_WORDS_FEA, said) or _FLOW_AS_LOAD.search(said)):
        return PurposeReading(why="a flow beside the part's mechanics")
    if flow and not fea:
        return PurposeReading(route=ROUTE_FLOW, topology=_topology(said), why="names: " + ", ".join(flow))
    return PurposeReading(why="names both" if fea else "names none")


def question_asked(messages) -> str:
    """Which purpose question the application already asked in this conversation ("" when none)."""
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "assistant":
            content = str(m.get("content") or "").strip()
            for kind, question in QUESTIONS.items():
                if content == question or content.endswith("\n\n" + question):
                    return kind
    return ""


def _user_texts(messages) -> list[str]:
    return [str(m.get("content") or "").strip() for m in messages or []
            if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()]


_ASKS = re.compile(r"^\s*(?:how|what|whats|what's|why|which|is|are|does|do|should|would|when|where|explain|"
                   r"tell me)\b", re.I)


def general_question(text: str) -> bool:
    """CHAT-llm2: a question about meshing in general ("how does a tet mesh differ from a hex mesh?") - its element
    words are what it asks about, never what the mesh is for: it never settles the route. (A request in question form,
    "can you make a hex mesh of this?", still does.)"""
    t = str(text or "")
    return bool(_ASKS.search(t)) and read_purpose(t).why.startswith("the model's make-up")


def _answer_to(messages, asked: str) -> str:
    """The user's reply to the purpose question the application asked: the first user message
    after it ("" while it is unanswered)."""
    question, seen = QUESTIONS.get(asked, ""), False
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = str(m.get("content") or "").strip()
        if not seen:
            seen = m.get("role") == "assistant" and (content == question or content.endswith("\n\n" + question))
        elif m.get("role") == "user" and content:
            return content
    return ""


#: THE ANALYSIS OPUS READ IN THE USER'S WORDS when it opened the part check again (its reopen_part_check), kept on the
#: user's own message under this key: the route is then what Opus understood, whatever words said it - no pattern
#: reads that message again. Each value's route, flow kind and the plain line the naming gets (it reads words only).
ANALYSIS_SET = "analysis_set"
SET_ANALYSES = {
    "fea": (ROUTE_FEA, "", "This is FEA: structural analysis."),
    "external_cfd": (ROUTE_FLOW, "external", "This is CFD: external flow around it."),
    "internal_cfd": (ROUTE_FLOW, "internal", "This is CFD: internal flow through it."),
    "cfd": (ROUTE_FLOW, "", "This is CFD."),
}


def with_analysis(messages, analysis: str) -> list:
    """The conversation with `analysis` (a SET_ANALYSES key) kept on the user's latest message; as it was for ""."""
    out = list(messages or [])
    if analysis not in SET_ANALYSES:
        return out
    at = next((i for i in range(len(out) - 1, -1, -1) if isinstance(out[i], dict) and out[i].get("role") == "user"),
              None)
    if at is not None:
        out[at] = {**out[at], ANALYSIS_SET: analysis}
    return out


def _set_reading(message: Mapping) -> PurposeReading | None:
    got = SET_ANALYSES.get(str(message.get(ANALYSIS_SET) or ""))
    if got is None:
        return None
    said = str(message.get("content") or "")
    return PurposeReading(route=got[0], topology=got[1], analysis=analysis_of(said) if got[0] == ROUTE_FEA else "",
                          why="Opus read it in the user's words")


def _latest_word(messages) -> tuple[PurposeReading | None, str]:
    """The latest message that settles the analysis by itself: (its reading, the plain line of an analysis Opus read,
    "" for words that name one). (None, "") when none does."""
    users = [m for m in messages or [] if isinstance(m, dict) and m.get("role") == "user"
             and str(m.get("content") or "").strip()]
    for i in range(len(users) - 1, -1, -1):
        kept = _set_reading(users[i])
        if kept is not None:
            return kept, SET_ANALYSES[str(users[i][ANALYSIS_SET])][2]
        if i == 0:
            break                       # (the first answer is read with the rest, as it always was)
        text = str(users[i].get("content") or "").strip()
        named = named_analysis(text)
        if named.settled:
            full = read_purpose(text)
            return (full if full.route == named.route else named), ""
    return None, ""


def set_analysis_line(messages) -> str:
    """The plain line of the analysis Opus read, while it is the latest word on it; "" otherwise."""
    return _latest_word(messages)[1]


def reading_for(messages) -> PurposeReading:
    """THE CONVERSATION'S PURPOSE, as the application routes it. The answer to a purpose question
    the application asked speaks first (it answers exactly that) and keeps speaking: it is the
    reply right after the question, not the latest message - otherwise the next reply ("Millimetres.")
    handed the route back to the words that made the question needed, and a part the user had
    sent to FEA ("shaft with an impeller" + the FEA button) turned back into a flow, its check card
    showing the far field and the stickers (Areen, shared dev, 3 Nov). Otherwise everything the user
    has said, read together. After the one question, words that still settle nothing take the
    generic path (a flow, whose stage asks through-or-around) - never a second question."""
    texts = _user_texts(messages)
    # THE LATEST WORD ON THE ANALYSIS WINS: a message that names one outright ("actually it is CFD, air
    # flowing through it") after the route was read sends the job down its path - the stage opens again. An analysis
    # Opus read in the user's words (ANALYSIS_SET) counts the same, whatever the words
    latest, _line = _latest_word(messages)
    if latest is not None:
        return latest
    asked = question_asked(messages)
    said = _answer_to(messages, asked) if asked else ""
    if said:
        answer = read_purpose(f"heat: {said}" if asked == ASK_THERMAL else said)
        if answer.settled:
            return answer
    reading = read_purpose("\n".join(t for t in texts if not general_question(t)))
    if reading.settled or not asked:
        return reading
    return PurposeReading(route=ROUTE_FLOW, why=f"still unclear after the {asked} question: the generic path")


def question_for(reading: PurposeReading, messages) -> str:
    """The question to ask now, or "" - the reading is settled, or a purpose question was asked
    already (one question, never two)."""
    if reading.settled or question_asked(messages):
        return ""
    return QUESTIONS.get(reading.ask, "")


def choices_for(reply: str) -> list[dict]:
    """The buttons under an application question, by its exact words; [] for any other reply.
    `send` is what a click sends as the user's message; `soon` greys a "coming soon" choice
    (still clickable: it is meshed as for static stress, with a note)."""
    text = str(reply or "").strip()
    for question in QUESTIONS.values():
        if text == question or text.endswith("\n\n" + question):
            # RENDER FIRST (Areen, 10 Dec): the one question at go is a plain sentence in the chat - no buttons; the
            # user answers in their own words (the words before it were read the same way)
            return []
    # the analysis question also closes a brief answer to an off-script message (agents/intake/flow):
    # the same step, with the same buttons
    if text == ANALYSIS_QUESTION or text.endswith("\n\n" + ANALYSIS_QUESTION):
        return [{"label": label + ("" if v1 else " (coming soon)"),
                 "send": label if v1 else f"{label} (coming soon)", "soon": not v1}
                for _k, label, v1 in ANALYSES]
    # the part check that did not finish: run it again, or go on without it (application/geometry_hold)
    from meshpipeline.application.geometry_hold import CHECK_FAILED_CHOICES, CHECK_FAILED_LINE
    if text == CHECK_FAILED_LINE:
        return [{"label": label, "send": send, "soon": False} for label, send in CHECK_FAILED_CHOICES]
    # (no cell-count buttons: the count is the user's to state, never ours to ask - Areen, 14 Nov)
    # the questionnaire's own steps (the CFD conditions, through-or-around): agents/intake/flow
    from meshpipeline.agents.intake.flow import step_choices
    return step_choices(text)


#: THE HOLD LINE an FEA part is checked under (after the drawing mark, which the intake never
#: reads as declared and the console holds the chat box on).
FEA_HOLD = "checking your part. It goes on by itself once the check is done; anything I need from you, I'll ask here."
#: Said with the hold for heat in a solid part, which version 1 does not mesh as its own kind yet.
HEAT_IN_SOLID_NOTE = ("Heat moving through a solid part is coming soon. For now I'll mesh it as for "
                      "static stress: the same solid mesh, with every face named.")
#: Said with the hold for electronics cooling from a file that is not an ECXML thermal model.
ELECTRONICS_NOTE = ("For the full electronics-cooling setup (parts, powers and fans read from the "
                    "file), upload the ECXML model exported from your thermal tool. For this file "
                    "I'll set up the cooling air.")


def coming_soon_note(analysis: str) -> str:
    """The plain note for a "coming soon" analysis type, "" for a V1 one (or none named)."""
    if not analysis or analysis in V1_ANALYSES:
        return ""
    return COMING_SOON.format(label=ANALYSIS_LABELS.get(analysis, analysis))


#: THE HOLD LINE ON THE AI MESH ENGINEER'S FEA SOLID: only the state. The engineer talks next, so nothing "goes on by
#: itself" and nothing "will show on the right" (live run 1, 15 Dec); a sentence the model wrote replaces it.
FEA_SOLID_HOLD = "checking your part."


def fea_hold_text(reading: PurposeReading, *, solid: bool = False) -> str:
    """What the chat says while an FEA part is checked, after the drawing mark: the hold line, and
    a plain note when what the words ask for is not in V1 yet. `solid`: the engineer's FEA solid (the short line)."""
    note = HEAT_IN_SOLID_NOTE if reading.heat_in_solid else coming_soon_note(reading.analysis)
    return (FEA_SOLID_HOLD if solid else FEA_HOLD) + (f" {note}" if note else "")


def solid_fea(reading: PurposeReading | None, messages: Sequence | None) -> bool:
    """Whether the words make this the AI mesh engineer's FEA solid: the FEA route, and no shell asked for."""
    if reading is None or reading.route != ROUTE_FEA:
        return False
    words = " ".join(str(m.get("content") or "") for m in messages or ()
                     if isinstance(m, Mapping) and m.get("role") == "user")
    return mesh_as_of(words).value not in (MESH_SHELL, MESH_MIXED)


__all__ = ["ANALYSES", "ANALYSIS_KEYS", "ANALYSIS_LABELS", "ANALYSIS_QUESTION", "ASK_DOMAIN",
           "ASK_THERMAL", "COMING_SOON", "DOMAIN_QUESTION", "ELECTRONICS_NOTE", "FEA_HOLD",
           "HEAT_IN_SOLID_NOTE", "MESH_AS_SAID", "MESH_MIXED", "MESH_SHELL", "MESH_SOLID", "MeshAsReading",
           "FEA_SOLID_HOLD", "PurposeReading", "ROUTES", "ROUTE_ELECTRONICS", "ROUTE_FEA",
           "ROUTE_FLOW", "THERMAL_QUESTION", "V1_ANALYSES", "analysis_of", "choices_for",
           "coming_soon_note", "fea_hold_text", "mesh_as_answer", "mesh_as_of", "question_asked", "question_for", "read_purpose",
           "reading_for", "set_analysis_line", "solid_fea", "with_analysis"]
