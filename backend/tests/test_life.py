"""Everyday mode (Scout): routing, bill math, HUD cards, memory, follow-ups, escalation. Models are mocked."""

import io
import json
import re

import pytest
from PIL import Image

from app.services import claude_cli, life, local_llm


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 120, 60)).save(buf, "JPEG")
    return buf.getvalue()


def _answer(**kw) -> dict:
    a = {"headline": "Monstera deliciosa", "detail": ["Swiss cheese plant", "Water when top 2 in. dry", "Bright, indirect light",
                                                       "Toxic to cats and dogs"],
         "spoken": "That's a monstera.", "fact": "Its holes may help it survive tropical storms.", "confidence": 0.9,
         "needs_web": False, "resale": False, "subject": "other"}
    return {**a, **kw}


@pytest.fixture
def fake_local(monkeypatch):
    """Local model up; replies are queued per test. Records each request (system+user messages)."""
    calls: list[dict] = []
    replies: list = []

    async def available():
        return True

    async def chat(messages, *, schema=None, tools=None, max_tokens=800, timeout=60):
        user = messages[-1]["content"]
        text = " ".join(p.get("text", "") for p in user) if isinstance(user, list) else user
        calls.append({"text": text, "image": isinstance(user, list) and any(p.get("type") == "image_url" for p in user),
                      "schema": schema})
        r = replies.pop(0) if replies else _answer()
        if callable(r):
            r = r(text)
        return {"content": json.dumps(r)}, {}

    monkeypatch.setattr(local_llm, "available", available)
    monkeypatch.setattr(local_llm, "chat", chat)
    monkeypatch.setattr(claude_cli, "available", lambda: False)
    return {"calls": calls, "replies": replies}


# ---------------------------------------------------------------------------------------------------------------- routing

@pytest.mark.parametrize("text,has_image,skill", [
    ("what's this?", True, "look"),
    ("", True, "look"),
    ("what is the capital of Peru", False, "ask"),
    ("read this to me", True, "read"),
    ("translate this", True, "translate"),
    ("how do I fix this leaky faucet", True, "steps"),
    ("split it four ways with 18% tip", True, "split"),
    ("how many calories is this", True, "food"),
    ("remember I parked on level 3, row F", False, "remember"),
    ("where did I park?", False, "recall"),
    ("who is this guy", True, "people"),
    ("can you identify this person", True, "people"),
    ("what breed is that dog", True, "look"),
    ("what is the capital of Peru", True, "ask"),  # photo attached by the pinch, but the question isn't about it
    ("how old is it", True, "look"),
])
def test_route(text, has_image, skill):
    assert life.route(text, has_image)["skill"] == skill


def test_route_flags():
    assert life.route("think hard: what era is this chair", True)["deep"]
    assert life.route("what's the weather tomorrow", False)["fresh"]
    assert not life.route("hello, how are you doing today", False)["fresh"]
    assert not life.route("what's this", True)["fresh"]
    assert life.plan("ask", False, True) == {"first": "claude", "model": "haiku", "web": True}
    assert life.plan("look", True, False)["model"] == "sonnet"
    assert life.plan("look", False, False) == {"first": "local"}


def test_escalation_rules():
    assert life.should_escalate(_answer(), "look") is None
    assert life.should_escalate(_answer(needs_web=True), "ask") == {"model": "haiku", "web": True}
    assert life.should_escalate(_answer(confidence=0.3), "look") == {"model": "sonnet", "web": False}


# ---------------------------------------------------------------------------------------------------------------- math

def test_parse_split():
    assert life.parse_split("split $84.50 four ways with 20% tip") == {"people": 4, "tip_pct": 20.0, "amount": 84.5}
    assert life.parse_split("split it between the two of us")["people"] == 2
    assert life.parse_split("what's the tip, no tip")["tip_pct"] == 0.0


