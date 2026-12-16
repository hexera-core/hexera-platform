# Responsibility: Fast checks of the engineer's rules with no mesher: every number needs a source, the acceptance list and the keep-the-best rule, engines by what they do, the hex core's mapping of commands onto its plan, and a scan that no engineer code reads the user's words with word lists or patterns.
# Boundaries: pure functions and a source scan; no gmsh, no model.
# Collaborates with: meshpipeline.engineer.controls, .acceptance, .catalog, .routes.hexcore.
from __future__ import annotations

import ast
from pathlib import Path

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import catalog as CAT
from meshpipeline.engineer.controls import Checker, check_source, quote_found
from meshpipeline.engineer.routes.hexcore import plan_overrides

ENGINEER = Path(__file__).resolve().parents[3] / "src" / "meshpipeline" / "engineer"


def _checker(said=("make the plate 3 mm",), looks=("L1",)):
    return Checker(lambda ref: ref in {"all", "P1", "P2", "F1", "E1"}, 100.0, list(said), set(looks),
                   set(CAT.ENGINES))


def test_every_number_needs_a_source_and_a_quote_must_be_the_users():
    c = _checker()
    ok = {"op": "size", "where": ["P1"], "size_mm": 3, "sources": {"size_mm": {"from": "user", "quote": "plate 3 mm"}}}
    assert c.review(ok)[0] == []
    no_source = {"op": "size", "where": ["P1"], "size_mm": 3}
    assert c.review(no_source)[0]
    made_up = {"op": "size", "where": ["P1"], "size_mm": 3, "sources": {"size_mm": {"from": "user", "quote": "3 mm on the boxes"}}}
    assert "not in the user's words" in c.review(made_up)[0][0]
    bad_look = {"op": "size", "where": ["P1"], "size_mm": 3, "sources": {"size_mm": {"from": "measured", "look": "L9"}}}
    assert "L9" in c.review(bad_look)[0][0]
    unknown_place = {"op": "size", "where": ["P7"], "size_mm": 3,
                     "sources": {"size_mm": {"from": "derived", "how": "half the 6 mm plate"}}}
    assert c.review(unknown_place)[0]
    assert check_source({"from": "derived", "how": "x"}, said=[], looks=set())          # a derivation is written out
    assert quote_found("Plate 3 MM", ["make the plate 3 mm"])


def test_physical_limits_warn_and_a_huge_count_needs_the_users_own_number():
    c = _checker()
    steep = {"op": "growth", "rate": 2.5, "sources": {"rate": {"from": "derived", "how": "the user wants it fast"}}}
    problems, warnings = c.review(steep)
    assert not problems and warnings
    huge = {"op": "count_target", "elements": 50_000_000,
            "sources": {"elements": {"from": "derived", "how": "fine enough for anything"}}}
    assert "OK" in c.review(huge)[0][0]
    flow = {"op": "flow", "direction": "sideways", "sources": {"direction": {"from": "derived", "how": "the chord is x"}}}
    assert c.review(flow)[0]


def test_the_best_mesh_is_kept_unless_a_rebuild_is_better_where_it_failed_and_no_worse_elsewhere():
    best = {"A1": 0.2, "A2": 0.0}
    assert ACC.better({"A1": 0.05, "A2": 0.0}, best)
    assert not ACC.better({"A1": 0.05, "A2": 0.3}, best)        # fixed one line, broke another
    assert not ACC.better({"A1": 0.2, "A2": 0.0}, best)         # no gain
    line = {"id": "A1", "measure": {"what": "element_size", "where": ["P1"]}, "target": 3.0, "tolerance_pct": 10}
    assert ACC.within(line, 3.2) and not ACC.within(line, 3.5)
    assert ACC.miss(line, 3.5) > 0 and ACC.miss(line, 3.1) == 0
    assert ACC.check_line({"id": "A2", "measure": {"what": "a_wish"}}, lambda r: True)


def test_engines_are_offered_by_what_they_do_and_the_plan_line_is_short():
    cfd = {r["engine"] for r in CAT.describe("cfd")}
    assert {"bodyfit", "gmsh_cfd", "snappy", "cfmesh", "snapgrid"} <= cfd and "gmsh" not in cfd
    assert CAT.default_engine("cfd") == "bodyfit" and CAT.default_engine("fea") == "gmsh"
    assert CAT.line("gmsh_cfd", True) == "Engine: gmsh only, as you asked"
    assert CAT.line("bodyfit", False) == "Engine: hex core"
    ok, why = CAT.check_choice("snappy", "cfd", {"bodyfit", "gmsh_cfd"})
    assert not ok and "not connected" in why
    assert not CAT.check_choice("gmsh_cfd", "fea", {"gmsh", "gmsh_cfd"})[0]


