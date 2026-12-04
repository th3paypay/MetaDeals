"""Barcodes (read + lookup + exact eBay comps), live captions/translation, listing cutouts. Network and models mocked."""

import asyncio
import base64
import io

import httpx
import numpy as np
import pytest
import respx
from PIL import Image

from app.services import barcode, captions, items, local_llm


def _barcode_photo(code: str, fmt: str = "EAN13") -> bytes:
    import zxingcpp

    bc = zxingcpp.create_barcode(code, getattr(zxingcpp.BarcodeFormat, fmt))
    img = Image.fromarray(np.asarray(bc.to_image(scale=4, add_quiet_zones=True))).convert("RGB")
    canvas = Image.new("RGB", (1200, 900), (230, 225, 210))  # barcode small in a bigger photo, like a glasses shot
    canvas.paste(img, (400, 380))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=92)
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------------------- barcodes

async def test_reads_isbn_and_upc_from_a_photo():
    assert (await barcode.read(_barcode_photo("9780439708180")))[0]["code"] == "9780439708180"
    assert (await barcode.read(_barcode_photo("036000291452", "UPCA")))[0]["code"] == "036000291452"
    blank = io.BytesIO()
    Image.new("RGB", (640, 480), (200, 200, 200)).save(blank, "JPEG")
    assert await barcode.read(blank.getvalue()) == []
    assert barcode.is_isbn("9780439708180") and not barcode.is_isbn("036000291452")


async def test_isbn_lookup_uses_open_library_and_caches():
    with respx.mock() as m:
        m.get("https://openlibrary.org/search.json").mock(return_value=httpx.Response(200, json={"docs": []}))
        m.get("https://www.googleapis.com/books/v1/volumes").mock(return_value=httpx.Response(429, json={}))
        route = m.get("https://openlibrary.org/api/books").mock(return_value=httpx.Response(200, json={
            "ISBN:9780439708180": {"title": "Harry Potter and the Sorcerer's Stone", "authors": [{"name": "J. K. Rowling"}],
                                   "publishers": [{"name": "Scholastic"}], "publish_date": "1998"}}))
        p = await barcode.lookup("9780439708180")
        assert p["kind"] == "book" and p["brand"] == "J. K. Rowling" and p["source"] == "Open Library"
        assert (await barcode.lookup("9780439708180"))["title"].startswith("Harry Potter")
        assert route.call_count == 1  # second time from the disk cache


async def test_unknown_product_falls_through_and_is_never_invented():
    with respx.mock() as m:
        m.get(url__regex=r"https://world.openfoodfacts.org/.*").mock(return_value=httpx.Response(200, json={"status": 0}))
        m.get("https://api.upcitemdb.com/prod/trial/lookup").mock(return_value=httpx.Response(200, json={"items": []}))
        assert await barcode.lookup("012345678905") is None
        m.get(url__regex=r"https://world.openfoodfacts.org/.*").mock(side_effect=httpx.ConnectError("down"))
        assert await barcode.lookup("099999999993") is None  # network trouble: no answer, not cached


async def test_barcode_comps_are_exact_matches(monkeypatch):
    async def fake_browse(params):
        if "gtin" in params:
            return [{"itemId": f"g{i}", "title": "Pyrex 402 Butterprint bowl", "price": {"value": str(20 + i)},
                     "categories": [{"categoryId": "1", "categoryName": "Bowls"}]} for i in range(5)]
        return [{"itemId": "t1", "title": "Pyrex bowl lot", "price": {"value": "90"}}]

    async def no_image(photo, limit=40):
        return []
    monkeypatch.setattr(items, "_browse", fake_browse)
    monkeypatch.setattr(items, "_browse_image", no_image)
    c = await items.comps({"brand": "Pyrex", "what": "mixing bowl", "barcode": "071160012345", "condition": "used"}, b"x")
    assert c["barcode_matches"] == 5 and c["stats"]["n"] == 5 and all(i["via"] == "barcode" for i in c["items"])


def test_apply_barcode_names_the_item():
    it = {"what": "paperback", "brand": None, "confidence": 0.4}
    items.apply_barcode(it, {"code": "9780439708180", "product": {"kind": "book", "title": "Harry Potter and the Sorcerer's Stone",
                                                                   "brand": "J. K. Rowling", "source": "Open Library"}})
    assert it["barcode"] == "9780439708180" and it["search_query"].startswith("Harry Potter") and it["confidence"] >= 0.9


