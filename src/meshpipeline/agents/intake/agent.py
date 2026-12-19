# Responsibility: Run the intake conversation and produce a typed, approved job.
# Owns: system-prompt composition, the conversation turn, and the node's state patch.
# Boundaries: it establishes intent; it never meshes, and it never proceeds past an unconfirmed geometry scale.
# Collaborates with: agents/intake/approval.py, engine_selection.py and unit_clarification.py.

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import meshpipeline.settings.policy as polcfg
from meshpipeline.agents.intake import approval as ap
from meshpipeline.agents.intake import engine_selection as es
from meshpipeline.agents.intake import flow, measured_choice, refusal, turn
from meshpipeline.agents.intake import settings as icfg
from meshpipeline.agents.intake import vocabulary as _vocab
from meshpipeline.agents.intake.executor import (
    IntakeExecutionState,
    IntakeToolExecutor,
    fea_path,
)
from meshpipeline.agents.intake.loop_policy import IntakeLoopPolicy
from meshpipeline.agents.intake.validation import (
    _ALL_BOUNDARY_ROLES,
    _DIMENSIONALITY_VALUES,
    _MESH_FIDELITY_INPUT_VALUES,
    normalise_submission,  # noqa: F401
)

# The submit-validation if-forest lives in its own module; the tool SCHEMA below
# reuses its role/dimensionality vocab so the contract and the checks never drift.
from meshpipeline.contracts import model_inference as llm_router

logger = logging.getLogger(__name__)

from meshpipeline.agents.loop.diagnostics import sanitized as _sanitize_run_record  # noqa: E402
from meshpipeline.agents.loop.runner import run_agent_loop  # noqa: E402
from meshpipeline.agents.loop.tracing import TraceContext  # noqa: E402
from meshpipeline.contracts.agent_loop import (
    LoopExit as _LoopExit,
)
from meshpipeline.contracts.agent_loop import (
    LoopLimits as _LoopLimits,
)
from meshpipeline.trace.sink import PublicTraceSink  # noqa: E402


def _implemented_engine_names() -> list[str]:
    from meshpipeline.engines.registry import engine_names
    return engine_names()


_IMPLEMENTED_ENGINES = _implemented_engine_names()

# WHAT THE MODEL IS OFFERED. Display names only - the internal keys stay out of every enum,
# description and error message intake can see. `vocabulary.normalize_tool_args` converts back at
# the executor boundary, so validation and everything downstream still route on the keys.
_PURPOSE_CHOICES = list(_vocab.purpose_choices())
_INPUT_KIND_CHOICES = list(_vocab.input_kind_choices())
_ENGINE_CHOICES = list(_vocab.engine_choices())

# PipelineState is the inter-node contract (defined in graph.py). Imported under
# TYPE_CHECKING only - annotations are strings here, so this adds typing/IDE support
# without a runtime import (which would cycle: graph imports these node modules).
if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState


#: CHAT-llm13: WHAT THIS CONSOLE CAN ACT ON, as a fact in the intake loop's system text on every turn (the same facts the
#: plan step's writer is given, agents/intake/reply_writer CHAT-llm12, said for a loop that has tools)
APP_REACH = (
    "\n\n## WHAT THIS CONSOLE CAN ACT ON\n"
    "Only this console's work: the part they uploaded, its mesh plan and their requirements for it, and the meshes "
    "made from it. Your tools act on that work only - web_search looks up meshing references for this part (typical "
    "setups for its geometry and simulation) and nothing else. Nothing here connects to anything outside this "
    "console: it cannot look up or check anything else (the weather, the news, the time, their files or accounts), "
    "and you know nothing about those beyond what the conversation says.\n"
)


#: CHAT-llm13: THE LOOKUP THE CHAT MODEL CALLS ITSELF - what the delivered mesh is at a place (application/mesh_lookup:
#: the place index the mesh machine built), for a place named in words or a follow-up; read only
LOOK_UP_MESH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "look_up_mesh",
        "description": (
            "Look up the mesh at a place. After a run: what the DELIVERED mesh is there, measured - element sizes on "
            "and behind the faces, each quality measure's worst and typical value with its limit, what the plan put "
            "there, elements through the wall and round holes, the neighbouring faces; on a CFD mesh, the wall there - the "
            "surface face width, the first cell and first layer height, the layers counted, and y+ only where the run "
            "holds it. Before any run: what the PLAN "
            "for the next run puts there - the planned element size, the planned count through a wall and per quarter "
            "turn of a hole or fillet (say these as planned, never as built). Give the place as any of: faces (ids "
            "such as Face_12, Part_3_Face_2, or a body such as Part_3), body (a body's id or the name the user sees), "
            "a point in mm with a radius, a kind of place the plan made (hole, fillet, notch, wall, thin spot, band, "
            "corner), or worst_by a quality measure (scaled_jacobian, aspect_ratio, min_dihedral; after a run). With "
            "none of them it returns the thinnest walls and the tightest places. After a run, close_up: true also looks at a "
            "picture of the mesh at that place and says what it looks like there (rows, grading, how it follows the "
            "CAD's edges, anything that looks wrong) - for how the mesh looks there; it takes some seconds. Read only: "
            "it changes nothing."),
        "parameters": {
            "type": "object",
            "properties": {
                "faces": {"type": "array", "items": {"type": "string"},
                          "description": "Face or body ids, e.g. [\"Face_12\"] or [\"Part_3\"]."},
                "body": {"type": "string", "description": "A body by its id (Part_3) or the name the user sees."},
                "point_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
                             "description": "A place by where it is, in mm in the delivered mesh's frame."},
                "radius_mm": {"type": "number", "description": "How far round point_mm to look (default 2)."},
                "kind": {"type": "string", "description": "A kind of place the plan made: hole, fillet, notch, "
                                                          "wall, thin spot, band, corner, round, edge, area."},
                "worst_by": {"type": "string", "description": "A quality measure: the worst faces by it."},
                "n": {"type": "integer", "description": "How many places to return (default 3, at most 12)."},
                "close_up": {"type": "boolean", "description": "After a run: also look at a close-up picture of "
                                                               "the mesh at that place."},
                "all_zones": {"type": "boolean", "description": "Before a run, with faces: also every plan zone "
                                                                "reaching them (only when the user asks what else "
                                                                "sizes the place; the size there is the one given)."},
            },
            "additionalProperties": False,
        },
    },
}

#: CHAT-llm13: A CHANGE ASKED IN THE CHAT ON THE DELIVERED MESH goes the send-back way - the same new run the Changes
#: box's Send starts (api/v1/simulation.dispute_job), on the faces the message carries. Offered only on a turn after a
#: delivered run whose message carries picked faces; the model calls it when the words ask the mesh to change there,
#: never for a question (a question is answered, and starts nothing)
SEND_BACK_CHANGE_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "send_back_change",
        "description": (
            "Start the change the user asks for on the DELIVERED mesh, at the faces their message carries: a new run "
            "of the same part with their words as the change on those faces (the same as sending it from the result "
            "screen's Changes box). Call it only when their words ask the mesh to be different there (finer, "
            "coarser, a size, more layers, better quality, 'fix this'). Never for a question about the mesh, its "
            "numbers or why it is so - answer those in words; a question never starts a run. Their own words are "
            "sent as the change; the application writes the reply."),
        "parameters": {
            "type": "object",
            "properties": {
                "understood": {"type": "string",
                               "description": "What you understood they want changed there, in a few words."},
            },
            "required": ["understood"],
            "additionalProperties": False,
        },
    },
}

