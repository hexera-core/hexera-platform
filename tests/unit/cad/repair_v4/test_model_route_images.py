# Responsibility: Prove the CRS model route carries IMAGES: `metered_call(images=...)` puts PNGs on the last user turn,
#                 each route's wire protocol receives its own image shape, and the ledger meters the images.
# Boundaries: hermetic. The only fake is the provider client (`test_model_route.Wire`); the router, pricing,
#             protocols and ledger run for real. The one LIVE call is devtools/validation/v4_eval/prove_model_images.py.
from __future__ import annotations

import asyncio
import base64
import io

import pytest

from meshpipeline.adapters.model_inference.messages import to_provider_messages
from meshpipeline.cad.repair_v4 import model_route
from meshpipeline.cad.repair_v4.model_ledger import WaveLedger
from meshpipeline.cad.repair_v4.model_route import (
    LedgerRefused,
    ModelImage,
    image_part,
    image_token_bound,
    images_in,
    user_turn,
    with_images,
)
from tests.unit.cad.repair_v4.test_model_route import ASTRA, wire  # noqa: F401 - the fixture

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png(w: int = 16, h: int = 16) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (255, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def _call(ledger, messages, *, images=None, ceiling=1.0):
    call = model_route.metered_call(ledger, "f1", ceiling, kind="verifier")
    return asyncio.run(call(messages, [], route=ASTRA, images=images, job_id="job-1"))


# --- the image value -------------------------------------------------------------------------------------------------


def test_bytes_base64_and_data_url_are_the_same_image():
    raw = png()
    b64 = base64.b64encode(raw).decode()
    assert ModelImage.of(raw) == ModelImage.of(b64) == ModelImage.of("data:image/png;base64," + b64)
    assert ModelImage.of(raw).size == (16, 16)
    assert ModelImage.of(raw).data_url() == "data:image/png;base64," + b64


@pytest.mark.parametrize("bad", [b"GIF89a....", "not base64 !!", "data:image/jpeg;base64,AAAA", b""])
def test_anything_but_a_png_is_refused(bad):
    with pytest.raises(ValueError):
        ModelImage.of(bad)


def test_an_unknown_detail_is_refused():
    with pytest.raises(ValueError):
        ModelImage(png(), "ultra")  # type: ignore[arg-type]


def test_the_token_bound_covers_both_openai_rules():
    # tile rule: 768x768 -> 4 tiles -> 765; patch rule: 24*24 = 576 patches x 2.5 = 1440. The larger wins.
    assert image_token_bound(768, 768) == 1440
    # a huge image: patches capped at 1536 x 2.5 = 3840, tiles at 2048 -> 768x768 -> 765
    assert image_token_bound(4000, 4000) == 3840
    assert image_token_bound(64, 64, detail="low") == 85
    # a long thin image: tiles grow with the long side
    assert image_token_bound(2048, 256) >= 85 + 170 * 12


# --- the neutral turn ------------------------------------------------------------------------------------------------


def test_user_turn_puts_each_label_before_its_image():
    turn = user_turn("compare", [ModelImage(png(), "high", "before"), png()])
    kinds = [(p["type"], p.get("text")) for p in turn["content"]]
    assert kinds == [("text", "compare"), ("text", "before"), ("image_url", None), ("image_url", None)]
    assert turn["content"][2]["image_url"]["detail"] == "high"


def test_with_images_appends_to_the_last_user_turn_and_copies():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "first"},
                {"role": "assistant", "content": "a"}, {"role": "user", "content": "look"}]
    out = with_images(messages, [png()])
    assert messages[-1] == {"role": "user", "content": "look"}, "the caller's messages were changed"
    assert out[1] == messages[1]
    assert [p["type"] for p in out[-1]["content"]] == ["text", "image_url"]
    assert with_images([{"role": "system", "content": "s"}], [png()])[-1]["role"] == "user"


def test_images_in_counts_and_bounds_every_image():
    messages = [user_turn("a", [png(768, 768)]), user_turn("b", [png(64, 64), png(64, 64)])]
    n, tokens = images_in(messages)
    assert n == 3 and tokens == 1440 + 2 * image_token_bound(64, 64)


def test_the_chat_completions_providers_get_the_chat_image_shape_unchanged():
    # deepinfra/deepseek speak chat completions: the neutral part IS their wire shape
    turn = user_turn("x", [png()])
    assert to_provider_messages([turn])[0]["content"][1] == image_part(png())
    assert to_provider_messages([turn])[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


# --- through the real router to the (fake) wire ------------------------------------------------------------------------


def test_metered_call_sends_images_to_the_responses_wire_with_detail(wire):  # noqa: F811
    model_route.install_router()
    ledger = WaveLedger.for_test(cap_usd=100.0)
    raw = png(32, 32)
    priced = _call(ledger, [{"role": "system", "content": "judge"}, {"role": "user", "content": "same part?"}],
                   images=[ModelImage(raw, "high", "before"), ModelImage(raw, "low", "after")])
    assert not priced.reply.failure_marker
    [req] = wire.requests
    assert req["model"] == "gpt-6-astra"
    [item] = req["input"]
    url = "data:image/png;base64," + base64.b64encode(raw).decode()
    assert item["content"] == [
        {"type": "input_text", "text": "same part?"},
        {"type": "input_text", "text": "before"},
        {"type": "input_image", "image_url": url, "detail": "high"},
        {"type": "input_text", "text": "after"},
        {"type": "input_image", "image_url": url, "detail": "low"},
    ]


def test_the_ledger_records_the_images_of_a_settled_call(wire):  # noqa: F811
    model_route.install_router()
    ledger = WaveLedger.for_test(cap_usd=100.0)
    _call(ledger, [user_turn("look", [png(768, 768)])], images=[png(768, 768)])
    [row] = ledger.entries()
    assert (row["kind"], row["images"], row["image_tokens_est"]) == ("verifier", 2, 2 * 1440)
    # the money is still the provider's billed usage (1000 in, 100 out on astra), images inside input_tokens
    assert row["usd"] == pytest.approx((1000 * 10 + 100 * 50) / 1e6)


def test_a_text_only_call_records_no_images(wire):  # noqa: F811
    model_route.install_router()
    ledger = WaveLedger.for_test(cap_usd=100.0)
    _call(ledger, [{"role": "user", "content": "hi"}])
    [row] = ledger.entries()
    assert (row["images"], row["image_tokens_est"]) == (0, 0)


def test_large_images_raise_the_reservation_until_the_ledger_refuses(wire):  # noqa: F811
    model_route.install_router()
    big = png(4000, 4000)                     # 3840 tokens bound each, above the flat 2000
    ceiling = 0.30                            # fits 4096 out x $50 + one big image at $12.50/M, not 40
    with pytest.raises(LedgerRefused):
        _call(WaveLedger.for_test(cap_usd=100.0), [{"role": "user", "content": "x"}], images=[big] * 40,
              ceiling=ceiling)
    assert wire.requests == [], "a refused call reached the provider"
    _call(WaveLedger.for_test(cap_usd=100.0), [{"role": "user", "content": "x"}], images=[big], ceiling=ceiling)
    assert len(wire.requests) == 1


def test_a_malformed_image_fails_before_the_ledger_or_the_wire(wire):  # noqa: F811
    model_route.install_router()
    ledger = WaveLedger.for_test(cap_usd=100.0)
    with pytest.raises(ValueError):
        _call(ledger, [{"role": "user", "content": "x"}], images=[b"not a png"])
    assert wire.requests == [] and ledger.entries() == [] and ledger.reserved_usd() == 0.0
