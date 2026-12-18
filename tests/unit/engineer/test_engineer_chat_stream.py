"""THE CHAT, LIVE (Areen, 17 Dec: the chat should feel like Claude): a talk turn's thinking lines and reply text stream
to the page as the model writes them; the checked reply still decides what is kept, and the page is told when it
differs from what streamed."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from meshpipeline.contracts import chat_push, live_reply
from meshpipeline.engineer.live import LiveReply, thinking_lines
from meshpipeline.engineer.ports import reply


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_thinking_lines_are_the_models_own_headings_or_first_sentences_and_wait_for_a_paragraph_to_end():
    summary = ("**Reading the question**\n\nThey ask whether the plate needs finer cells.\n\n"
               "The holes carry the load. So the walls matter most.\n\n**Still writ")
    assert thinking_lines(summary) == ["Reading the question", "The holes carry the load."]
    assert thinking_lines(summary + "ing this**\n\n") == ["Reading the question", "The holes carry the load.",
                                                          "Still writing this"]


def test_a_thinking_line_with_a_number_not_in_the_record_is_left_out():
    sent = []
    live = LiveReply(sent.append, lambda: [4.0, 2.5])
    live.started()
    live.thinking("**Checking 4 mm against the 2.5 mm walls**\n\n**Guessing about 31,000 elements**\n\n"
                  "**Looking at the holes**\n\n")
    assert sent[-1]["lines"] == ["Checking 4 mm against the 2.5 mm walls", "Looking at the holes"]


def test_the_reply_streams_word_by_word_paced_and_says_how_long_it_thought():
    sent, clock = [], _Clock()
    live = LiveReply(sent.append, lambda: [], clock=clock)
    live.started()
    clock.t += 3.0
    live.thinking("**Reading the question**\n\n")
    clock.t += 4.0
    live.tool_input("reply", {"message": "Yes"})
    clock.t += 0.1
    live.tool_input("reply", {"message": "Yes: 4 mm"})          # inside the pace: held
    assert sent[-1]["text"] == "Yes" and sent[-1]["thought_s"] == 7.0
    clock.t += 0.3
    live.tool_input("reply", {"message": "Yes: 4 mm everywhere", "plan": "4 mm everywhere"})
    assert sent[-1]["text"] == "Yes: 4 mm everywhere" and sent[-1]["plan"] == "4 mm everywhere"
    live.tool_input("look", {"views": ["iso"]})                  # another tool's input is not text
    clock.t += 0.5
    live.ended()
    assert sent[-1]["lines"] == ["Reading the question"]
    ph = live.phases()
    assert ph == [{"open_s": 0.0, "wait_s": 3.0, "think_s": 4.0, "write_s": 0.9}]


def test_the_page_is_told_when_the_words_kept_are_not_the_words_that_streamed():
    live = LiveReply(lambda p: None, lambda: [])
    live.started()
    live.tool_input("reply", {"message": "About 31,000 elements."})
    live.ended()
    live.started()                                               # sent back for the number, written again
    live.tool_input("reply", {"message": "About 20k-25k elements, as an estimate."})
    assert live.differs("About 20k-25k elements, as an estimate.")
    fresh = LiveReply(lambda p: None, lambda: [])
    fresh.started()
    fresh.tool_input("reply", {"message": "Yes:  4 mm."})
    assert not fresh.differs("Yes: 4 mm.")                       # spacing is never a correction


def test_the_anthropic_stream_hands_the_watcher_thinking_tool_input_and_nothing_unwatched():
    from meshpipeline.adapters.model_inference.protocols import anthropic as A

    events = [SimpleNamespace(type="thinking", thinking="**Reading**\n\n"),
              SimpleNamespace(type="content_block_start", index=1,
                              content_block=SimpleNamespace(type="tool_use", name="reply")),
              SimpleNamespace(type="input_json", partial_json='{"message": "Ye', snapshot={"message": "Ye"}),
              SimpleNamespace(type="input_json", partial_json='s"}', snapshot={"message": "Yes"})]

    class _Stream:
        def __aiter__(self):
            async def gen():
                for e in events:
                    yield e
            return gen()

        async def get_final_message(self):
            return SimpleNamespace(stop_reason="tool_use")

    seen = []

    class _W:
        def started(self):
            seen.append(("started",))

        def thinking(self, s):
            seen.append(("thinking", s))

        def tool_input(self, name, snap):
            seen.append(("tool", name, dict(snap)))

        def text(self, s):
            seen.append(("text", s))

    asyncio.run(A.consume_anthropic_stream(_Stream(), label="t"))
    assert seen == []                                            # nobody watching: nothing handed on
    with live_reply.watching(_W()):
        asyncio.run(A.consume_anthropic_stream(_Stream(), label="t"))
    assert seen[0] == ("started",) and ("thinking", "**Reading**\n\n") in seen
    assert seen[-2:] == [("tool", "reply", {"message": "Ye"}), ("tool", "reply", {"message": "Yes"})]


def test_a_watcher_that_raises_is_dropped_and_the_call_goes_on():
    class _Bad:
        def started(self):
            raise RuntimeError("page gone")

    with live_reply.watching(_Bad()):
        live_reply.started()                                     # never raises
        live_reply.thinking("x")


def test_the_live_push_carries_only_the_fields_the_socket_forwards_and_writes_tool_names_out():
    p = chat_push.live_payload("k1", {"text": "I set_size to 4 mm.", "lines": ["Reading"], "thought_s": 7.04,
                                      "secret": "no"})
    assert set(p) <= chat_push.FIELDS and p["status"] == chat_push.LIVE and p["thought_s"] == 7.0
    assert "secret" not in p and "set_size" not in p["text"]


@pytest.fixture
def _gmsh():
    pytest.importorskip("gmsh")


def test_a_talk_turn_streams_its_thinking_and_reply_and_keeps_its_phases(tmp_path, _gmsh):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session

    from meshpipeline.engineer.ports import Recorded

    final = "Yes: 4 mm everywhere is a sound start for this part."

    def streams(_messages):
        live_reply.started()
        live_reply.thinking("**Reading their question about 4 mm**\n\n**Weighing 77,777 elements**\n\n")
        live_reply.tool_input("reply", {"message": "Yes: 4 mm"})
        live_reply.tool_input("reply", {"message": final})
        return reply(("reply", {"message": final}))

    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([streams]), checker_passes())
    pushed = []
    s.on_live = pushed.append
    out = asyncio.run(s.talk("Is 4 mm everywhere a good start?"))
    assert out.messages == [final]
    assert pushed[-1]["text"] == final
    assert "Reading their question about 4 mm" in pushed[-1]["lines"]
    assert not any("77,777" in ln for p in pushed for ln in p["lines"])        # not a number of the record
    assert s.s["turns"][-1].get("corrected") is False
    rows = [json.loads(x) for x in s.timings.read_text().splitlines()]
    ph = [r for r in rows if r.get("role") == "talk_phases"]
    assert len(ph) == 1 and len(ph[0]["calls"]) == 1 and ph[0]["check_s"] is not None
    # the way to the model on its own (18 Dec: 15 s of a first call were a failed try's pause, and no phase said so)
    assert ph[0]["open_s"] == ph[0]["calls"][0]["open_s"] >= 0
    assert {"wait_s", "think_s", "write_s", "tools_s", "pictures_s", "total_s"} <= set(ph[0])


def test_a_reply_sent_back_for_a_number_is_marked_corrected_and_only_the_checked_one_is_kept(tmp_path, _gmsh):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session

    from meshpipeline.engineer.ports import Recorded

    wrong = "Expect exactly 31,337 elements at 4 mm."
    right = "4 mm everywhere is a sound start; the count comes with the first build."

    def first(_m):
        live_reply.started()
        live_reply.tool_input("reply", {"message": wrong})
        return reply(("reply", {"message": wrong}))

    def second(_m):
        live_reply.started()
        live_reply.tool_input("reply", {"message": right})
        return reply(("reply", {"message": right}))

    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([first, second]), checker_passes())
    pushed = []
    s.on_live = pushed.append
    out = asyncio.run(s.talk("Is 4 mm everywhere a good start?"))
    assert out.messages == [right] and s.s["turns"][-1]["corrected"] is True
    assert pushed[-1]["text"] == right                           # the bubble's text was replaced in place
    assert wrong not in json.dumps(s.s["chat"])                  # the record keeps only the checked reply


def test_the_chat_marks_a_corrected_reply_in_its_row_and_the_page_reads_it(tmp_path, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    rows, lives = [], []
    monkeypatch.setattr(REC, "restore", lambda sid, here: None)
    monkeypatch.setattr(REC, "save", lambda here, sid: None)
    monkeypatch.setattr(EC, "_write_owed", lambda sid, row: rows.append(dict(row)))
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k1"})
    monkeypatch.setattr(chat_push, "publish", lambda *a, **k: None)
    monkeypatch.setattr(chat_push, "publish_live", lambda sid, key, p: lives.append((key, p)))

    async def _talk(here, **k):
        k["on_live"]({"text": "Yes, 4", "lines": ["Reading"]})
        k["on_reply"]("Yes, 4 mm.", "", False, True)
        return "Yes, 4 mm.", "", None, False
    monkeypatch.setattr(EC, "_talk", _talk)
    EC.run_talk(session_id="s1", owner_id="u1", key="k1", text="Is 4 mm fine?")
    assert lives == [("k1", {"text": "Yes, 4", "lines": ["Reading"]})]
    assert rows[0]["corrected"] is True and rows[0]["reply"] == "Yes, 4 mm."
