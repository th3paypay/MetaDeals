"""Claude vision: read the card's printed identifiers and assess visible condition in one call."""

import base64
from typing import Literal

from pydantic import BaseModel, Field

from ..config import get_settings
from . import claude


class ConditionRead(BaseModel):
    grade_estimate: Literal["NM", "LP", "MP", "HP", "DMG", "unknown"]
    confidence: float = Field(description="0-1. Low when the photo is blurry, glared, sleeved, or only shows the front.")
    issues: list[str] = Field(description="Specific visible defects, e.g. 'whitening on top-left corner'.")
    notes: str = Field(description="One sentence: what cannot be judged from this photo.")


class CardRead(BaseModel):
    is_pokemon_card: bool
    name: str | None = Field(description="Card name exactly as printed, e.g. 'Charizard ex', 'Pikachu V'.")
    number: str | None = Field(description="Collector number before the slash, as printed, e.g. '4', '025', 'TG05', 'SWSH050'.")
    set_total: str | None = Field(description="Number after the slash, e.g. '102'. Null for promos without one.")
    set_name_guess: str | None = Field(description="Best guess of the expansion name from the set symbol, set code, layout and copyright.")
    set_code: str | None = Field(description="Printed set/regulation code at the bottom, e.g. 'PAF', 'SVI', 'G'.")
    language: str
    first_edition_stamp: bool
    holo_pattern: Literal["none", "holo", "reverse_holo", "full_art", "unknown"]
    rarity_symbol: str | None
    copyright_line: str | None
    image_quality: Literal["good", "fair", "poor"]
    read_confidence: float = Field(description="0-1 confidence that name+number+set_total were read correctly.")
    condition: ConditionRead
    notes: str


PROMPT = """You are looking at a photo of a trading card taken at a card show or shop, possibly through smart glasses.
Read the printed identifiers precisely; do not guess a number you cannot see (use null). Judge condition only from what is visible
(centering, corners, edges, surface scratches, creases, whitening, print lines); sleeves, glare and blur lower your confidence.
Raw-card grade scale: NM, LP, MP, HP, DMG."""


def _media_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


async def read_card(image: bytes) -> tuple[CardRead, dict]:
    """Returns the parsed read and usage metadata. Raises claude.ClaudeUnavailable without an API key."""
    s = get_settings()
    c = claude.client()
    response = await claude.call_with_fallback(
        c.messages.parse,
        model=s.claude_model,
        max_tokens=16000,
        output_config={"effort": s.claude_vision_effort},
        output_format=CardRead,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": _media_type(image),
                                             "data": base64.standard_b64encode(image).decode()}},
                {"type": "text", "text": PROMPT},
            ],
        }],
    )
    refusal = claude.check_refusal(response)
    if refusal:
        raise RuntimeError(refusal)
    if response.parsed_output is None:
        raise RuntimeError(f"Claude returned no structured output (stop_reason={response.stop_reason})")
    usage = {"model": response.model, "input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    return response.parsed_output, usage


# ---------------------------------------------------------------- shared schema for local model and Claude CLI

CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "is_pokemon_card": {"type": "boolean"},
        "name": {"type": ["string", "null"]},
        "number": {"type": ["string", "null"]},
        "set_total": {"type": ["string", "null"]},
        "set_name_guess": {"type": ["string", "null"]},
        "hp": {"type": ["string", "null"]},
        "attacks": {"type": "array", "items": {"type": "string"}},
        "language": {"type": "string"},
        "first_edition_stamp": {"type": "boolean"},
        "holo_pattern": {"type": "string", "enum": ["none", "holo", "reverse_holo", "full_art", "unknown"]},
        "read_confidence": {"type": "number"},
        "condition_grade": {"type": "string", "enum": ["NM", "LP", "MP", "HP", "DMG", "unknown"]},
        "condition_confidence": {"type": "number"},
        "condition_issues": {"type": "array", "items": {"type": "string"}},
        "condition_notes": {"type": "string"},
    },
    "required": ["is_pokemon_card", "name", "number", "set_total", "set_name_guess", "hp", "attacks", "language", "first_edition_stamp",
                 "holo_pattern", "read_confidence", "condition_grade", "condition_confidence", "condition_issues",
                 "condition_notes"],
    "additionalProperties": False,
}

FLAT_PROMPT = """You are reading a photo of a Pokémon trading card (phone or smart-glasses camera; glare, angle and blur are common).
name: exactly as printed (e.g. "Charizard ex", "Pikachu V"). number: collector number BEFORE the slash in the bottom corner
(e.g. "4", "025", "TG05", "SWSH050"); null if you cannot read it - never guess. set_total: number AFTER the slash; null for promos
or if unreadable. set_name_guess from the set symbol/code/layout. read_confidence 0-1 for name+number+set_total.
hp: the HP number top-right (e.g. "40"), null if unreadable. attacks: the names of the card's attacks and abilities exactly as
printed, in order (e.g. ["Gnaw", "Thunder Jolt"]); [] if unreadable. They are printed large: read them even when the number is
too small or blurry - they tell the printings of one Pokémon apart.
condition_grade NM/LP/MP/HP/DMG from visible wear only (corners, edges, whitening, scratches, creases, centering); "unknown"
if the photo cannot show it; condition_confidence 0-1 (low for glare/blur/sleeves/front-only); condition_issues: physical
card defects only, never photo quality (no "blurry", "glare"), at most 2, 2-4 words each (e.g. "whitening top-left corner"),
[] if none visible; condition_notes: at most 6 words. Be terse: every word is read aloud on smart glasses and costs time."""


