"""Measured centering on synthetic straightened cards with known border widths."""

import io

import numpy as np
from PIL import Image

from app.services import centering, display


def _card(left, right, top, bottom, border=(232, 204, 72), sliver=3) -> bytes:
    """A 500x698 straightened photo: the card itself plus a few px of background the warp left on two edges."""
    w, h = 500, 698
    cw, ch = w - sliver, h - sliver
    card = Image.new("RGB", (cw, ch), border)
    rng = np.random.default_rng(1)
    card.paste(Image.fromarray(rng.integers(0, 255, (ch - top - bottom, cw - left - right, 3), dtype=np.uint8)), (left, top))
    img = Image.new("RGB", (w, h), (40, 90, 150))
    img.paste(card, (sliver, sliver))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_well_centred_card_is_psa10_territory():
    r = centering.measure(_card(18, 18, 20, 20))
    assert int(r["lr"].split("/")[0]) <= 52 and int(r["tb"].split("/")[0]) <= 52 and r["psa_cap"] == "PSA 10"  # ±2 points


def test_off_centre_card_caps_the_grade():
    r = centering.measure(_card(26, 14, 20, 20))  # 65/35 left/right
    assert abs(int(r["lr"].split("/")[0]) - 65) <= 2 and r["psa_cap"] in ("PSA 8", "PSA 7")


def test_full_art_is_not_measured():
    rng = np.random.default_rng(2)
    buf = io.BytesIO()
    Image.fromarray(rng.integers(0, 255, (698, 500, 3), dtype=np.uint8)).save(buf, "JPEG")
    assert centering.measure(buf.getvalue()) is None


def test_condition_page_shows_centering():
    r = {"card": {"name": "Charizard", "set_name": "Base Set", "number": "4"}, "recommendation": {}, "market": {"sources": []},
         "condition": {"grade_estimate": "NM", "confidence": 0.8, "issues": [],
                       "centering": {"lr": "55/45", "tb": "52/48", "psa_cap": "PSA 10"}},
         "identification": {"confidence": 0.9}, "comps": {}}
    cond_page = next(p for p in display.build_pages(r) if p["headline"] == "Condition")
    assert "Centering 55/45 L/R 52/48 T/B" in cond_page["lines"]
