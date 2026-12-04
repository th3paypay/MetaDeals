"""Binder/table mode with mocked detection and matching (TEST FIXTURES)."""

import pytest

from app.services import multi


def _quad(x, y, w=100, h=140):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def test_layout_rows_and_columns_even_when_tilted():
    cards = [{"quad": _quad(220, 12)}, {"quad": _quad(10, 0)}, {"quad": _quad(115, 8)},   # row 1, slightly tilted
             {"quad": _quad(5, 200)}, {"quad": _quad(118, 190)}]                          # row 2
    multi._layout(cards)
    labels = sorted((c["quad"][0][0], c["position"]["label"]) for c in cards)
    assert [l for _, l in labels] == ["R2C1", "R1C1", "R1C2", "R2C2", "R1C3"]


def test_pages_lead_with_most_valuable_and_flag_unsure():
    cards = [
        {"position": {"label": "R1C1"}, "confidence": 0.92, "card": {"name": "Charizard ex"}, "reference_price_usd": 350.0},
        {"position": {"label": "R1C2"}, "confidence": 0.5, "card": {"name": "Pikachu"}, "reference_price_usd": 2.0},
        {"position": {"label": "R2C1"}, "confidence": 0.9, "card": {"name": "Iono"}, "reference_price_usd": 9.0},
    ]
    priced = sorted(cards, key=lambda c: -c["reference_price_usd"])
    pages = multi._pages(cards, priced, 361.0, [cards[1]])
    assert pages[0]["headline"] == "3 cards · $361"
    assert pages[0]["lines"][0].startswith("R1C1 Charizard ex")
    assert pages[0]["lines"][2].endswith("?")  # unsure card is marked
    assert any(p["headline"] == "Unsure" for p in pages)


async def test_multi_endpoint(client, auth, tcgdex_mock, monkeypatch):
    from tests.test_api import _jpeg
    from app.services import matcher

    async def fake_detect(photo):
        return [{"quad": _quad(10, 10), "jpeg": b"a", "via": "opencv"}, {"quad": _quad(130, 10), "jpeg": b"b", "via": "opencv"}]

    async def fake_search(jpegs, k=8):
        return [[{"catalog_id": "base1-4", "name": "Charizard", "number": "4", "sim": 0.95},
                 {"catalog_id": "base4-4", "name": "Charizard", "number": "4", "sim": 0.86}],
                [{"catalog_id": "base4-4", "name": "Charizard", "number": "4", "sim": 0.81},
                 {"catalog_id": "base1-4", "name": "Charizard", "number": "4", "sim": 0.80}]]

    async def fake_rerank(jpeg, ids):
        return {"base1-4": 400, "base4-4": 40} if jpeg == b"a" else {"base4-4": 20, "base1-4": 18}

    monkeypatch.setattr(multi, "_detect", fake_detect)
    monkeypatch.setattr(matcher, "search_many", fake_search)
    monkeypatch.setattr(matcher, "rerank", fake_rerank)
    r = (await client.post("/api/v1/scans/multi", headers=auth, files={"image": ("p.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["kind"] == "multi" and r["count"] == 2
    first, second = r["cards"]
    assert first["position"]["label"] == "R1C1" and first["card"]["catalog_id"] == "base1-4" and first["confidence"] >= 0.9
    assert first["reference_price_usd"] > 0
    assert second["confidence"] < 0.8 and second["reference_price_usd"] is None  # unsure cards are not priced as facts
    again = (await client.get(f"/api/v1/scans/{r['id']}", headers=auth)).json()
    assert again["kind"] == "multi" and again["count"] == 2


async def test_second_look_replaces_only_when_more_confident(monkeypatch):
    import asyncio
    from app.services import local_llm, multi, pipeline

    async def vision_json(img, prompt, schema, max_tokens=400, one_line=False):
        return {"is_pokemon_card": True, "name": "Pikachu", "hp": "40", "attacks": ["Gnaw", "Thunder Jolt"]}, {}
    monkeypatch.setattr(local_llm, "vision_json", vision_json)

    async def identify(read, hint, errors, crop=None, photo=None):
        return [{"catalog_id": "base1-58", "name": "Pikachu", "number": "58"}], {}, 0.9
    monkeypatch.setattr(pipeline, "identify", identify)
    card = {"jpeg": b"x", "catalog_id": "xy12-35", "name": "Pikachu", "confidence": 0.5}
    await multi._second_look(card, asyncio.Semaphore(1))
    assert card["catalog_id"] == "base1-58" and card["confidence"] == 0.9 and card["second_look"]

    sure = {"jpeg": b"x", "catalog_id": "sv08-238", "name": "Pikachu ex", "confidence": 0.95}
    await multi._second_look(sure, asyncio.Semaphore(1))
    assert sure["catalog_id"] == "sv08-238"


async def test_same_art_twin_is_never_sure(monkeypatch):
    from app.services import matcher, multi

    async def rerank(jpeg, ids):
        return {ids[0]: 400, ids[1]: 380}
    monkeypatch.setattr(matcher, "rerank", rerank)
    card = {"jpeg": b"x"}
    await multi._identify(card, [{"catalog_id": "base4-15", "name": "Venusaur", "number": "15", "sim": 0.93},
                                 {"catalog_id": "base1-15", "name": "Venusaur", "number": "15", "sim": 0.925}])
    assert card["confidence"] < 0.8