INTAKE_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web for reference examples and typical parameters for a "
                "specific geometry type and simulation domain. A search sub-agent "
                "retrieves and distills the results into a short answer. Use only "
                "after the user has established the simulation type (e.g. CFD, FEA, "
                "thermal) to look up representative configurations and sensible defaults."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "A specific question about the geometry type and simulation "
                            "scenario. E.g. 'typical domain sizing for rocket external "
                            "aerodynamics', 'centrifugal pump internal flow CFD setup', "
                            "'knee implant structural FEA mesh parameters'."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recommend_compatible_engines",
            "description": (
                "Compare the REGISTERED engines for the user's declared setup and get the admission "
                "catalog's own verdict for each. Call this ONLY when the user's latest message "
                "explicitly asked which engines are compatible, for a recommendation, or for "
                "alternatives. It is READ-ONLY: it selects no engine, writes nothing, and authorizes "
                "nothing. Report only the engines and reasons it returns - never add an engine, "
                "never invent a compatibility reason, never rank by your own knowledge. An "
                "incompatible candidate is just one row of the comparison, not a problem to solve. "
                "Even if exactly ONE engine is compatible it is NOT selected: say which are "
                "compatible, ask which the user wants, and STOP - in this turn you may not propose a "
                "selection, check admission, submit, or dispatch."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "purpose": {"type": "string", "enum": _PURPOSE_CHOICES,
                                "description": "The declared use case."},
                    "input_kind": {"type": "string", "enum": _INPUT_KIND_CHOICES,
                                   "description": "What the geometry represents."},
                    "dimensionality": {"type": "string", "enum": _DIMENSIONALITY_VALUES,
                                       "description": "2D or 3D, if the user declared it."},
                    "patches": {
                        "type": "array",
                        "description": "The boundary patches the user declared, EXACTLY as stated - "
                                       "compatibility can depend on patch count and roles.",
                        "items": {"type": "object", "properties": {
                            "name": {"type": "string"},
                            "type": {"type": "string", "enum": _ALL_BOUNDARY_ROLES}},
                            "required": ["name", "type"]},
                    },
                    "engine_params": {"type": "object",
                                      "description": "Declared engine params, if any were given."},
                },
                "required": ["purpose", "input_kind"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_engine_selection",
            "description": (
                "Settle the engine - the ONE way it is ever asked. Two uses: (1) the user NAMED or "
                "CHANGED the engine in their own words (e.g. 'use Gmsh', 'switch to cfMesh'): pass "
                "their words in user_named_verbatim and it is selected at once, with no question. "
                "(2) The user has named NO engine: propose the one you would use for THIS case, "
                "with a one-line `reason`. The application then asks them its own one-line "
                "question ('I'd mesh this with X: <reason>. OK, or do you use a different "
                "mesher?') and the turn ENDS there - you do not compose that reply, and you never "
                "ask the engine in your own words. An engine the user already confirmed is never "
                "proposed again. NEVER call this in a turn where you compared engines, to replace "
                "an engine the user chose, or to route around a refusal."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "engine": {"type": "string", "enum": _ENGINE_CHOICES,
                               "description": ("The engine the user named, or - when they named "
                                               "none - the one you would use for this case.")},
                    "reason": {
                        "type": "string",
                        "description": (
                            "Only when the user named no engine: ONE short line, in plain words, "
                            "on why this engine suits THIS part - e.g. 'it fits the mesh to the "
                            "nozzle's curved walls and grows thin layers along them'. No other "
                            "engine's name, no question, no jargon the user did not use."),
                    },
                    "user_named_verbatim": {
                        "type": "string",
                        "description": (
                            "The user's OWN words that ask for this engine, quoted exactly from "
                            "their latest message - by its name ('use snappyHexMesh') or by what they "
                            "want from it ('polyhedral cells at the wall', 'keep it all gmsh', "
                            "'whatever is fastest'): you read what they mean. Supply this whenever "
                            "their words chose it - the application then selects it directly instead "
                            "of asking them to confirm what they just said. A plain yes is not a "
                            "choice of an engine (it answers the question asked). Leave it out if "
                            "their words did not ask for an engine; never invent or paraphrase it."),
                    },
                },
                "required": ["engine"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "confirm_engine_selection",
            "description": (
                "Record the user's confirmation of the proposed engine, given after they saw the "
                "application's engine question ('I'd mesh this with X ... OK?'). A plain 'yes', "
                "'ok', 'sure', 'go with that' or 'your call' answers that question and confirms X "
                "- the application reads it itself, so this call is then simply accepted. "
                "Otherwise quote their words "
                "exactly: the application checks the quote against their actual message and "
                "refuses words they did not write. If they answered with a different engine, call "
                "propose_engine_selection for that engine instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "user_agreed_verbatim": {
                        "type": "string",
                        "description": ("The user's exact words confirming the engine. If you cannot "
                                        "quote them from their latest message, they did not confirm."),
                    },
                },
                "required": ["user_agreed_verbatim"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "preview_selected_admission",
            "description": (
                "DETERMINISTICALLY check whether the user's CONFIRMED engine can mesh their DECLARED "
                "setup, decided by the engine admission catalog - NOT your own judgement. Requires an "
                "engine the user has explicitly selected AND confirmed; an engine that was merely "
                "recommended, proposed, or assumed will be refused. Pass EVERY value the user has "
                "declared (purpose, input_kind, and also dimensionality, patches and engine_params "
                "when known) - declaring patches is essential because some impossibilities depend on "
                "patch count/roles. You MUST call this before telling the user their setup is "
                "impossible, and before submit_requirements, which accepts ONLY the token this "
                "returns for the EXACT payload previewed. If the verdict is 'impossible' the result "
                "says why and what would pass, and NOTHING was recorded: a value that was your own "
                "(a patch the user never named, a role you assigned) you repair and check again in "
                "the same turn; a value the USER declared you keep - put the finding to them with "
                "the one revision that would pass, and ask. Never add an engine suggestion. NEVER "
                "silently drop, merge, rename or re-role a patch the user declared to make it fit."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "selected_engine": {"type": "string", "enum": _ENGINE_CHOICES,
                                        "description": "The engine the user confirmed."},
                    "purpose": {"type": "string", "enum": _PURPOSE_CHOICES,
                                "description": "The declared use case."},
                    "input_kind": {"type": "string", "enum": _INPUT_KIND_CHOICES,
                                   "description": "What the geometry represents."},
                    "input_kind_user_words": {
                        "type": "string",
                        "description": (
                            "Only when input_kind differs from the one the user confirmed on the geometry "
                            "stage BECAUSE THE USER CORRECTED IT in the chat after the stage: their words "
                            "saying so, copied exactly from that message. Leave it out otherwise; never "
                            "invent or paraphrase it."),
                    },
                    "dimensionality": {"type": "string", "enum": _DIMENSIONALITY_VALUES,
                                       "description": "2D or 3D, if the user declared it."},
                    "patches": {
                        "type": "array",
                        "description": "The boundary patches the user declared, EXACTLY as stated - "
                                       "every separately named patch, none merged or dropped.",
                        "items": {"type": "object", "properties": {
                            "name": {"type": "string"},
                            "type": {"type": "string", "enum": _ALL_BOUNDARY_ROLES}},
                            "required": ["name", "type"]},
                    },
                    "engine_params": {"type": "object",
                                      "description": "The chosen engine's declared params, if known."},
                },
                "required": ["selected_engine", "purpose", "input_kind"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_requirements",
            "description": (
                "Call this when all required information has been gathered and you are ready "
                "to submit the simulation requirements. This signals completion of the intake "
                "conversation and triggers mesh generation. "
                "All domain-specific parameters the user stated (flow conditions, load cases, material "
                "properties, etc.) must be captured inside request_txt - do not submit until the user has "
                "confirmed every parameter you intend to include."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {
                        "type": "string",
                        "description": "2-5 word plain-English label for the geometry and task, e.g. 'aircraft external aerodynamics', 'elbow internal flow'. DESCRIPTIVE only - it becomes the reviewer's task context and the run's corpus label; nothing routes on it.",
                    },
                    "request_txt": {
                        "type": "string",
                        "description": (
                            "Complete natural language summary of all user requirements. "
                            "Must include: geometry description, simulation type and purpose, "
                            "all domain-specific parameters confirmed by the user (e.g. flow "
                            "conditions, loads, material constraints), mesh density target, "
                            "domain sizing constraints, geometry problem areas, and patch/boundary "
                            "requirements. 4-10 sentences. "
                            "Every quantitative requirement you record MUST be unambiguous (admit a "
                            "single interpretation) and be worded IDENTICALLY here and in "
                            "review_brief_txt, so the builder and the reviewer cannot read it "
                            "differently. If the user did NOT specify a given parameter, do NOT "
                            "invent a value - state plainly that it is unspecified and left to the "
                            "builder's engineering discretion. (This applies per simulation type: "
                            "for external-flow it is most often the far-field domain extent - avoid "
                            "vague phrasings such as 'N body-lengths in all directions'; for "
                            "internal-flow, biomedical, or structural cases it applies to whatever "
                            "parameters the user left open.) "
                            "CRITICAL: treat 'standard', 'typical', 'normal', or 'at your discretion' "
                            "as UNSPECIFIED - do NOT substitute a textbook figure (e.g. '100 chord "
                            "lengths', '50 diameters', '20 body-lengths'). The builder uses its own "
                            "sound default; your job is only to record explicit user-given values, "
                            "not to invent acceptance thresholds the builder never agreed to. "
                            "If the user leaves a parameter unspecified but gave OTHER values that "
                            "bound or imply it, say so explicitly instead of inventing a number "
                            "(e.g. 'first-layer thickness unspecified - size it for a y+ estimate of about 50 at the "
                            "stated 70 m/s and sea-level air') - the builder then computes it."
                        ),
                    },
                    "review_brief_txt": {
                        "type": "string",
                        "description": (
                            "Qualitative acceptance criteria for the mesh reviewer. "
                            "Must include: expected domain/region sizing, required patch structure, "
                            "near-wall or near-surface cell quality targets, surface integrity "
                            "requirements, transition smoothness, and any "
                            "case-specific quality criteria from the conversation. 5-10 sentences. "
                            "Do NOT include a cell-count target or budget - mesh size is gated by "
                            "the executor for compute feasibility, not judged by the reviewer. "
                            "Word every quantitative criterion IDENTICALLY to request_txt (same "
                            "single interpretation). Wherever the user left a parameter to the "
                            "builder's engineering discretion, instruct the reviewer to ACCEPT any "
                            "sound choice (sanity only - e.g. for external flow a far-field that "
                            "comfortably encloses the body and is not clipped) rather than fail for "
                            "a specific figure the user never required."
                        ),
                    },
                    "patches": {
                        "type": "array",
                        "description": (
                            "Structured list of boundary patches the user wants the mesh to expose, captured "
                            "verbatim from the conversation. The downstream pipeline enforces this list "
                            "exactly - patch names AND types must match what is produced. Use the names the "
                            "user actually said (e.g. 'airfoil', 'fuselage', 'inlet1') - do NOT translate or "
                            "normalise them. Each patch entry needs a name and a ROLE from the "
                            "chosen engine's vocabulary (validated mechanically against that engine)."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "description": "Patch name exactly as the user named it (or as inferred from their description if they didn't name it explicitly).",
                                },
                                "type": {
                                    "type": "string",
                                    "enum": _ALL_BOUNDARY_ROLES,
                                    "description": (
                                        "Boundary ROLE in the declared PURPOSE's vocabulary (roles belong "
                                        "to the workflow, not to any engine) - flow purposes "
                                        "(external/internal CFD): 'wall' for solid surfaces, "
                                        "'inlet'/'outlet' for explicit flow boundaries, 'farfield' for a "
                                        "single combined freestream patch, 'symmetry' for symmetry planes, "
                                        "'empty' for the front/back faces of a true 2D case. Structural: "
                                        "'fixed' for constrained faces, 'load' where forces act, "
                                        "'contact', 'free'. Only the declared purpose's roles are accepted."
                                    ),
                                },
                            },
                            "required": ["name", "type"],
                            "additionalProperties": True,
                        },
                    },
                    "port_details_note": {
                        "type": "string",
                        "description": (
                            "INTERNAL FLOW ONLY, and only when the user stated them: each "
                            "inlet/outlet patch entry may also carry the user's OWN dimensions "
                            "and hints as extra fields on the patch object - 'diameter_mm' (a "
                            "circular bore diameter - the pipe's bore, NEVER the radial gap; "
                            "for an ANNULAR opening add 'inner_diameter_mm', the centre body's "
                            "diameter, and state both as given - never compute the ring's area "
                            "yourself), OR 'area_mm2', "
                            "OR 'width_mm' plus 'height_mm' (rectangular); 'near_mm' as [x, y, z] in the "
                            "geometry's millimetre coordinates when the user located the port; "
                            "'interchangeable_with' as a list of other port names ONLY when the "
                            "user explicitly confirmed those same-size ports carry no distinct "
                            "streams. Capture verbatim from the conversation - NEVER invent a "
                            "dimension, location or interchangeability the user did not state. "
                            "Set this field to 'captured' when any port carries details, else "
                            "omit it."
                        ),
                    },
                    "requested_extents": {
                        "type": "object",
                        "description": (
                            "EXTERNAL FLOW ONLY, and only when the user stated far-field "
                            "margins in body/reference lengths (e.g. '5 lengths upstream, 8 "
                            "downstream'): capture them VERBATIM as numbers per direction. "
                            "Never invent margins the user did not state."
                        ),
                        "properties": {
                            "upstream": {"type": "number"},
                            "downstream": {"type": "number"},
                            "lateral": {"type": "number"},
                            "vertical": {"type": "number"},
                        },
                    },
                    "flow_axis": {
                        "type": "string",
                        "enum": ["+x", "-x", "+y", "-y", "+z", "-z"],
                        "description": (
                            "EXTERNAL FLOW: the direction the flow travels, as the user stated "
                            "it (e.g. 'flow is along +Y' -> '+y'). REQUIRED whenever "
                            "requested_extents is captured - upstream/downstream are "
                            "meaningless without it. Never guess it from the geometry."
                        ),
                    },
                    "reference_length_m": {
                        "type": "number",
                        "description": (
                            "The reference length IN METRES the user's extents multiply (their "
                            "stated chord/body length - convert their unit to metres). Required "
                            "whenever requested_extents is given. Never invent it."
                        ),
                    },
                    "repair_goal": {
                        "type": "string",
                        "enum": ["meshing", "standalone", "off"],
                        "description": (
                            "WHAT HAPPENS TO THE CAD: 'meshing' (default - check the CAD, repair "
                            "what it can, then mesh), 'standalone' (the user only wants the CAD "
                            "fixed - e.g. 'just fix my STEP', 'repair the file, no mesh' - the run "
                            "delivers the repaired STEP and meshes nothing), 'off' (the user wants "
                            "no repair at all - e.g. 'mesh only', 'don't touch my geometry'). Carry "
                            "the geometry check's choice (its declaration's 'Repair:' sentence) "
                            "unless the user said otherwise in the chat afterwards; omit it for "
                            "the default."
                        ),
                    },
                    "requirements_strict": {
                        "type": "boolean",
                        "description": (
                            "true ONLY if the user explicitly said requirements must be met "
                            "exactly (no near-miss deliveries). Default false: a measured "
                            "NEAR-miss on a stated requirement is delivered with the miss "
                            "stated plainly, rather than refused."
                        ),
                    },
                    "mesh_engine": {
                        "type": "string",
                        "enum": _ENGINE_CHOICES,
                        "description": (
                            "The engine that builds the mesh - a DIRECT USER INPUT, never "
                            "an inferred output. Either the user named their toolchain "
                            "(authoritative - do not second-guess it from the geometry), or "
                            "they named none and you proposed one through "
                            "propose_engine_selection and THEY CONFIRMED it. There is no "
                            "'auto': every submission carries a user-confirmed engine."
                        ),
                    },
                    "engine_source": {
                        "type": "string",
                        "enum": ["user_direct", "suggested_confirmed"],
                        "description": (
                            "Provenance of mesh_engine: 'user_direct' = the user named "
                            "their engine/toolchain themselves; 'suggested_confirmed' = "
                            "you proposed it through the application's one engine question "
                            "and the user agreed."
                        ),
                    },
                    "dimensionality": {
                        "type": "string",
                        "enum": _DIMENSIONALITY_VALUES,
                        "description": (
                            "Geometric dimensionality of the simulation: "
                            "'2D' - true 2D problem (e.g. NACA airfoil cross-section, fully developed flow); "
                            "the mesh will be a single layer of cells with front/back faces marked 'empty' "
                            "and simpleFoam will skip the spanwise dimension. "
                            "'3D' - fully three-dimensional case (default; a thin slab meshed in "
                            "full 3D with symmetry patches is declared '3D', not 2D)."
                        ),
                    },
                    "purpose": {
                        "type": "string",
                        "enum": _PURPOSE_CHOICES,
                        "description": (
                            "The user's declared USE CASE for the mesh - what they will DO with it, "
                            "derived from the analysis type they described: 'structural' (FEA - stress, "
                            "modal), 'external_cfd' (flow AROUND a body in a far-field), 'internal_cfd' "
                            "(flow THROUGH a cavity/duct), 'conjugate_heat_transfer' (coupled fluid + "
                            "solid heat transfer - a multi-region CHT case: fluid plus one or more solids "
                            "meshed together with fluid-solid interfaces). This drives the boundary-role "
                            "vocabulary and the (engine × purpose × geometry) compatibility gate. A USER "
                            "declaration - never inferred from the geometry or filename."
                        ),
                    },
                    "input_kind": {
                        "type": "string",
                        "enum": _INPUT_KIND_CHOICES,
                        "description": (
                            "What the submitted geometry REPRESENTS (ask the user; never infer from the "
                            "filename): 'solid-body' - a CAD solid of the physical part (mesh its interior "
                            "for structural); 'fluid-domain' - a CAD solid of the FLUID region itself, e.g. "
                            "the wetted volume or a body already subtracted from a box (mesh it directly for "
                            "CFD); 'body-surface' - the body's surface, to wrap with a fluid domain or fill "
                            "as a cavity (the usual external/internal CFD input); 'solid-assembly' - a "
                            "multi-solid CAD assembly, one closed solid per region (fluid + each solid), for "
                            "a multi-region case such as conjugate heat transfer; 'planar-domain' - a FLAT "
                            "face/sheet body for 2D plane-stress/strain FEA (boundary conditions on its "
                            "edges). Which engines can consume "
                            "which kind is DECLARED per engine (capabilities) and enforced at submit - the "
                            "engine must be able to produce the purpose's mesh from THIS geometry kind."
                        ),
                    },
                    "engine_params": {
                        "type": "object",
                        "description": (
                            "The chosen engine's OWN declared parameters - keys and "
                            "allowed values come from that engine's spec (the native "
                            "questions listed for it in the ENGINE FIRST block). Many "
                            "engines declare none: pass {}. Do NOT put topology here - "
                            "internal-vs-external follows from the purpose and is derived "
                            "automatically. Validated MECHANICALLY against the submitted "
                            "mesh_engine: unknown keys, missing required params, or "
                            "out-of-enum values are rejected and you must re-ask. Answers "
                            "given for a previously-considered engine do NOT carry over - "
                            "re-confirm after any engine switch."
                        ),
                    },
                    "mesh_fidelity": {
                        "type": "string",
                        "enum": _MESH_FIDELITY_INPUT_VALUES,
                        "description": (
                            "OPTIONAL. The user's mesh DETAIL preference, if they expressed one: "
                            "'draft' (fast, coarse - geometry checks, boundary setup, early "
                            "iteration), 'standard' (the balanced default), or 'max' (the highest "
                            "bounded detail the engine supports). "
                            "DO NOT ASK for this - never spend a turn obtaining a tier, and never "
                            "hold up a submission for it. OMIT the field entirely when the user has "
                            "expressed no speed/detail preference; the system then applies Standard "
                            "as its own default and says so in the confirmation summary. "
                            "Record a tier ONLY when the user selects one or clearly states an "
                            "equivalent preference: 'make it quick'/'rough pass' -> draft; 'use the "
                            "standard tier' -> standard; 'high fidelity'/'high detail'/'high "
                            "quality'/'maximum detail'/'prioritize detail'/'production-quality "
                            "detail' -> max. There are exactly three tiers: draft, standard, max. "
                            "It is a QUALITATIVE preference, never a cell count: never ask the user "
                            "for target cells, maximum cells, element counts or refinement levels."
                        ),
                    },
                    "user_note_quotes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "OPTIONAL. For every message in which the user themselves stated a "
                            "specific requirement for this simulation or its mesh (a region to "
                            "refine, a layer count, an element type, a solver, a pasted spec, a "
                            "support or load, the outputs they want), a short quote copied EXACTLY "
                            "from that message. The application keeps each whole message word for "
                            "word as the user's notes and refuses quotes they did not write - never "
                            "paraphrase. Their answer to the application's notes question is kept "
                            "without a quote. Omit when they stated nothing specific."),
                    },
                    "preview_token": {
                        "type": "string",
                        "description": (
                            "The token returned by a SUCCESSFUL single-engine preview_admission of "
                            "the EXACT payload you are submitting (same engine, purpose, input_kind, "
                            "dimensionality, patches, engine_params). Submission is IMPOSSIBLE "
                            "without it; a token for a different payload, from recommendation "
                            "exploration, or from before the user's latest message is rejected."
                        ),
                    },
                },
                "required": ["domain", "request_txt", "review_brief_txt", "patches", "dimensionality", "purpose", "input_kind", "mesh_engine", "engine_source", "engine_params", "preview_token"],
            },
        },
    },
    LOOK_UP_MESH_TOOL,
]


