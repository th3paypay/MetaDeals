"""Claude chat (Claude mode on the glasses): continuous conversation, photos at any point, memory. Claude mocked."""

import asyncio
from datetime import datetime, timedelta, timezone

from app.services import chat, claude_cli


def test_new_chat_and_staleness():
    assert chat.wants_new_chat("ok new chat please") and not chat.wants_new_chat("what's new")
    now = datetime(2026, 12, 2, 20, tzinfo=timezone.utc)
    assert chat.stale(now - timedelta(hours=7), now) and not chat.stale(now - timedelta(hours=1), now) and chat.stale(None)


def test_prompt_carries_history_photos_and_memories():
    p = chat.build_prompt([{"text": "what is this?", "reply": "A Pyrex bowl.", "photo_label": "photo 1",
                            "photo_note": "a turquoise Pyrex bowl"}], "how much is it worth?", 1, ["parking on level 3"])
    assert "parking on level 3" in p and "[photo 1 (a turquoise Pyrex bowl)] what is this?" in p
    assert "You: A Pyrex bowl." in p and p.rstrip().endswith("Alex now says: how much is it worth?")


async def _wait(client, auth, tid):
    for _ in range(50):
        d = (await client.get(f"/api/v1/chat/{tid}", headers=auth)).json()
        if not d["pending"]:
            return d
        await asyncio.sleep(0.05)
    raise AssertionError("still pending")


async def test_chat_round_trip_keeps_the_conversation(client, auth, monkeypatch):
    seen = []

    async def fake_run(prompt, **kw):
        seen.append((prompt, len(kw.get("images") or []), kw.get("model"), kw.get("effort")))
        return {"structured": {"headline": "About $40", "lines": ["Butterprint"], "spoken": "That's worth about forty.",
                               "full": "**$40**", "photo_note": "a Pyrex bowl" if kw.get("images") else ""},
                "model": "claude-opus-5-5", "secs": 1.2}

    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(claude_cli, "run", fake_run)
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (40, 160, 170)).save(buf, "JPEG")
    jpeg = buf.getvalue()
    r = (await client.post("/api/v1/chat", headers=auth, data={"text": "what is this?"},
                           files={"image": ("p.jpg", jpeg, "image/jpeg")})).json()
    assert r["pending"] and r["display"]["headline"] == "Thinking"
    d = await _wait(client, auth, r["id"])
    assert d["spoken"] == "That's worth about forty." and d["glance_pages"][0]["headline"] == "About $40"
    assert d["glance_pages"][0]["icon"] == "brain" and seen[0][1:] == (1, "claude-opus-5-5", "medium")
    r2 = (await client.post("/api/v1/chat", headers=auth, data={"text": "and on eBay?"})).json()
    await _wait(client, auth, r2["id"])
    assert r2["conversation_id"] == r["conversation_id"]
    assert "[photo 1 (a Pyrex bowl)] what is this?" in seen[1][0] and seen[1][1] == 1  # the earlier photo still attached
    r3 = (await client.post("/api/v1/chat", headers=auth, data={"text": "new chat"})).json()
    assert r3["conversation_id"] != r["conversation_id"] and r3["spoken"].startswith("Fresh start")
    conv = (await client.get("/api/v1/chat", headers=auth)).json()
    assert conv["conversation_id"] == r3["conversation_id"]
    assert (await client.post("/api/v1/chat", headers=auth, data={"text": " "})).status_code == 422
