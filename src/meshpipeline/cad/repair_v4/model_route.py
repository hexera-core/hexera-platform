# Responsibility: Put the REAL model router under the v4 proposer, outside a server process, and refuse to start a
#                 model arm that could not reach it; and carry IMAGES on that route, metered.
# Owns: `require_model_key`, `install_router`, `probe_route_chain`, `NoModelKey`, `metered_call` and the image
#       input (`ModelImage`, `image_part`, `user_turn`, `image_token_bound`).
# Boundaries: it composes the router the API composes (`CachingModelRouter` over the OpenAI-compatible adapter,
#             a local capacity controller) and nothing else. It invents no credential path: the key is whatever
#             `settings.providers.OPENAI_API_KEY` read from the environment when it was imported.
"""The proposer's route to a model.

`AIProposer` calls `contracts.model_inference.call_repair_v4_propose`, which asks the INSTALLED router. A server
installs one in `runtime.composition`; a wave shard (`devtools/validation/v4_eval/run_arm.py`) is not a server, so
without this module a `search_ai` shard fails on its first round with "no model router configured" - which the
proposer reads as a failed round, three in a row end the AI for that file, and the arm quietly degrades into
`search_det`. `require_model_key` stops that at the START of the shard instead.

IMAGES ON THE CRS ROUTE (CRS v5, plan 2026-12-02 section 4; the verifier sees before/after renders)::

    call = metered_call(ledger, file_id, ceiling_usd, kind="verifier")
    priced = await call(messages, tools, route="openai:gpt-6-astra",
                        images=[png_bytes, ModelImage.of(b64, detail="low", label="after, site S1")])

`images` (PNG bytes, base64 PNG text, a `data:image/png;base64,` URL, or a `ModelImage`) are appended, in order, to
the LAST user turn of `messages` (a string content becomes a text part first); a `ModelImage` with a `label` is
preceded by that label as a text part, so the model can tell the pictures apart. Images may also be put in the
messages directly with `user_turn(text, images)` / `image_part(img)`. Either way the turn is the product's NEUTRAL
(chat-shaped) conversation: `{"type": "image_url", "image_url": {"url": <data url>, "detail": ...}}`. Each route's
wire protocol translates it: the `openai` routes (every route in `REPAIR_V4_PROPOSE_ROUTES`) speak Responses, which
flattens it to `{"type": "input_image", "image_url": <data url>, "detail": ...}`
(`protocols/responses_request._content_part`); the chat-completions providers send the chat shape unchanged.

METERING. The reservation counts every image in the final messages at `image_token_bound` (an upper bound from the
PNG's own size over OpenAI's tile and patch rules) instead of the proposer's flat 2000 when that is larger; the
settled row carries `images` and `image_tokens_est` beside the provider-billed `input_tokens` (which already include
the image tokens; the provider does not break them out). Nothing is sent that is not a PNG: a malformed image raises
`ValueError` before the ledger is touched.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal


class NoModelKey(RuntimeError):
    """A model arm was asked for but this process holds no model credential."""


def require_model_key(key: str | None = None) -> str:
    """The model key this process holds, or NoModelKey. `key` is for tests; the default reads the provider setting."""
    if key is None:
        from meshpipeline.settings import providers as provcfg

        key = provcfg.OPENAI_API_KEY
    if not key or not key.strip():
        raise NoModelKey(
            "a model arm needs OPENAI_API_KEY in the shard's environment and none is set. The v4 VM carries no "
            "model key unless the launcher names a Secret Manager secret (v4-model-secret metadata -> secret.env)")
    return key


#: () -> (the real router module, a fresh capacity controller): composed by the process that runs a wave
#: (`set_wave_router_parts(crs_wave.wave_router_parts)`), so this product module imports no adapter
_wave_parts: Any = None


def set_wave_router_parts(parts: Any) -> None:
    global _wave_parts
    _wave_parts = parts


def install_router(*, inner: Any = None) -> Any:
    """Install the router the proposer's calls go through, and the capacity controller it admits against.

    `inner` defaults to the real router module (`adapters.model_inference.router`); tests pass nothing and fake the
    PROVIDER CLIENT beneath it, so the router's pricing, retry and normalisation all run for real. The wrapper is the
    same `CachingModelRouter` the API installs, whose `call_repair_v4_propose` forwards without recording (a replayed
    answer would cost $0 against the ledger). Returns the installed router."""
    from meshpipeline.contracts import model_capacity, model_inference
    from meshpipeline.contracts.decision_cache import CachingModelRouter

    if _wave_parts is None:
        raise RuntimeError("install_router needs the wave's router parts composed first "
                           "(model_route.set_wave_router_parts(adapters/model_inference/crs_wave.wave_router_parts))")
    real_router, capacity_controller = _wave_parts()
    model_capacity.set_capacity_controller(capacity_controller)
    installed = CachingModelRouter(inner if inner is not None else real_router, model_of=lambda step: "",
                                   store=_NoRecords(), mode="off")
    model_inference.set_model_router(installed)
    return installed


class _NoRecords:
    """A decision store that keeps nothing: the wave never records or replays a model answer."""

    def get(self, key: str) -> None:
        return None

    def put(self, key: str, value: Any) -> None:
        return None


#: the ledger file id every route-probe call is settled under (kind `route_probe`), so a shard's probe spend is on
#: the same books as its files' and inside the same wave cap
ROUTE_PROBE_FILE_ID = "_route_probe"
#: the most a shard's probes may spend between them (each call reserves its full output allowance up front)
ROUTE_PROBE_USD_CEILING = 1.00


def probe_route_chain(routes: Sequence[str], *, ledger: Any) -> str:
    """The first route that passes the tool-and-image probe (`proposer.select_route`), or NoUsableRoute.

    METERED: every probe call is admitted against the shard's `ledger` before it is sent and settled with the
    router's priced reply after (file id `ROUTE_PROBE_FILE_ID`, kind `route_probe`); a call that failed unbilled is
    released. The ledger is REQUIRED - Task 49 found these startup calls were the one paid call outside the books.
    A probe the ledger has no room for is not sent, and counts as that route failing its probe."""
    from meshpipeline.cad.repair_v4.proposer import select_route

    return asyncio.run(select_route(list(routes), call=metered_call(ledger, ROUTE_PROBE_FILE_ID,
                                                                    ROUTE_PROBE_USD_CEILING, kind="route_probe")))


class LedgerRefused(RuntimeError):
    """The ledger had no room for a call; it was not sent."""


def metered_call(ledger: Any, file_id: str, ceiling_usd: float, *, kind: str,
                 max_output_tokens: int | None = None) -> Any:
    """A `call_repair_v4_propose` that is admitted by `ledger` before it is sent and settled (or released) after,
    for model calls that do not go through an `AIProposer` (the route probe, v5's describe and agent calls).
    `max_output_tokens` LOWERS the call's output allowance, and the reservation with it (v5's agent: one call has to
    fit its $0.15 per-defect cap, which the full allowance on the dearest route does not).

    The returned `call(messages, tools, *, route, images=None, **kw)` takes images alongside the text (see the module
    docstring): they are appended to the last user turn, counted into the reservation at `image_token_bound` each,
    and recorded on the settled ledger row (`images`, `image_tokens_est`)."""
    from meshpipeline.cad.repair_v4.proposer import IMAGE_TOKENS, estimate_call_usd
    from meshpipeline.contracts.model_inference import (
        REPAIR_V4_PROPOSE_MAX_OUTPUT_TOKENS,
        call_repair_v4_propose,
        repair_v4_route_prices,
    )

    async def call(messages: list, tools: list, *, route: str,
                   images: Sequence[ImageLike] | None = None, **kw: Any) -> Any:
        if images:
            messages = with_images(messages, images)
        out_tokens = REPAIR_V4_PROPOSE_MAX_OUTPUT_TOKENS
        if max_output_tokens is not None:
            out_tokens = max(1, min(int(max_output_tokens), REPAIR_V4_PROPOSE_MAX_OUTPUT_TOKENS))
            kw = {**kw, "max_output_tokens": out_tokens}
        prices = repair_v4_route_prices(route)
        est, _tokens = estimate_call_usd(messages, tools, prices=prices, output_tokens=out_tokens)
        n_images, image_tokens = images_in(messages)
        # the proposer's estimate counts each image at a flat IMAGE_TOKENS; a large picture can bill more
        est += max(0, image_tokens - n_images * IMAGE_TOKENS) * prices[0] / 1e6
        admission = ledger.admit(file_id, est, file_ceiling_usd=ceiling_usd)
        if not admission.ok:
            raise LedgerRefused(f"the ledger refused the {kind} call ({admission.reason}); it was not sent")
        try:
            # CRS v5 hard phase limits: a describe / agent call is cancelled at its phase's end (`wall.phase`)
            from meshpipeline.cad.repair_v4.verdict import wall

            left = wall.phase_left_s()
            sent = call_repair_v4_propose(messages, tools, route=route, **kw)
            priced = await (sent if left is None else asyncio.wait_for(sent, timeout=left))
        except BaseException:
            ledger.release(admission.reservation)
            raise
        reply = priced.reply
        if reply.failure_marker:
            ledger.release(admission.reservation)      # a failed round was not billed
        else:
            ledger.settle(admission.reservation, file_id=file_id, job_id=kw.get("job_id", ""),
                          provider=priced.provider, model=priced.model, input_tokens=reply.input_tokens,
                          cached_input_tokens=reply.cached_input_tokens, output_tokens=reply.output_tokens,
                          cost_usd=priced.cost_usd, kind=kind, cache_write_tokens=reply.cache_write_tokens,
                          cache_write_30m_tokens=reply.cache_write_30m_tokens,
                          images=n_images, image_tokens_est=image_tokens)
        return priced

    return call


# --- images on the route ----------------------------------------------------------------------------------------------

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_DATA_URL_PREFIX = "data:image/png;base64,"
ImageDetail = Literal["low", "high", "auto"]


@dataclass(frozen=True)
class ModelImage:
    """One PNG for the model: its bytes, the `detail` the provider should read it at, and an optional `label` sent
    as a text part just before it ("before, site S1")."""

    png: bytes
    detail: ImageDetail = "high"
    label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.png, bytes | bytearray) or not bytes(self.png).startswith(_PNG_MAGIC):
            raise ValueError("a model image must be PNG bytes")
        if len(self.png) < 24:
            raise ValueError("a model image is too short to be a PNG")
        if self.detail not in ("low", "high", "auto"):
            raise ValueError(f"image detail must be low, high or auto, not {self.detail!r}")

    @classmethod
    def of(cls, value: ImageLike, *, detail: ImageDetail = "high", label: str = "") -> ModelImage:
        """A `ModelImage` from PNG bytes, base64 PNG text or a `data:image/png;base64,` URL (a `ModelImage` is
        returned as is)."""
        if isinstance(value, ModelImage):
            return value
        if isinstance(value, bytes | bytearray):
            return cls(bytes(value), detail, label)
        if isinstance(value, str):
            text = value[len(_DATA_URL_PREFIX):] if value.startswith(_DATA_URL_PREFIX) else value
            if text.startswith("data:"):
                raise ValueError("only PNG data URLs are accepted")
            try:
                return cls(base64.b64decode(text, validate=True), detail, label)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f"not a base64 PNG: {exc}") from None
        raise TypeError(f"an image is PNG bytes, base64 text or a ModelImage, not {type(value).__name__}")

    @property
    def size(self) -> tuple[int, int]:
        """(width, height) in pixels, from the PNG header."""
        return png_size(self.png)

    def data_url(self) -> str:
        return _DATA_URL_PREFIX + base64.b64encode(self.png).decode("ascii")

    def token_bound(self) -> int:
        return image_token_bound(*self.size, detail=self.detail)


#: what the route accepts as one image
ImageLike = bytes | str | ModelImage


def png_size(png: bytes) -> tuple[int, int]:
    """(width, height) of a PNG, from its IHDR chunk."""
    if not png.startswith(_PNG_MAGIC) or png[12:16] != b"IHDR":
        raise ValueError("not a PNG (no IHDR)")
    width, height = struct.unpack(">II", png[16:24])
    return int(width), int(height)


#: OpenAI's per-image token rules (vision docs): TILE models read a "high" image fitted into 2048 px, scaled so its
#: short side is 768 px, as 85 + 170 per 512 px tile ("low": 85 flat); PATCH models read it as 32 px patches, at most
#: 1536 of them, times a per-model multiplier (the largest published is 2.46). The CRS routes do not say which rule
#: they follow, so the bound is the larger of the two.
_TILE_BASE, _TILE_EACH, _TILE_PX = 85, 170, 512
_PATCH_PX, _PATCH_CAP, _PATCH_MULT = 32, 1536, 2.5


def image_token_bound(width: int, height: int, *, detail: str = "high") -> int:
    """An UPPER BOUND on the input tokens one `width` x `height` image costs on an OpenAI route."""
    w, h = max(1, int(width)), max(1, int(height))
    if detail == "low":
        tile = _TILE_BASE
    else:
        scale = min(1.0, 2048 / max(w, h))
        tw, th = w * scale, h * scale
        short = min(tw, th)
        # scaled to a 768 px short side either way: a small image may be scaled UP, and the bound must hold
        tw, th = tw * 768 / short, th * 768 / short
        tile = _TILE_BASE + _TILE_EACH * math.ceil(tw / _TILE_PX) * math.ceil(th / _TILE_PX)
    patches = math.ceil(w / _PATCH_PX) * math.ceil(h / _PATCH_PX)
    patch = math.ceil(min(patches, _PATCH_CAP) * _PATCH_MULT)
    return max(tile, patch)


def image_part(image: ImageLike, *, detail: ImageDetail = "high") -> dict:
    """The neutral (chat-shaped) content part for one image; each wire protocol translates it."""
    img = ModelImage.of(image, detail=detail)
    return {"type": "image_url", "image_url": {"url": img.data_url(), "detail": img.detail}}


def _parts_for(images: Sequence[ImageLike]) -> list[dict]:
    parts: list[dict] = []
    for image in images:
        img = ModelImage.of(image)
        if img.label:
            parts.append({"type": "text", "text": img.label})
        parts.append(image_part(img))
    return parts


def user_turn(text: str, images: Sequence[ImageLike] = ()) -> dict:
    """One user turn: `text`, then each image (after its label, when it has one)."""
    return {"role": "user", "content": [{"type": "text", "text": text}, *_parts_for(images)]}


def with_images(messages: Sequence[dict], images: Sequence[ImageLike]) -> list[dict]:
    """`messages` with `images` appended to the LAST user turn (a copy; the caller's list is untouched). With no
    user turn, a new one carrying only the images is added at the end."""
    out = [dict(m) for m in messages]
    parts = _parts_for(images)
    for m in reversed(out):
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, str):
                content = [{"type": "text", "text": content}] if content else []
            m["content"] = [*(content or []), *parts]
            return out
    out.append({"role": "user", "content": parts})
    return out


def images_in(messages: Sequence[dict]) -> tuple[int, int]:
    """(how many images `messages` carry, their summed `image_token_bound`). An image this module cannot size (a
    remote URL, a non-PNG) is counted at the largest bound any image can have."""
    count, tokens = 0, 0
    worst = image_token_bound(2048, 2048)
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if part.get("type") != "image_url":
                continue
            count += 1
            url = (part.get("image_url") or {}).get("url", "")
            detail = (part.get("image_url") or {}).get("detail") or "high"
            try:
                tokens += image_token_bound(*ModelImage.of(url).size, detail=detail)
            except (ValueError, TypeError):
                tokens += worst
    return count, tokens