def _confirmation_block(state: dict) -> str:
    _patches = ", ".join(
        f"{p.get('name')}({p.get('type')})" for p in (state.get("intake_patches") or [])
    ) or "(none)"
    return (
        "\n\n## CONFIRMATION TURN - the requirements below are ALREADY SUBMITTED\n"
        "You asked the user whether to proceed. Their latest message is the answer.\n\n"
        f"  engine:         {state.get('engine') or '(unset)'}\n"
        f"  engine_params:  {json.dumps(state.get('engine_params') or {})}\n"
        f"  purpose:        {state.get('purpose') or '(unset)'}\n"
        f"  input_kind:     {state.get('input_kind') or '(unset)'}\n"
        f"  dimensionality: {state.get('dimensionality') or '(unset)'}\n"
        f"  patches:        {_patches}\n"
        f"  request_txt:    {state.get('request_txt') or '(unset)'}\n\n"
        "THIS TURN STARTS NOTHING, and no message does: only the Proceed button on the card\n"
        "starts the run. A go typed in words is answered with one line: press Proceed on the card.\n"
        "Decide from the WHOLE conversation:\n"
        "- They ASK a question about the summary or their own solver set-up (how big, which\n"
        "  element type, which parts to bond, what units) → answer it from the summary and the\n"
        "  FACTS section, and submit NOTHING: the card they are looking at still stands, and\n"
        "  its Proceed starts the run. Never ask them to confirm it again.\n"
        "- They changed anything (a number, the engine, a patch, the domain size, the\n"
        "  dimensionality) → apply it, re-run preview_selected_admission on the FULL updated\n"
        "  payload, and call submit_requirements again. The application will show them a new\n"
        "  summary with what changed; you do not write it.\n"
        "- They changed the ENGINE → that is a new selection: call propose_engine_selection.\n"
        "- They refuse or hesitate → answer them.\n"
        "- It reads to you like pure agreement with no change → the application could not be\n"
        "  certain it was consent. Do not argue and do not announce progress: re-run\n"
        "  preview_selected_admission on the UNCHANGED payload and call submit_requirements\n"
        "  again, so the user gets a fresh summary to approve.\n"
        "- You are unsure what they meant → ask. Never guess.\n"
        "You cannot start the mesh yourself and must never claim it has started or will\n"
        "start.\n"
        "Do NOT re-ask for information already settled above."
    )


def _submit_fields() -> tuple[str, ...]:
    """submit_requirements' own argument names, less the single-use preview token - read off the
    tool definition, so the rerun context can never fall behind an argument the tool gains."""
    for tool in INTAKE_TOOLS:
        fn = tool.get("function") or {}
        if fn.get("name") == "submit_requirements":
            return tuple(k for k in fn["parameters"]["properties"] if k != "preview_token")
    return ()


#: where each submit_requirements argument lives on the session, for a run whose approval
#: record is gone. Only these survive there; the rest (engine_source, the typed far-field
#: request, strictness, ...) were only ever on the approval record.
_SESSION_COLUMN_OF = {
    "domain": "domain", "request_txt": "request_txt", "review_brief_txt": "review_brief_txt",
    "patches": "intake_patches", "dimensionality": "dimensionality", "purpose": "purpose",
    "input_kind": "input_kind", "mesh_engine": "engine", "engine_params": "engine_params",
    "mesh_fidelity": "requested_mesh_fidelity",
}


def _approved_last_time(state: Mapping[str, Any]) -> tuple[dict, bool]:
    """What the previous run was approved with, as submit_requirements arguments, and whether
    that is the approval record itself.

    The dispatched approval snapshot's payload IS the exact argument set the approval authority
    ran - request and review brief, engine provenance, the typed far-field request and its
    strictness included - so 'the same again' can be re-submitted from it without the model
    having to recreate anything. The session columns are only a fallback, and an incomplete one:
    request_txt is cleared from them at dispatch (approval.py disarms consent that way) and the
    typed values were never stored there."""
    fields = _submit_fields()
    approval = (state.get("intake_gate") or {}).get("approval") or {}
    if approval.get("job_id") and approval.get("payload"):
        payload = dict(approval.get("payload") or {})
        return {k: payload[k] for k in fields if k in payload}, True
    recorded = {}
    for arg, column in _SESSION_COLUMN_OF.items():
        value = state.get(column)
        if value not in (None, "", [], {}):
            recorded[arg] = value
    return recorded, False


def _mark_of_turn(state: Mapping[str, Any], last_user: Mapping[str, Any]) -> dict | None:
    """CHAT-llm13: the mark on the delivered mesh the newest message was made at (VER-mark1: a note with its mark, the
    same words as the message), or None."""
    words = str((last_user or {}).get("content") or "").strip()
    if not words:
        return None
    for note in reversed(list(state.get("user_notes") or [])):
        if isinstance(note, Mapping) and isinstance(note.get("mark"), Mapping)                 and str(note.get("text") or "").strip() == words:
            return dict(note["mark"])
    return None


def _previous_run_block(state: Mapping[str, Any]) -> str:
    """THE TURN AFTER A RUN HAS ENDED. This conversation already produced a run on this geometry
    and the user is back for another one - the same again, or with a change. The block tells the
    model how the last run ended and what it was approved with, so every question it asks can
    carry 'the same as last time' as the proposal. It records nothing: a new run dispatches only
    after a fresh submit_requirements and a fresh approval, exactly like the first."""
    prev = state.get("previous_run") or {}
    last, from_record = _approved_last_time(state)
    ended = str(prev.get("status") or "").strip()
    outcome = str(prev.get("outcome") or "").strip()
    outcome_lines = ("\n".join("  " + ln for ln in outcome.splitlines() if ln.strip())
                     if outcome else "  (no verdict text is on record for it)")
    if from_record:
        provenance = (
            "That run was approved with these submit_requirements arguments - the approval record\n"
            "itself, every argument it ran with except the single-use preview_token. An argument\n"
            "that is absent was not given, and stays absent for the same again:\n")
    else:
        missing = [k for k in _submit_fields() if k not in last]
        provenance = (
            "No approval record survives for that run, so these are the conversation's last\n"
            "recorded requirements, and they are INCOMPLETE - not on record: "
            f"{', '.join(missing) or '(nothing)'}.\n"
            "Establish each missing value that applies from the conversation before submitting;\n"
            "never invent one:\n")
    from meshpipeline.agents.intake import chat_facts
    delivered = ended == "succeeded"
    return (
        "\n\n## THE LAST RUN - it has ENDED; answer questions about it from this\n"
        f"This conversation already approved a run (job {prev.get('job_id') or 'unknown'}), "
        f"and it ended: {ended or 'the record of it is gone'}."
        + (" Its mesh WAS GENERATED and delivered: never say it has not been generated yet."
           if delivered else "")
        + (f" Engine that built it: {prev.get('engine')}." if prev.get("engine") else "")
        + f" {chat_facts.size_fact(state) if delivered else ''}".rstrip()
        + "\nThe user was told:\n"
        f"{outcome_lines}\n\n"
        "A QUESTION about that run (how it turned out, whether anything needs attention before the\n"
        "solver, its size, its files, its quality figures) is ANSWERED from the lines above, in\n"
        "plain words, naming each figure past its limit - and nothing else happens: no question, no\n"
        "new summary, no submit_requirements. Only when the user asks for another run does the part\n"
        "below apply.\n\n"
        "## ANOTHER RUN ON THE SAME GEOMETRY\n"
        f"{provenance}"
        f"{json.dumps(last, indent=2, ensure_ascii=False, default=str)}\n\n"
        "The uploaded geometry and its confirmed unit are unchanged; never ask about them again.\n"
        "NOTHING above is recorded for the new run - it is your proposal, and the user's latest\n"
        "message says what they want. Decide from it:\n"
        "- The same again ('run it again', 'same as last time', a bare yes) → re-run\n"
        "  preview_selected_admission on the payload above and call submit_requirements with\n"
        "  EVERY argument above exactly as it is, plus the new preview_token. The application\n"
        "  shows the summary and takes a fresh approval; you do not write the summary.\n"
        "- A change (a number, a patch, the fluid, the domain size, the mesh detail) → apply it\n"
        "  to the arguments above and keep every other one as it is (request_txt and\n"
        "  review_brief_txt must both state the change, worded identically), re-run\n"
        "  preview_selected_admission on the FULL updated payload, and call submit_requirements.\n"
        "- A different ENGINE → that is a new selection: call propose_engine_selection.\n"
        "- The verdict above ends with an OFFER ('Reply \"use ...\"') and the user takes it → the\n"
        "  offer IS the change and nothing else moves: an offered engine is a new selection of\n"
        "  that engine (propose_engine_selection, quoting their words); an offered setting\n"
        "  (fewer layers) is a change like any other. Never re-ask what the offer settled.\n"
        "- The verdict above blames the request itself → say in one line what it needs, propose\n"
        "  the specific change that addresses it, and ask whether to go with that.\n"
        "- You cannot tell what they want → ask ONE question whose proposal is the same settings\n"
        "  again.\n"
        "If a tool answers that the engine selection is no longer confirmed, propose it again\n"
        "and let the user confirm it in their next message.\n"
        "You cannot start the mesh yourself and must never claim it has started or will start.\n"
        "Do NOT re-ask for information already settled above."
    )


#: CHAT-llm13 (dev, 11 Dec, db73348c: a chip on "what's the element size on this face?" after delivery was answered
#: "Which face do you mean? Click it on the model"): THE PICK IS PART OF WHAT THE USER SAID. The faces or bodies a
#: message carries are named in brackets after its words, in the model's own copy of the turn - "this face" and
#: "here" then point at them - and on the newest turn after a run, where that place's measured numbers are
PICKED_LINE = "[Picked on the model with this message: {picks}.]"
PICKED_NUMBERS = (" [Their measured numbers on the delivered mesh are in the system text under "
                  "at_the_place_they_picked: \"this face\", \"here\" and \"this hole\" mean these.]")


def _picks_named(m: Mapping) -> str:
    out = []
    for f in m.get("faces") or ():
        if isinstance(f, Mapping) and f.get("id"):
            label, fid = str(f.get("label") or "").strip(), str(f["id"])
            out.append(f"{label} ({fid})" if label and fid not in label else (label or fid))
        elif isinstance(f, str) and f:
            out.append(f)
    return "; ".join(out[:20])


def _build_llm_messages(system: str, state_messages: list, *, place_held: bool = False) -> list[dict]:
    """The model's messages: the system text, then the conversation's user and assistant turns as said - a user turn
    with picks names them after its words (PICKED_LINE); `place_held`: the newest user turn's place has its numbers in
    the system text (a turn after a run)."""
    messages: list[dict] = [{"role": "system", "content": system}]
    users = [i for i, m in enumerate(state_messages) if isinstance(m, dict) and m.get("role") == "user"]
    newest = users[-1] if users else -1
    for i, m in enumerate(state_messages):
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            text = str(m.get("content", ""))
            picks = _picks_named(m) if m.get("role") == "user" else ""
            if picks:
                text = (text.rstrip() + "\n" if text.strip() else "") + PICKED_LINE.format(picks=picks)
                if place_held and i == newest:
                    text += PICKED_NUMBERS
            messages.append({"role": m["role"], "content": text})
    return messages


# THE USER'S PICTURES (NOTE-16). The newest user turn's pictures (at most MAX_TURN_PICTURES, already downscaled by
# the store) reach the model as content parts - only when the intake route declares vision. Without it the turn says,
# in brackets after the user's words, that a picture came and the model cannot see it, and the reply says so in one
# line. Older turns name their pictures in a bracket line: the model knows they exist, never sees them again. The
# data URLs are built here, at call time, from the stored file; nothing that is kept (the transcript) holds them.
MAX_TURN_PICTURES = 4
NO_VISION_LINE = "I could not look at the picture here; it is kept with your notes."