def test_split_bill_tips_pretax_and_rounds_up():
    m = life.split_bill(subtotal=80.0, total=87.2, people=3, tip_pct=20)
    assert m["tip"] == 16.0 and m["grand"] == 103.2 and m["each"] == 34.4
    m = life.split_bill(None, 100.0, 3, None)  # default 20% on total; 120/3
    assert m["each"] == 40.0
    assert life.split_bill(None, 10.0, 3, 0)["each"] == 3.34  # never short by a cent
    assert life.split_bill(50, 55, 2, 20, tip_included=True)["tip"] == 0.0


# ---------------------------------------------------------------------------------------------------------------- HUD

def test_answer_pages_are_glanceable():
    pages = life.answer_pages("look", _answer(resale=True), "spark")
    first = pages[0]
    assert first["kicker"] == "LOOK · SPARK" and first["icon"] == "eye" and first["accent"] == "violet"
    assert first["headline"] == "Monstera deliciosa" and len(first["lines"]) <= 3
    assert all(len(l) <= life.FACT for p in pages for l in p["lines"])
    assert len(first["lines"]) <= 2 and first["footer"].startswith("1/3") and "price it" in first["footer"]
    assert pages[1]["subhead"] == "More" and pages[2]["headline"] == "Fun fact"
    unsure = life.answer_pages("look", _answer(confidence=0.3, fact="", detail=["a"]), "spark")
    assert "think hard" in unsure[0]["subhead"] and len(unsure) == 1


def test_steps_one_per_card():
    pages = life.steps_pages({"title": "Fix a running toilet", "steps": ["Shut the water off at the valve.", "Flush to drain.",
                                                                          "Replace the flapper."], "spoken": "", "confidence": 0.9,
                              "needs_web": False}, "spark")
    assert len(pages) == 3 and pages[1]["headline"] == "Step 2" and pages[-1]["footer"].startswith("3/3")
    assert pages[0]["layout"] == "step" and pages[0]["lines"] == ["Shut the water off at the valve."]


def test_wrap_clips_with_ellipsis():
    lines = life.wrap("word " * 80, max_lines=3)
    assert len(lines) == 3 and lines[-1].endswith("…") and all(len(l) <= life.WIDTH for l in lines)


# ---------------------------------------------------------------------------------------------------------------- endpoints

async def test_look_answers_locally(client, auth, fake_local):
    r = await client.post("/api/v1/life", headers=auth, data={"text": "what's this plant?"}, files={"image": ("p.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["skill"] == "look" and d["source"] == "spark" and not d["pending"]
    assert d["display"]["headline"] == "Monstera deliciosa" and d["spoken"] == "That's a monstera."
    assert fake_local["calls"][0]["image"] and d["image_url"]


async def test_follow_up_reuses_last_photo(client, auth, fake_local):
    await client.post("/api/v1/life", headers=auth, data={"text": "what's this?"}, files={"image": ("p.jpg", _jpeg(), "image/jpeg")})
    fake_local["replies"].append(_answer(headline="About 3 years old"))
    r = await client.post("/api/v1/life", headers=auth, data={"text": "how old is it?"})
    d = r.json()
    assert d["display"]["headline"] == "About 3 years old"
    last = fake_local["calls"][-1]
    assert last["image"] and "Recent conversation" in last["text"] and "Monstera" in last["text"]


async def test_plain_question_needs_no_photo(client, auth, fake_local):
    fake_local["replies"].append(_answer(headline="Lima", detail=["Capital of Peru"], fact=""))
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "what is the capital of Peru"})).json()
    assert d["skill"] == "ask" and d["display"]["headline"] == "Lima"


async def test_people_are_never_identified(client, auth, fake_local):
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "who is this guy?"},
                           files={"image": ("p.jpg", _jpeg(), "image/jpeg")})).json()
    assert d["skill"] == "people" and "face" in " ".join(d["display"]["lines"]).lower()
    assert fake_local["calls"] == []  # no model ever sees the request


async def test_split_receipt_math_in_python(client, auth, fake_local):
    fake_local["replies"].append({"subtotal": 80.0, "tax": 7.2, "total": 87.2, "tip_included": False, "currency": "USD"})
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "split it 3 ways, 20% tip"},
                           files={"image": ("r.jpg", _jpeg(), "image/jpeg")})).json()
    assert d["skill"] == "split" and d["display"]["headline"] == "$34.40 each"
    assert d["display"]["lines"][0] == "Total $103.20 with 20% tip"