def _to_read(flat: dict, provider: str) -> dict:
    return {
        "is_pokemon_card": flat.get("is_pokemon_card", True), "name": flat.get("name"), "number": flat.get("number"),
        "set_total": flat.get("set_total"), "set_name_guess": flat.get("set_name_guess"), "set_code": None,
        "hp": flat.get("hp"), "attacks": [a for a in (flat.get("attacks") or []) if isinstance(a, str) and a.strip()][:4],
        "language": flat.get("language") or "English", "first_edition_stamp": bool(flat.get("first_edition_stamp")),
        "holo_pattern": flat.get("holo_pattern", "unknown"), "rarity_symbol": None, "copyright_line": None,
        "image_quality": "fair", "read_confidence": float(flat.get("read_confidence") or 0),
        "condition": {"grade_estimate": flat.get("condition_grade", "unknown"),
                      "confidence": float(flat.get("condition_confidence") or 0),
                      "issues": list(flat.get("condition_issues") or [])[:6], "notes": flat.get("condition_notes") or ""},
        "notes": "", "provider": provider,
    }


def hires_card_found(crop_method: str | None) -> bool:
    """The model located the card first (glasses stills): its box is trusted over a whole-photo re-read."""
    return bool(crop_method and crop_method.startswith("model"))


async def read_local(image: bytes, hires: bytes | None = None, locate_first: bool = False) -> dict:
    from . import local_llm

    import asyncio

    from . import matcher

    # OpenCV straightens the card in ~10 ms. Reading the flat 500x698 card instead of the whole frame means far fewer
    # image tokens (faster) and upright text (more accurate). The model's bounding box is the fallback.
    crop, crop_method = None, None
    if hires and locate_first:
        # A full-res glasses still is a whole room: OpenCV alone found the photo's border, then a paper bag (Dec 2).
        # The model knows what a card is, so it points (~1 s), the box is cut from the full pixels, and OpenCV only
        # straightens what's inside.
        try:
            box = await local_llm.locate_card(image, source=hires)
        except Exception:
            box = None
        if box:
            crop = await matcher.detect(box)
            crop_method = "model+opencv-hires" if crop else "model-hires"
            crop = crop or box
    if not crop and hires:
        crop = await matcher.detect(hires)  # a phone photo: the card usually fills it, OpenCV finds it at once
        crop_method = "opencv-hires" if crop else None
    if not crop:
        crop = await matcher.detect(image)
        crop_method = "opencv" if crop else None

    async def zoom(card: bytes | None) -> str | None:
        if not (card and get_settings().local_zoom_pass):
            return None
        try:
            return await local_llm.zoom_number(card)
        except Exception:  # bonus signal only
            return None

    if crop:
        (flat, usage), zoom_number = await asyncio.gather(local_llm.vision_json(crop, FLAT_PROMPT, CARD_SCHEMA, one_line=True), zoom(crop))
        if not flat.get("name") and not hires_card_found(crop_method):
            # OpenCV can straighten a patch of texture INSIDE a card that already fills the photo (real listing photos,
            # Dec 3: a rainbow Magnezone VSTAR came back as a square of holo foil and read as "not a card"): read the
            # whole photo instead
            (flat, usage) = await local_llm.vision_json(image, FLAT_PROMPT, CARD_SCHEMA, one_line=True)
            crop, crop_method, zoom_number = None, "whole", None
    else:
        method = {"m": None}

        async def locate_then_zoom():
            # the model finds cards OpenCV can't (dim, in a toploader, low in a glasses frame); its box is cut from the
            # full-res still when there is one, then straightened by OpenCV, which now sees a big card
            try:
                c = await local_llm.locate_card(image, source=hires)
            except Exception:
                c = None
            if c:
                flat_card = await matcher.detect(c)
                method["m"] = ("model+opencv" if flat_card else "model") + ("-hires" if hires else "")
                c = flat_card or c
            return c, await zoom(c)

        (flat, usage), (crop, zoom_number) = await asyncio.gather(local_llm.vision_json(image, FLAT_PROMPT, CARD_SCHEMA, one_line=True),
                                                                  locate_then_zoom())
        crop_method = method["m"] if crop else None
    read = _to_read(flat, "local:" + get_settings().local_vlm_model)
    read["usage"] = usage
    read["zoom_number"] = zoom_number
    read["_crop"] = crop  # bytes, removed before saving; used for image matching
    read["crop_method"] = crop_method
    return read


async def read_claude_cli(image: bytes, context: str = "") -> dict:
    from . import claude_cli

    s = get_settings()
    out = await claude_cli.run(FLAT_PROMPT + ("\n" + context if context else ""), image=image, schema=CARD_SCHEMA,
                               model=s.claude_cli_model, effort=s.claude_cli_effort)
    read = _to_read(out["structured"], f"claude-cli:{out.get('model') or s.claude_cli_model}")
    read["usage"] = {"secs": out["secs"], "usage": out.get("usage"), "cost_usd_equiv": out.get("cost_usd"),
                     "image_mode": out.get("image_mode")}
    return read