def _pictures_of(m: Any) -> list[dict]:
    return [a for a in (m.get("attachments") or ()) if isinstance(a, dict) and a.get("kind") == "image"
            and a.get("id")] if isinstance(m, dict) else []


def _intake_sees_pictures() -> bool:
    from meshpipeline.agents.intake.settings import INTAKE_ROUTE
    from meshpipeline.contracts.model_routing import Capability
    return Capability.MULTIMODAL in INTAKE_ROUTE.required_capabilities


def _with_pictures(llm_messages: list[dict], state_messages: list, *, vision: bool,
                   load: Callable[[dict], str | None]) -> list[dict]:
    """`llm_messages` with the user's pictures placed (see above). `load(row)` gives a picture's data URL, or None
    when it cannot be read now (it is then only named). Pure but for `load`; the list is a new one."""
    from meshpipeline.agents.intake.turn import SYNTHETIC_NUDGES

    users = [m for m in state_messages if isinstance(m, dict) and m.get("role") == "user" and not m.get("_synthetic")]
    if not any(_pictures_of(m) for m in users):
        return llm_messages
    newest = users[-1] if users else None
    out = [dict(m) for m in llm_messages]
    real = [i for i, m in enumerate(out) if m.get("role") == "user" and not m.get("_synthetic")
            and m.get("content") not in SYNTHETIC_NUDGES]
    # the llm user turns are the state's user turns in order (nudges, appended by the application, are skipped)
    for i, m in zip(real, users, strict=False):
        pics = _pictures_of(m)
        if not pics:
            continue
        names = ", ".join(str(p.get("name") or "picture") for p in pics)
        words = str(out[i].get("content") or "")
        if m is not newest:
            out[i]["content"] = (words + "\n" if words else "") + f"[the user attached a picture earlier: {names}]"
            continue
        if not vision:
            out[i]["content"] = (words + "\n" if words else "") + (
                f"[the user attached a picture: {names}. You cannot see pictures here; the application tells "
                f"the user so. A number they want applied must be typed.]")
            continue
        urls = [u for u in (load(p) for p in pics[:MAX_TURN_PICTURES]) if u]
        parts: list[dict] = [{"type": "text", "text": words or f"(a picture: {names})"}]
        parts += [{"type": "image_url", "image_url": {"url": u}} for u in urls]
        out[i]["content"] = parts if urls else words + f"\n[the user attached a picture that could not be read now: {names}]"
    return out


def _with_part_views(llm_messages: list[dict], views: list[str], *, caption: str = "") -> list[dict]:
    """CHAT-llm9 / llm10: `llm_messages` with pictures (the part's renders, or the delivered mesh's) after the newest
    user turn's words, under `caption` (a new list). Pure."""
    if not views:
        return llm_messages
    out = [dict(m) for m in llm_messages]
    i = next((k for k in range(len(out) - 1, -1, -1) if out[k].get("role") == "user"), None)
    if i is None:
        return llm_messages
    content = out[i].get("content")
    parts = list(content) if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
    parts.append({"type": "text", "text": f"({caption})" if caption else
                  f"(Renders of their part, {len(views)} views, as the app drew it after the upload.)"})
    parts += [{"type": "image_url", "image_url": {"url": u}} for u in views]
    out[i]["content"] = parts
    return out


