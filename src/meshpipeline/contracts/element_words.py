"""CHAT-N2: THE ONE SET OF WORDS FOR A HEXAHEDRAL (BRICK) SOLID ELEMENT.

Dev, 12 Dec: "hex mesh, 4 mm" was read as an FEA solid model ("Okay, an FEA mesh") while "brick mesh, 4 mm" was asked
"What is the mesh for - structural FEA, thermal, or CFD?". Each reader kept its own list: the purpose reader
(application/purpose_map) took "hex mesh" and "brick elements" but not "brick mesh" or "bricks"; the model reader
(agents/intake/model_spec_reader) took any "brick". One engineer's word for the same element is one word everywhere:
hex, hexes, hexa, hexahedra / hexahedral, brick / bricks / brick elements, CHEXA (Nastran), C3D8 / C3D8R / C3D20
(Abaqus). A part's name is not the element: a hex nut, a hex bolt, a hex key, a brick wall; nor is a CFD mesh's
name ("hex core").
"""
from __future__ import annotations

import re

RULE = "CHAT-N2"

#: what follows "hex" or "brick" when it names a part or a feature, never the element
_PART_AFTER = (r"(?![- ]?(?:nuts?|bolts?|heads?|keys?|sockets?|screws?|bars?|stock|shafts?|standoffs?|spacers?|caps?|"
               r"drives?|wrench\w*|bits?|holes?|pockets?|bosses|boss|recess\w*|walls?|work|layers?|patterns?|"
               r"houses?|buildings?|paving|pavers?|"
               # a CFD mesh's own name (hex core: the flow volume's hexahedral core), never an FEA solid's element
               r"cores?)\b)")
#: the words, as one regex source (case is ignored wherever it is compiled)
HEX_WORDS = (r"\b(?:hex(?:a|es)?" + _PART_AFTER + r"|hexahedr\w*|bricks?" + _PART_AFTER +
             r"|chexa|c3d(?:8|20|27)\w*)\b")
HEX_RX = re.compile(HEX_WORDS, re.IGNORECASE)


def says_hex(text: str) -> bool:
    """Whether the words name the hexahedral (brick) element."""
    return bool(HEX_RX.search(str(text or "")))
