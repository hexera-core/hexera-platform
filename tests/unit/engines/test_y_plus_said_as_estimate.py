# Responsibility: Verify that before a solve the product never states a bare y+ ("y+ of 1", "y+ about 1"): only the
# solver measures y+, so every pre-solve y+ it says - design facts, rows, replies, cards, notes - is "y+ estimate of
# about N" (a typed aim is "your y+ target of N").
import ast
import re
from pathlib import Path

from meshpipeline.engines import mesh_requirements as MR

SRC = Path(__file__).resolve().parents[3] / "src" / "meshpipeline"

#: a y+ said as if it were known: "y+ of 1", "y+ about 1", "y+ around 1", "y+ ~1", "y+ near 1"
BARE = re.compile(r"y\+\s*(?:of|about|around|near|≈|~)", re.I)
#: the user's own words, and the rule's own example of what not to say, are quoted: '...', "..." or “...”
#: (an apostrophe, as in "they're", opens no quote; a double-quoted span may wrap onto the next line)
QUOTED = re.compile(r"(?<![A-Za-z])'[^'\n]*'|\"[^\"]*\"|“[^”]*”")
QUOTE_OPEN = ("'", '"', "“")


def _said_strings(path: Path):
    """(line, text) of every string the code can say: each literal and f-string piece, docstrings left out."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for n in ast.walk(tree):
        body = getattr(n, "body", None)
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and body and \
                isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            docs.add(id(body[0].value))
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            yield n.lineno, n.value


def _bare(text: str) -> list[str]:
    quoted = [m.span() for m in QUOTED.finditer(text)]
    # a quote that opens right on the y+ ("y+ around 1" -> 1) is quoted whatever stray quote marks came before it
    return [text[max(0, m.start() - 30):m.end() + 20] for m in BARE.finditer(text)
            if not any(a <= m.start() < b for a, b in quoted)
            and text[max(0, m.start() - 1):m.start()] not in QUOTE_OPEN]


def test_no_string_the_product_says_holds_a_bare_pre_solve_y_plus():
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for line, text in _said_strings(path):
            found += [f"{path.relative_to(SRC)}:{line}: ...{bit}..." for bit in _bare(text)]
    assert not found, "say 'y+ estimate of about N' (or 'your y+ target of N'):\n" + "\n".join(found)


def test_the_ban_catches_the_old_words_and_lets_quotes_through():
    assert _bare("From your flow conditions: y+ of about 1 at the walls")
    assert _bare("first layer 0.02 mm high, its centre at y+ about 2")
    assert _bare("a wall-resolved y+~1 case")
    assert not _bare("From your flow conditions: y+ estimate of about 1 at the walls")
    assert not _bare("your y+ target of 1 suits a resolved wall")
    assert not _bare("They: 'y+ of 1 on the walls please' -> 'I've kept a y+ estimate of about 1'")
    assert not _bare("the y+ they're after: \"y+ around 1\" -> 1")


def test_the_cfd_design_step_says_its_y_plus_as_an_estimate():
    assert MR._layer_words("y_plus", 1.0) == "y+ estimate of about 1 at the walls"
    assert MR._layer_words("y_plus", 50.0) == "y+ estimate of about 50 at the walls"