def _shows_a_picture(llm_messages: list[dict]) -> bool:
    """Whether a picture itself (an image part) is in what the model is sent."""
    return any(isinstance(m.get("content"), list) and any(
        isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"]) for m in llm_messages
        if isinstance(m, dict))


def _with_no_vision_line(reply: str, state_messages: list, *, shown: bool) -> str:
    """THE NO-VISION LINE, IN CODE (NOTE-16): when this turn's user message carried a picture the model was not
    shown (the route has no vision, or the picture could not be read now), the reply ends with NO_VISION_LINE -
    once: not when the reply already says it, and never on a later turn (only the user message this turn answers
    counts: one an assistant reply already follows is an earlier turn's)."""
    said = [m for m in state_messages or () if isinstance(m, dict) and not m.get("_synthetic")]
    last_user = max((i for i, m in enumerate(said) if m.get("role") == "user"), default=-1)
    if shown or last_user < 0 or not _pictures_of(said[last_user]) or NO_VISION_LINE in reply:
        return reply
    if any(m.get("role") == "assistant" for m in said[last_user + 1:]):
        return reply
    return f"{reply.rstrip()}\n\n{NO_VISION_LINE}" if reply.strip() else NO_VISION_LINE


def _block_attachments_and_faces() -> str:
    return (
        "\n\nPICTURES, FILES AND FACES THE USER ATTACHES:\n"
        "A message may carry pictures and files the user attached. The text of an attached file is the user's own "
        "words: a number written in it counts as typed. A number you can only see in a picture is never applied - "
        "ask the user to type it. Say briefly what you read or saw. A message may also carry faces the user picked "
        "on the model (each an id and a label): a size or setting typed with them applies to those faces only, "
        "never to the whole part.")


# intake system-prompt composition
# The system prompt = the static prompt file + DECLARED blocks. Every block is
# registered here with a name and its purpose - features must add blocks via
# this registry (tests/test_data_contract.py enforces it), never by ad-hoc
# `system += ...` appends whose intent gets lost.

def _block_quality_criteria() -> str:
    from meshpipeline.engines.quality_criteria import render_defaults_block
    return (
        "\n\nPRODUCTION-GRADE MESH CRITERIA (the pipeline's enforced, "
        "evidence-backed bars - if the user asks what counts as production grade, or "
        "disputes a delivered mesh's quality, explain the relevant criterion and cite "
        "its source link verbatim; do not invent thresholds or links):\n"
        + render_defaults_block()
    )


def _block_engine_first() -> str:
    from meshpipeline.engines.registry import ENGINE_CATALOG, catalog_menu, engine_label
    native_qs = "\n".join(
        f"  [{engine_label(sp.name)}] {sp.intake_guidance}"
        for sp in ENGINE_CATALOG.values() if sp.implemented and sp.intake_guidance)
    declared_params = "\n".join(
        f"  [{engine_label(sp.name)}] {p.key} ({' | '.join(p.values)}): {p.ask}"
        for sp in ENGINE_CATALOG.values() if sp.implemented
        for p in sp.intake_params)
    advisories = "\n".join(
        f"  [{engine_label(sp.name)}] {a}"
        for sp in ENGINE_CATALOG.values() if sp.implemented
        for a in sp.intake_advisories)
    return (
        "\n\nENGINE FIRST - QUESTION-ORDER POLICY (this is the single authority for how the engine "
        "is settled; it overrides any general ordering hint elsewhere in the prompt):\n"
        "  1. The engine is a DIRECT USER INPUT, never inferred and never inferred FROM (do not "
        "     read the engineering purpose off the engine name - a mesher's name does not imply a use case).\n"
        "  2. If the user has ALREADY named an engine (in their message or earlier in the chat), "
        "     that answer is AUTHORITATIVE: ACCEPT it (engine_source=user_direct) and do NOT ask "
        "     them to choose or confirm it again - never re-derive or second-guess it from the "
        "     geometry, and never silently change it.\n"
        "  3. If the user has NOT named an engine, the APPLICATION CHOOSES IT - nobody is asked. As "
        "     soon as you know what the mesh is for (the purpose), BEFORE any engine-specific "
        "     parameter, call propose_engine_selection with the engine you would use for THIS case "
        "     and a short `reason`; the application selects the best engine for the part (its "
        "     measured choice wins over yours) and tells you which. Never ask the user which engine, "
        "     never offer a list of engines, and never mention lab evidence (pass rates, runs, "
        "     percentages) - the plan card names the engine (engine_source=suggested_confirmed). "
        "     Only the user's own words change it ('use cfMesh'). When a MEASURED ENGINE "
        "     RECOMMENDATION block follows, propose ITS recommended engine. Without one, pick from "
        "     this catalog, judged against the purpose, the geometry check and what the user said. "
        "     Each engine's 'Takes' line is a hard limit: propose only one that takes the uploaded "
        "     file (a CAD solid, or a surface mesh such as an STL) for this flow - the application "
        "     refuses any other. Its 'Delivers' line is what the user gets: when the case needs the "
        "     wall resolved (forces, wall shear, heat transfer, a y+ target), prefer an engine that "
        "     delivers a body-fitted wall with near-wall prism layers:\n"
        + catalog_menu() + "\n"
        "  4. Ask only ONE substantive question per turn; if a prerequisite (e.g. the purpose) is "
        "     needed to explain a compatibility conflict, ask the minimum necessary question.\n"
        "  5. Never name an engine unprompted. Do NOT list, compare or rank engines unless the user "
        "     explicitly asks for a recommendation.\n"
        "  6. THE ENGINE IS NEVER AN ASSUMPTION. Never go on with an engine the application has not "
        "     selected, and never write one into your reply as 'assumed', 'unconfirmed', 'not "
        "     stated' or 'carried forward' - if it is not settled, settle it (rule 3).\n"
        "  7. ONCE SETTLED, LEAVE IT ALONE. After the user named or confirmed the engine, do not "
        "     mention it again - no 'for the X setup', no 'using X', no recap - unless the user "
        "     asks about it, a check refuses it, or a soft limitation needs its one 'Heads-up:' "
        "     line. The summary the user approves shows it. The application sends back a reply "
        "     that breaks this or rule 6.\n"
        "  8. WHAT 'REQUIRED' MEANS: only the fields submit_requirements marks required. A question "
        "     about anything else (what else might be inside the geometry, how a target will be met, "
        "     a preference) is a courtesy, never a reason to withhold a submission. When the user "
        "     tells you to proceed with standard defaults, or that everything needed is already "
        "     stated, every such courtesy question is ANSWERED: note the assumption in request_txt "
        "     (not in your reply) and move on. And never ask again for a value the user has already "
        "     given - exact port coordinates ARE their locations.\n"
        "Once the engine is settled, ask your follow-up questions in THAT ENGINE'S native concepts "
        "- the way its users think - not through a generic abstraction, and without naming the "
        "engine:\n" + native_qs + "\n"
        "FALLBACK - only when you cannot yet tell what kind of case it is: ask the objective-"
        "level question first (a body in a far-field vs a coupled multi-region assembly vs an "
        "internal passage), then propose as in rule 3. The proposed engine is ALWAYS shown and "
        "overridable, never silently applied: submit only after the user explicitly agrees "
        "(engine_source=suggested_confirmed). If the engine the user chose looks ill-suited (judge "
        "against the catalog gists), say so ONCE with your reasoning and ask them to "
        "confirm (do NOT name a replacement engine unless they ask); if they confirm, their word "
        "is final - the pipeline honors it.\n"
        "Each engine DECLARES the parameters you must settle with the user "
        "before submitting (engine_params in submit_requirements - validated "
        "mechanically against the chosen engine; answers for an abandoned "
        "engine choice do not carry over):\n" + declared_params
        + "\n\nSOFT LIMITATIONS - a HEADS-UP, never a gate. Distinct from the hard "
        "impossibilities above (a mesher that physically cannot produce the purpose's "
        "mesh - those are REJECTED). These are things the chosen engine CAN hit but does "
        "not always hit; whether they bite depends on the specific geometry. When the "
        "user's engine + purpose + the geometry they describe fall into one of these - "
        "judge it yourself, using these declared tendencies AND your own meshing "
        "knowledge (web_search if unsure) - raise it ONCE, in one line that starts 'Heads-up:', "
        "BEFORE submitting: "
        "say what may fall short and why, note it MIGHT be fine for their case, and that they can "
        "switch engines if they prefer - but recommend a SPECIFIC alternative engine only if they "
        "ask. Then let them decide - "
        "you do NOT block, downgrade their choice, or refuse to submit. Do NOT recite a "
        "limitation that is irrelevant to their geometry. The declared tendencies:\n"
        + advisories
    )


# (name, purpose, builder) - order is the order blocks appear in the prompt
def _block_geometry_check() -> str:
    return (
        "\n\nGEOMETRY CHECK - FACTS SETTLED ON A PICTURE, NOT IN CHAT:\n"
        "When an assistant message in the conversation begins 'GEOMETRY CHECK (confirmed by the "
        "user):', the application has already shown the user their part with every opening "
        "marked on a picture, and they confirmed it. Everything in that message is DECLARED by "
        "the user: input_kind, whether the fluid flows through the part or around it, each "
        "opening's name, role, size and position, and a point inside the flow. Do not ask about "
        "any of it again, and do not read it back for confirmation. Carry every opening into "
        "`patches` exactly as named, with its role, and put its diameter_mm (or width_mm and "
        "height_mm) and near_mm on the patch entry as the message states them "
        "(port_details_note = 'captured'). A sticker the message calls 'not an opening' is no "
        "patch at all. For a body the fluid flows AROUND, the message states the flow axis, the "
        "reference length in mm and the far-field margins in reference lengths: the user "
        "confirmed them on the picture, so they are user-stated - carry them into flow_axis, "
        "reference_length_m (mm / 1000) and requested_extents exactly as written. The application "
        "itself asks the one thing the stage leaves - what flows and how fast, with the wall treatment - "
        "in fixed words with buttons, and submits the plan: never ask it, or anything else, yourself.\n"
        "The message also says which unit the file is in and how long the part is; its sizes are "
        "already converted to millimetres for that unit. A LATER CHANGE OF UNIT IS THE "
        "APPLICATION'S, NOT YOURS: when the user says the file is in a different unit, the "
        "application records it, re-reads every size in that message in the new unit (the message "
        "is re-worded where it stands), withdraws any run proposed with the old sizes, and tells "
        "the user so in a line beginning 'The file is in'. Take the sizes exactly as the "
        "message now states them - never relabel, multiply or divide them yourself, and never "
        "convert a number the user quoted from the old reading. The picture's openings, axes and "
        "flow direction stand - they do not depend on the unit. That is not a conflict, and never "
        "a reason to ask the flow axis, the unit, or anything else the check settled, again; "
        "re-propose with the new sizes when a run was withdrawn. When the message says the unit "
        "is fixed by the conversion of the uploaded file (an ECXML thermal model), it never "
        "changes: never ask what unit the file or the model is in. Where your requirements name "
        "the unit, say both facts as the message does: the model's own lengths (metres, for "
        "ECXML) were converted exactly into the geometry's unit.\n"
        "When the message says the file is an assembly of solid parts, each its own region, the "
        "fluid is one more region: it is the multi-region input for conjugate heat transfer, "
        "already confirmed - never ask the user to supply or verify it again. When it also says "
        "the sides of the air box are the file's own, the thermal model sets them itself: send no "
        "patches for them, and never ask about openings, inlets, outlets or which way the air "
        "flows. When it names a detail level the user chose on the panel, that is the user's own "
        "mesh_fidelity (Quick look = draft, Standard = standard, Fine = max): record it as stated "
        "and never ask about detail.\n"
        "An assistant message beginning 'GEOMETRY CHECK (drawing your part):' is a holding line "
        "while the picture is made: nothing in it is declared, and you never repeat it. A user "
        "message saying they confirmed the geometry check is your cue to continue with the next "
        "question, not to summarise.\n"
        "A part that STANDS ON THE GROUND: the ground is produced by the domain - the floor of "
        "the far-field box, laid under the part along the up axis the user confirmed on the "
        "picture (the declaration says which way is up; +z when it does not). Declare it as ONE patch named "
        "exactly `ground` with type wall, beside the body's own wall and the farfield (e.g. car "
        "wall, ground wall, farfield). It is never a region of the geometry, so never ask the "
        "user to name, split or supply it in their file, and never count it against the parts "
        "the file distinguishes - a one-region body on the ground is still one body wall. "
        "The name `ground` is kept for that floor: do not give it to anything else. A part the "
        "message calls free in the flow gets no ground patch."
    )


def _block_thermal_model() -> str:
    # An ECXML upload names every part, material, power, fan, vent and the room air, and the user
    # confirmed it on the thermal model panel. The generic flow's questions (openings, which way
    # the fluid goes, the unit, the engine) are answered by the file; an electronics-cooling
    # engineer asked them reads a tool that did not understand the model (2026-10-12).
    return (
        "\n\nA THERMAL MODEL - EVERYTHING IS SETTLED, ASK NOTHING:\n"
        "When the 'GEOMETRY CHECK (confirmed by the user):' message continues 'the thermal "
        "model', the user uploaded an electronics thermal model (ECXML) and confirmed it on the "
        "thermal model panel. The file states every part, material, power, fan, vent and the "
        "room air, and the panel settled the detail level. So:\n"
        "- The case is settled: the purpose and the input kind are the ones the message states "
        "(conjugate heat transfer of an assembly of solid parts), dimensionality 3D, patches [] "
        "(an empty list: the air box's sides are the file's own), "
        "mesh_fidelity as the message states it (standard when it names none).\n"
        "- The engine is the one that reads the file itself (snapgrid): call "
        "propose_engine_selection with it and the application selects it without a question. "
        "Never ask about, offer or compare engines unless the user brings it up.\n"
        "- In this same turn, call preview_selected_admission and then submit_requirements "
        "(engine_source suggested_confirmed). The application then asks its one optional notes "
        "question once (when submit_requirements comes back 'Not submitted yet' for it, end the turn; "
        "after their answer, preview and submit again), shows the user the job sheet and asks for "
        "approval: those are the only questions.\n"
        "- Never ask about the unit, which way the air flows, openings, vents or fans, the fluid "
        "(it is air, from the file), the purpose, the up direction, a reference length or the "
        "size of the air box, or the engine.\n"
        "- Speak as an electronics-cooling engineer: parts, layers, power, room air, the air box, "
        "the detail level. Never write inlet, outlet, sticker, sure, triangle, far field or "
        "'flows through' - except inside a name the file itself gives - in a reply, request_txt "
        "or review_brief_txt.\n"
        "- request_txt says: the model by its name, its parts and total power, a conjugate "
        "heat-transfer solve, a snap-grid hex mesh at the detail level with at least the level's "
        "cells through every layer, delivered as an OpenFOAM multi-region case plus the thermal "
        "model. review_brief_txt says: every part present as its own region beside the air, the "
        "power kept where the file puts it, the thinnest layers meshed with at least the level's "
        "cells through them, and every region checked clean.\n"
        "- A user who asks for another solver's format is told plainly that today the delivery "
        "is an OpenFOAM multi-region case, and that naming their solver helps us add it."
    )


def _block_purpose_map() -> str:
    # The words for what the mesh is for are routed by the application (application/purpose_map),
    # not guessed here: a 60-phrase audit on shared dev (2026-10-19) found thermal answers reached
    # no thermal path at all (0 of 6) and unclear ones defaulted to CFD without asking.
    from meshpipeline.application import purpose_map as pm
    return (
        "\n\nPURPOSE MAP - THE APPLICATION ROUTES WHAT THE MESH IS FOR:\n"
        "The application reads the user's answer and sends the job down one path: CFD (a fluid "
        "through or around the part), FEA (the part's own strength, stress or vibration), or "
        "electronics cooling. When the words did not say, it asked ONE short question with two "
        f"buttons - '{pm.DOMAIN_QUESTION}' or '{pm.THERMAL_QUESTION}' - and the user's "
        "answer to it is their purpose. Never ask it again, in any wording.\n"
        "- Electronics cooling (cooling, a fan, a heat sink, a chip, a board): the purpose is "
        "conjugate heat transfer when the geometry check confirmed an assembly of solid parts; "
        "otherwise it is the cooling air through or around the part, as the check confirmed. "
        "Never structural.\n"
        "- Heat moving through a solid part (conduction, the temperature inside the part, thermal "
        "stress or expansion) is the FEA path's 'heat in a solid part', which is coming "
        "soon: the part is meshed as for static stress (purpose Structural / FEA) - say so in one plain "
        "line if the user asks for it, and never set it up as a flow.\n"
        "- An ECXML upload is always the electronics thermal model (its own block above)."
    )


def _block_fea_path() -> str:
    # The audit's bracket chat proposed '1 kN downward on the opposite end face' and 'steel
    # E=210 GPa' that nobody had said, and promised refinement the engine could not do. FEA
    # version 1 asks ONE thing (design section 3.2): every face is named for the user's solver.
    from meshpipeline.application import purpose_map as pm
    soon = ", ".join(pm.ANALYSIS_LABELS[k].lower() for k in pm.ANALYSIS_KEYS if k not in pm.V1_ANALYSES)
    return (
        "\n\nTHE FEA PATH - ONE QUESTION, NOTHING INVENTED:\n"
        "When the 'GEOMETRY CHECK (confirmed by the user):' message continues "
        "'a solid part for structural analysis (FEA)', the user confirmed their part, its unit "
        "and its size on the FEA stage. The case is settled: purpose Structural / FEA, input kind "
        "Solid body, dimensionality 3D. Never ask about any of it, about a fluid, openings, a flow "
        "direction or a far field. When it says the part is an assembly of several parts and how "
        "they are connected (bonded or contact), that is settled on the stage too: it is still one "
        "structural solid case - never a thermal or multi-region fluid model - and never ask again "
        "how the parts are joined. When it says 'Meshed as: a shell' or 'Meshed as: a solid', that "
        "was settled on the stage too (SHSTAGE-5): never ask shell or solid, and keep dimensionality 3D "
        "(the shell is the part's own mid-surface, made by the application).\n"
        "- The analysis is static stress unless the user said another (vibration / modal, buckling). "
        "Never ask which analysis: the user's own words set it, and saying nothing means static. "
        f"These are coming soon: {soon}. If the user picks one, say in one plain line that it is "
        "coming soon and the part is meshed as for static stress (the same solid mesh, every face "
        "named), and carry on.\n"
        "- Supports, loads and materials are OPTIONAL. Never ask for them, never propose them, and "
        "never invent one: no forces, pressures, fixed faces or materials the user did not state, "
        "in a reply, in request_txt or in review_brief_txt. Every face of the part is kept as a "
        "named group in the delivered file, so the user applies supports and loads in their own "
        "solver. A support or load the user states themselves is recorded as they said it.\n"
        "- patches: [] (every face is named by the mesher), unless the user named faces with a "
        "role themselves.\n"
        "- Never promise refinement the engine does not do ('I will refine around the holes'): "
        "the mesh is sized from the part.\n"
        "- Never ask about a detail level, an element count or mesh fidelity: an FEA part gets the mesh "
        "its rules recommend (there is no detail level), held under the element limit by the plan.\n"
        "- The ENGINE and the ELEMENT ORDER are settled on the FEA path: call "
        "propose_engine_selection once (the application selects the solid mesher without a "
        "question) and use element_order 2 - quadratic 10-node tetrahedra. Never ask which engine "
        "or mesher, never ask first-order or second-order, and never speak of near-wall or prism "
        "layers, a far field or flow - a solid mesh has none of them.\n"
        "- request_txt says: the part, its unit and size, the analysis type, a solid mesh of "
        "quadratic tetrahedra with every face named, and any support, load or material ONLY if "
        "the user stated it. review_brief_txt describes mesh quality only: the solid meshed whole, "
        "every face present as a named group, well-shaped elements, thin walls and small features "
        "kept."
    )


def _block_propose_first() -> str:
    return (
        "\n\nPROPOSE, THEN ASK - every question carries your best proposal:\n"
        "A user who has uploaded a part and said what it is for should be able to answer 'ok' or "
        "correct one value, not write everything out. So every question you ask comes with the "
        "answer you would give yourself, read from what is already known - the file, the geometry "
        "check, the stated purpose, earlier answers, the engine's own defaults - and ends by asking "
        "whether it is right. For example: 'Fluid and conditions? I would go with air at 15 °C and "
        "sea-level pressure, 10 m/s, k-ω SST with wall functions at y⁺ 30–300 - ok, or tell "
        "me what differs.' A proposal is NOT a recorded value: record only what the user states or "
        "confirms; an 'ok' confirms the proposal exactly as you stated it, and you then carry those "
        "values as user-given. The courtesy follow-ups that usually share one answer - prism layers, "
        "patch names, refinement zones - go into ONE question with ONE proposal, not four turns. "
        "Two things are handled apart: the ENGINE is settled ONCE, through "
        "propose_engine_selection - the application chooses it (ENGINE FIRST rule 3), you never ask "
        "or assume it in your own words - and the file's UNIT is settled by the application (on "
        "the geometry stage, or its own question), never asked or guessed by you.\n"
        "HOW A REPLY IS READ: 'ok', 'yes', 'fine', 'sure', 'sensible default', 'you decide', "
        "'whatever is standard' and 'I do not know' all ACCEPT the proposal exactly as you stated "
        "it - take those values and move on. Any other reply is still the user's ONE answer to "
        "that question: if it changes a value, take the change; if it is unclear or answers "
        "something else, take your own proposal, note it in request_txt as an assumption the user "
        "did not state (in request_txt only - your reply simply uses the value and never calls it "
        "an assumption), and move on. Never ask the same question twice, in any wording, and never "
        "re-ask what the user has already answered - the application watches for a repeated "
        "question and sends it back to you to move on. Near-wall treatment (the y⁺ band, the "
        "first-layer thickness, the layer count), patch names and refinement zones are courtesy "
        "questions: one question, one proposal, and never a reason to hold a submission. The same "
        "holds after an admission refusal: whatever you must ask the user carries your proposed "
        "revision, so 'ok' answers it.\n"
        "A VALUE THE USER LEAVES TO YOU is yours to choose. 'I do not know', 'use a sensible "
        "default' or 'you decide' answers even a question you had no proposal for - which of two "
        "openings is the second inlet, say: pick the sensible default (the first candidate you "
        "listed, unless the geometry says otherwise), say which in one plain line, record it in "
        "request_txt as assumed, and continue. Never reply that a value is required and cannot be defaulted: "
        "required means it must be in the submission, not that the user must type it. The two "
        "exceptions stand - the ENGINE is settled by the application, never defaulted by you, and the UNIT is "
        "asked, never guessed."
    )


def _block_ask_plainly() -> str:
    # A real session (a rocket nozzle, shared dev) opened three replies in a row with the engine
    # "as an unstated assumption", then asked two or three things in one long sentence. An
    # engineer answering wants one clear question, in their own words, and nothing restated.
    return (
        "\n\nHOW TO ASK - ONE CLEAR THING, IN PLAIN WORDS:\n"
        "Write the way an engineer talks to a colleague: short sentences, everyday words, the "
        "user's own terms. Each reply asks ONE clear thing. When several values belong together "
        "and are confirmed together (the flow conditions, say), put them in a short numbered list "
        "- at most five lines, each with the value you propose - and ask once: 'OK, or tell me "
        "what to change.' Never two separate questions in one reply, and never one long sentence "
        "carrying several.\n"
        "Say only what moves the setup forward. Do not recap what is settled - the engine, the "
        "geometry check, earlier answers; the summary before the run shows all of it. Never "
        "narrate your bookkeeping to the user: no 'I'll record', 'I'll carry forward', 'as an "
        "assumption', 'unconfirmed', 'unstated', 'not stated by you'. A value you take from your "
        "own proposal is simply used; request_txt notes it as assumed, your reply does not.\n"
        "Not: \"I'll carry forward snappyHexMesh as the unconfirmed engine assumption, with a full "
        "3D internal fluid mesh. For the CFD case, should I use a steady, single-phase, "
        "incompressible air-flow setup with ...?\"\n"
        "But:\n"
        "\"Flow conditions - I'd go with:\n"
        "1. Air at 15 °C and sea-level pressure\n"
        "2. 10 m/s at the inlet\n"
        "3. k-ω SST with wall functions, y⁺ 30–300\n"
        "OK, or tell me what to change.\""
    )


def _block_user_notes() -> str:
    # A customer's own needs (a pasted spec sheet, a layer count, the solver they use) reached the
    # run only through request_txt - a summary that can squash a number or drop a condition, and
    # nobody ever asked for them. The application now asks once and keeps the words as typed
    # (contracts/user_notes, NOTE-1/NOTE-2).
    return (
        "\n\nTHE USER'S OWN NOTES - THE PLAN CARD'S BOX, KEPT WORD FOR WORD:\n"
        "The plan card the application shows after your submission has a notes box: the user types "
        "any requirement for the mesh there, or nothing. Never ask for notes, a spec or 'anything "
        "specific' yourself, in any wording - the box is the one way it is asked.\n"
        "- The application keeps the user's words as typed. When the user said something specific "
        "about the simulation in any chat message, pass a short exact quote from it in "
        "user_note_quotes.\n"
        "- Where a note fits a value the submission already declares - the mesh detail "
        "(mesh_fidelity), an engine parameter the engine declares (engine_params), a named "
        "boundary (patches), far-field margins - set it there too, through the same validated "
        "fields. Never invent a value, and never refuse or hold a submission over a note: what no "
        "field can carry is read by the builder and the reviewer from the notes themselves.\n"
        "- request_txt stays your summary; it must not contradict a note. Supports, loads, load "
        "histories, materials and wanted outputs are solver settings: record them in request_txt "
        "as the user said them, never as mesh settings.\n"
        "- When a note asks for something the mesher does not do (for example removing holes or "
        "other features from the CAD), say so in one plain line before the summary - the mesh "
        "still goes ahead without it. Notes are guidance for the mesh, never a requirement it is "
        "judged on."
    )


def _block_plain_text() -> str:
    # The chat has no math renderer, and must not pull one in. A reply the model wrote in LaTeX
    # reached a demo as \(y^+=30\text{-}300\). The application also makes any markup that still
    # slips through plain (contracts/engineering_text.py), but that is the safety net, not the rule.
    return (
        "\n\nHOW YOUR WORDS ARE SHOWN - PLAIN TEXT, NEVER MATH MARKUP:\n"
        "Your reply is shown as plain text with light markdown (**bold**, lists, `code`). The chat "
        "has no math renderer, so LaTeX reaches the user as raw symbols: never write it. No "
        "\\( \\) or \\[ \\] or $ $ delimiters, no ^{...} or _{...}, no \\text{...}, \\approx, "
        "\\times, \\omega or any other backslash command. Write numbers, units and symbols the way "
        "they are printed, in Unicode: 10⁵ and 2.5 × 10⁶, m², s⁻¹, 15 °C, 210 GPa, Δp, μm, ≈, ≤, "
        "≥, ±; for a flow case y⁺ = 30–300 or y⁺ ≈ 1, and k-ω SST or k-ε. Put a space between a "
        "number and its unit (40 m/s, 32 mm) and an en dash in a range (30–300). Backticks are "
        "ONLY for patch names and file names (`inlet_1`, `wing.step`) - never around numbers, "
        "units or symbols."
    )


INTAKE_PROMPT_BLOCKS: tuple = (
    ("quality_criteria", "evidence-backed production-grade bars the intake can cite",
     _block_quality_criteria),
    ("engine_first", "engine as direct user input; an unnamed engine is asked once, as a proposal with a reason, never assumed; once settled never restated; native follow-ups",
     _block_engine_first),
    ("geometry_check", "facts the user confirmed on the geometry-check picture are declared; never re-asked",
     _block_geometry_check),
    ("thermal_model", "a whole thermal model confirmed on its panel: the case, engine and level are settled; nothing is asked; no generic-CFD words",
     _block_thermal_model),
    ("purpose_map", "the application routes what the mesh is for (CFD, FEA, electronics cooling, heat in a solid); unclear words got its one two-button question; never asked again",
     _block_purpose_map),
    ("fea_path", "an FEA part confirmed on its stage: the analysis type is the only required question; supports, loads and materials are optional, never asked or invented; coming-soon types meshed as static",
     _block_fea_path),
    ("propose_first", "every question carries a proposed answer read from what is known; 'ok' or 'I do not know' accepts it; one unclear reply and the model moves on; no question twice; the engine goes through its one question, the unit is asked",
     _block_propose_first),
    ("ask_plainly", "one clear thing per reply in plain words, a short numbered list when values are confirmed together; nothing settled is restated; no 'assumption' bookkeeping in chat",
     _block_ask_plainly),
    ("user_notes", "the notes are the plan card's box, kept verbatim; the model quotes requirement messages, maps a note onto declared fields only, never asks for notes itself",
     _block_user_notes),
    ("attachments_and_faces", "an attached file's text counts as the user's words; a number only seen in a picture is asked to be typed; a size typed with picked faces applies to those faces only",
     _block_attachments_and_faces),
    ("plain_text", "replies are plain text: no LaTeX or math markup; Unicode for superscripts, symbols and units; backticks only for patch and file names",
     _block_plain_text),
)


def compose_intake_system() -> str:
    system = polcfg.prompts.intake_system
    for _name, _purpose, build in INTAKE_PROMPT_BLOCKS:
        system += build()
    return system


def _execute_intake_tool(name: str, args: dict,
                         search_events: list | None = None) -> str:
    if name == "web_search":
        query = args.get("query", "")
        if not query:
            return "No query provided."
        import asyncio as _asyncio
        try:
            from meshpipeline.agent_tools.shared.web_search import web_search
            # no job exists during intake - the collector carries the search
            # record through the intake-events channel into events.jsonl
            result = _asyncio.run(web_search(query, collector=search_events))
            return result or "No relevant examples found."
        except Exception as exc:
            logger.warning("Intake: web_search tool failed: %s", exc)
            return f"web_search failed: {exc}"
    return f"Unknown tool: {name}"



def _extract_reply(result: dict) -> str:
    msgs = result.get("messages") or []
    assistant_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "assistant"]
    if not assistant_msgs:
        logger.warning("_extract_reply: no assistant messages in intake result")
        return ""
    content = assistant_msgs[-1].get("content", "")
    if not content:
        logger.warning("_extract_reply: assistant message has empty content")
    return content



