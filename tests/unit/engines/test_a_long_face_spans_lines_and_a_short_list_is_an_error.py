# Responsibility: A polyMesh faces file is read whole, including the long faces refineMesh's transition cells make, and a short read raises rather than answering.
# Owns: engines/bodyfit/measure.read_faces.
# Boundaries: parsing only. What the faces are then measured for is the chord-scan tests' business.
"""A 67-vertex face appeared in the first mesh this route built with a refined sub-box.

OpenFOAM writes a short face as `4(a b c d)` on one line, and a LONG one as a count, then `(`, then
ONE VERTEX PER LINE. `refineMesh` makes long faces where the refined set meets the coarse mesh - the
polyhedral transition cells - so the long form is not an exotic case here, it is the signature of the
very lever this route depends on.

The first reader matched line by line and silently dropped that face, leaving the list one short of
what `boundary` declares. It surfaced as an IndexError in the caller, which was LUCK: a reader that
quietly returns a short list gives a wrong answer to every question asked of it afterwards. So the
declared count is now checked, and a mismatch raises.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.bodyfit.measure import read_faces

HEAD = """FoamFile
{
    version 2.0; format ascii; class faceList;
    location "constant/polyMesh"; object faces;
}

"""


def _write(tmp_path, body: str):
    d = tmp_path / "polyMesh"
    d.mkdir(parents=True, exist_ok=True)
    (d / "faces").write_text(HEAD + body)
    return d


def test_short_faces_on_one_line_each(tmp_path):
    d = _write(tmp_path, "3\n(\n4(0 1 2 3)\n4(4 5 6 7)\n3(8 9 10)\n)\n")
    conn, sizes = read_faces(d)
    assert list(sizes) == [4, 4, 3]
    assert list(conn) == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_a_long_face_written_one_vertex_per_line(tmp_path):
    """The form the first reader dropped. Seven vertices is enough to prove the shape; the real
    one had 67."""
    body = "2\n(\n4(0 1 2 3)\n7\n(\n10\n11\n12\n13\n14\n15\n16\n)\n)\n"
    conn, sizes = _mesh = read_faces(_write(tmp_path, body))
    assert list(sizes) == [4, 7], (
        "a face written as a count then a parenthesised list one vertex per line must be read")
    assert list(conn) == [0, 1, 2, 3, 10, 11, 12, 13, 14, 15, 16]


def test_the_two_forms_mixed_in_one_file(tmp_path):
    body = ("4\n(\n3(0 1 2)\n5\n(\n20\n21\n22\n23\n24\n)\n4(7 8 9 10)\n"
            "6\n(\n30\n31\n32\n33\n34\n35\n)\n)\n")
    conn, sizes = read_faces(_write(tmp_path, body))
    assert list(sizes) == [3, 5, 4, 6]
    assert len(conn) == 18


def test_a_declared_count_that_does_not_match_raises(tmp_path):
    """A short list is not a result. This is the check whose absence let a face vanish."""
    d = _write(tmp_path, "3\n(\n4(0 1 2 3)\n4(4 5 6 7)\n)\n")
    with pytest.raises(ValueError, match="declares 3 faces and 2 were read"):
        read_faces(d)


def test_a_face_whose_vertex_count_is_wrong_raises(tmp_path):
    d = _write(tmp_path, "1\n(\n4(0 1 2)\n)\n")
    with pytest.raises(ValueError, match="declares 4 vertices and carries 3"):
        read_faces(d)


def test_a_face_with_no_list_after_its_count_raises(tmp_path):
    d = _write(tmp_path, "1\n(\n4\n)\n")
    with pytest.raises(ValueError, match="no list follows"):
        read_faces(d)


def test_a_file_with_no_list_at_all_raises(tmp_path):
    d = _write(tmp_path, "\n")
    with pytest.raises(ValueError, match="no list at all"):
        read_faces(d)


def test_an_empty_list_is_read_as_empty_and_not_as_an_error(tmp_path):
    """A region with no faces is a legal thing to read; it is a SHORT list that is not."""
    conn, sizes = read_faces(_write(tmp_path, "0\n(\n)\n"))
    assert len(sizes) == 0 and len(conn) == 0