async def test_remember_then_recall(client, auth, fake_local):
    fake_local["replies"].append({"caption": "Parking garage pillar marked 3F"})
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "remember I parked on level 3"},
                           files={"image": ("g.jpg", _jpeg(), "image/jpeg")})).json()
    assert d["skill"] == "remember" and d["memory"]["text"] == "I parked on level 3"
    mid = d["memory"]["id"]

    def recall_reply(prompt):
        assert mid in prompt and "level 3" in prompt
        return {"found": True, "headline": "Level 3, pillar 3F", "detail": ["Parking garage"], "spoken": "Level 3.", "memory_ids": [mid]}
    fake_local["replies"].append(recall_reply)
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "where did I park?"})).json()
    assert d["skill"] == "recall" and d["display"]["headline"] == "Level 3, pillar 3F"
    assert d["image_url"] == f"/api/v1/memories/{mid}/image" and "noted" in d["display"]["subhead"]
    mems = (await client.get("/api/v1/memories", headers=auth)).json()
    assert any(m["id"] == mid for m in mems)
    assert (await client.delete(f"/api/v1/memories/{mid}", headers=auth)).status_code == 200


async def test_recall_never_invents(client, auth, fake_local):
    fake_local["replies"].append({"found": True, "headline": "Made up", "detail": [], "spoken": "", "memory_ids": ["nope"]})
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "remember the wifi password is on the fridge"})).json()
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "where did I put my passport?"})).json()
    assert d["display"]["headline"] == "Not in my notes"


async def test_unsure_local_answer_gets_claude_second_opinion(client, auth, fake_local, monkeypatch):
    fake_local["replies"].append(_answer(headline="Some chair", confidence=0.3))
    seen = {}

    async def run(prompt, **kw):
        seen.update(kw)
        return {"structured": _answer(headline="Eames lounge chair, 1956", confidence=0.85)}
    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(claude_cli, "run", run)
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "what is this chair"},
                           files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert d["source"] == "claude" and d["display"]["headline"] == "Eames lounge chair, 1956"
    assert seen["model"] == "sonnet" and seen["image"] and not seen.get("tools")


async def test_fresh_question_goes_to_claude_with_web(client, auth, fake_local, monkeypatch):
    seen = {}

    async def run(prompt, **kw):
        seen.update(kw)
        return {"structured": _answer(headline="Rain, 48°F", detail=["Showers after 2 pm"], fact="")}
    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(claude_cli, "run", run)
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "what's the weather tomorrow"})).json()
    assert d["source"] == "claude+web" and d["display"]["kicker"] == "ASK · CLAUDE · WEB"
    assert seen["model"] == "haiku" and seen["tools"] == ["WebSearch", "WebFetch"]
    assert fake_local["calls"] == []


async def test_claude_failure_falls_back_to_spark(client, auth, fake_local, monkeypatch):
    async def run(prompt, **kw):
        raise claude_cli.ClaudeCliError("rate limited")
    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(claude_cli, "run", run)
    fake_local["replies"].append(_answer(headline="Probably rain", needs_web=False))
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "what's the news today"})).json()
    assert d["source"] == "spark" and d["display"]["headline"] == "Probably rain"


async def test_voice_life_mode_and_fallback(client, auth, fake_local):
    fake_local["replies"].append(_answer(headline="Lima", fact=""))
    r = await client.post("/api/v1/voice", headers=auth, json={"text": "what is the capital of Peru", "mode": "life"})
    d = r.json()
    assert d["intent"] == "life_ask" and d["display"]["headline"] == "Lima" and d["reply"]
    # deals mode: anything it doesn't understand goes to Scout too
    fake_local["replies"].append(_answer(headline="1969", fact=""))
    d = (await client.post("/api/v1/voice", headers=auth, json={"text": "when was the moon landing"})).json()
    assert d["intent"] == "life_ask" and d["display"]["headline"] == "1969"
    d = (await client.post("/api/v1/voice", headers=auth, json={"text": "help", "mode": "life"})).json()
    assert d["display"]["headline"] == "Ask Scout"