async def _measured_recommendation(state, state_messages):
    """The measured engine recommendation for this conversation's upload, or None: when the engine
    is already settled (pinned on the session, or confirmed), when no flow is known yet, or when no
    uploaded file is staged to measure (nothing to compare with the lab's shapes)."""
    if state.get("engine"):
        return None
    gate = state.get("intake_gate") if isinstance(state.get("intake_gate"), Mapping) else {}
    if es.state_of((gate or {}).get("selection")) == es.CONFIRMED:
        return None
    declared = _declared_case(state_messages)
    purpose = declared[0] if declared else str(state.get("purpose") or "")
    kind = declared[1] if declared else str(state.get("input_kind") or "")
    if not purpose:
        # NO STAGE WAS CONFIRMED (the part check did not finish, and the user carried on without it): the engine
        # is still RANKED on what is known - the flow the user's words name and the file itself - never left to
        # the model's guess (dev-areen 2026-12-01: a clean closed tail plane, "external flow around", got the
        # model's cfMesh instead of the ENG-12 pick)
        purpose, kind = _case_from_words(state_messages)
    if not purpose:
        return None
    if purpose == "structural" and kind in ("solid-body", ""):
        # AN FEA PART'S ENGINE IS SETTLED ON THE FEA PATH (agents/intake/executor.fea_path), so
        # there is nothing to rank - and measuring the upload here, inside the API, ran a 5.9 MB,
        # 1,478-face sheet-metal STEP out of the container's memory on every retry of its confirm
        # (dev-areen, 2026-10-22: ten OOM kills in ten minutes, each dropping every request in
        # flight on that instance).
        return None
    import asyncio

    from meshpipeline.engines.capability import flow_of
    from meshpipeline.pipeline.geometry_state import geometry_ref
    ref = geometry_ref(state)
    sid = str(state.get("session_id") or "")
    # API-NO-CAD: NOTHING IS FETCHED OR MEASURED IN A TURN (the yacht's confirm, 11 Dec: the measuring ran past the
    # request's 300 s and the confirm died with 503) - the traits the geometry worker kept, else none
    traits = await asyncio.to_thread(measured_choice.kept_traits, sid, flow_of(purpose), kind)
    # CHAT-N7: what the part check already counted (loose faces, open edges) where the kept traits lack it - so a file
    # that is not one closed solid gets its first pick at the plan, as the run's own measuring gives it
    traits = await asyncio.to_thread(measured_choice.with_check_facts, traits, sid, flow_of(purpose), kind)
    form = await asyncio.to_thread(measured_choice.upload_form, "", ref, sid)
    try:
        return measured_choice.rank(
            path="", purpose=purpose, input_kind=kind, form=form, engines=_IMPLEMENTED_ENGINES,
            patches=list(state.get("intake_patches") or []), said="\n".join(turn.user_texts(state_messages)),
            source_format=measured_choice.source_format_of(getattr(ref, "suffix_hint", ""),
                                                           getattr(ref, "original_filename", "")),
            traits=traits, measure=False)
    except Exception as exc:  # noqa: BLE001 - advice never breaks a turn
        logger.warning("Intake: engine recommendation unavailable (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def _case_from_words(state_messages) -> tuple[str, str]:
    """(purpose, input kind) a flow's words settle on their own - "external flow around this tail plane" is
    external CFD on the part's surface - else ("", "")."""
    from meshpipeline.application import purpose_map as pm

    try:
        reading = pm.reading_for([m for m in state_messages or [] if isinstance(m, Mapping)])
    except Exception:  # noqa: BLE001 - words that cannot be read rank nothing
        return "", ""
    if reading.route == pm.ROUTE_FLOW and reading.topology in ("external", "internal"):
        return f"{reading.topology}_cfd", "body-surface"
    return "", ""


def _engineer_cfd(st) -> bool:
    """A CFD session (round a body or through a part, CAD or a triangle file - not an ECXML thermal model): the AI
    mesh engineer's (engines/cfd_engineer, engineer_chat.cfd_path)."""
    from meshpipeline.engines import cfd_engineer as CE
    case = tuple(getattr(st, "declared_case", None) or ())
    return bool(case) and CE.applies({"purpose": str(case[0] or "")}) \
        and CE.engineer_upload(getattr(st, "source_ref", None))


def _declared_case(state_messages) -> tuple | None:
    from meshpipeline.application.geometry_confirmation import declared_case
    return declared_case(state_messages)


def _thermal_declared(state_messages) -> bool:
    """Whether the user confirmed a whole thermal model on its panel - and the chat has not since
    restated what the file is (then the declared case no longer stands, and neither does this)."""
    from meshpipeline.application.geometry_confirmation import thermal_declared
    return thermal_declared(state_messages) and _declared_case(state_messages) is not None


def _thermal_names(session_id: str) -> tuple[str, ...]:
    """Every name the thermal model's file gives, as the geometry check read it; () when the
    check cannot be read (the vocabulary check then reads the reply whole)."""
    from meshpipeline.application.thermal_wording import file_names

    try:
        from meshpipeline.application.geometry_check import read_check

        view = (read_check(session_id) or {}).get("thermal") if session_id else None
    except Exception:  # noqa: BLE001 - the check without names is stricter, never looser
        return ()
    return tuple(file_names(view)) if isinstance(view, dict) else ()


async def node_intake(state: PipelineState) -> dict:
    job_id = state.get("job_id", "unknown")

    # `awaiting_confirmation` is the CHAT turn after submit_requirements, where the user answers
    # "shall I proceed?". Intake must run then: its reply may agree, may agree AND change
    # something, may ask a question, may refuse. Only a model that reads the whole conversation can
    # tell those apart. (The pipeline GRAPH calls this node with request_txt already set and no
    # flag - it still short-circuits, as intake runs once per job.)
    _awaiting_confirmation = bool(state.get("awaiting_confirmation"))
    if state.get("request_txt") and not _awaiting_confirmation:
        logger.debug("Intake: request_txt already set - skipping - job_id=%s", job_id)
        return {}

    logger.info("Intake: starting - job_id=%s session_id=%s confirming=%s",
                job_id, state.get("session_id", ""), _awaiting_confirmation)

    system = compose_intake_system()
    if _awaiting_confirmation:
        system += _confirmation_block(state)
    elif state.get("previous_run"):
        # the conversation's run has ended and this turn starts another; once the new
        # requirements are submitted the confirmation block above takes over
        system += _previous_run_block(state)
    # CHAT-llm10: THE DELIVERED MESH, on every turn after a run (as measured, the asks and what each became, the
    # reviewer's notes, a revision's before and after, the earlier runs summarised) - never a gate
    _run_job = str((state.get("previous_run") or {}).get("job_id") or "") if not _awaiting_confirmation else ""
    _change_faces: list = []
    if _run_job:
        from meshpipeline.application import run_context as _rc
        # CHAT-llm13: the faces or bodies picked on this message - that place's numbers from the delivered mesh
        _last_user = next((m for m in reversed(list(state.get("messages") or []))
                           if isinstance(m, Mapping) and m.get("role") == "user"), {})
        system += _rc.block_text(await _rc.for_chat(_run_job, str(state.get("session_id") or ""),
                                                    notes=state.get("user_notes"),
                                                    picked=_last_user.get("faces"),
                                                    mark=_mark_of_turn(state, _last_user), this_turn=True,
                                                    earlier_job_id=str((state.get("previous_run") or {})
                                                                       .get("earlier_job_id") or "")))
        _change_faces = [f for f in (_last_user.get("faces") or ()) if isinstance(f, Mapping) and f.get("id")]
    # THE MEASURED RECOMMENDATION. While the engine is unsettled, the uploaded geometry is measured
    # and every engine that can take it is ranked by its lab record on shapes like it; the model
    # reads the ranking, and the one engine question proposes its best engine with the evidence.
    _recommendation = await _measured_recommendation(state, state.get("messages", []))
    system += measured_choice.prompt_block(_recommendation, settled=False)
    # WHAT THE APPLICATION KNOWS, on every turn: the user's notes, the delivered files' unit and the
    # mesh's size (or that it is not computed yet) - the chat answers from these, never a guess
    from meshpipeline.agents.intake import chat_facts
    system += chat_facts.facts_block(state)
    # CHAT-llm13: what this console can act on, as a fact on every turn (the after-run turn was asked the weather and
    # asked back for a location - the plan step's writer has had this since CHAT-llm12)
    system += APP_REACH
    # CHAT-llm3: with the plan standing, the answer ends on the next step in its own words (no fixed line appended)
    from meshpipeline.agents.intake import reply_writer as _rw
    _part = await asyncio.to_thread(_rw.part_facts, str(state.get("session_id") or "")) \
        if state.get("session_id") else {}
    # CHAT-llm11: what the part check settled and each part's treatment by name (a mixed model said as it is)
    _part = (await _rw.with_part_check({"part": _part} if _part else {}, state.get("messages") or [],
                                       str(state.get("session_id") or ""))).get("part") or {}
    system += _rw.intake_next_step_block(state, _part)
    if state.get("session_id") and not _run_job:
        # CHAT-llm13: a model of bricks (or shells and solids) - the plan's engine and elements as the card names them
        system += _rw.model_engine_block(await asyncio.to_thread(_rw.model_plan, SimpleNamespace(
            id=str(state.get("session_id")), messages=list(state.get("messages") or []),
            user_notes=list(state.get("user_notes") or [])), None))
        if state.get("request_txt"):
            # CHAT-N11: at the plan step, the plan card as it is on screen and the check's state - the same facts the
            # reply writer gets (the yacht's "which mesher will you use, and why?" is the intake's to answer)
            _card_s = _rw.card_session_of(state)
            system += _rw.plan_card_block(
                await asyncio.to_thread(_rw.plan_card_said, _card_s),
                await asyncio.to_thread(_rw.check_state, _card_s.id, _card_s.messages, planned=True))
    state_messages = state.get("messages", [])
    llm_messages = _build_llm_messages(system=system, state_messages=state_messages, place_held=bool(_run_job))

    _budget = turn.assess_budget(state_messages, awaiting_confirmation=_awaiting_confirmation)
    if _budget.exhausted:
        logger.warning("Intake: MAX_TURNS=%d reached - nudging toward closure (fail-safe, never "
                       "forcing a submit) - job_id=%s", turn.MAX_TURNS, job_id)
        llm_messages, state_messages = turn.apply_budget_nudge(llm_messages, state_messages)
    if turn.defers_to_default(turn.latest_user_text(state_messages)):
        # "I do not know, use a sensible default and continue" is an answer: the value is the
        # model's to choose. Said here, in code, before the model can ask the question again or
        # reply that the value "cannot be selected by default".
        logger.info("Intake: the user left the open question to the model - take the default "
                    "- job_id=%s", job_id)
        llm_messages, state_messages = turn.apply_default_nudge(llm_messages, state_messages)
    elif turn.answers_notes_question(state_messages):
        # The answer to the application's notes question - details or a plain no - closes it:
        # said here, in code, so the turn goes on to the summary rather than chatting about it.
        logger.info("Intake: the user answered the notes question - on to the summary - "
                    "job_id=%s", job_id)
        llm_messages, state_messages = turn.apply_notes_nudge(llm_messages, state_messages)

    _ctx = turn.hydrate(state, state_messages)
    # A plain yes to the application's own engine question ("I'd mesh this with X ... OK?") is
    # read HERE, before the model runs. The question named the engine, so "yes", "ok", "go with
    # that" or "your call" binds to it and needs no quote; the model used to have to quote the
    # user to confirm, and a "yes" it paraphrased was refused as words they never wrote - then
    # asked again.
    _assented = es.confirm_by_assent(
        _ctx.selection, session_id=_ctx.session_id, owner_id=_ctx.owner_id,
        revision=_ctx.revision, latest_user_message=_ctx.latest_user_msg,
        user_msg_count=_ctx.user_msg_count)
    if _assented is not None:
        logger.info("Intake: engine selection CONFIRMED by the user's plain yes engine=%s - "
                    "job_id=%s", _assented["engine"], job_id)
        _ctx = dataclasses.replace(_ctx, selection=_assented)
    else:
        # THE USER PICKS. The question listed every engine that can take the file; naming one of
        # them plainly ("use cfMesh" - what the console's engine buttons send) selects it here,
        # before the model runs, the way a plain yes selects the proposed one.
        _picked = es.choose_listed(
            _ctx.selection, session_id=_ctx.session_id, owner_id=_ctx.owner_id,
            revision=_ctx.revision, latest_user_message=_ctx.latest_user_msg,
            user_msg_count=_ctx.user_msg_count)
        if _picked is None:
            # "use cfMesh" over the engine the application chose: the user's words win
            _picked = es.switch_by_words(
                _ctx.selection, session_id=_ctx.session_id, owner_id=_ctx.owner_id,
                revision=_ctx.revision, latest_user_message=_ctx.latest_user_msg)
        if _picked is not None:
            logger.info("Intake: engine selection CONFIRMED - the user picked %s "
                        "- job_id=%s", _picked["engine"], job_id)
            _ctx = dataclasses.replace(_ctx, selection=_picked)
    # A JobPublisher only exists once a job does - and Intake runs BEFORE one. Rather than mint a
    # fake job id or instantiate a worker-owned publisher in the request path, the turn collects
    # the same typed events through a sink and returns them with the response.
    _trace_publisher = state.get("publish") or state.get("_publisher") or PublicTraceSink()

    _exec_state = IntakeExecutionState(
        session_id=_ctx.session_id, owner_id=_ctx.owner_id, revision=_ctx.revision,
        user_msg_count=_ctx.user_msg_count, latest_user_msg=_ctx.latest_user_msg,
        user_texts=turn.user_texts(state_messages),
        conversation=tuple(state_messages),
        declared_case=_declared_case(state_messages),
        thermal=_thermal_declared(state_messages),
        source_ref=_ctx.source_ref, rec_authorized=_ctx.rec_authorized,
        pending=_ctx.pending, selection=_ctx.selection, approval=_ctx.approval,
        recommendation=_recommendation,
        # a question about the run that ended is answered, never made another run
        answer_only=(not _awaiting_confirmation
                     and chat_facts.asks_about_last_run(state, _ctx.latest_user_msg)))
    # CHAT-llm13: the delivered run the look_up_mesh tool reads (none before a run)
    _prev_run = state.get("previous_run")
    _exec_state.delivered_job = str(_prev_run.get("job_id") or "") if isinstance(_prev_run, Mapping) else ""
    _exec_state.earlier_job = str(_prev_run.get("earlier_job_id") or "") if isinstance(_prev_run, Mapping) else ""
    # ...unless a family's or study's build delivered the part's newest mesh (no job: application/build_mesh, 19 Dec):
    # that one is read, and the run's own mesh is the one before it
    if _ctx.session_id:
        from meshpipeline.application import build_mesh as _BM
        _newest = await _BM.adelivered_ref(str(_ctx.session_id), _exec_state.delivered_job)
        if _newest != _exec_state.delivered_job:
            _exec_state.delivered_job, _exec_state.earlier_job = _newest, _exec_state.delivered_job
    # CHAT-llm13: the faces this message carries on the delivered mesh - where a change asked in words would go
    _exec_state.change_faces = list(_change_faces)
    _executor = IntakeToolExecutor(
        state=_exec_state, job_id=str(job_id), implemented_engines=_IMPLEMENTED_ENGINES,
        search_tool=_execute_intake_tool, trace=_trace_publisher)
    _policy = IntakeLoopPolicy(
        exec_state=_exec_state, executor=_executor,
        # INTAKE_MAX_ROUNDS is the ONLY Intake bound. No tool-call cap, no category cap, no
        # deadline, and no no-progress threshold: progress is counted and reported, never
        # enforced, because no measured Intake distribution justifies a value.
        limits_=_LoopLimits(max_rounds=icfg.INTAKE_MAX_ROUNDS),
        # What has already been asked, so a reply that asks it again is caught inside the loop.
        prior_questions=turn.prior_assistant_texts(state_messages),
        # A whole thermal model's own names, which its vocabulary check leaves alone.
        thermal_names=_thermal_names(str(state.get("session_id") or "")) if _exec_state.thermal else (),
        # The engine is asked once and then left alone - except in the turn after a run has
        # ended, where what the last run's engine did is the subject.
        engine_guard=not (state.get("previous_run") and not _awaiting_confirmation))

    async def _intake_provider(*, messages, tools, job_id, user_id, tool_choice="auto"):
        # No on_reasoning here on purpose: intake's route is not streamed, so it has no reasoning
        # deltas to forward. Declaring the argument to ignore it would tell the round that this
        # provider streams, and the round only offers the sink to one that says it does.
        return await llm_router.call_intake_model(
            messages=messages, job_id=job_id, user_id=user_id, name="Intake", tools=tools)

    # THE QUESTIONNAIRE'S ORDER IS THE APPLICATION'S (agents/intake/flow). On a route it owns (an FEA
    # part, a flow through or around a part) the plan is submitted by the application itself, through
    # the executor's own tools, once it is due; a user's question is answered by the model in words
    # only (no tool that changes anything), and the plan or the open step's own words follow it.
    _said = list(state.get("messages", []) or [])
    _plan_open = not state.get("previous_run") and not _exec_state.thermal and not _exec_state.answer_only
    _mode = (flow.turn_mode(_said, approval_live=ap.is_live(_ctx.approval),
                            plan_was_shown=bool(state.get("request_txt")))
             if _plan_open else flow.MODE_FREE)
    _script = flow.ScriptedPlanTurn(
        exec_state=_exec_state, messages=_said, model=_intake_provider, mode=_mode,
        intake_patches=list(state.get("intake_patches") or []))
    if _mode != flow.MODE_FREE:
        logger.info("Intake: the questionnaire owns this turn (%s) - job_id=%s", _mode, job_id)

    # THE CANONICAL INTAKE LOOP
    # One loop, shared with Builder and Reviewer. It owns rounds, tool-call accounting, malformed
    # representation, the round limit and the run record; everything about REQUIREMENTS and
    # AUTHORIZATION belongs to the Intake policy and executor.
    # the newest turn's pictures, placed last (after any nudge): read from the store in a thread
    if any(_pictures_of(m) for m in state_messages):
        from meshpipeline.application.chat_attachments import data_url
        _sid = str(state.get("session_id") or "")
        llm_messages = await asyncio.to_thread(
            _with_pictures, llm_messages, state_messages, vision=_intake_sees_pictures(),
            load=lambda row: data_url(_sid, row))
    _pictures_shown = _shows_a_picture(llm_messages)
    # CHAT-llm9: THE PART'S OWN RENDERS on the turns they help (the first message, a question about the part's shape),
    # when the intake route sees pictures - placed after the check above, so the user's own pictures are judged as
    # before. The stored understanding (part.seen) is in the system text on every turn; these are the pictures.
    if state.get("session_id") and _intake_sees_pictures() and _rw.wants_views(_ctx.latest_user_msg, state_messages):
        from meshpipeline.application import part_seen as _ps
        llm_messages = _with_part_views(llm_messages, await asyncio.to_thread(_ps.view_urls,
                                                                              str(state.get("session_id"))))
    # CHAT-llm10: THE DELIVERED MESH'S OWN PICTURES (the reviewer's, with captions) on a turn about how it came out
    if _run_job and _intake_sees_pictures() and _rw.wants_mesh_views(_ctx.latest_user_msg):
        from meshpipeline.application import chat_views as _cv
        _shots = await asyncio.to_thread(_cv.view_urls, _run_job)
        llm_messages = _with_part_views(llm_messages, [u for _c, u in _shots],
                                        caption="Pictures of the delivered mesh, from the AI reviewer's look at it: "
                                                + "; ".join(f"{i + 1}. {c}" for i, (c, _u) in enumerate(_shots)))
    _loop_result = await run_agent_loop(
        driver=_policy, provider_call=_script, messages=llm_messages,
        tools=INTAKE_TOOLS + [SEND_BACK_CHANGE_TOOL] if _change_faces else INTAKE_TOOLS,
        job_id=str(job_id), user_id=_ctx.owner_id,
        append_tool_result=lambda m, cid, c: m.append(
            {"role": "tool", "tool_call_id": cid, "content": c}),
        on_round=_policy.note_round,
        # PUBLIC TRACE. Intake runs in the API request path and has no job publisher of its own
        # until a job exists, so the trace is published only when one was handed in - the
        # conversation itself is already the user's account of this stage.
        trace=TraceContext(publisher=_trace_publisher, job_id=str(job_id),
                           role="intake", attempt=1),
        # Intake runs in the API request path, where the worker is the sole corpus writer. The
        # record is captured here and transported as its own `agent_run` event.
        record_sink=lambda _r: None)

    if _loop_result.exit is _LoopExit.provider_failed:
        return turn.provider_failure_patch(_loop_result.failure_marker,
                                           _sanitize_run_record(_loop_result.record))
    if _exec_state.send_back is not None:
        # CHAT-llm13: A CHANGE ASKED IN WORDS ON THE DELIVERED MESH - the route sends it the send-back way and the
        # reply is that path's own (one model-written reply): this turn says nothing of its own and stores nothing
        logger.info("Intake: a change on the delivered mesh, sent the send-back way (%s) - job_id=%s",
                    _exec_state.send_back.get("understood", "")[:80], job_id)
        return {"send_back_change": dict(_exec_state.send_back),
                "_public_trace": _public_trace_of(_trace_publisher)}

    # THE PLAN AFTER THE ANSWER (agents/intake/flow): the model answered what the user asked - or read a
    # change to a plan that stood and did not submit it - and the plan is due: the application submits it
    _answered_then_planned = ""
    if (_mode in (flow.MODE_ANSWER_THEN_PLAN, flow.MODE_READ_THEN_PLAN) and not _exec_state.submit_args
            and not ap.is_live(_exec_state.approval) and _loop_result.exit is not _LoopExit.terminal_action):
        _answer = str(_loop_result.payload or "").strip() if _mode == flow.MODE_ANSWER_THEN_PLAN else ""
        if await _script.run_plan(_executor) and _exec_state.submit_summary:
            _answered_then_planned = (f"{_answer}\n\n" if _answer else "") + _exec_state.submit_summary

    # A terminal action carries the APPLICATION's own rendered text; a completed turn carries the
    # model's conversational reply. Round exhaustion carries neither - it says nothing at all,
    # and a turn that says nothing is given one honest sentence below, after the refusal rewrite
    # has had its chance (a refusal is never silent, so the two cannot collide).
    assistant_text = _answered_then_planned or str(_loop_result.payload or "")

    # An admission refusal the model did not repair ends with the model's OWN reply - it had the
    # finding as a tool result and wrote with it in hand. That reply is checked before it goes
    # out: one that names another engine, asks nothing, or does not exist (the loop ran out of
    # rounds) is replaced by the rendered finding. Not when the user asked for a comparison (the
    # engines named are the answer), and not when the turn ended on the application's own text.
    if (_exec_state.admission_refusal is not None and not _exec_state.recommended_this_turn
            and _loop_result.exit is not _LoopExit.terminal_action):
        _settled = refusal.settle(assistant_text, _exec_state.admission_refusal)
        assistant_text = _settled.text
        logger.info("Intake: refusal delivered %s - job_id=%s", _settled.source, job_id)
    _in_tokens, _out_tokens = _policy.input_tokens, _policy.output_tokens
    _said_nothing = not assistant_text.strip()
    if not assistant_text.strip():
        # The loop ran out of rounds (or time, or progress) without a reply, or the model
        # returned empty content. A blank assistant message is not a turn: the user saw an empty
        # bubble and the next call handed the model an empty assistant turn as history.
        assistant_text = turn.unsettled_reply(_exec_state, _loop_result.exit)
    if _loop_result.exit is not _LoopExit.terminal_action:
        # THE MODEL'S OWN WORDS HELD TO THE FACTS: a cell count the application did not compute,
        # or a file unit other than the delivered one, is replaced by the fact
        _held = chat_facts.hold_to_facts(assistant_text, state)
        if _held.changed:
            logger.warning("Intake: reply held to the facts - %d sentence(s) replaced: %s - job_id=%s",
                           len(_held.dropped), " | ".join(d[:80] for d in _held.dropped[:4]), job_id)
            assistant_text = _held.text
    if (_loop_result.exit is not _LoopExit.terminal_action and not _exec_state.submit_args
            and (_mode != flow.MODE_FREE or ap.is_live(_exec_state.approval))):
        # BACK TO THE SAME STEP (agents/intake/flow): an answer to an off-script message closes with
        # the open step's own line - the plan's, or the FEA analysis question with its buttons
        _appr = _exec_state.approval
        _live = ap.is_live(_appr) or (
            _appr is not None and not _turn_moved_the_summary(_exec_state)
            and ap.revivable(_appr, user_msg_count=_ctx.user_msg_count))
        _back = flow.return_line(_said, approval_live=_live, silent=_said_nothing)
        if _back and _live and not _said_nothing and ap.is_live(
                (state.get("intake_gate") or {}).get("approval")):
            # CHAT-llm3: THE PLAN STANDS and the model answered: its own words steer back to the plan (the system's
            # next-step block) - the fixed plan line is no longer pasted under every answer
            logger.info("Intake: the answer ends in its own words, no plan line appended (CHAT-llm3) - job_id=%s",
                        job_id)
            _back = ""
        if _back:
            # a turn that said nothing is the step's own line alone, never "I could not settle this"
            assistant_text = _back if _said_nothing else flow.closed_with(assistant_text, _back)
    if _exec_state.submit_args and fea_path(_exec_state):
        # A "COMING SOON" ANALYSIS is said with the plan it is meshed by (as for static stress): the
        # plan's line is the application's, and a note the model wrote beside it would be lost
        from meshpipeline.application import purpose_map as _pm
        _note = _pm.coming_soon_note(flow.analysis_said(_said))
        if _note and _note not in assistant_text and not any(
                _note in str(m.get("content") or "") for m in _said if isinstance(m, dict)):
            assistant_text = f"{_note}\n\n{assistant_text}"
        if _mode != flow.MODE_FREE and assistant_text.rstrip().endswith(ap.PROCEED_ASK):
            # CFDREQ-37: A TYPED ANALYSIS IS SAID BACK ("a modal one please" to "What will you analyze?", or "make
            # it buckling" at the plan) - the analysis the plan carries, before the plan's lines, in one short
            # sentence the model writes under a guard; a click on an analysis button adds nothing
            from meshpipeline.agents.intake import step_ack as _SA
            _f = _SA.analysis_facts(_said, _exec_state.submit_args)
            if _f:
                _ack = await _SA.sentence(_f, session_id=_ctx.session_id, user_id=_ctx.owner_id)
                assistant_text = _SA.before_plan_line(assistant_text, _ack)
    if (_exec_state.submit_args and fea_path(_exec_state) and _mode != flow.MODE_FREE
            and not state.get("request_txt") and assistant_text.strip() in ap.PROCEED_ASKS):
        # CHAT-llm6: THE FIRST PLAN IS SAID IN THE MODEL'S OWN WORDS - one or two sentences on what the plan is, from
        # its own numbers, before the plan's line (nothing when the model cannot: the line alone, as before)
        _lead = await _rw.plan_lead(_said, session_id=_ctx.session_id, user_id=_ctx.owner_id,
                                    notes=list(state.get("user_notes") or []))
        if _lead:
            assistant_text = f"{_lead}\n\n{assistant_text.strip()}"
    _then_ask = ""
    if (_exec_state.submit_args and _mode != flow.MODE_FREE and not fea_path(_exec_state)
            and flow.cfd_declared(_said) and assistant_text.rstrip().endswith(ap.PROCEED_ASK)
            and flow.conditions_ask_after_plan(_said) and not _engineer_cfd(_exec_state)):
        # (on the AI mesh engineer's CFD session the engineer settles the fluid, the speed and the wall itself, in
        # its plan: no second voice asks them under the card - engines/cfd_engineer)
        # CFDREQ-37 (rulebook 122): THE CONDITIONS ARE ASKED AFTER THE PLAN - the plan stands on the proposal, and one
        # more message, under the card, says what it assumed, with its two buttons; nothing waits on it
        _then_ask = flow.conditions_question(_said)
    elif (_exec_state.submit_args and _mode != flow.MODE_FREE and not fea_path(_exec_state)
            and flow.cfd_declared(_said) and assistant_text.rstrip().endswith(ap.PROCEED_ASK)):
        # CFDREQ-37: THE CONDITIONS THE USER TYPED ARE SAID BACK before the plan line - the values the plan
        # really carries, in a sentence the model writes under a guard (the plain sentence when it cannot)
        from meshpipeline.agents.intake import conditions_reply
        assistant_text = await conditions_reply.said_back(
            _said, _exec_state.submit_args, assistant_text, first_plan=not state.get("request_txt"),
            session_id=_ctx.session_id, user_id=_ctx.owner_id)
    if (_exec_state.submit_args and fea_path(_exec_state) and _mode != flow.MODE_FREE
            and state.get("previous_run") and assistant_text.lstrip().startswith("Changed from the last run")):
        # CHAT-llm12: A CHANGE ASKED AFTER DELIVERY IS ANSWERED BY THE MODEL - what will change and where, from the
        # delivered mesh's numbers and the card's rows for this message - before the plan line (the app's "Changed
        # from the last run: ..." line alone when it cannot)
        _head, _sep, _plan = assistant_text.strip().rpartition("\n\n")
        _prev_run = state.get("previous_run")
        _prev_job = str(_prev_run.get("job_id") or "") if isinstance(_prev_run, Mapping) else ""
        _rev = await _rw.revision_reply(
            _said, SimpleNamespace(id=_ctx.session_id, owner_id=_ctx.owner_id, messages=_said,
                                   user_notes=list(state.get("user_notes") or []), job_id=None,
                                   intake_gate=None),
            job_id=_prev_job, user_id=_ctx.owner_id)
        if _rev and _sep:
            assistant_text = f"{_rev}\n\n{_plan}"
    # CHAT-llm11: the stage's stored record (read by this loop) is never words for the user - a paragraph quoting it
    # is left out of the answer
    if _rw.leaks(assistant_text):
        _kept = _rw.without_internal(assistant_text)
        logger.warning("Intake: the answer quoted the app's internal record ('%s'); that part left out (CHAT-llm11) - "
                       "job_id=%s", _rw.leaks(assistant_text), job_id)
        assistant_text = _kept or turn.unsettled_reply(_exec_state, _loop_result.exit)
    # a picture the model did not see is said by the application, in one line, never left to the model
    assistant_text = _with_no_vision_line(assistant_text, state_messages, shown=_pictures_shown)
    _had_usage = bool(_in_tokens or _out_tokens)
    _record = turn.TurnRecord(
        finish_reason=_policy.finish_reason or "unknown",
        usage=({"prompt_tokens": _in_tokens,
                "completion_tokens": _out_tokens,
                "total_tokens": _in_tokens + _out_tokens}
               if _had_usage else None),
        agent_run=_sanitize_run_record(_loop_result.record),
        search_events=_exec_state.search_events,
        public_trace=_public_trace_of(_trace_publisher),
        budget=_budget, assistant_text=assistant_text,
        transcript=turn.serialise_transcript(llm_messages, assistant_text),
        system_snapshot=system)
    # The gate sub-records the executor may have advanced during the loop.
    _ctx = dataclasses.replace(_ctx, selection=_exec_state.selection,
                               pending=_exec_state.pending, approval=_exec_state.approval)

    logger.info("Intake: response turn=%d finish_reason=%s chars=%d - job_id=%s",
                _budget.turn_number, _record.finish_reason, len(assistant_text), job_id)

    if _exec_state.submit_args:
        _requirements = normalise_submission(_exec_state.submit_args)
        logger.info(
            "Intake: submit_requirements complete - domain=%r engine=%r params=%r "
            "dimensionality=%s patches=%d request=%d chars review_brief=%d chars - job_id=%s",
            _requirements.domain, _requirements.mesh_engine, _requirements.engine_params,
            _requirements.dimensionality, len(_requirements.intake_patches),
            len(_requirements.request_txt), len(_requirements.review_brief_txt), job_id)
        _done = turn.completed_patch(_ctx, _record, _requirements, _exec_state.user_notes)
        if _then_ask:
            # stored as its own message after the plan's (agents/intake/message.persist_turn), sent as `then`
            _done["then_ask"] = _then_ask
        return _done

    if (_ctx.approval is not None and not _turn_moved_the_summary(_exec_state)
            and ap.revivable(_ctx.approval, user_msg_count=_ctx.user_msg_count)):
        # THE SUMMARY STANDS AGAIN: this turn's message withdrew it as a change, yet the turn
        # changed nothing - the intake answered and submitted nothing new - so the user's next
        # yes lands on the summary they are looking at, instead of being asked it again
        logger.info("Intake: the turn changed nothing - the summary %s stands again - job_id=%s",
                    (_ctx.approval or {}).get("id"), job_id)
        _ctx = dataclasses.replace(_ctx, approval=ap.revive(_ctx.approval,
                                                            user_msg_count=_ctx.user_msg_count))
    logger.info("Intake: asking question turn=%d - job_id=%s: %s",
                _budget.turn_number, job_id, assistant_text[:120])
    return turn.continuing_patch(_ctx, _record)


def _turn_moved_the_summary(st: IntakeExecutionState) -> bool:
    """Whether the turn moved anything a summary stands on: a submission, the engine selection
    proposed again, or the application's own question asked in place of a summary."""
    return (bool(st.submit_args) or st.selection_prompt is not None or st.notes_prompt is not None
            or "propose_engine_selection" in st.tools_invoked)


def _public_trace_of(publisher) -> list:
    drain = getattr(publisher, "session_events", None)
    if drain is None:
        return []
    try:
        return drain()
    except Exception:
        return []
