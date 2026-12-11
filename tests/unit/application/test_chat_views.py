# Responsibility: Verify the pictures kept for the chat after delivery (CHAT-llm10, CHAT-llm12): which of the
# reviewer's pictures are kept and in what order, that a flat fill with no mesh lines is never kept (the reviewer's
# whole-body comparison, a model-route review that came back as flat blue fills), their keys and index, and reading
# them back as data URLs.
# Boundaries: pictures drawn here with PIL; the object store is a dict.
from __future__ import annotations

import base64
import json

from PIL import Image, ImageDraw

from meshpipeline.application import chat_views as CV


def _flat(path, colour=(0, 102, 255)):
    im = Image.new("RGB", (400, 300), (255, 255, 255))
    ImageDraw.Draw(im).rectangle([60, 50, 340, 250], fill=colour)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


def _meshed(path, colour=(0, 102, 255)):
    im = Image.new("RGB", (400, 300), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([60, 50, 340, 250], fill=colour)
    for x in range(60, 341, 14):
        d.line([x, 50, x, 250], fill=(0, 0, 0))
    for y in range(50, 251, 14):
        d.line([60, y, 340, y], fill=(0, 0, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


def test_the_rule_is_cited():
    assert CV.RULE == "CHAT-llm10" and CV.MAX_VIEWS == 4


def test_a_flat_fill_has_no_mesh_lines_and_a_meshed_view_has(tmp_path):
    flat, meshed = _flat(tmp_path / "f.png"), _meshed(tmp_path / "m.png")
    assert CV.line_share(flat) < CV.MIN_LINE_SHARE <= CV.line_share(meshed)
    assert not CV.shows_lines(flat) and CV.shows_lines(meshed)


def test_an_empty_or_unreadable_picture_is_not_shown(tmp_path):
    Image.new("RGB", (100, 100), (255, 255, 255)).save(tmp_path / "blank.png")
    (tmp_path / "bad.png").write_bytes(b"not a png")
    assert CV.line_share(tmp_path / "blank.png") == 0.0 and not CV.shows_lines(tmp_path / "bad.png")


def test_pick_keeps_the_cad_views_then_the_first_and_last_screens_and_never_a_flat_fill(tmp_path):
    review = tmp_path / "review_1"
    _flat(review / "cad" / "cad_compare_body.png", colour=(201, 204, 209))   # the whole body, drawn without lines
    _meshed(review / "cad" / "cad_compare_thin.png")
    _meshed(review / "001.png")
    _flat(review / "002.png")
    _meshed(review / "003.png")
    _flat(review / "004.png")                                                  # the last screen: a flat blue fill
    got = CV.pick(tmp_path)
    names = [p.name for p, _c in got]
    assert names == ["cad_compare_thin.png", "001.png", "003.png"]
    assert all(c for _p, c in got) and len(got) <= CV.MAX_VIEWS


def test_pick_takes_the_latest_review_and_is_empty_without_one(tmp_path):
    assert CV.pick(tmp_path) == []
    _meshed(tmp_path / "review_1" / "001.png")
    assert [p.parent.name for p, _c in CV.pick(tmp_path)] == ["review_1"]


def test_planned_keys_each_picture_under_the_job_and_writes_the_index(tmp_path):
    _meshed(tmp_path / "review_1" / "001.png")
    _meshed(tmp_path / "review_1" / "002.png")
    scratch: list = []
    got = CV.planned("job-1", tmp_path, scratch)
    keys = [k for _l, k, _t, _p in got]
    assert keys == ["jobs/job-1/chat_views/0.png", "jobs/job-1/chat_views/1.png", "jobs/job-1/chat_views/index.json"]
    index = json.loads(scratch[0].read_text())
    assert [v["key"] for v in index["views"]] == keys[:2]
    assert CV.planned("job-1", tmp_path / "none", []) == []


def test_view_urls_reads_the_kept_pictures_back_and_ignores_keys_of_another_job(monkeypatch):
    png = b"\x89PNG-bytes"
    store = {"jobs/j/chat_views/index.json": json.dumps({"views": [
        {"key": "jobs/j/chat_views/0.png", "caption": "the delivered mesh at its thinnest place"},
        {"key": "jobs/other/chat_views/0.png", "caption": "not this job"}]}).encode(),
        "jobs/j/chat_views/0.png": png}

    class Store:
        def get_bytes(self, *, object_key):
            return store[object_key]
    import meshpipeline.contracts.object_storage as OS
    monkeypatch.setattr(OS, "get_object_store", lambda: Store())
    got = CV.view_urls("j")
    assert got == [("the delivered mesh at its thinnest place",
                    "data:image/png;base64," + base64.b64encode(png).decode())]
    assert CV.view_urls("missing") == []