async def test_price_it_without_photo_asks_for_one(client, auth, fake_local):
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "price it"})).json()
    assert d["display"]["headline"] == "Show me first"


async def test_progressive_thinking_card_then_answer(client, auth, fake_local, monkeypatch):
    import asyncio

    from app.config import get_settings

    async def run(prompt, **kw):
        await asyncio.sleep(0.05)
        raise claude_cli.ClaudeCliError("busy")  # Claude fails: the Spark answers instead
    monkeypatch.setattr(get_settings(), "progressive_results", True)
    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(claude_cli, "run", run)
    fake_local["replies"].append(_answer(headline="Likely rain", fact=""))
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "what's the weather tomorrow"})).json()
    assert d["pending"] and d["display"]["headline"] == "Thinking…" and d["display"]["kicker"] == "ASK · CLAUDE · WEB"
    for _ in range(50):
        await asyncio.sleep(0.05)
        r = (await client.get(f"/api/v1/life/{d['id']}", headers=auth)).json()
        if not r["pending"]:
            break
    assert not r["pending"] and r["display"]["headline"] == "Likely rain" and r["source"] == "spark"


@pytest.mark.parametrize("text,mode", [("deals mode", "deals"), ("switch to everyday", "life"), ("card mode", "deals"),
                                       ("scan mode", "deals"), ("everyday mode", "life"), ("switch", "toggle"),
                                       ("switch modes", "toggle")])
def test_mode_voice_intent(text, mode):
    from app.services import voice
    p = voice.parse(text)
    assert p["intent"] == "set_mode" and p["value"] == mode
    assert voice.parse("scan the binder")["intent"] == "scan_multi"  # unaffected


async def test_voice_switches_mode(client, auth):
    d = (await client.post("/api/v1/voice", headers=auth, json={"text": "switch", "mode": "life"})).json()
    assert d["intent"] == "set_mode" and d["mode"] == "deals" and d["display"]["kicker"] == "DEALS"
    assert d["display"]["footer"] == "2/2 · swipe to switch"
    d = (await client.post("/api/v1/voice", headers=auth, json={"text": "everyday mode", "mode": "deals"})).json()
    assert d["mode"] == "life" and d["display"]["headline"] == "Everyday"


async def test_price_it_routes_by_what_was_seen(client, auth, fake_local, monkeypatch):
    from app.routers import items as items_router
    from app.services import ebay, pipeline
    calls = []

    async def run_scan(db, **kw):
        calls.append("card")
        return {"id": "c1", "display": {"headline": "Charizard"}, "display_pages": [{"headline": "Charizard"}]}

    async def run_item_scan(db, photo, **kw):
        calls.append("item")
        return {"id": "i1", "kind": "item", "display": {"headline": "Pyrex"}, "display_pages": [{"headline": "Pyrex"}]}
    monkeypatch.setattr(pipeline, "run_scan", run_scan)
    monkeypatch.setattr(items_router, "run_item_scan", run_item_scan)
    monkeypatch.setattr(ebay, "configured", lambda: True)

    fake_local["replies"].append(_answer(headline="Charizard, Base Set", subject="trading_card", resale=True))
    await client.post("/api/v1/life", headers=auth, data={"text": "what's this"}, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})
    d = (await client.post("/api/v1/life", headers=auth, data={"text": "price it"})).json()
    assert calls == ["card"] and d["kind"] == "single"

    fake_local["replies"].append(_answer(headline="Pyrex bowl", subject="other", resale=True))
    await client.post("/api/v1/life", headers=auth, data={"text": "what's this"}, files={"image": ("p.jpg", _jpeg(), "image/jpeg")})
    d = (await client.post("/api/v1/voice", headers=auth, json={"text": "what's it worth", "mode": "life"})).json()
    assert calls == ["card", "item"] and d["intent"] == "price_it"