# ---------------------------------------------------------------------------------------------------------- captions

def _pcm(seconds: float, loud: bool = True) -> bytes:
    t = np.arange(int(16000 * seconds)) / 16000
    a = (0.3 * np.sin(2 * np.pi * 220 * t) if loud else np.zeros_like(t)) * 32767
    return a.astype("<i2").tobytes()


async def test_captions_stream_commits_after_a_pause_and_translates(monkeypatch):
    said = iter(["¿Dónde está", "¿Dónde está el baño?"])

    async def asr(pcm, language=None):
        return {"text": next(said), "language": "spanish"}

    async def chat(messages, **kw):
        assert "Spanish" in messages[0]["content"] and "English" in messages[0]["content"]
        return {"content": "Where is the bathroom?"}, {}

    async def up():
        return True
    monkeypatch.setattr(captions, "transcribe", asr)
    monkeypatch.setattr(local_llm, "chat", chat)
    monkeypatch.setattr(local_llm, "available", up)
    s = captions.stream(None, "en")
    out = await captions.feed(s, _pcm(1.0))  # still talking: partial only
    assert out["partial"] == "¿Dónde está" and not out["committed"]
    out = await captions.feed(s, _pcm(1.0, loud=False))  # pause: commit + translate
    line = out["committed"][0]
    assert line["text"] == "¿Dónde está el baño?" and line["translation"] == "Where is the bathroom?" and s["lang"] == "es"
    card = captions.card(s)
    assert card["layout"] == "captions" and card["kicker"] == "CAPTIONS · ES→EN" and card["lines"] == ["Where is the bathroom?"]


async def test_captions_endpoint_and_voice(client, auth, monkeypatch):
    async def asr(pcm, language=None):
        return {"text": "Front center.", "language": "english"}
    monkeypatch.setattr(captions, "transcribe", asr)
    pcm = base64.b64encode(_pcm(1.0) + _pcm(0.8, loud=False)).decode()
    d = (await client.post("/api/v1/captions", headers=auth, json={"pcm16": pcm, "translate_to": "en"})).json()
    assert d["lines"][0]["text"] == "Front center." and d["lines"][0]["translation"] is None  # already English
    assert d["display"]["lines"] == ["Front center."] and d["display"]["kicker"] == "CAPTIONS · EN"
    stop = (await client.post(f"/api/v1/captions/{d['stream_id']}/stop", headers=auth)).json()
    assert len(stop["lines"]) == 1
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "translate to spanish", "mode": "life"})).json()
    assert v["intent"] == "captions_start" and v["life"]["translate_to"] == "es"
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "stop captions", "mode": "life"})).json()
    assert v["intent"] == "captions_stop"
    assert (await client.post("/api/v1/captions", headers=auth, json={"pcm16": "!!"})).status_code == 422


def test_caption_tail_cuts_at_words():
    assert captions.tail("short line", 40) == "short line"
    t = captions.tail("the quick brown fox jumps over the lazy dog", 20)
    assert t.startswith("…") and t.endswith("lazy dog") and len(t) <= 21 and " " not in t[:2]


def test_language_codes():
    assert captions.lang_code("english") == "en" and captions.lang_code("es") == "es" and captions.lang_code(None) is None


# ---------------------------------------------------------------------------------------------------------- cutouts

async def test_cutout_quality_gate(monkeypatch):
    from app.config import get_settings
    from app.services import matcher

    monkeypatch.setattr(get_settings(), "embed_url", "http://embed.test")
    white = base64.b64encode(b"jpeg").decode()
    with respx.mock() as m:
        r = m.post("http://embed.test/cutout")
        r.mock(return_value=httpx.Response(200, json={"ok": True, "image": white, "coverage": 0.4, "confidence": 0.99}))
        assert await matcher.cutout(b"x") == b"jpeg"
        r.mock(return_value=httpx.Response(200, json={"ok": True, "image": white, "coverage": 0.4, "confidence": 0.7}))
        assert await matcher.cutout(b"x") is None  # fuzzy mask: keep the real photo
        r.mock(return_value=httpx.Response(200, json={"ok": True, "image": white, "coverage": 0.99, "confidence": 0.99}))
        assert await matcher.cutout(b"x") is None  # "item" fills the frame: mask found nothing useful