def test_the_hex_core_takes_the_engineers_wall_size_layers_flow_and_says_what_it_cannot_do():
    scene = {"parts": [{"id": "P1"}], "faces": [{"id": "F1", "parts": ["P1"]}, {"id": "F2", "parts": ["P1"]}]}
    plan = {"wall_m": 0.004, "min_m": 0.001, "far_m": 0.4, "layers": 5, "first_m": 6e-4, "layer_growth": 1.2,
            "growth_rate": 0.2, "estimated_cells": 400_000}
    applied: list = []
    got = plan_overrides(plan, [
        {"id": "C1", "op": "size", "where": ["all"], "size_mm": 6.0},
        {"id": "C2", "op": "layers", "where": ["all"], "count": 7, "first_mm": 0.05, "growth": 1.2},
        {"id": "C3", "op": "size", "where": ["F2"], "size_mm": 0.5},
        {"id": "C4", "op": "size", "where": [{"box": [100, -50, -50, 400, 250, 50]}], "size_mm": 10},
        {"id": "C5", "op": "growth", "rate": 1.3},
        {"id": "C6", "op": "flow", "direction": "+x"},
    ], scene, applied)
    assert abs(got["wall_m"] - 0.006) < 1e-12 and got["layers"] == 7 and abs(got["first_m"] - 5e-5) < 1e-12
    assert got["layers_typed"] and "7 layers" in got["layer_words"]
    # a box is its own refinement region now (275831399: the planner's wake box stays as it was)
    (reg,) = got["regions"]
    assert abs(reg["m"] - 0.01) < 1e-12 and reg["id"] == "C4" and reg["box"][0] == 0.1
    assert abs(got["growth_rate"] - 0.3) < 1e-12
    done = {a["id"]: a["done"] for a in applied}
    # a size on faces is honoured as a face mark (16 Dec: the hex core's VER-mark7 path)
    assert done == {"C1": True, "C2": True, "C3": True, "C4": True, "C5": True, "C6": True}
    assert got["_face_sizes"] == [{"id": "C3", "faces": ["F2"], "mm": 0.5}]
    assert plan["wall_m"] == 0.004                                   # the planner's own plan is not changed in place


# ---------------------------------------------------------------------------------------------------- the scan
#: names that carry the user's words through the engineer
_WORDS = ("words", "said", "quote", "user")


def _mentions_words(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and any(w in n.id.lower() for w in _WORDS) or
               isinstance(n, ast.Attribute) and any(w in n.attr.lower() for w in _WORDS) or
               isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in _WORDS
               for n in ast.walk(node))


def _string_list(node: ast.AST) -> bool:
    return isinstance(node, (ast.List, ast.Tuple, ast.Set)) and len(node.elts) >= 2 and all(
        isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts)


def test_no_engineer_code_reads_the_users_words_with_word_lists_or_patterns():
    """The model reads meaning; code only checks that a quoted number is in the user's words (quote_found) and asks
    the platform's own yes reader whether a reply is a plain yes. Nothing else may match the user's words."""
    found = []
    # the engineer package, plus the code that carries the user's words to it on the FEA solid route (addendum 1)
    beside = [ENGINEER.parent / "application" / "engineer_chat.py", ENGINEER.parent / "engines" / "fea_engineer.py"]
    for path in [*sorted(ENGINEER.rglob("*.py")), *beside]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(ENGINEER).as_posix() if ENGINEER in path.parents else path.name
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) else [])
                if any(n in ("re", "regex", "fnmatch", "difflib") for n in names if n):
                    found.append(f"{rel}:{node.lineno} imports a pattern matcher")
            if isinstance(node, ast.FunctionDef):
                if node.name == "quote_found" and rel == "controls.py":
                    continue
                for sub in ast.walk(node):
                    if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr in ("lower", "casefold", "upper", "startswith", "endswith", "split",
                                                  "find", "count")
                            and _mentions_words(sub.func.value)):
                        found.append(f"{rel}:{sub.lineno} {node.name}() reads the user's words with .{sub.func.attr}()")
                    if isinstance(sub, ast.Compare) and any(isinstance(o, (ast.In, ast.NotIn)) for o in sub.ops):
                        left, right = sub.left, sub.comparators[0]
                        if ((isinstance(left, ast.Constant) and isinstance(left.value, str) and _mentions_words(right))
                                or (_string_list(right) and _mentions_words(left))):
                            found.append(f"{rel}:{sub.lineno} {node.name}() matches words against a word list")
    assert not found, "\n".join(found)
