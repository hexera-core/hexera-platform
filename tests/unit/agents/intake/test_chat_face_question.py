# Responsibility: Verify CHAT-N11 for a question asked with a face picked (dev, 12 Dec, sessions 3c40aa20 and 71ca8286,
#       exercise_jion.igs, "FEA please, static stress, 2 mm on the whole part"): Face_13 picked, "what will the size be
#       here?" was kept as the user's note n2 (the plan step kept every message that carries a face), so the notes had
#       a new one to read, the plan with them was pending again, and the settled plan's "1.18 mm - the 4.5 mm hole needs
#       it" at that face was said as "not worked out yet". A question about the mesh is a question with faces too:
#       nothing kept, answered with the picked faces from the plan as it stands. A request with faces stays a note.
# Boundaries: pure readers; the go reader's model is a stub that must not be asked.
from __future__ import annotations

import asyncio

import pytest

from meshpipeline.agents.intake import plan_go as PG
from meshpipeline.agents.intake import plan_talk as PT

ASKED = "what will the size be here?"


@pytest.mark.parametrize("words", [ASKED, "how fine will the mesh be here?", "what's the element size on this face",
                                   "how many elements through this wall?"])
def test_a_question_about_the_mesh_with_faces_picked_is_a_question_never_a_note(words):
    assert PT.reading(words, carries=True) == PT.QUESTION

    async def no_model(*_a, **_k):
        raise AssertionError("the model was asked")
    got = asyncio.run(PG.read(words, carries=True, ask_fn=no_model))
    assert got.reading == PT.QUESTION and got.by == PG.BY_CODE, got


@pytest.mark.parametrize("words", ["1 mm here", "make it finer here", "can you make it finer here?", "here",
                                   "finer on these", "would 0.5 mm do here?"])
def test_a_request_with_faces_picked_is_still_kept_as_a_note(words):
    assert PT.reading(words, carries=True) in (PT.NOTE, PT.BOTH)
